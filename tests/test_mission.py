import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from omniagent_runtime import LocalPlanner, MissionPlanner, MissionRuntime, TaskRuntime
from omniagent_runtime.archive import Archive


def node(node_id, tool='read', deps=(), **args):
    return dict(id=node_id, tool=tool, role='analyst' if tool == 'sum' else 'scout',
                deps=list(deps), args=args)


class MissionTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / 'mission.sqlite'
        self.policy = self.root / 'policy.json'
        self.source = self.root / 'data.csv'
        self.source.write_text('item,qty\napple,12\npear,5\n', encoding='utf-8')
        self.write('tasks.json', {'resources': {'data': {'path': 'data.csv', 'tools': ['read', 'search', 'sum']}}})
        self.write('policy.json', {'task_policy': 'tasks.json'})

    def write(self, name, data):
        (self.root / name).write_text(json.dumps(data), encoding='utf-8')

    def runtime(self, scope='ops'):
        return MissionRuntime(self.policy, store=self.database, scope=scope)

    def command(self, goal, run='one', *more):
        return [sys.executable, '-B', '-m', 'omniagent_runtime', 'mission', '--policy', str(self.policy),
                '--store', str(self.database), '--scope', 'ops', '--goal', goal, '--run-id', run, *more]

    def test_two_process_checkpoint_and_idempotent_replay(self):
        goal = 'read data lines 2-2; sum data column qty'
        pause = subprocess.run(self.command(goal, 'one', '--pause-after', '1'), capture_output=True, check=True)
        self.assertEqual(json.loads(pause.stdout)['status'], 'PAUSED')
        resume = subprocess.run(self.command(goal), capture_output=True, check=True)
        result = json.loads(resume.stdout)
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['output'][1]['result']['exact_sum'], '17')
        self.assertEqual([e['resumed'] for e in result['trace'] if e['event'] == 'session_started'], [False, True])
        self.assertEqual(result, self.runtime().run(goal, run_id='one'))
        self.assertEqual(self.runtime('outside').run(goal, run_id='one')['code'], 'RUN_BOUND')

    def test_offline_observation_selects_different_branch(self):
        hit = self.runtime().run('search data for "apple"; sum data column qty', run_id='hit')
        miss = self.runtime().run('search data for "absent"; sum data column qty', run_id='miss')
        self.assertEqual([row['tool'] for row in hit['output']], ['search', 'sum'])
        self.assertEqual([row['tool'] for row in miss['output']], ['read', 'sum'])
        self.assertEqual(miss['code'], 'RECOVERED')
        self.assertEqual(miss['output'][0]['fallback_for'], 'n1')
        self.assertIn('NO_MATCH', [row.get('code') for row in miss['trace']])

    def test_dag_accepts_reverse_presentation_order_and_routes_roles(self):
        def planner(goal, context):
            self.assertEqual(context['phase'], 'initial')
            return [node('third', 'sum', ('second', 'first'), resource='data', column='qty'),
                    node('second', 'search', ('first',), resource='data', query='apple'),
                    node('first', resource='data', start=1, end=1)]

        result = self.runtime().run('Audit inventory quantities', run_id='run', planner=planner)
        self.assertEqual([o['node'] for o in result['output']], ['first', 'second', 'third'])
        self.assertEqual([e['reviewed_role'] for e in result['trace'] if e['event'] == 'cross_review'],
                         ['scout', 'scout', 'analyst'])

    def test_replan_keeps_pending_nodes_and_new_ids(self):
        def planner(goal, context):
            if context['phase'] == 'initial':
                return [node('find', 'search', resource='data', query='missing'),
                        node('sum', 'sum', ('find',), resource='data', column='qty')]
            self.assertEqual(context['failed']['code'], 'NO_MATCH')
            return [node('find_pear', 'search', resource='data', query='pear')]

        result = self.runtime().run('Audit inventory', run_id='run', planner=planner)
        self.assertEqual(result['code'], 'RECOVERED')
        self.assertEqual([x['node'] for x in result['output']], ['find_pear', 'sum'])

    def test_denials_source_and_policy_change(self):
        def invalid(goal, context):
            return [node('first', resource='data', start=1, end=1),
                    node('outside', resource='private', start=1, end=1)]

        denied = self.runtime().run('Audit', run_id='no', planner=invalid)
        self.assertEqual(denied['code'], 'TOOL_DENIED')
        self.assertFalse(any(item['event'] == 'tool_requested' for item in denied['trace']))

        def cyclic(goal, context):
            return [node('loop', deps=('loop',), resource='data', start=1, end=1)]

        self.assertEqual(self.runtime().run('Read', run_id='loop', planner=cyclic)['code'], 'INVALID_DAG')
        goal = 'read data lines 2-2'
        self.runtime().run(goal, run_id='source', pause_after=1)
        self.source.write_text('item,qty\napple,19\n', encoding='utf-8')
        source = self.runtime().run(goal, run_id='source')
        self.assertEqual(source['code'], 'SOURCE_CHANGED')
        self.assertIsNone(source['output'])
        self.runtime().run(goal, run_id='policy', pause_after=1)
        self.write('policy.json', {'task_policy': 'tasks.json', 'max_steps': 8})
        self.assertEqual(self.runtime().run(goal, run_id='policy')['code'], 'RUN_BOUND')

    def test_document_and_scoped_preference_in_context(self):
        (self.root / 'guide.md').write_text('# Inventory\nCount morning stock.', encoding='utf-8')
        self.write('policy.json', {'documents': {'guide': 'guide.md'}, 'recall': True})
        Archive(self.database, 'ops').remember('Inventory for morning', kind='preference', topic='inventory')
        Archive(self.database, 'other').remember('Inventory confidential', kind='preference', topic='inventory')

        def planner(goal, context):
            self.assertEqual([entry['text'] for entry in context['recall']], ['Inventory for morning'])
            self.assertIn('morning stock', context['materials']['guide']['text'])
            return [node('guide', 'document', name='guide')]

        result = self.runtime().run('Inventory guide', run_id='archive', planner=planner)
        self.assertEqual(result['code'], 'MATCH', result)
        self.assertIn('morning stock', result['output'][0]['result'])
        self.assertTrue(any(e['event'] == 'recall' and e['count'] == 1 for e in result['trace']))

    def test_budgets_and_dependency_denial(self):
        self.write('policy.json', {'task_policy': 'tasks.json', 'max_steps': 2, 'max_replans': 0})
        self.assertEqual(self.runtime().run('read data lines 1-1; sum data column qty', run_id='steps')['code'],
                         'STEP_LIMIT')
        self.assertEqual(self.runtime().run('search data for "missing"', run_id='replans')['code'], 'REPLAN_LIMIT')
        self.assertEqual(self.runtime().run('Delete all data', run_id='unknown')['code'], 'UNSUPPORTED_REQUEST')
        (self.root / 'locked.pdf').write_bytes(b'fixture')
        self.write('policy.json', {'documents': {'locked': 'locked.pdf'}})
        with patch('omniagent_runtime.mission.find_spec', return_value=None):
            result = self.runtime().run('read material locked', run_id='dependency')
        self.assertEqual(result['code'], 'DEPENDENCY_UNAVAILABLE')

    @unittest.skipUnless(find_spec('mcp'), 'mcp extra unavailable')
    def test_real_stdio_discovery_calls_and_host_enforcement(self):
        peer = Path(__file__).with_name('mcp_peer.py').resolve()
        self.write('mcp.json', {'command': sys.executable, 'args': [str(peer)],
                                'tools': ['lookup'], 'resources': ['demo://inventory'], 'prompts': ['describe']})
        self.write('policy.json', {'mcp_policy': 'mcp.json'})
        supported = 'mcp call lookup {"name":"apple"}; mcp read demo://inventory; mcp prompt describe {"name":"pear"}'
        result = self.runtime().run(supported, run_id='stdio')
        self.assertEqual(result['code'], 'MATCH', result)
        self.assertIn('catalog:apple', json.dumps(result['output'][0]))
        self.assertIn('inventory fixture', json.dumps(result['output'][1]))
        self.assertIn('Describe pear', json.dumps(result['output'][2]))
        denied = self.runtime().run('mcp call hidden', run_id='denied')
        self.assertEqual(denied['code'], 'TOOL_DENIED')
        self.assertEqual([e.get('action') for e in denied['trace'] if e['event'] == 'tool_requested'], ['list'])

    def test_reviewer_recomputes_the_local_result(self):
        original = TaskRuntime.run

        def changed_result(runtime, *args, **kwargs):
            receipt = original(runtime, *args, **kwargs)
            receipt['output'][0]['result']['exact_sum'] = '999'
            return receipt

        with patch.object(TaskRuntime, 'run', changed_result):
            result = self.runtime().run('sum data column qty', run_id='corrupt')
        self.assertEqual(result['code'], 'REVIEW_MISMATCH')
        self.assertIsNone(result['output'])

    def test_expired_planner_cannot_start_a_tool(self):
        from time import sleep

        self.write('policy.json', {'task_policy': 'tasks.json', 'timeout_seconds': 1})

        def planner(goal, context):
            sleep(1.05)
            return [node('read', resource='data', start=1, end=1)]

        result = self.runtime().run('Audit', run_id='deadline', planner=planner)
        self.assertEqual(result['code'], 'TIMEOUT')
        self.assertFalse(any(event['event'] == 'tool_requested' for event in result['trace']))

    def test_structured_loopback_planning(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append((self.path, request))
                draft = {'steps': [node('count', 'sum', resource='data', column='qty')]}
                payload = json.dumps({'choices': [{'message': {'content': json.dumps(draft)}}]}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            peer = Thread(target=server.serve_forever)
            peer.start()
            try:
                planner = MissionPlanner(LocalPlanner('openai', f'http://127.0.0.1:{server.server_port}', 'fake'))
                result = self.runtime().run('Please total the quantity column', run_id='local', planner=planner)
            finally:
                server.shutdown()
                peer.join()
        self.assertEqual(calls[0][0], '/v1/chat/completions')
        self.assertEqual(calls[0][1]['response_format'], {'type': 'json_object'})
        self.assertEqual(result['output'][0]['result']['exact_sum'], '17')
