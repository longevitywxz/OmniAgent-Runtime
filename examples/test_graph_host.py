"""Tests for the optional graph, executed separately from core discovery."""
from copy import deepcopy
import json
import tempfile
from unittest import IsolatedAsyncioTestCase

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from graph_host import EXAMPLES, Gate, chat_adapter, check_merge, supervise, ExtractiveModel


class GraphTests(IsolatedAsyncioTestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = work.name

    async def test_combined(self):
        result = await supervise(['shipping', 'laboratory'], self.directory)
        self.assertTrue(result['allowed'])
        self.assertEqual(list(result['output']), ['shipping', 'laboratory'])
        self.assertEqual(result['output']['shipping']['records'][0]['ref'], 'R3')
        self.assertEqual(result['output']['laboratory']['records'][0]['concentration'], '0.125')

    async def test_no_partial_output(self):
        class Wrong(ExtractiveModel):
            async def generate(self, ctx):
                step = await super().generate(ctx)
                if self.plan['description'] == 'shipping':
                    step.payload[0]['ref'] = 'R1'
                return step
        result = await supervise(['shipping', 'laboratory'], self.directory, factory=Wrong, model='wrong-v1')
        self.assertEqual({b['status'] for b in result['branches']}, {'DELIVERED', 'REVIEW'})
        self.assertFalse(result['allowed'])
        self.assertIsNone(result['output'])

    async def test_final_rewrite(self):
        result = await supervise(['shipping'], self.directory)
        gate = Gate(EXAMPLES['shipping'])
        part = dict(name='shipping', records=result['output']['shipping']['records'],
                    status='DELIVERED', policy_sha=gate.policy_sha)
        def check(parts):
            return check_merge(['shipping'], parts, {'shipping': gate})
        self.assertTrue(check([part])['allowed'])
        self.assertIsNone(check([])['output'])
        self.assertIsNone(check([part,part])['output'])
        self.assertIsNone(check([dict(part, policy_sha='other')])['output'])
        part['records'][0]['ref'] = 'R1'
        self.assertIsNone(check([part])['output'])

    async def test_chat_repair(self):
        initial = await supervise(['shipping'], self.directory)
        correct = initial['output']['shipping']['records']
        changed = deepcopy(correct)
        changed[0]['ref'] = 'R1'
        fake = FakeMessagesListChatModel(responses=[AIMessage(content=json.dumps(r)) for r in [changed,correct]])
        result = await supervise(['shipping'], self.directory, factory=chat_adapter(fake), model='fake-v1')
        self.assertTrue(result['allowed'])
        self.assertEqual(result['output']['shipping']['records'], correct)
        self.assertNotEqual(initial['branches'][0]['run'], result['branches'][0]['run'])

    async def test_invalid(self):
        for plan in [[],['unknown'],['shipping','shipping']]:
            with self.assertRaises(ValueError):
                await supervise(plan, self.directory)
