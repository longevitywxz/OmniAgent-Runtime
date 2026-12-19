import asyncio
import copy
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from omniagent.gate import Gate
from omniagent.policy import Policy, parse, canonical, digest
from omniagent.flow import run, Limits, Step


@contextmanager
def connection(path):
    db = sqlite3.connect(path)
    try:
        with db:
            yield db
    finally:
        db.close()


class Tools:
    """Read-only bounded source selection. No filesystem/code/network tool."""
    def __init__(self, evidence, config, record):
        self._evidence = copy.deepcopy(evidence)
        self._config = copy.deepcopy(config)
        self._record = record
        self._calls = 0

    def _log(self, tool, arguments, count):
        self._calls += 1
        if self._calls > 5000:
            raise ValueError('Tool budget exhausted / 工具预算耗尽')
        self._record(tool, arguments, count)

    def split_task(self, batch_size=50):
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError('batch_size must be 1..100')
        n = len(self._config['expected'])
        parts = [list(range(i, min(i + batch_size, n))) for i in range(0, n, batch_size)]
        self._log('split_task', {'batch_size': batch_size}, len(parts))
        return parts

    def select_rows(self, expected_indices):
        if (type(expected_indices) is not list or len(expected_indices) > 100
                or any(type(i) is not int or not 0 <= i < len(self._config['expected']) for i in expected_indices)):
            raise ValueError('Selection requires up to 100 valid frozen expected indices')
        config = self._config
        columns = self._evidence['sources'][0]['columns']
        selected = []
        keys = {tuple(config['expected'][i][k] for k in config['identity']) for i in expected_indices}
        for row in self._evidence['rows']:
            data = dict(zip(columns, row['values']))
            if tuple(data[k] for k in config['identity']) in keys:
                selected.append(dict(row=row['row'], line=row['line'], values=data,
                                     source_sha=self._evidence['sources'][0]['sha']))
        self._log('select_rows', {'expected_indices': expected_indices}, len(selected))
        return copy.deepcopy(selected)


class ExtractiveModel:
    """Deterministic extraction from raw rows; no answer fixture or LLM."""
    controlled = True
    version = 'extractive-0.1'

    def __init__(self, tools, plan):
        self.tools = tools
        self.plan = copy.deepcopy(plan)

    async def generate(self, context):
        records = []
        for part in self.tools.split_task():
            rows = self.tools.select_rows(part)
            for index in part:
                key = self.plan['expected'][index]
                matches = [r for r in rows if all(r['values'][k] == v for k, v in key.items())]
                if matches:
                    item = matches[0]
                    record = {k: item['values'][k] for k in self.plan['fields']}
                    record[self.plan['citation']] = 'R' + str(item['row'] + 1)
                    records.append(record)
        return Step(records)

    async def retrieve(self, context):
        # Actually reread the frozen source cells; decision alone is not evidence.
        return Step([row for part in self.tools.split_task() for row in self.tools.select_rows(part)])

    async def repair(self, context):
        return await self.generate(context)


