"""Offline orchestration with the real framework SDKs and synthetic local files."""
import argparse
import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
from typing import TypedDict

from omniagent_runtime import TaskRuntime
from omniagent_runtime import frameworks

POLICY = Path(__file__).resolve().parent / "general" / "policy.json"
DEFAULT = 'search notes for "timeout"; sum orders column amount'


def crew(runtime, request):
    from crewai import Agent, BaseLLM, Crew, Task

    class OfflineAction(BaseLLM):
        def supports_function_calling(self):
            return False

        def call(self, messages, **kwargs):
            # Exercise Crew's own tool dispatch without a provider or credentials.
            args = json.dumps({"request": request}, ensure_ascii=False)
            return "Thought: Check the local records.\nAction: omniagent_task\nAction Input: " + args

    worker = Agent(role="Reader", goal="Run the provided bounded request",
                   backstory="Report only the raw local tool receipt.",
                   tools=[frameworks.crewai_tool(runtime, result_as_answer=True)],
                   llm=OfflineAction(model="offline"), cache=False,
                   max_iter=2, max_retry_limit=0, allow_delegation=False)
    task = Task(description="Use the read-only task tool once.", expected_output="JSON receipt",
                agent=worker)
    outcome = Crew(agents=[worker], tasks=[task], cache=False,
                   tracing=False, share_crew=False).kickoff()
    return json.loads(outcome.raw)


@dataclass
class Request:
    request: str


async def autogen(runtime, request):
    from autogen_core import AgentId, MessageContext, RoutedAgent, SingleThreadedAgentRuntime, message_handler

    tool = frameworks.autogen_tool(runtime)

    class Reader(RoutedAgent):
        @message_handler
        async def handle(self, message: Request, ctx: MessageContext) -> str:
            return await tool.run_json({"request": message.request}, ctx.cancellation_token)

    host = SingleThreadedAgentRuntime()
    await Reader.register(host, "reader", lambda: Reader("Local records"))
    host.start()
    try:
        reply = await host.send_message(Request(request), AgentId("reader", "default"))
        return json.loads(reply)
    finally:
        await host.stop_when_idle()


class State(TypedDict, total=False):
    request: str
    receipt: dict
    route: str


def graph(runtime, request):
    from langgraph.graph import START, END, StateGraph

    workflow = StateGraph(State)
    workflow.add_node("execute", frameworks.langgraph_node(runtime))
    workflow.add_edge(START, "execute")
    workflow.add_conditional_edges("execute",
        lambda state: "success" if state["receipt"]["status"] == "COMPLETED" else "review")
    for route in ("success", "review"):
        workflow.add_node(route, lambda state, name=route: {"route": name})
        workflow.add_edge(route, END)
    output = workflow.compile().invoke({"request": request})
    return output["receipt"], output["route"]


async def invoke(platform, runtime, request):
    if platform == "crewai":
        return await asyncio.to_thread(crew, runtime, request)
    if platform == "autogen":
        return await autogen(runtime, request)
    if platform == "langgraph":
        return graph(runtime, request)[0]
    if platform == "langchain":
        return json.loads(frameworks.langchain_tool(runtime).invoke({"request": request}))
    if platform == "openai":
        from agents.tool_context import ToolContext

        tool = frameworks.openai_tool(runtime)
        args = json.dumps({"request": request})
        context = ToolContext(context=None, tool_name=tool.name, tool_call_id="offline",
                              tool_arguments=args)
        return json.loads(await tool.on_invoke_tool(context, args))
    raise ValueError("Unknown framework")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("crewai", "autogen", "langchain", "langgraph", "openai"))
    parser.add_argument("--request", default=DEFAULT)
    opts = parser.parse_args()
    receipt = asyncio.run(invoke(opts.platform, TaskRuntime.from_file(POLICY), opts.request))
    print(json.dumps(receipt, ensure_ascii=False))
    return 0 if receipt["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
