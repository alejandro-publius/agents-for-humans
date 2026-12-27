"""Pause at draft_message or a direct Plan when the policy flags a rider decision.

Built on ``strands.vended_plugins.steering`` (verified in the installed SDK 1.55.1):
``steer_before_tool`` returns ``Proceed``, ``Guide`` (cancel with feedback; the model retries) or
``Interrupt`` (the handler calls ``event.interrupt`` and the run stops with ``stop_reason ==
"interrupt"``; a truthy response on resume lets the tool run, a falsy one cancels it as denied).
Attached with ``Agent(plugins=[handler])``.

Answers are remembered per case key in ``agent.state["decisions"]`` (persisted by the session
manager) and mirrored into the ``decisions`` dict the caller passes. The final verifier applies
the card's selected route or withholds directions when the rider declined the fallback.
"""

from __future__ import annotations

import json
from typing import Any

from strands.vended_plugins.steering.core.action import Guide, Interrupt, Proceed
from strands.vended_plugins.steering.core.handler import SteeringHandler

from agent.schema import Plan, normalize_option
from agent.tracing import span_event

STEERED_TOOL = "draft_message"
STATE_KEY = "decisions"


class OptionOrderSteering(SteeringHandler):
    """Guides draft_message toward ``required_option``; interrupts when the case needs a rider decision."""

    def __init__(
        self,
        required_option: str | None,
        *,
        case_key: str | None = None,
        decision_flags: list[str] | None = None,
        card: dict[str, Any] | None = None,
        decisions: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.required_option = normalize_option(required_option)
        self.case_key = case_key
        self.decision_flags = list(decision_flags or [])
        self.card = card or {}
        self.decisions = decisions if decisions is not None else {}
        self.guides: list[dict[str, Any]] = []
        self.interrupts: list[dict[str, Any]] = []
        self.proceeds: int = 0

    # --- remembered answers ------------------------------------------------------------------
    def stored_answer(self, agent: Any) -> str | None:
        if not self.case_key or not self.decision_flags:
            return None
        state = agent.state.get(STATE_KEY) or {}
        if not isinstance(state, dict):
            return None
        saved = state.get(self.case_key)
        local = self.decisions.get(self.case_key)
        if saved is not None and local is not None and saved != local:
            return None
        answer = local if local is not None else saved
        return answer if answer in ("accept", "decline") else None

    def remember(self, agent: Any, answer: str) -> None:
        if not self.case_key:
            return
        saved = agent.state.get(STATE_KEY)
        state = dict(saved) if isinstance(saved, dict) else {}
        state[self.case_key] = answer
        agent.state.set(STATE_KEY, state)
        self.decisions[self.case_key] = answer

    # --- steering ------------------------------------------------------------------------------
    async def steer_before_tool(self, *, agent: Any, tool_use: dict[str, Any], **kwargs: Any):
        name = tool_use.get("name")
        if name not in (STEERED_TOOL, Plan.__name__) or self.required_option is None:
            return Proceed(reason="no route decision on this tool")
        answer = self.stored_answer(agent)
        # A model can call the structured Plan tool without ever drafting.
        # Both paths must pause before a route can reach the rider.
        if self.decision_flags and answer is None:
            self.interrupts.append({"case_key": self.case_key, "flags": self.decision_flags})
            span_event("steering.interrupt", {"case_key": self.case_key, "flags": self.decision_flags})
            return Interrupt(reason=json.dumps(self.card or {"flags": self.decision_flags}))
        if name == Plan.__name__:
            return Proceed(reason="the final verifier checks the structured plan")
        required = self.card.get("decline_option") if answer == "decline" else self.required_option
        if required is None:
            return Proceed(reason="no route will be delivered after declining the fallback")
        proposed = normalize_option(str((tool_use.get("input") or {}).get("option", "")))
        if proposed != required:
            self.guides.append({"proposed": proposed, "required": required})
            span_event("steering.guide", {"proposed": proposed, "required": required})
            return Guide(
                reason=(
                    f"The required option for this decision is '{required}'. "
                    f"Call draft_message again with option='{required}'."
                )
            )
        self.proceeds += 1
        return Proceed(reason="option matches the decision")
