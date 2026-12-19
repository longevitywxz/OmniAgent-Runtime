import asyncio
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from omniagent_runtime import LocalPlanner, LocalStore, MCPClient, TaskRuntime

ROOT=Path(__file__).resolve().parents[1]
EXAMPLE=ROOT/'examples/general/policy.json'


class PlannerTests(unittest.TestCase):
    def test_both_native_endpoints_and_strict_dynamic_plan(self):
        calls=[]
        class Peer(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                request=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append((self.path,request))
                content=json.dumps({'steps':[{'tool':'sum','resource':'orders','column':'amount'}]})
                if len(calls)==3:
                    content=json.dumps({'steps':[{'tool':'read','resource':'notes','start':1,'end':1},
                                                 {'tool':'sum','resource':'notes','column':'amount'}]})
                msg={'content':content}
                body=json.dumps({'message':msg} if self.path=='/api/chat' else {'choices':[{'message':msg}]}).encode()
                self.send_response(200);self.end_headers();self.wfile.write(body)
        with HTTPServer(('127.0.0.1',0),Peer) as server:
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                endpoint=f'http://127.0.0.1:{server.server_port}'
                runtime=TaskRuntime.from_file(EXAMPLE)
                for kind in ('ollama','openai'):
                    result=runtime.run('多少钱？',planner=LocalPlanner(kind,endpoint,'fixture'))
                    self.assertEqual(result['output'][0]['result']['exact_sum'],'15')
                result=runtime.run('invalid plan',planner=LocalPlanner('openai',endpoint,'fixture'))
                self.assertEqual((result['code'],result['bytes_read']),('TOOL_DENIED',0))
            finally:
                server.shutdown();thread.join()
        self.assertEqual([path for path,_ in calls],['/api/chat','/v1/chat/completions','/v1/chat/completions'])
        self.assertNotIn('notes.txt',json.dumps(calls))
        choices=calls[0][1]['format']['properties']['steps']['items']['anyOf']
        allowed={step['properties']['tool']['enum'][0]:step['properties']['resource']['enum'] for step in choices}
        self.assertEqual(allowed,{'read':['notes'],'search':['notes'],'sum':['orders']})
        self.assertTrue(all(not s['additionalProperties'] for s in choices))

    def test_remote_planner_refused(self):
        with self.assertRaises(ValueError):LocalPlanner('openai','https://example.com:443','fixture')


class StoreTests(unittest.TestCase):
    def test_scope_and_deletion_persist(self):
        with TemporaryDirectory(dir=ROOT) as tmp:
            path=Path(tmp)/'local.sqlite3'
            a=LocalStore(path,scope='a');b=LocalStore(path,scope='b')
            a.put('note',{'x':1});b.put('note',None)
            self.assertEqual(LocalStore(path,scope='a').get('note')['value'],{'x':1})
            self.assertTrue(a.delete('note'));self.assertFalse(a.get('note')['found'])
            self.assertEqual(b.get('note'),{'found':True,'value':None})

    def test_due_queue_one_claim_and_scope(self):
        with TemporaryDirectory(dir=ROOT) as tmp:
            path=Path(tmp)/'local.sqlite3'
            store=LocalStore(path,scope='a');other=LocalStore(path,scope='b')
            id_=store.enqueue(EXAMPLE,'sum orders column amount',not_before=10)
            self.assertEqual(store.run_once(EXAMPLE,now=9)['status'],'IDLE')
            self.assertEqual(other.run_once(EXAMPLE,now=10)['status'],'IDLE')
            self.assertIsNone(other.receipt(id_))
            with ThreadPoolExecutor(2) as pool:
                results=list(pool.map(lambda _:LocalStore(path,scope='a').run_once(EXAMPLE,now=10),range(2)))
            self.assertCountEqual([r['status'] for r in results],['COMPLETED','IDLE'])
            self.assertEqual(store.receipt(id_)['receipt']['output'][0]['result']['exact_sum'],'15')

    def test_queue_refuses_changed_policy(self):
        with TemporaryDirectory(dir=ROOT) as tmp:
            policy=Path(tmp)/'policy.json';shutil.copyfile(EXAMPLE,policy)
            store=LocalStore(Path(tmp)/'jobs.db',scope='a')
            store.enqueue(policy,'sum orders column amount',not_before=0)
            policy.write_text('{}',encoding='utf-8')
            self.assertEqual(store.run_once(policy)['code'],'POLICY_CHANGED')


@unittest.skipUnless(find_spec('mcp'),'mcp extra unavailable')
class MCPTests(unittest.TestCase):
    def test_actual_stdio_tools_resources_prompts_and_denial(self):
        client=MCPClient(sys.executable,args=[str(ROOT/'tests/mcp_peer.py')],tools=['lookup'],resources=['demo://inventory'],prompts=['describe'])
        async def probe():
            catalog=await client.execute('list')
            self.assertEqual([t['name'] for t in catalog['tools']],['lookup'])
            self.assertEqual([r['uri'] for r in catalog['resources']],['demo://inventory'])
            self.assertEqual([p['name'] for p in catalog['prompts']],['describe'])
            with self.assertRaises(ValueError):await client.execute('call','hidden')
            self.assertIn('catalog:sample',json.dumps(await client.execute('call','lookup',{'name':'sample'})))
            self.assertIn('inventory fixture',json.dumps(await client.execute('read','demo://inventory')))
            self.assertIn('Describe sample',json.dumps(await client.execute('prompt','describe',{'name':'sample'})))
        asyncio.run(probe())
