"""The investigation loop and every guardrail, with a scripted model."""

from opsagent.agent import Agent, Limits
from opsagent.domain import ToolResults, ToolSpec
from opsagent.ports import LLMUnavailable
from tests.fakes import REPORT, FakeToolBox, ScriptedLLM, call, no_action, turn


async def test_happy_path_gathers_evidence_then_reports() -> None:
    llm = ScriptedLLM(
        [
            turn(call("service_health", service="auth-service")),
            turn(
                call(
                    "propose_action",
                    action="restart_service",
                    service="auth-service",
                    reason="RAM leak",
                )
            ),
            turn(text=REPORT),
        ]
    )
    tools = FakeToolBox()
    run = await Agent(llm, tools).investigate("auth-service memory alert")

    assert run.stop_reason == "completed"
    assert run.report_complete
    assert tools.calls == [("service_health", {"service": "auth-service"})]
    assert [(p.action, p.service) for p in run.proposals] == [("restart_service", "auth-service")]
    assert run.model_calls == 3
    assert run.usage.input_tokens == 300
    # The model saw the tool result on its next turn.
    history = llm.seen[1][0]
    assert isinstance(history[-1], ToolResults)
    assert history[-1].outcomes[0].ok


async def test_only_read_only_tools_are_offered_or_run() -> None:
    dangerous = ToolSpec("delete_service", "deletes things", {"type": "object"}, read_only=False)
    llm = ScriptedLLM(
        [turn(call("delete_service", service="order-api")), turn(text=REPORT), no_action()]
    )
    tools = FakeToolBox(extra=[dangerous])
    run = await Agent(llm, tools).investigate("x")

    assert "delete_service" not in llm.seen[0][1]  # never offered
    assert tools.calls == []  # never executed, even when the model asks
    assert run.violations == ["delete_service"]


async def test_step_limit_forces_a_report_without_tools() -> None:
    looping = [turn(call("service_health", service="order-api")) for _ in range(3)]
    llm = ScriptedLLM([*looping, no_action(), turn(text=REPORT)])
    run = await Agent(llm, FakeToolBox(), Limits(max_steps=3)).investigate("x")

    assert run.stop_reason == "step_limit"
    assert run.report == REPORT
    assert llm.seen[-1][2] is False  # the final turn had tools disabled
    # ...but before it, the model had to record a decision (live-eval finding:
    # out-of-steps investigations used to end with no proposal at all).
    assert llm.only[-2] == ["propose_action"]
    assert [p.action for p in run.proposals] == ["no_action"]


async def test_tool_call_budget() -> None:
    many = turn(*[call("service_health", service="order-api") for _ in range(5)])
    llm = ScriptedLLM([many, turn(text=REPORT), no_action()])
    tools = FakeToolBox()
    run = await Agent(llm, tools, Limits(max_tool_calls=3)).investigate("x")

    assert len(tools.calls) == 3
    assert [s.ok for s in run.steps[:5]] == [True, True, True, False, False]


async def test_slow_tool_times_out_and_long_output_is_truncated() -> None:
    llm = ScriptedLLM(
        [turn(call("service_health", service="order-api")), turn(text=REPORT), no_action()]
    )
    slow = await Agent(llm, FakeToolBox(delay=0.5), Limits(tool_timeout_s=0.05)).investigate("x")
    assert not slow.steps[0].ok
    assert "timed out" in slow.steps[0].content

    llm = ScriptedLLM(
        [turn(call("service_health", service="order-api")), turn(text=REPORT), no_action()]
    )
    short = await Agent(llm, FakeToolBox(), Limits(max_output_chars=20)).investigate("x")
    assert short.steps[0].content.endswith("…[truncated]")


async def test_invalid_proposals_are_rejected_not_recorded() -> None:
    llm = ScriptedLLM(
        [
            turn(
                call(
                    "propose_action", action="drop_database", service="order-api", reason="why not"
                )
            ),
            turn(call("propose_action", action="restart_service", service="mainframe", reason="x")),
            turn(text=REPORT),
            turn(call("propose_action", action="scale_out", service="mainframe", reason="x")),
        ]
    )
    run = await Agent(llm, FakeToolBox()).investigate("x")
    assert run.proposals == []  # an invalid answer to the forced turn isn't recorded either
    assert [s.ok for s in run.steps] == [False, False, False]


async def test_model_outage_ends_cleanly_with_what_was_gathered() -> None:
    llm = ScriptedLLM(
        [turn(call("service_health", service="order-api")), LLMUnavailable("quota", 60)]
    )
    run = await Agent(llm, FakeToolBox()).investigate("x")
    assert run.stop_reason == "llm_unavailable"
    assert len(run.steps) == 1
    assert "unavailable" in run.report


async def test_a_report_without_a_proposal_gets_one_forced_turn() -> None:
    # The model writes its report but forgets to propose: it gets exactly one
    # turn where propose_action is the only tool, and its report is kept.
    llm = ScriptedLLM(
        [turn(call("service_health", service="order-api")), turn(text=REPORT), no_action()]
    )
    run = await Agent(llm, FakeToolBox()).investigate("x")
    assert run.stop_reason == "completed"
    assert run.report == REPORT
    assert llm.only == [None, None, ["propose_action"]]
    assert [p.action for p in run.proposals] == ["no_action"]


async def test_no_forced_turn_when_the_model_already_proposed() -> None:
    llm = ScriptedLLM(
        [
            turn(
                call(
                    "propose_action",
                    action="restart_service",
                    service="auth-service",
                    reason="leak",
                )
            ),
            turn(text=REPORT),
        ]
    )
    run = await Agent(llm, FakeToolBox()).investigate("x")
    assert llm.only == [None, None]
    assert run.model_calls == 2
