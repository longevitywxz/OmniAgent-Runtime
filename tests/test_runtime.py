import asyncio
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from omniagent.flow import Step, Limits
from omniagent_runtime import Runtime, ExtractiveModel

ROOT = Path(__file__).resolve().parents[1]
TASK = {'operation': 'evidence_report', 'description': 'Report selected records / 汇总策略内记录'}


class Wrong(ExtractiveModel):
    async def generate(self, context):
        step = await super().generate(context)
        step.payload[0][self.plan['fields'][-2]] = '999'
        return step

    async def repair(self, context):
        return await ExtractiveModel.generate(self, context)


class AlwaysWrong(Wrong):
    async def repair(self, context):
        return await self.generate(context)


class Slow(ExtractiveModel):
    async def generate(self, context):
        await asyncio.sleep(1)
        return await super().generate(context)


class UnknownField(ExtractiveModel):
    async def generate(self, context):
        step = await super().generate(context)
        step.payload[0]['unapproved'] = 'extra'
        return step

    async def repair(self, context):
        return await self.generate(context)


class WrongReference(ExtractiveModel):
    async def generate(self, context):
        step = await super().generate(context)
        step.payload[0]['ref'] = 'R1'
        return step

    async def repair(self, context):
        return await self.generate(context)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)

    def runtime(self, domain='shipping'):
        return Runtime(ROOT/'examples'/domain/'policy.json', store=self.path/'state.sqlite3')

    def test_two_domains_actual_final_gate_and_raw_refs(self):
        for domain in ('shipping', 'laboratory'):
            r = self.runtime(domain).run(TASK)
            self.assertEqual(r['status'], 'DELIVERED', r)
            self.assertTrue(r['verification']['allowed'])
            self.assertEqual(len(r['output']), 2)
            self.assertTrue(any(t['tool']=='select_rows' for t in r['tools']))
            self.assertIn('final_verify', [e['event'] for e in r['trace']])

    def test_repair_and_actual_reread(self):
        rt = self.runtime(); rt.register_model('wrong', Wrong)
        r = rt.run(TASK, model='wrong')
        self.assertEqual(r['status'], 'DELIVERED', r)
        self.assertEqual(r['attempts'], 2)
        self.assertIn('retrieve_completed', [e['event'] for e in r['trace']])

    def test_repeated_failure_human_rejection_and_valid_review(self):
        rt = self.runtime(); rt.register_model('wrong', AlwaysWrong)
        r = rt.run(TASK, model='wrong')
        self.assertEqual(r['status'], 'REVIEW'); self.assertIsNone(r['output'])
        bad = rt.run(TASK, model='wrong', run_id=r['run_id'], review_records=[])
        self.assertEqual(bad['code'], 'HUMAN_REVIEW_REJECTED')
        good = self.runtime().run(TASK)['output']
        fixed = rt.run(TASK, model='wrong', run_id=r['run_id'], review_records=good)
        self.assertEqual(fixed['status'], 'DELIVERED', fixed)

    def test_pause_resume_and_idempotent_delivery(self):
        rt = self.runtime(); r = rt.run(TASK, pause_after=1)
        self.assertEqual(r['status'], 'PAUSED')
        r = rt.run(TASK, run_id=r['run_id'])
        self.assertEqual(r['status'], 'DELIVERED')
        again = rt.run(TASK)
        self.assertEqual(again['code'], 'ALREADY_DELIVERED')
        self.assertEqual(again['output'], r['output'])

    def test_model_and_task_binding(self):
        rt = self.runtime(); rt.run(TASK, task_id='job1')
        rt.register_model('alternate', ExtractiveModel)
        r = rt.run(TASK, model='alternate', task_id='job1')
        self.assertEqual(r['code'], 'TASK_BINDING_MISMATCH')
        r = rt.run(TASK, model='alternate')
        self.assertEqual(r['code'], 'MATCH')
        self.assertFalse(r.get('replayed', False))

    def test_scope_model_and_bad_resume(self):
        rt = self.runtime()
        self.assertEqual(rt.run({'operation':'shell', 'description':'anything'})['code'], 'TASK_OUT_OF_SCOPE')
        self.assertEqual(rt.run(TASK, model='online')['code'], 'MODEL_NOT_REGISTERED')
        r = rt.run(TASK, pause_after=1)
        task = dict(TASK, description='changed')
        self.assertEqual(rt.run(task, run_id=r['run_id'])['code'], 'RESUME_TASK_MISMATCH')

    def test_budget_and_timeout(self):
        rt = self.runtime()
        r = rt.run(TASK, limits=Limits(max_cost=0))
        self.assertEqual(r['code'], 'MAX_COST'); self.assertIsNone(r['output'])
        rt.register_model('slow', Slow)
        r = rt.run(TASK, model='slow', limits=Limits(timeout_seconds=.02))
        self.assertEqual(r['code'], 'TIMEOUT'); self.assertIsNone(r['output'])

    def test_same_key_conflict_and_missing_unit_block(self):
        for extra in ('East,2026-11,Local A,99,days\n', 'East,2026-11,Local A,99,\n'):
            source = (ROOT/'examples/shipping/source.csv').read_text(encoding='utf-8') + extra
            (self.path/'source.csv').write_text(source, encoding='utf-8')
            config = json.loads((ROOT/'examples/shipping/policy.json').read_text())
            (self.path/'policy.json').write_text(json.dumps(config), encoding='utf-8')
            r = Runtime(self.path/'policy.json', store=self.path/(str(len(extra))+'.sqlite3')).run(TASK)
            self.assertEqual(r['status'], 'REVIEW', r); self.assertIsNone(r['output'])

    def test_cli_subprocess(self):
        result = subprocess.run([sys.executable,'-B','-m','omniagent_runtime','run',
            '--policy',str(ROOT/'examples/shipping/policy.json'),'--task','Shipping summary',
            '--store',str(self.path/'cli.sqlite3')], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr+result.stdout)
        self.assertEqual(json.loads(result.stdout)['status'], 'DELIVERED')

    def test_actual_changed_final_and_extra_fields_rejected(self):
        rt = self.runtime(); rt.register_model('extra', UnknownField)
        r = rt.run(TASK, model='extra')
        self.assertEqual(r['status'], 'REVIEW'); self.assertIsNone(r['output'])
        self.assertEqual(r['verification']['code'], 'UNKNOWN_FIELD')

    def test_same_value_wrong_version_reference(self):
        source = (ROOT/'examples/shipping/source.csv').read_text(encoding='utf-8').replace('3.5', '4.25')
        (self.path/'source.csv').write_text(source, encoding='utf-8')
        (self.path/'policy.json').write_text((ROOT/'examples/shipping/policy.json').read_text(), encoding='utf-8')
        rt = Runtime(self.path/'policy.json', store=self.path/'wrongref.sqlite3')
        rt.register_model('wrongref', WrongReference)
        r = rt.run(TASK, model='wrongref')
        self.assertEqual(r['status'], 'REVIEW'); self.assertIsNone(r['output'])

    def test_tools_cannot_select_outside_frozen_scope(self):
        def factory(tools, plan):
            for indices in ([-1], [2], [True]):
                with self.assertRaises(ValueError):
                    tools.select_rows(indices)
            rows = tools.select_rows([0, 1])
            self.assertEqual({r['row'] for r in rows}, {1, 2})
            rows[0]['values']['transit'] = 'tampered'
            self.assertNotEqual(tools.select_rows([0,1])[0]['values']['transit'], 'tampered')
            return ExtractiveModel(tools, plan)
        rt = self.runtime(); rt.register_model('bounds', factory)
        self.assertEqual(rt.run(TASK, model='bounds')['status'], 'DELIVERED')

    def test_source_snapshot_and_missing_identity(self):
        config = json.loads((ROOT/'examples/shipping/policy.json').read_text())
        (self.path/'policy.json').write_text(json.dumps(config), encoding='utf-8')
        original = (ROOT/'examples/shipping/source.csv').read_text()
        (self.path/'source.csv').write_text(original, encoding='utf-8')
        rt = Runtime(self.path/'policy.json', store=self.path/'snapshot.sqlite3')
        (self.path/'source.csv').write_text(original.replace('4.25','999'), encoding='utf-8')
        r = rt.run(TASK)
        self.assertEqual(r['output'][0]['transit'], '4.25')
        config['expected'][0]['route'] = 'missing'
        (self.path/'policy.json').write_text(json.dumps(config), encoding='utf-8')
        r = Runtime(self.path/'policy.json', store=self.path/'missing.sqlite3').run(TASK)
        self.assertEqual(r['status'], 'REVIEW'); self.assertIsNone(r['output'])

    def test_multifile_scope_explicitly_rejected(self):
        config = json.loads((ROOT/'examples/shipping/policy.json').read_text())
        config['sources']['other'] = {'path':'else.csv'}
        (self.path/'policy.json').write_text(json.dumps(config), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'out of scope'):
            Runtime(self.path/'policy.json', store=self.path/'bad.sqlite3')

    def test_nonexistent_resume_and_duplicate_model_registration(self):
        rt = self.runtime()
        self.assertEqual(rt.run(TASK, run_id='missing')['code'], 'RUN_NOT_FOUND')
        with self.assertRaisesRegex(ValueError, 'already registered'):
            rt.register_model('extractive', AlwaysWrong)
        self.assertEqual(rt.run(TASK)['status'], 'DELIVERED')

    def test_consistent_duplicate_group_produces_one_report_item(self):
        original = (ROOT/'examples/shipping/source.csv').read_text(encoding='utf-8')
        (self.path/'source.csv').write_text(original+'East,2026-11,Local A,4.25,days\n', encoding='utf-8')
        (self.path/'policy.json').write_text((ROOT/'examples/shipping/policy.json').read_text(), encoding='utf-8')
        r = Runtime(self.path/'policy.json', store=self.path/'duplicate.sqlite3').run(TASK)
        self.assertEqual(r['status'], 'DELIVERED', r)
        self.assertEqual(len(r['output']), 2)
        self.assertEqual(r['tools'][1]['rows'], 3)

    def test_atomic_task_binding_concurrent_different_models(self):
        barrier = Barrier(2)
        def worker(model):
            rt = self.runtime()
            rt.register_model('alternate', ExtractiveModel)
            barrier.wait(timeout=5)
            return rt.run(TASK, model=model, task_id='shared-task')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, ['extractive','alternate']))
        self.assertEqual(sorted(r['status'] for r in results), ['DELIVERED','REVIEW'])
        self.assertEqual([r['code'] for r in results if r['status']=='REVIEW'], ['TASK_BINDING_MISMATCH'])


if __name__ == '__main__':
    unittest.main()
