"""Advance one host-selected workflow from one SDK, then exit the process."""
import argparse
import asyncio
from dataclasses import dataclass
import json
from typing import TypedDict

from omniagent_runtime import WorkflowRuntime, workflow_hosts

PLATFORMS = ("crewai", "autogen", "langchain", "langgraph", "openai")


def _crew(bound, action):
    from crewai import Agent, BaseLLM, Crew, Task

    class OfflineAction(BaseLLM):
        def supports_function_calling(self):
            return False

        def call(self, messages, **kwargs):
            return ("Thought: Run the approved operation once.\nAction: advance_workflow\n"
                    "Action Input: " + json.dumps({"action": action}))

    agent = Agent(role="Operator", goal="Advance one workflow",
                  backstory="Report the receipt without modification.",
                  llm=OfflineAction(model="offline"), cache=False, max_iter=2,
                  max_retry_limit=0, allow_delegation=False,
                  tools=[workflow_hosts.crewai_tool(bound, result_as_answer=True)])
    step = Task(description="Advance the approved workflow once.",
                expected_output="Tool receipt", agent=agent)
    run = Crew(agents=[agent], tasks=[step], cache=False, tracing=False, share_crew=False)
    return json.loads(run.kickoff().raw)


@dataclass
class Advance:
    action: str


async def _autogen(bound, action):
    from autogen_core import AgentId, MessageContext, RoutedAgent, SingleThreadedAgentRuntime, message_handler

    entry = workflow_hosts.autogen_tool(bound)

    class Operator(RoutedAgent):
        @message_handler
        async def handle(self, message: Advance, ctx: MessageContext) -> str:
            return await entry.run_json({"action": message.action}, ctx.cancellation_token)

    host = SingleThreadedAgentRuntime()
    await Operator.register(host, "operator", lambda: Operator("Workflow operator"))
    host.start()
    try:
        reply = await host.send_message(Advance(action), AgentId("operator", "default"))
        return json.loads(reply)
    finally:
        await host.stop_when_idle()


class State(TypedDict, total=False):
    action: str
    receipt: dict
    route: str


def graph(bound, action):
    from langgraph.graph import START, END, StateGraph

    flow = StateGraph(State)
    flow.add_node("advance", workflow_hosts.langgraph_node(bound))
    flow.add_edge(START, "advance")
    flow.add_conditional_edges("advance", lambda s: s["receipt"]["status"])
    for status in ("PAUSED", "REVIEW", "DELIVERED"):
        flow.add_node(status, lambda s, name=status: {"route": name})
        flow.add_edge(status, END)
    return flow.compile().invoke({"action": action})


async def invoke(platform, bound, action="advance"):
    if platform == "crewai":
        return await asyncio.to_thread(_crew, bound, action)
    if platform == "autogen":
        return await _autogen(bound, action)
    if platform == "langchain":
        tool = workflow_hosts.langchain_tool(bound)
        return json.loads(await tool.ainvoke({"action": action}))
    if platform == "langgraph":
        return (await asyncio.to_thread(graph, bound, action))["receipt"]
    if platform == "openai":
        from agents.tool_context import ToolContext

        entry = workflow_hosts.openai_tool(bound)
        args = json.dumps({"action": action})
        ctx = ToolContext(context=None, tool_name=entry.name, tool_call_id="offline",
                          tool_arguments=args)
        return json.loads(await entry.on_invoke_tool(ctx, args))
    raise ValueError("Unknown framework")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=PLATFORMS)
    for arg in ("policy", "store", "scope", "run-id", "out"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--pause-after", type=int)
    opts = parser.parse_args()
    runtime = WorkflowRuntime(opts.policy, store=opts.store, scope=opts.scope)
    bound = workflow_hosts.BoundWorkflow(runtime, run_id=opts.run_id, out=opts.out,
                                         pause_after=opts.pause_after)
    receipt = asyncio.run(invoke(opts.platform, bound))
    print(json.dumps(receipt, ensure_ascii=False))
    return {"DELIVERED": 0, "PAUSED": 3, "REVIEW": 1}[receipt["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
