"""Execute bounded read-only plans over a host-owned resource catalog."""
import csv
from fractions import Fraction
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import stat
from time import monotonic

from omniagent.policy import parse

_NAME = r'[A-Za-z][A-Za-z0-9_-]{0,63}'
_ARGS = {'read': {'start', 'end'}, 'search': {'query'}, 'sum': {'column'}}


class TaskError(ValueError):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def plan_request(request):
    """Recognize the entire clause so unsupported suffixes never execute."""
    patterns = [
        ('read', rf'(?:read\s+({_NAME})\s+lines\s+(\d+)-(\d+)|读取\s*({_NAME})\s*第\s*(\d+)\s*[至到-]\s*(\d+)\s*行)'),
        ('search', rf'(?:search\s+({_NAME})\s+for\s+"([^"\n]+)"|在\s*({_NAME})\s*中查找\s*“([^”\n]+)”)'),
        ('sum', rf'(?:sum\s+({_NAME})\s+column\s+([^\s;，]+)|汇总\s*({_NAME})\s*的\s*([^\s;，]+)\s*列)'),
    ]
    steps = []
    for clause in re.split(r'；|;|，\s*并|\s+and then\s+', request.strip(), flags=re.I):
        for tool, pattern in patterns:
            match = re.fullmatch(pattern, clause.strip().removesuffix('。'), re.I)
            if match:
                resource, *args = [value for value in match.groups() if value is not None]
                step = dict(tool=tool, resource=resource)
                if tool == 'read':
                    step.update(start=int(args[0]), end=int(args[1]))
                else:
                    step['query' if tool == 'search' else 'column'] = args[0]
                steps.append(step)
                break
        else:
            raise TaskError('UNSUPPORTED_REQUEST', '请求不符合读取、查找或汇总语法 / Unsupported read, search or sum clause')
    return steps


class TaskRuntime:
    """Host configuration grants tools per file. A planner proposes data only."""
    @classmethod
    def from_file(cls, path, *, expected_sha256=None):
        path = Path(path).resolve(strict=True)
        with path.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError('Policy exceeds 64 KiB')
        if expected_sha256 is not None and sha256(raw).hexdigest() != expected_sha256:
            raise TaskError('POLICY_CHANGED', 'Policy bytes differ from the queued snapshot')
        config = parse(raw.decode('utf-8-sig'))
        if type(config) is not dict or 'resources' not in config or set(config) - {'resources', 'max_steps', 'max_bytes', 'timeout_seconds'}:
            raise ValueError('Invalid task policy')
        return cls(path.parent, **config)

    def __init__(self, root, resources, *, max_steps=8, max_bytes=262144, timeout_seconds=10):
        self.root = Path(root).resolve(strict=True)
        if (not self.root.is_dir() or type(max_steps) is not int or not 1 <= max_steps <= 32
                or type(max_bytes) is not int or not 1 <= max_bytes <= 1048576
                or type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 60
                or type(resources) is not dict or not 1 <= len(resources) <= 64):
            raise ValueError('Invalid resource catalog or task budget')
        self.max_steps, self.max_bytes, self.timeout = max_steps, max_bytes, timeout_seconds
        self._catalog = {}
        for name, spec in resources.items():
            if (type(name) is not str or not re.fullmatch(_NAME, name) or type(spec) is not dict
                    or set(spec) != {'path', 'tools'} or type(spec['path']) is not str
                    or type(spec['tools']) is not list or not spec['tools']
                    or any(type(t) is not str or t not in _ARGS for t in spec['tools'])):
                raise ValueError('Invalid resource entry')
            relative = Path(spec['path'])
            if relative.anchor or '..' in relative.parts:
                raise ValueError('Resource path must be relative to policy directory')
            self._catalog[name] = (relative, frozenset(spec['tools']))

    def run(self, request, *, planner=None):
        started = monotonic()
        used_bytes = 0
        completed = 0
        plan = []
        snapshots = {}

        def deadline():
            if monotonic() - started >= self.timeout:
                raise TaskError('TIMEOUT', 'Task deadline exceeded')

        def snapshot(resource):
            nonlocal used_bytes
            if resource in snapshots:
                return snapshots[resource]
            path = (self.root / self._catalog[resource][0]).resolve(strict=True)
            if not path.is_relative_to(self.root) or not stat.S_ISREG(path.stat().st_mode):
                raise TaskError('RESOURCE_DENIED', 'Resource must resolve to a regular file inside the policy directory')
            with path.open('rb') as stream:
                raw = stream.read(self.max_bytes - used_bytes + 1)
            if len(raw) + used_bytes > self.max_bytes:
                raise TaskError('BYTE_LIMIT', 'Cumulative source byte budget exhausted')
            used_bytes += len(raw)
            snapshots[resource] = (raw.decode('utf-8-sig'), sha256(raw).hexdigest())
            return snapshots[resource]

        def receipt(status, code, output=None, reason=None):
            return dict(status=status, code=code, reason=reason, plan=plan, output=output,
                        completed_steps=completed, bytes_read=used_bytes,
                        limits=dict(steps=self.max_steps, bytes=self.max_bytes, timeout_seconds=self.timeout))

        try:
            if type(request) is not str or not request.strip() or len(request) > 2000:
                raise TaskError('INVALID_REQUEST', 'Request must contain 1–2000 characters')
            proposed = (planner(request, {name: sorted(tools) for name, (_, tools) in self._catalog.items()})
                        if planner is not None else plan_request(request))
            deadline()
            if type(proposed) is not list or not 1 <= len(proposed) <= self.max_steps:
                raise TaskError('STEP_LIMIT', 'Plan is empty or exceeds the step budget')
            for step in proposed:
                if type(step) is not dict or type(step.get('tool')) is not str or type(step.get('resource')) is not str:
                    raise TaskError('INVALID_PLAN', 'Each step needs a tool and catalog resource')
                tool, resource = step['tool'], step['resource']
                if resource not in self._catalog or tool not in self._catalog[resource][1]:
                    raise TaskError('TOOL_DENIED', 'Tool or resource outside host permission')
                if set(step) != {'tool', 'resource'} | _ARGS[tool]:
                    raise TaskError('INVALID_PLAN', 'Unexpected plan fields')
                if tool == 'read':
                    if any(type(step[k]) is not int for k in ('start', 'end')) or not 1 <= step['start'] <= step['end'] <= step['start'] + 99:
                        raise TaskError('INVALID_PLAN', 'Read requests at most 100 positive numbered lines')
                elif any(type(step[k]) is not str or not step[k].strip() or len(step[k]) > 256 for k in _ARGS[tool]):
                    raise TaskError('INVALID_PLAN', 'Empty or oversized tool argument')
            plan = [dict(step) for step in proposed]
            output = []
            for step in plan:
                deadline()
                resource, tool = step['resource'], step['tool']
                source, digest = snapshot(resource)
                result, spans = _execute(source, step, deadline)
                output.append(dict(tool=tool, resource=resource, result=result,
                                   evidence=dict(resource=resource, sha256=digest, line_spans=spans)))
                if len(json.dumps(output, ensure_ascii=False).encode('utf-8')) > self.max_bytes:
                    raise TaskError('OUTPUT_LIMIT', 'Output exceeds byte budget')
                completed += 1
                deadline()
            return receipt('COMPLETED', 'MATCH', output)
        except TaskError as exc:
            return receipt('REVIEW', exc.code, reason=str(exc))
        except (OSError, UnicodeError, csv.Error, ValueError, ArithmeticError) as exc:
            return receipt('REVIEW', 'INPUT_ERROR', reason=type(exc).__name__)
        except Exception as exc:
            return receipt('REVIEW', 'TASK_ERROR', reason=type(exc).__name__)


