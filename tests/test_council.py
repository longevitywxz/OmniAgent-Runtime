from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from omniagent_runtime import MissionRuntime
from omniagent_runtime.council import Council

POLICY = Path(__file__).resolve().parents[1] / "examples/mission/policy.json"


def scout(goal, context):
    if context["phase"] == "replan":
        return [dict(id="replacement", tool="read", role="scout", deps=[],
                     args=dict(resource="stock", start=1, end=2))]
    return [dict(id="lookup", tool="search", role="scout", deps=[],
                 args=dict(resource="stock", query=goal))]


def analyst(goal, context):
    proposal = context["scout_proposal"]
    if context["failed"]:
        return proposal
    return proposal + [dict(id="total", tool="sum", role="analyst", deps=[proposal[0]["id"]],
                            args=dict(resource="stock", column="quantity"))]


def critic(goal, context):
    return (context["proposed_plan"][0] == context["scout_proposal"][0]
            and all(x["args"]["resource"] == "stock" for x in context["proposed_plan"]))


class Collaboration(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.m = MissionRuntime(POLICY, store=Path(td.name)/"m.db", scope="shop")

    def test_handoffs(self):
        for name, count in (("apple", 3), ("plum", 6)):
            council = Council(scout=scout, analyst=analyst, critic=critic, revision="v1")
            result = self.m.run(name, run_id=name, planner=council)
            self.assertEqual(result["status"], "COMPLETED", result)
            self.assertEqual(result["output"][-1]["result"]["exact_sum"], "25")
            self.assertEqual(len(council.messages), count)
            self.assertEqual([m["role"] for m in council.messages[:3]], ["scout", "analyst", "critic"])

    def test_veto_and_resume(self):
        for name, reply in (("no", False), ("wrong", 1)):
            council = Council(scout=scout, analyst=analyst, critic=lambda g,c: reply, revision="v1")
            res = self.m.run("apple", run_id=name, planner=council)
            self.assertEqual(res["status"], "REVIEW")
            self.assertIsNone(res["output"])
        team = Council(scout=scout, analyst=analyst, critic=critic, revision="v1")
        self.assertEqual(self.m.run("apple", run_id="test", planner=team, pause_after=1)["status"], "PAUSED")
        other = Council(scout=scout, analyst=analyst, critic=critic, revision="v2")
        self.assertEqual(self.m.run("apple", run_id="test", planner=other)["status"], "REVIEW")
        self.assertEqual(self.m.run("apple", run_id="test", planner=team)["status"], "COMPLETED")
