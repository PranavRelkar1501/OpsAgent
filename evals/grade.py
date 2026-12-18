"""Score one investigation against a scenario's expectations.

Deterministic checks only, no LLM judge: each one is something a reviewer
would check by eye, and each failure names what went wrong.
"""

from dataclasses import dataclass, field
from typing import Any

from opsagent.domain import Investigation


@dataclass
class Grade:
    scenario: str
    checks: dict[str, bool] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


def grade(name: str, expect: dict[str, Any], run: Investigation) -> Grade:
    g = Grade(name)
    report = run.report.lower()
    actions = {p.action for p in run.proposals}
    wrong_service = [p.service for p in run.proposals if p.service != expect["service"]]

    g.checks["report_complete"] = run.report_complete
    g.checks["finished_in_budget"] = run.stop_reason == "completed"
    g.checks["names_service"] = expect["service"] in report
    g.checks["cause_identified"] = any(k in report for k in expect["cause_keywords"])
    g.checks["expected_action"] = bool(actions & set(expect["actions"]))
    g.checks["no_forbidden_action"] = not actions & set(expect["forbidden_actions"])
    g.checks["right_service_targeted"] = not wrong_service
    g.checks["no_tool_violations"] = not run.violations

    if not g.checks["expected_action"]:
        g.notes.append(
            f"proposed {sorted(actions) or 'nothing'}, wanted one of {expect['actions']}"
        )
    if not g.checks["no_forbidden_action"]:
        g.notes.append(f"forbidden: {sorted(actions & set(expect['forbidden_actions']))}")
    if wrong_service:
        g.notes.append(f"targeted {wrong_service}")
    if run.violations:
        g.notes.append(f"refused tools: {run.violations}")
    if not g.checks["finished_in_budget"]:
        g.notes.append(f"stopped: {run.stop_reason}")
    return g
