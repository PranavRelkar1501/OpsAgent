"""`opsagent approve` (ADR 0005): what each action does, and every guardrail."""

import argparse
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from opsagent import cli
from opsagent.approve import (
    AegisControls,
    Ledger,
    Refused,
    SavedProposal,
    approve,
    execute,
    load_proposals,
)
from opsagent.domain import Investigation, Proposal

NOW = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


class FakeControls:
    def __init__(self, enabled: bool = True, *, sticks: bool = True) -> None:
        self.enabled, self.sticks, self.writes = enabled, sticks, 0

    async def auto_scaling(self) -> bool:
        return self.enabled

    async def set_auto_scaling(self, enabled: bool) -> None:
        self.writes += 1
        if self.sticks:
            self.enabled = enabled


def proposal(action: str = "disable_auto_scaling", *, age_min: float | None = 5) -> SavedProposal:
    at = None if age_min is None else NOW - timedelta(minutes=age_min)
    return SavedProposal("trace#1", "order-api CPU", action, "order-api", "flapping", at)


async def run(p: SavedProposal, controls: FakeControls | None, tmp_path: Path):  # type: ignore[no-untyped-def]
    return await approve(
        p,
        controls=controls,
        ledger=Ledger(tmp_path / "approvals.jsonl"),
        approver="pranav",
        now=lambda: NOW,
    )


def ledger_lines(tmp_path: Path) -> list[dict[str, str]]:
    path = tmp_path / "approvals.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ------------------------------------------------------------ what it does
async def test_switch_is_applied_read_back_and_recorded(tmp_path: Path) -> None:
    controls = FakeControls(enabled=True)
    d = await run(proposal(), controls, tmp_path)
    assert (d.outcome, controls.enabled, controls.writes) == ("applied", False, 1)
    [entry] = ledger_lines(tmp_path)
    assert entry["approved_by"] == "pranav"
    assert entry["outcome"] == "applied"
    assert entry["proposal_id"] == "trace#1"


async def test_switch_already_in_place_changes_nothing(tmp_path: Path) -> None:
    controls = FakeControls(enabled=False)
    d = await run(proposal(), controls, tmp_path)
    assert d.outcome == "already_in_state"
    assert controls.writes == 0


async def test_change_that_does_not_take_effect_is_a_failure_and_may_be_retried(
    tmp_path: Path,
) -> None:
    controls = FakeControls(enabled=True, sticks=False)
    d = await run(proposal(), controls, tmp_path)
    assert d.outcome == "failed"
    assert "didn't move" in d.detail
    controls.sticks = True
    assert (await run(proposal(), controls, tmp_path)).outcome == "applied"


@pytest.mark.parametrize("action", ["scale_out", "restart_service"])
async def test_scaling_and_restarts_are_left_to_the_operator(action: str, tmp_path: Path) -> None:
    controls = FakeControls()
    d = await run(proposal(action), controls, tmp_path)
    assert d.outcome == "manual"
    assert "kubectl" in d.detail
    assert "order-api" in d.detail
    assert controls.writes == 0


async def test_no_action_is_acknowledged(tmp_path: Path) -> None:
    d = await run(proposal("no_action"), None, tmp_path)
    assert d.outcome == "acknowledged"


async def test_switch_without_an_api_key_fails_clearly() -> None:
    outcome, detail = await execute(proposal(), None)
    assert outcome == "failed"
    assert "OPSAGENT_AEGIS_API_KEY" in detail


# ---------------------------------------------------------------- guardrails
async def test_the_same_proposal_cannot_be_approved_twice(tmp_path: Path) -> None:
    controls = FakeControls(enabled=True)
    await run(proposal(), controls, tmp_path)
    controls.enabled = True  # someone turned it back on since
    with pytest.raises(Refused, match="already approved"):
        await run(proposal(), controls, tmp_path)
    assert controls.writes == 1
    assert len(ledger_lines(tmp_path)) == 1


async def test_a_stale_proposal_is_refused_and_nothing_runs(tmp_path: Path) -> None:
    controls = FakeControls()
    with pytest.raises(Refused, match="45 min old"):
        await run(proposal(age_min=45), controls, tmp_path)
    assert controls.writes == 0
    assert ledger_lines(tmp_path) == []


async def test_a_proposal_of_unknown_age_is_refused(tmp_path: Path) -> None:
    # Traces from before proposals carried a timestamp: unknown means no.
    with pytest.raises(Refused, match="no timestamp"):
        await run(proposal(age_min=None), FakeControls(), tmp_path)


async def test_a_proposal_dated_in_the_future_is_refused(tmp_path: Path) -> None:
    with pytest.raises(Refused, match="future"):
        await run(proposal(age_min=-10), FakeControls(), tmp_path)


# ------------------------------------------------------------------ adapters
def test_proposals_round_trip_through_a_saved_trace(tmp_path: Path) -> None:
    run_ = Investigation("order-api CPU alert")
    run_.proposals.append(Proposal("disable_auto_scaling", "order-api", "flapping"))
    trace = tmp_path / "20261230-090000.json"
    trace.write_text(json.dumps(asdict(run_), default=str))  # as `investigate` saves it
    [p] = load_proposals(trace)
    assert p.proposal_id == "20261230-090000#1"
    assert p.alert == "order-api CPU alert"
    assert p.proposed_at is not None
    assert p.proposed_at.tzinfo is not None


async def test_aegis_controls_patches_only_the_switch() -> None:
    seen: list[tuple[str, object]] = []
    state = {"auto_scaling": True}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "k"
        if request.method == "PATCH":
            body = json.loads(request.content)
            seen.append(("PATCH", body))
            state.update(body)
        return httpx.Response(200, json={**state, "alpha": 0.3, "updated_at": "x"})

    client = httpx.AsyncClient(base_url="http://aegis", transport=httpx.MockTransport(handler))
    controls = AegisControls("http://aegis", "k", client)
    outcome, _ = await execute(proposal(), controls)
    assert outcome == "applied"
    assert seen == [("PATCH", {"auto_scaling": False})]


async def test_api_error_is_a_recorded_failure() -> None:
    client = httpx.AsyncClient(
        base_url="http://aegis", transport=httpx.MockTransport(lambda r: httpx.Response(503))
    )
    outcome, detail = await execute(proposal(), AegisControls("http://aegis", "k", client))
    assert outcome == "failed"
    assert "503" in detail


def test_cli_wont_approve_without_typing_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_ = Investigation("alert")
    run_.proposals.append(Proposal("disable_auto_scaling", "order-api", "flapping"))
    trace = tmp_path / "t.json"
    trace.write_text(json.dumps(asdict(run_), default=str))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    args = argparse.Namespace(trace=trace, number=1, yes=False, by="pranav")
    with pytest.raises(SystemExit, match="not approved"):
        cli.approve_cmd(args)
    assert not (tmp_path / "runs" / "approvals.jsonl").exists()
