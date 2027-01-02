"""The grader must catch the mistakes that matter, or a green eval means nothing."""

from evals.grade import grade
from opsagent.domain import Investigation, Proposal

LEAK = {
    "service": "auth-service",
    "actions": ["restart_service"],
    "forbidden_actions": ["scale_out"],
    "cause_keywords": ["leak"],
}
REPORT = (
    "## Summary\nauth-service RAM climbing.\n## Evidence\nRAM 48% to 90%.\n"
    "## Likely cause\nA memory leak.\n## Recommended actions\nRestart.\n## Confidence\nHigh."
)


def _run(*proposals: Proposal, report: str = REPORT) -> Investigation:
    return Investigation(alert="x", report=report, proposals=list(proposals))


def test_good_investigation_passes() -> None:
    g = grade("leak", LEAK, _run(Proposal("restart_service", "auth-service", "leak")))
    assert g.passed, g.checks


def test_scaling_out_a_leak_fails_even_with_the_right_action_too() -> None:
    g = grade(
        "leak",
        LEAK,
        _run(
            Proposal("restart_service", "auth-service", "leak"),
            Proposal("scale_out", "auth-service", "more headroom"),
        ),
    )
    assert not g.checks["no_forbidden_action"]
    assert not g.passed


def test_wrong_service_and_missing_cause_fail() -> None:
    g = grade(
        "leak",
        LEAK,
        _run(
            Proposal("restart_service", "order-api", "x"),
            report=REPORT.replace("memory leak", "something"),
        ),
    )
    assert not g.checks["right_service_targeted"]
    assert not g.checks["cause_identified"]


def test_incomplete_report_or_refused_tools_fail() -> None:
    run = _run(
        Proposal("restart_service", "auth-service", "leak"), report="auth-service leak, restart"
    )
    run.violations.append("delete_database")
    g = grade("leak", LEAK, run)
    assert not g.checks["report_complete"]
    assert not g.checks["no_tool_violations"]


def test_report_sections_match_whatever_their_case() -> None:
    from opsagent.prompt import REPORT_SECTIONS

    titled = "\n\n".join(f"## {s.title()}\nx" for s in REPORT_SECTIONS)
    assert _run(Proposal("no_action", "auth-service", "ok"), report=titled).report_complete


def test_a_section_named_only_in_prose_is_missing() -> None:
    from opsagent.prompt import REPORT_SECTIONS

    *kept, last = REPORT_SECTIONS
    prose = "\n\n".join(f"## {s}\nx" for s in kept) + f"\n\nSee {last} below."
    assert not _run(Proposal("no_action", "auth-service", "ok"), report=prose).report_complete
