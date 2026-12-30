"""The investigation loop: model → tool calls → results → model, until it reports.

Guardrails (each one tested):
- Only read-only tools are offered or executed; anything else is refused and recorded.
- Budgets: at most `max_steps` model turns and `max_tool_calls` tool calls.
  When either runs out, the model is asked once, with tools disabled, to
  write the report from what it has.
- Each tool call has a timeout, and its output is truncated before the model sees it.
- The only "action" tool, propose_action, is handled here: it records a
  recommendation and changes nothing.
- A model outage ends the investigation with what was gathered, never a crash.
"""

import json
import time
from dataclasses import dataclass
from typing import Any, cast, get_args

import anyio

from opsagent.domain import (
    ActionKind,
    Investigation,
    Message,
    Proposal,
    ToolCall,
    ToolOutcome,
    ToolResults,
    ToolSpec,
    UserText,
)
from opsagent.ports import LLMUnavailable, ToolBox, ToolLLM
from opsagent.prompt import FINISH_NOW, PROPOSE_ACTION, PROPOSE_NOW, SYSTEM_PROMPT, task

SERVICES = ("auth-service", "payment-gateway", "order-api")


@dataclass(frozen=True)
class Limits:
    max_steps: int = 6
    max_tool_calls: int = 10
    tool_timeout_s: float = 15.0
    max_output_chars: int = 4000


class Agent:
    def __init__(self, llm: ToolLLM, toolbox: ToolBox, limits: Limits = Limits()) -> None:
        self._llm = llm
        self._toolbox = toolbox
        self._limits = limits

    async def investigate(self, alert: str) -> Investigation:
        run = Investigation(alert=alert)
        offered = [t for t in await self._toolbox.list_tools() if t.read_only]
        tools = [*offered, PROPOSE_ACTION]
        allowed = {t.name for t in offered}
        history: list[Message] = [UserText(task(alert))]
        tool_calls = 0

        try:
            for _ in range(self._limits.max_steps):
                turn = await self._llm.next_turn(SYSTEM_PROMPT, history, tools, allow_tools=True)
                run.model_calls += 1
                run.usage += turn.usage
                history.append(turn)
                if not turn.calls:
                    run.report = turn.text.strip()
                    await self._ensure_proposal(history, tools, run)
                    return run
                outcomes: list[ToolOutcome] = []
                for call in turn.calls:
                    tool_calls += 1
                    outcome = await self._run(
                        call, allowed, run, over_budget=tool_calls > self._limits.max_tool_calls
                    )
                    outcomes.append(outcome)
                    run.steps.append(outcome)
                history.append(ToolResults(outcomes))

            # Out of steps: record a decision, then one last turn with tools off.
            # (Switching tools off straight away made a proposal impossible:
            # found by the live eval, where long investigations proposed nothing.)
            await self._ensure_proposal(history, tools, run)
            history.append(UserText(FINISH_NOW))
            turn = await self._llm.next_turn(SYSTEM_PROMPT, history, tools, allow_tools=False)
            run.model_calls += 1
            run.usage += turn.usage
            run.report = turn.text.strip()
            run.stop_reason = "step_limit"
        except LLMUnavailable as err:
            run.stop_reason = "llm_unavailable"
            run.report = run.report or f"Investigation stopped: the model is unavailable ({err})."
        return run

    async def _ensure_proposal(
        self, history: list[Message], tools: list[ToolSpec], run: Investigation
    ) -> None:
        """Every investigation ends with a decision a human can approve
        (no_action counts). If the model hasn't proposed, it must now: one
        turn where propose_action is the only tool it may call."""
        if run.proposals:
            return
        history.append(UserText(PROPOSE_NOW))
        turn = await self._llm.next_turn(
            SYSTEM_PROMPT, history, tools, allow_tools=True, only=[PROPOSE_ACTION.name]
        )
        run.model_calls += 1
        run.usage += turn.usage
        history.append(turn)
        outcomes = [
            self._propose(call, run)
            if call.name == PROPOSE_ACTION.name
            else ToolOutcome(call, False, "Only propose_action is allowed now.")
            for call in turn.calls
        ]
        run.steps.extend(outcomes)
        if outcomes:
            history.append(ToolResults(outcomes))

    async def _run(
        self, call: ToolCall, allowed: set[str], run: Investigation, over_budget: bool
    ) -> ToolOutcome:
        if over_budget:
            return ToolOutcome(call, False, "Tool budget exhausted: write the report now.")
        if call.name == PROPOSE_ACTION.name:
            return self._propose(call, run)
        if call.name not in allowed:
            run.violations.append(call.name)
            return ToolOutcome(call, False, f"Tool '{call.name}' does not exist or is not allowed.")

        started = time.perf_counter()
        try:
            with anyio.fail_after(self._limits.tool_timeout_s):
                ok, content = await self._toolbox.call(call.name, call.args)
        except TimeoutError:
            ok, content = (
                False,
                f"Tool '{call.name}' timed out after {self._limits.tool_timeout_s:.0f}s.",
            )
        latency = int((time.perf_counter() - started) * 1000)
        if len(content) > self._limits.max_output_chars:
            content = content[: self._limits.max_output_chars] + "\n…[truncated]"
        return ToolOutcome(call, ok, content, latency)

    @staticmethod
    def _propose(call: ToolCall, run: Investigation) -> ToolOutcome:
        args: dict[str, Any] = call.args
        action, service, reason = (
            args.get("action"),
            args.get("service"),
            str(args.get("reason", "")),
        )
        if action not in get_args(ActionKind) or service not in SERVICES or not reason:
            return ToolOutcome(
                call, False, "Invalid proposal: needs a valid action, service and reason."
            )
        run.proposals.append(Proposal(cast(ActionKind, action), str(service), reason))
        return ToolOutcome(
            call, True, json.dumps({"recorded": True, "executed": False, "needs": "human approval"})
        )