def _execute(source, step, deadline):
    tool = step['tool']
    if tool in ('read', 'search'):
        lines = source.split('\n')
        if lines[-1] == '':
            lines.pop()
        if tool == 'read':
            if step['end'] > len(lines):
                raise TaskError('LINE_RANGE', 'Requested line is absent')
            hits = [(n, lines[n - 1].removesuffix('\r')) for n in range(step['start'], step['end'] + 1)]
        else:
            hits = []
            for n, line in enumerate(lines, 1):
                deadline()
                if step['query'] in line:
                    hits.append((n, line.removesuffix('\r')))
                    if len(hits) > 100:
                        raise TaskError('MATCH_LIMIT', 'Search matches exceed 100 lines')
        return [dict(line=n, text=line) for n, line in hits], [[n, n] for n, _ in hits]
    reader = csv.reader(StringIO(source, newline=''), strict=True)
    columns = next(reader, [])
    if not columns or any(not c.strip() for c in columns) or len(set(columns)) != len(columns) or step['column'] not in columns:
        raise TaskError('INVALID_TABLE', 'Missing or ambiguous CSV header')
    index = columns.index(step['column'])
    total = Fraction(0)
    spans = []
    start = reader.line_num + 1
    for row in reader:
        deadline()
        if len(spans) >= 2000 or len(row) != len(columns) or not re.fullmatch(r'[+-]?[0-9]{1,128}(?:\.[0-9]{1,128})?', row[index]):
            raise TaskError('INVALID_TABLE', 'CSV row count, width or exact decimal is invalid')
        total += Fraction(row[index])
        spans.append([start, reader.line_num])
        start = reader.line_num + 1
    if not spans:
        raise TaskError('INVALID_TABLE', 'CSV contains no data rows')
    return dict(column=step['column'], count=len(spans), exact_sum=str(total)), [[1, spans[0][0]-1], *spans]
