"""One local model request produces an untrusted plan for TaskRuntime."""
import ipaddress
import json
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from omniagent.policy import parse
from .tasks import TaskError


def plan_schema(catalog):
    """Describe only authorized shapes. TaskRuntime still validates the entire plan."""
    cases = []
    for tool, fields in [('read', ('start', 'end')), ('search', ('query',)), ('sum', ('column',))]:
        aliases = sorted(name for name, tools in catalog.items() if tool in tools)
        if not aliases:
            continue
        props = {'tool': {'type': 'string', 'enum': [tool]},
                 'resource': {'type': 'string', 'enum': aliases}}
        for key in fields:
            props[key] = {'type': 'integer'} if tool == 'read' else {'type': 'string'}
        cases.append(dict(type='object', properties=props, required=list(props), additionalProperties=False))
    if not cases:
        raise TaskError('TOOL_DENIED', 'No permitted operation')
    return dict(type='object', properties={'steps': dict(type='array', items={'anyOf': cases})},
                required=['steps'], additionalProperties=False)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise TaskError('PLANNER_REDIRECT', 'Local planner redirects are disabled')


class LocalPlanner:
    def __init__(self, provider, endpoint, model, *, timeout=5, api_key=None):
        url = urlsplit(endpoint)
        try:
            loopback = ipaddress.ip_address(url.hostname or '').is_loopback
        except ValueError:
            loopback = False
        if (provider not in ('ollama', 'openai') or url.scheme != 'http' or not loopback
                or url.username is not None or url.password is not None or url.query or url.fragment
                or url.path not in ('', '/', '/v1', '/v1/') or not url.port):
            raise ValueError('Use an explicit loopback HTTP endpoint and port')
        if type(model) is not str or not model.strip() or len(model) > 128 or not 0 < timeout <= 30:
            raise ValueError('Invalid model or timeout')
        self.provider, self.model, self.timeout, self.api_key = provider, model, timeout, api_key
        self.url = url._replace(path='/api/chat' if provider == 'ollama' else '/v1/chat/completions').geturl()

    def __call__(self, request, catalog):
        system = ('Create one JSON object with exactly one field steps, an array. '
                  'Each step has tool and resource. read requires integer start,end, '
                  'search requires string query, sum requires string column. '
                  'Use only listed aliases and their allowed tools. Return no code or paths. '
                  'Use an empty array when the request cannot be fulfilled.')
        return self.complete_json(system, dict(request=request, catalog=catalog),
                                  schema=plan_schema(catalog))

    def complete_json(self, system, request, *, schema=None):
        """Request one structured steps envelope from the configured loopback transport."""
        payload = dict(model=self.model, messages=[dict(role='system', content=system),
                   dict(role='user', content=json.dumps(request, ensure_ascii=False))],
                   temperature=0, stream=False)
        if self.provider == 'ollama':
            payload.pop('temperature')
            payload.update(format=schema if schema is not None else 'json', think=False,
                           options=dict(temperature=0, num_predict=768))
        else:
            payload.update(response_format=dict(type='json_object'), max_tokens=768)
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers['Authorization'] = 'Bearer ' + self.api_key
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(Request(self.url, json.dumps(payload).encode(), headers), timeout=self.timeout) as reply:
                raw = reply.read(65537)
            if len(raw) > 65536:
                raise TaskError('PLANNER_LIMIT', 'Model response exceeds 64 KiB')
            body = parse(raw.decode())
            content = (body['message']['content'] if self.provider == 'ollama'
                       else body['choices'][0]['message']['content'])
            if type(content) is not str:
                raise ValueError('Expected JSON text')
            plan = parse(content)
            if type(plan) is not dict or set(plan) != {'steps'} or type(plan['steps']) is not list:
                raise ValueError('Expected exactly one steps array')
            return plan['steps']
        except TaskError:
            raise
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise TaskError('PLANNER_ERROR', type(exc).__name__) from exc