class Runtime:
    """Host-owned single CSV/TSV policy. Arbitrary natural-language execution is refused."""
    def __init__(self, policy_path, *, store='runtime.sqlite3'):
        path = Path(policy_path).resolve()
        raw = path.read_bytes()
        if len(raw) > 1024 * 1024:
            raise ValueError('Policy exceeds 1 MiB')
        config = parse(raw.decode('utf-8-sig'))
        if (type(config) is not dict or type(config.get('sources')) is not dict
                or len(config['sources']) != 1 or 'join' in config):
            raise ValueError('Runtime v0.1 supports one CSV/TSV source; multi-file execution is out of scope')
        source = next(iter(config['sources'].values()))
        if (type(source) is not dict or set(source) != {'path'}
                or Path(source['path']).suffix.lower() not in ('.csv', '.tsv')):
            raise ValueError('Runtime accepts an unmapped CSV/TSV source only')
        self._gate = Gate(Policy.from_dict(config, base_dir=path.parent))
        self._config = copy.deepcopy(config)
        self.store = str(store)
        self._models = {'extractive': ExtractiveModel}
        with connection(self.store) as db:
            db.execute('CREATE TABLE IF NOT EXISTS runtime_tasks(run TEXT PRIMARY KEY, spec TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS runtime_bindings(task TEXT PRIMARY KEY, spec TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS runtime_tools(run TEXT, seq INTEGER, body TEXT, PRIMARY KEY(run,seq))')

    def register_model(self, name, factory):
        if type(name) is not str or not name or len(name) > 80 or not callable(factory):
            raise ValueError('Model needs a name and trusted factory(tools, plan)')
        if name in self._models:
            raise ValueError('Model already registered')
        self._models[name] = factory

    def inspect(self, run_id):
        from omniagent.flow import Store
        db = Store(self.store)
        try:
            state = db.inspect(run_id)
            return dict(run_id=run_id, state=state, trace=db.events(run_id), tools=self._tool_trace(run_id))
        finally:
            db.close()

    def _tool_trace(self, run_id):
        with connection(self.store) as db:
            return [parse(r[0]) for r in db.execute('SELECT body FROM runtime_tools WHERE run=? ORDER BY seq', (run_id,))]

    async def arun(self, task, *, model='extractive', task_id=None, limits=None, run_id=None,
                   review_records=None, pause_after=None):
        def refused(code, reason):
            return dict(status='REVIEW', code=code, reason=reason, output=None)
        if (type(task) is not dict or set(task) != {'operation', 'description'}
                or task.get('operation') != 'evidence_report' or type(task.get('description')) is not str
                or not task['description'].strip() or len(task['description']) > 4000):
            return refused('TASK_OUT_OF_SCOPE', '仅支持宿主策略范围的结构化证据报告；不解释描述中的指令。')
        if type(model) is not str or model not in self._models:
            return refused('MODEL_NOT_REGISTERED', '模型未注册。')
        if run_id is not None and (type(run_id) is not str or not run_id or len(run_id)>256):
            return refused('INVALID_RUN_ID', '运行编号无效。')
        task = parse(canonical(task))
        restoring = run_id is not None
        run_id = run_id or uuid4().hex
        if task_id is not None and (type(task_id) is not str or not task_id or len(task_id)>128):
            return refused('INVALID_TASK_ID', '任务编号须为最多128字符的非空字符串。')
        spec = canonical({'task': task, 'policy_sha': self._gate.policy_sha, 'model': model})
        task_id = task_id or digest(parse(spec))
        with connection(self.store) as db:
            # Serialize both check/insert pairs across processes. IGNORE alone
            # cannot ensure that the winning row belongs to this request.
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT spec FROM runtime_tasks WHERE run=?', (run_id,)).fetchone()
            if restoring and previous is None:
                return refused('RUN_NOT_FOUND', '恢复的运行编号不存在，不能隐式新建运行。')
            if previous and previous[0] != spec:
                return refused('RESUME_TASK_MISMATCH', '恢复任务或来源策略不一致。')
            binding = db.execute('SELECT spec FROM runtime_bindings WHERE task=?', (task_id,)).fetchone()
            if binding and binding[0] != spec:
                return refused('TASK_BINDING_MISMATCH', '任务编号已绑定其他任务、策略或模型；请使用新的编号。')
            db.execute('INSERT OR IGNORE INTO runtime_bindings VALUES(?,?)', (task_id, spec))
            db.execute('INSERT OR IGNORE INTO runtime_tasks VALUES(?,?)', (run_id, spec))
        config = self._config
        fields = list(config['identity'])
        for metric in config['metrics']:
            fields.append(metric['value'])
            if metric.get('unit') and metric['unit'] not in fields:
                fields.append(metric['unit'])
        plan = dict(operation='evidence_report', description=task['description'],
                    expected=copy.deepcopy(config['expected']), fields=fields,
                    citation=config.get('citation', 'ref'), model=model,
                    steps=['split_task', 'select_rows', 'structured_report', 'Gate.check', 'final_Gate', 'local_delivery'],
                    policy_sha=self._gate.policy_sha, source_sha=self._gate.source_sha)
        def record(tool, arguments, count):
            with connection(self.store) as db:
                seq = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM runtime_tools WHERE run=?', (run_id,)).fetchone()[0]
                db.execute('INSERT INTO runtime_tools VALUES(?,?,?)', (run_id, seq, canonical(
                    dict(tool=tool, arguments=arguments, rows=count, seq=seq, time=time.time(),
                         policy_sha=self._gate.policy_sha, source_sha=self._gate.source_sha))))
        tools = Tools(self._gate.evidence(), config, record)
        try:
            agent = self._models[model](tools, copy.deepcopy(plan))
            result = await run(self._gate, agent, store=self.store, task_id=task_id,
                               limits=limits or Limits(), run_id=run_id,
                               review_records=review_records, pause_after=pause_after)
        except Exception as exc:
            result = dict(status='REVIEW', code='RUNTIME_ERROR', reason=type(exc).__name__, output=None, run_id=run_id)
        # flow revalidates delivered checkpoints too. Never expose a stale output.
        if result.get('output') is not None:
            final = self._gate.check(result['output'])
            if not final.allowed:
                result.update(status='REVIEW', code='FINAL_CHECK_FAILED', output=None)
            result['verification'] = final.to_dict()
        else:
            result['verification'] = result.get('decision')
        actual_run = result.get('run_id', run_id)
        from . import __version__
        result.update(plan=plan, tools=self._tool_trace(actual_run), runtime_version=__version__, model=model)
        return result

    def run(self, task, **kwargs):
        return asyncio.run(self.arun(task, **kwargs))
