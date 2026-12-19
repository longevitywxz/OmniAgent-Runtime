"""One host-approved invocation of a persistent workflow, shared by optional SDKs."""
import json
from pathlib import Path
from threading import Lock


def _review(code):
    return {"status": "REVIEW", "code": code, "output": None}


class BoundWorkflow:
    """An in-process, single-use invocation. The host owns all execution parameters."""

    def __init__(self, workflow, *, run_id, out, pause_after=None, timeout_seconds=30):
        from omniagent_runtime import WorkflowRuntime

        if not isinstance(workflow, WorkflowRuntime):
            raise TypeError("The host must bind a WorkflowRuntime")
        self._workflow = workflow
        self._params = dict(run_id=run_id, out=Path(out).absolute(),
                            pause_after=pause_after, timeout_seconds=timeout_seconds)
        self._lock = Lock()
        self._used = False

    def advance(self, action):
        if type(action) is not str or action != "advance":
            return _review("ACTION_DENIED")
        with self._lock:
            if self._used:
                return _review("INVOCATION_CONSUMED")
            # Even an indeterminate failure must not trigger an automatic retry.
            self._used = True
        try:
            receipt = self._workflow.run(**self._params)
            # The host owns paths, identities and report contents. Frameworks get
            # only progress, the routing decision and the published file names.
            view = {k: receipt[k] for k in ("status", "code", "stage", "completed_stages",
                                            "reused_stages")}
            view["output"] = ({"files": receipt["output"]["files"]}
                              if receipt["status"] == "DELIVERED" else None)
            return view
        except Exception:
            return _review("WORKFLOW_INTERRUPTED")


def _entrypoint(bound):
    if not isinstance(bound, BoundWorkflow):
        raise TypeError("Expected a host-bound workflow")

    def advance_workflow(action: str) -> str:
        """Call once with action='advance'. The host chose all files and limits.
        Return the JSON receipt unchanged. Stop on PAUSED or REVIEW.
        """
        return json.dumps(bound.advance(action), ensure_ascii=False, allow_nan=False)

    return advance_workflow


def _no_cache(*args, **kwargs):
    return False


def crewai_tool(bound, *, result_as_answer=False):
    from crewai.tools import tool

    entry = tool("advance_workflow", result_as_answer=result_as_answer)(_entrypoint(bound))
    entry.cache_function = _no_cache
    return entry


def autogen_tool(bound):
    from autogen_core.tools import FunctionTool

    fn = _entrypoint(bound)
    return FunctionTool(fn, description=fn.__doc__, strict=True)


def langchain_tool(bound):
    from langchain_core.tools import StructuredTool

    return StructuredTool.from_function(_entrypoint(bound))


def langgraph_node(bound):
    invoke = _entrypoint(bound)

    def run(state):
        return {"receipt": json.loads(invoke(state.get("action")))}

    return run


def openai_tool(bound):
    from agents import function_tool

    return function_tool(_entrypoint(bound), failure_error_function=None)
