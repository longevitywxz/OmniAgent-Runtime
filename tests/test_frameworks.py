"""Optional, offline integration tests on real framework runtimes."""
import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.framework_host import DEFAULT, POLICY, graph, invoke
from omniagent_runtime import TaskRuntime
from omniagent_runtime import frameworks

DENIED = "read notes lines 1-1; read orders lines 1-1"


class Frameworks(unittest.TestCase):
    def setUp(self):
        self.runtime = TaskRuntime.from_file(POLICY)

    def exercise(self, platform):
        for request in (DEFAULT, DENIED):
            with self.subTest(platform=platform, request=request):
                receipt = asyncio.run(invoke(platform, self.runtime, request))
                self.assertEqual(receipt, self.runtime.run(request))
                if request == DEFAULT:
                    self.assertEqual(receipt["output"][1]["result"]["exact_sum"], "15")
                    self.assertEqual(receipt["output"][0]["evidence"]["line_spans"], [[3, 3]])
                else:
                    self.assertEqual((receipt["status"], receipt["code"]), ("REVIEW", "TOOL_DENIED"))
                    self.assertEqual(receipt["bytes_read"], 0)
                    self.assertIsNone(receipt["output"])

    def test_no_optional_import(self):
        with self.assertRaises(TypeError):
            frameworks._entrypoint("policy.json")

    def test_fresh_file_on_each_call(self):
        with TemporaryDirectory() as folder:
            source = Path(folder, "sales.csv")
            runtime = TaskRuntime(folder, {"sales": {"path": source.name, "tools": ["sum"]}})
            task = frameworks._entrypoint(runtime)
            for value in ["1", "2"]:
                source.write_text("v\n" + value + "\n", encoding="utf-8")
                receipt = json.loads(task("汇总 sales 的 v 列"))
                self.assertEqual(receipt["output"][0]["result"]["exact_sum"], value)

    @unittest.skipUnless(find_spec("crewai"), "optional CrewAI SDK")
    def test_crew_kickoff(self):
        self.exercise("crewai")
        self.assertFalse(frameworks.crewai_tool(self.runtime).cache_function({}, "cached?"))

    @unittest.skipUnless(find_spec("autogen_core"), "optional AutoGen Core SDK")
    def test_autogen_routed_agent(self):
        self.exercise("autogen")
        schema = frameworks.autogen_tool(self.runtime).schema["parameters"]
        self.assertEqual(set(schema["properties"]), {"request"})

    @unittest.skipUnless(find_spec("langchain_core"), "optional LangChain SDK")
    def test_langchain(self):
        self.exercise("langchain")
        tool = frameworks.langchain_tool(self.runtime)
        self.assertEqual(set(tool.args), {"request"})

    @unittest.skipUnless(find_spec("langgraph"), "optional LangGraph SDK")
    def test_langgraph_routes(self):
        self.exercise("langgraph")
        self.assertEqual(graph(self.runtime, DENIED)[1], "review")
        self.assertEqual(graph(self.runtime, DEFAULT)[1], "success")

    @unittest.skipUnless(find_spec("agents"), "optional OpenAI Agents SDK")
    def test_openai(self):
        self.exercise("openai")
        schema = frameworks.openai_tool(self.runtime).params_json_schema
        self.assertEqual(set(schema["properties"]), {"request"})
