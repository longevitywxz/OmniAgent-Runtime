import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from importlib.util import find_spec
from omniagent_runtime.chain import run_chain

ROOT=Path(__file__).resolve().parents[1]

class ChainTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        shutil.copytree(ROOT/'examples/chain',self.path,dirs_exist_ok=True)
        self.recipe=self.path/'recipe.json'
        self.store=self.path/'db.sqlite'
        self.args=dict(recipe=self.recipe,store=self.store,scope='ops',run_id='r')

    def test_new_process(self):
        cmd=[sys.executable,'-B','-m','omniagent_runtime','chain','--scope','ops','--run-id','r',
             '--recipe',str(self.recipe),'--store',str(self.store)]
        pause=subprocess.run(cmd+['--pause-after','2'],capture_output=True)
        self.assertEqual(pause.returncode,0)
        self.assertEqual(json.loads(pause.stdout)['status'],'PAUSED')
        resume=json.loads(subprocess.check_output(cmd))
        self.assertEqual(resume['reused'],2)
        self.assertEqual(resume['output']['net']['value'],'11.25')
        self.assertEqual(resume['output']['net']['records'],[2,3])
        self.assertEqual(run_chain(**self.args)['reused'],4)
        self.assertEqual(run_chain(**dict(self.args,scope='other'))['reused'],0)

    def test_source_changed(self):
        run_chain(**self.args,pause_after=1)
        (self.path/'rules.txt').write_text('other')
        self.assertEqual(run_chain(**self.args)['code'],'INPUT_CHANGED')

    def test_checkpoint_corruption(self):
        run_chain(**self.args,pause_after=1)
        db=sqlite3.connect(self.store)
        db.execute("UPDATE chains04 SET steps=replace(steps,'East','West')")
        db.commit()
        db.close()
        self.assertEqual(run_chain(**self.args)['code'],'CHECKPOINT_CHANGED')

    def test_invalid_reference_before_first_step(self):
        spec=json.loads(self.recipe.read_text())
        spec['steps'][-1]['left']={'from':'missing'}
        self.recipe.write_text(json.dumps(spec))
        self.assertEqual(run_chain(**self.args,pause_after=1)['code'],'INVALID_RECIPE')
        self.assertFalse(self.store.exists())

    def test_assertion_and_interrupted_run(self):
        spec=json.loads(self.recipe.read_text())
        spec['steps'][-1]['right']='0'
        self.recipe.write_text(json.dumps(spec))
        self.assertEqual(run_chain(**self.args)['code'],'ASSERTION_FAILED')
        self.assertEqual(run_chain(**self.args)['code'],'INTERRUPTED_OR_ACTIVE')

    @unittest.skipUnless(find_spec('mcp'),'MCP extra')
    def test_mcp_after_restart(self):
        spec=json.loads(self.recipe.read_text())
        spec['peer']=dict(command=sys.executable,args=[str(ROOT/'tests/mcp_peer.py')],tools=['lookup'],resources=['demo://inventory'])
        spec['steps']+=[
            dict(id='remote',op='mcp_call',name='lookup',arguments={'name':{'from':'area'}}),
            dict(id='catalog',op='mcp_read',name='demo://inventory'),
            dict(id='confirm',op='assert_equal',left={'from':'remote'},right='catalog:East')]
        self.recipe.write_text(json.dumps(spec))
        self.assertEqual(run_chain(**self.args,pause_after=4)['status'],'PAUSED')
        result=run_chain(**self.args)
        self.assertEqual(result['status'],'COMPLETED',result)
        self.assertEqual(result['output']['catalog']['value'],'inventory fixture')
        self.assertEqual(run_chain(**self.args)['reused'],7)
