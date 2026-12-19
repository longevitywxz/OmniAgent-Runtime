import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omniagent_runtime import TaskRuntime
from omniagent_runtime.cli import main
from contextlib import redirect_stdout
from io import StringIO

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/general/policy.json'


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.runtime = TaskRuntime.from_file(EXAMPLE)

    def test_three_real_operations_and_chained_request(self):
        read = self.runtime.run('read notes lines 1-2')
        self.assertEqual(read['output'][0]['result'][0]['text'], 'Shipping log')
        search = self.runtime.run('在 notes 中查找“超时”')
        self.assertEqual(search['output'][0]['evidence']['line_spans'], [[2, 2]])
        result = self.runtime.run('汇总 orders 的 amount 列')
        self.assertEqual(result['output'][0]['result']['exact_sum'], '15')
        chain = self.runtime.run('读取 notes 第1至2行；在 notes 中查找“超时”，并汇总 orders 的 amount 列')
        self.assertEqual(chain['status'], 'COMPLETED')
        self.assertEqual(chain['completed_steps'], 3)
        self.assertEqual(chain['output'][0]['evidence']['sha256'], chain['output'][1]['evidence']['sha256'])
        self.assertEqual(chain['bytes_read'], sum((EXAMPLE.parent / n).stat().st_size for n in ('notes.txt', 'orders.csv')))

    def test_plan_denial_precedes_any_file_read(self):
        r = self.runtime.run('read notes lines 1-2; read orders lines 1-2')
        self.assertEqual((r['code'], r['bytes_read'], r['output']), ('TOOL_DENIED', 0, None))
        self.assertEqual(self.runtime.run('read notes lines 1-2 and delete the file')['code'], 'UNSUPPORTED_REQUEST')

    def test_planner_cannot_supply_paths_or_unauthorized_actions(self):
        def planner(request, catalog):
            self.assertEqual(catalog['orders'], ['sum'])
            return [dict(tool='sum', resource='orders', column='amount')]
        self.assertEqual(self.runtime.run('请算这些订单一共多少钱', planner=planner)['status'], 'COMPLETED')
        r = self.runtime.run('free text', planner=lambda *_: [dict(tool='read', resource='../secret', start=1, end=1)])
        self.assertEqual(r['code'], 'TOOL_DENIED')

    def test_budgets_fail_closed(self):
        self.assertEqual(self.runtime.run(';'.join(['read notes lines 1-1']*5))['code'], 'STEP_LIMIT')
        rt = TaskRuntime(EXAMPLE.parent, {'notes': {'path':'notes.txt','tools':['read']}}, max_bytes=4)
        self.assertEqual(rt.run('read notes lines 1-1')['code'], 'BYTE_LIMIT')
        self.assertIsNone(self.runtime.run('read notes lines 1-1; read notes lines 1-99')['output'])

    def test_exact_sum_multiline_evidence_and_invalid_value(self):
        with TemporaryDirectory(dir=EXAMPLE.parent) as temp:
            root = Path(temp)
            table = root/'test.csv'
            table.write_text('name,amount\n"line\nbreak",0.1\na,0.2\n', encoding='utf-8')
            rt = TaskRuntime(root, {'orders': {'path':'test.csv','tools':['sum']}})
            r = rt.run('sum orders column amount')
            self.assertEqual(r['output'][0]['result']['exact_sum'], '3/10')
            self.assertEqual(r['output'][0]['evidence']['line_spans'], [[1,1],[2,3],[4,4]])
            table.write_text('name,amount\na,NaN\n', encoding='utf-8')
            self.assertEqual(rt.run('sum orders column amount')['code'], 'INVALID_TABLE')

    def test_cli(self):
        with redirect_stdout(StringIO()) as out:
            status = main(['task','--policy',str(EXAMPLE),'--request','search notes for "timeout"'])
        self.assertEqual(status,0)
        self.assertEqual(json.loads(out.getvalue())['output'][0]['evidence']['line_spans'], [[3,3]])
