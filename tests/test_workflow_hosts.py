"""Offline cross-host handoffs using a fresh runtime binding per session."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.workflow_hosts import graph, invoke
from omniagent_runtime import WorkflowRuntime, workflow_hosts


class WorkflowHosts(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.policy = self.root / "policy.json"
        self.store = self.root / "shared.sqlite3"
        self.out = self.root / "reports"
        self.policy.write_text(json.dumps({
            "schema": "oa-delivery/1", "sources": {"orders": "orders.csv", "rates": "rates.csv"},
            "join": ["id", "version"], "group": ["region"], "left": "qty",
            "right": "price", "unit": "currency",
        }), encoding="utf-8")
        (self.root / "orders.csv").write_text(
            "id,version,region,qty\nA,1,华东,3\nB,1,华东,1.5\nA,2,华南,2\n", encoding="utf-8")
        self.rates = self.root / "rates.csv"
        self.rates.write_text(
            "id,version,price,currency\nB,1,4,CNY\nA,2,12,CNY\nA,1,2,CNY\n", encoding="utf-8")

    def bind(self, n=None, scope="tenant"):
        runtime = WorkflowRuntime(self.policy, store=self.store, scope=scope)
        return workflow_hosts.BoundWorkflow(runtime, run_id="owned", out=self.out, pause_after=n)

    def test_only_host_selects_files_and_pause(self):
        bound = self.bind(1)
        dispatch = workflow_hosts._entrypoint(bound)
        with self.assertRaises(TypeError):
            dispatch(action="advance", pause_after=5)
        self.assertEqual(json.loads(dispatch("choose another file"))["code"], "ACTION_DENIED")
        self.assertFalse(self.store.exists())
        self.assertEqual(json.loads(dispatch("advance"))["status"], "PAUSED")
        self.assertEqual(json.loads(dispatch("advance"))["code"], "INVOCATION_CONSUMED")
        self.assertFalse(self.out.exists())
        self.assertEqual(self.bind(scope="other").advance("advance")["code"], "SCOPE_DENIED")
        result = self.bind().advance("advance")
        self.assertEqual(result["status"], "DELIVERED")
        self.assertEqual(set(result["output"]), {"files"})
        self.assertNotIn("tenant", json.dumps(result))
        self.assertNotIn(self.root.name, json.dumps(result))

    def test_denial_replaces_old_receipt(self):
        bound = self.bind(1)
        node = workflow_hosts.langgraph_node(bound)
        self.assertEqual(node({"action": "advance", "out": "ignored", "pause_after": None})
                         ["receipt"]["status"], "PAUSED")
        old = {"status": "DELIVERED", "output": {"files": ["stale"]}}
        receipt = node({"action": "advance", "receipt": old})["receipt"]
        self.assertEqual(receipt, {"status": "REVIEW", "code": "INVOCATION_CONSUMED", "output": None})

    def test_single_authorization_under_race(self):
        bound = self.bind(1)
        with ThreadPoolExecutor(max_workers=2) as threads:
            results = list(threads.map(bound.advance, ["advance", "advance"]))
        self.assertCountEqual([r["code"] for r in results], ["PAUSED", "INVOCATION_CONSUMED"])
        self.assertFalse(self.out.exists())

    def test_interrupted_invocation_is_not_replayed(self):
        bound = self.bind()
        with patch.object(WorkflowRuntime, "run", side_effect=OSError("private path")) as run:
            self.assertEqual(bound.advance("advance"), {
                "status": "REVIEW", "code": "WORKFLOW_INTERRUPTED", "output": None})
            self.assertEqual(bound.advance("advance")["code"], "INVOCATION_CONSUMED")
            run.assert_called_once()

    def test_source_change_requires_review(self):
        self.assertEqual(self.bind(2).advance("advance")["status"], "PAUSED")
        self.rates.write_bytes(self.rates.read_bytes().replace(b",4,", b",8,"))
        result = self.bind().advance("advance")
        self.assertEqual((result["status"], result["code"], result["output"]),
                         ("REVIEW", "INPUT_CHANGED", None))
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(find_spec("crewai"), "optional CrewAI SDK")
    def test_crew_pause(self):
        bound = self.bind(2)
        receipt = asyncio.run(invoke("crewai", bound))
        self.assertEqual(receipt["completed_stages"], ["read", "join"])
        self.assertFalse(self.out.exists())
        self.assertFalse(workflow_hosts.crewai_tool(bound).cache_function({}, "stale"))
        self.assertEqual(self.bind().advance("advance")["status"], "DELIVERED")

    @unittest.skipUnless(find_spec("autogen_core") and find_spec("langchain_core")
                         and find_spec("langgraph") and find_spec("agents"),
                         "requires the four optional non-Crew SDKs")
    def test_four_hosts_with_fresh_bindings_and_changed_output(self):
        expected = ["read", "join", "aggregate"]
        for i, host in enumerate(("autogen", "langchain", "langgraph")):
            receipt = asyncio.run(invoke(host, self.bind(1)))
            self.assertEqual(receipt["status"], "PAUSED")
            self.assertEqual(receipt["reused_stages"], expected[:i])
            self.assertFalse(self.out.exists())
        done = asyncio.run(invoke("openai", self.bind()))
        self.assertEqual(done["status"], "DELIVERED")
        self.assertEqual(done["reused_stages"], expected)
        report = json.loads((self.out / "report.json").read_text("utf-8"))
        self.assertEqual(report["rows"], [
            {"group": ["华东"], "unit": "CNY", "total": "12", "refs": [[1, 3], [2, 1]]},
            {"group": ["华南"], "unit": "CNY", "total": "24", "refs": [[3, 2]]},
        ])
        self.assertEqual(graph(self.bind(), "advance")["route"], "DELIVERED")
        (self.out / "report.md").write_text("edited", encoding="utf-8")
        self.assertEqual(graph(self.bind(), "advance")["receipt"]["code"], "OUTPUT_CHANGED")
        self.assertEqual(graph(self.bind(), "advance")["route"], "REVIEW")
