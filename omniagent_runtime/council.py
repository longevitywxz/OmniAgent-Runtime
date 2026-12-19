"""Three independent host agents that negotiate a mission DAG before execution."""
from copy import deepcopy
import hashlib
import json
from .store import _key


class Council:
    """Pass as MissionRuntime.run(..., planner=council).

    Each trusted agent receives a fresh copy. Only the proposed DAG reaches
    the executor. A critic may veto it, never override the host's tool policy.
    """

    def __init__(self, *, scout, analyst, critic, revision):
        if not all(callable(x) for x in (scout, analyst, critic)):
            raise TypeError("All three participants must be callable")
        if len({id(x) for x in (scout, analyst, critic)}) != 3:
            raise ValueError("Use three separate agents")
        self.scout, self.analyst, self.critic = scout, analyst, critic
        self.mission_id = "council:" + _key(revision)
        self.messages = []

    def __call__(self, goal, context):
        def ask(role, **inputs):
            answer = getattr(self, role)(goal, deepcopy(dict(context, **inputs)))
            raw = json.dumps(answer, ensure_ascii=False, allow_nan=False, sort_keys=True).encode()
            if len(raw) > 65536:
                raise ValueError("Agent message exceeds 64 KiB")
            self.messages.append(dict(phase=context["phase"], role=role,
                                      sha256=hashlib.sha256(raw).hexdigest()))
            return json.loads(raw)

        scout = ask("scout")
        if not isinstance(scout, list) or len(scout) > context["remaining_steps"]:
            raise ValueError("Invalid scout proposal")
        plan = ask("analyst", scout_proposal=scout)
        if not isinstance(plan, list) or not 1 <= len(plan) <= context["remaining_steps"]:
            raise ValueError("Invalid analyst plan")
        verdict = ask("critic", scout_proposal=scout, proposed_plan=plan)
        if verdict is not True:
            raise ValueError("Critic withheld approval")
        return plan
