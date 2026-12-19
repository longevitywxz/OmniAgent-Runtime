import json
from hashlib import sha256
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from contextlib import closing
from unittest.mock import patch

from omniagent_runtime import WorkflowRuntime
from omniagent_runtime.delivery import policy_from, read_tables, join_tables

ROOT=Path(__file__).resolve().parents[1]
EXAMPLE=ROOT/'examples/workflow-logistics'


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.inputs=self.root/'inputs'
        shutil.copytree(EXAMPLE,self.inputs)
        self.policy=self.inputs/'policy.json'
        self.out=self.root/'out'
        self.store=self.root/'workflow.sqlite3'

    def invoke(self,scope='a',**kwargs):
        return WorkflowRuntime(self.policy,store=self.store,scope=scope).run(run_id='sample',out=self.out,**kwargs)

    def test_exact_contract_arbitrary_source_order_and_matching_versions(self):
        run=self.invoke()
        self.assertEqual(run['status'],'DELIVERED',run)
        self.assertEqual({p.name for p in self.out.iterdir()},{'report.json','report.csv','report.md'})
        actual=json.loads((self.out/'report.json').read_text(encoding='utf-8'))
        self.assertEqual(actual,dict(schema='oa-delivery/1',sources={name:sha256((self.inputs/(name+'.csv')).read_bytes()).hexdigest() for name in ('orders','rates')},
                         rows=[dict(group=['East'],total='12',unit='CNY',refs=[[1,3],[2,1]]),dict(group=['West'],total='12.75',unit='CNY',refs=[[3,2]])]))
        self.assertEqual((self.out/'report.md').read_bytes(),b'| group | total | unit | refs |\n| --- | --- | --- | --- |\n| East | 12 | CNY | 1:3;2:1 |\n| West | 12.75 | CNY | 3:2 |\n')
        self.assertEqual((self.out/'report.csv').read_bytes(),b'group,total,unit,refs\nEast,12,CNY,1:3;2:1\nWest,12.75,CNY,3:2\n')

    def test_independent_process_resume_reuses_checkpoints(self):
        base=[sys.executable,'-B','-m','omniagent_runtime','workflow','--policy',str(self.policy),'--store',str(self.store),
              '--scope','a','--run-id','sample','--out',str(self.out)]
        first=json.loads(subprocess.check_output(base+['--pause-after','2'],cwd=ROOT))
        self.assertEqual(first['completed_stages'],['read','join'])
        self.assertFalse(self.out.exists())
        second=json.loads(subprocess.check_output(base,cwd=ROOT))
        self.assertEqual(second['reused_stages'],['read','join'])
        self.assertEqual(second['status'],'DELIVERED')
        self.assertEqual(json.loads(subprocess.check_output(base,cwd=ROOT))['code'],'ALREADY_DELIVERED')

    def test_scope_and_changed_input_block_resume(self):
        self.assertEqual(self.invoke(pause_after=1)['status'],'PAUSED')
        self.assertEqual(self.invoke(scope='b')['code'],'SCOPE_DENIED')
        rates=self.inputs/'rates.csv'
        rates.write_bytes(rates.read_bytes().replace(b'5,CNY',b'6,CNY'))
        self.assertEqual(self.invoke()['code'],'INPUT_CHANGED')
        self.assertFalse(self.out.exists())

    def test_final_recheck_accepts_crlf_and_rejects_tamper(self):
        self.assertEqual(self.invoke()['status'],'DELIVERED')
        for file in self.out.iterdir():
            file.write_bytes(file.read_bytes().replace(b'\n', b'\r\n'))
        self.assertEqual(self.invoke()['code'],'ALREADY_DELIVERED')
        report=self.out/'report.csv'
        report.write_bytes(report.read_bytes().replace(b'East,12,',b'East,13,'))
        self.assertEqual(self.invoke()['code'],'OUTPUT_CHANGED')
        self.assertIn(b'East,13,',report.read_bytes())

    def test_after_rename_exception_recovers_without_repairing_files(self):
        publish=WorkflowRuntime._publish
        def broken(runtime,out,artifacts,check_current):
            publish(runtime,out,artifacts,check_current)
            raise OSError('simulated stop after publishing')
        with patch.object(WorkflowRuntime,'_publish',broken):
            self.assertEqual(self.invoke()['status'],'REVIEW')
        hashes={p.name:sha256(p.read_bytes()).hexdigest() for p in self.out.iterdir()}
        recovered=self.invoke()
        self.assertEqual(recovered['reused_stages'],['read','join','aggregate','render'])
        self.assertEqual(recovered['status'],'DELIVERED')
        self.assertEqual(hashes,{p.name:sha256(p.read_bytes()).hexdigest() for p in self.out.iterdir()})

    def test_reject_duplicate_key_unit_mix_and_precision(self):
        rates=self.inputs/'rates.csv'
        raw=rates.read_bytes()
        for modified in (raw+b'box,1,3.5,CNY\n',raw.replace(b'box,2,5,CNY',b'box,2,5,USD'),raw.replace(b'box,2,5,CNY',b'box,2,5.123456789,CNY'),
                         raw.replace(b'box,2',b'box,8')):
            rates.write_bytes(modified)
            run=WorkflowRuntime(self.policy,store=self.root/(sha256(modified).hexdigest()+'.db'),scope='a').run(run_id='x',out=self.out)
            self.assertEqual(run['status'],'REVIEW',run)
            self.assertFalse(self.out.exists())

    def test_checkpoint_tampering_stops(self):
        self.assertEqual(self.invoke(pause_after=2)['status'],'PAUSED')
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE workflow_step04 SET value='[]' WHERE stage='join'")
        self.assertEqual(self.invoke()['code'],'CHECKPOINT_CHANGED')
        self.assertFalse(self.out.exists())

    def test_strict_interchange_constraints(self):
        raw=self.policy.read_bytes()
        with self.assertRaises(ValueError):policy_from(b'\xef\xbb\xbf'+raw)
        p=policy_from(raw)
        for invalid in (dict(p,group=['id']), dict(p,right='currency'), dict(p,left=' qty'),
                        dict(p,sources=dict(p['sources'],orders='.orders.csv'))):
            with self.assertRaises(ValueError):policy_from(json.dumps(invalid).encode())
        rates=(self.inputs/'rates.csv').read_bytes()
        orders=(self.inputs/'orders.csv').read_bytes()
        for invalid in (orders.replace(b'route',b'ID'),orders.replace(b'express',b'ex\x00press'),
                        b'id,version,region,qty,'+b','.join(f'c{i}'.encode() for i in range(29))+b'\n'):
            with self.assertRaises(ValueError):read_tables({'orders':invalid,'rates':rates},p,lambda:None)
        for a,b in ((orders.replace(b'box',b'UnKnOwN'),rates.replace(b'box',b'UnKnOwN')),
                    (orders.replace(b'East',b'na'),rates), (orders,rates.replace(b'CNY',b'null'))):
            tables=read_tables({'orders':a,'rates':b},p,lambda:None)
            with self.assertRaises(ValueError):join_tables(tables,p,lambda:None)
