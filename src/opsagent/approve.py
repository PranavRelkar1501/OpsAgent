"""`opsagent approve`: a human applies one proposal from a saved investigation.

    opsagent approve runs/20261230-071500.json        # list its proposals
    opsagent approve runs/20261230-071500.json 1      # approve proposal 1

What approving does (ADR 0005):
- enable/disable_auto_scaling: applied through AegisScale's
  PATCH /api/v1/controls, then read back to confirm it took effect.
- scale_out, restart_service: recorded as approved, and the exact command is
  printed for the operator to run. The autoscaler owns replica counts, and
  OpsAgent's credentials stay read-only plus that one switch.
- no_action: recorded as acknowledged.

Guardrails: a proposal older than MAX_AGE, or with no timestamp, is refused
(the system has moved on: investigate again); one already approved is
refused (a file-locked ledger); the live state is read first, so applying a
switch that is already in place changes nothing; every decision is recorded
with who made it and what happened.
"""

from __future__ import annotations

import fcntl
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx

MAX_AGE = timedelta(minutes=30)
LEDGER = Path("runs") / "approvals.jsonl"

Outcome = Literal["applied", "already_in_state", "manual", "acknowledged", "failed"]

MANUAL_STEPS = {
    "restart_service": "kubectl rollout restart deployment/{service} -n aegis-workloads",
    "scale_out": (
        "kubectl scale deployment/{service} -n aegis-workloads --replicas=<n>"
        "  (the autoscaler may change it again: disable auto-scaling first to hold it)"
    ),
}
SWITCHES = {"enable_auto_scaling": True, "disable_auto_scaling": False}


@dataclass(frozen=True)
class SavedProposal:
    proposal_id: str  # "<trace name>#<n>", stable across runs of this command
    alert: str
    action: str
    service: str
    reason: str
    proposed_at: datetime | None


@dataclass(frozen=True)
class Decision:
    proposal_id: str
    action: str
    service: str
    approved_by: str
    approved_at: str
    outcome: Outcome
    detail: str


def load_proposals(trace: Path) -> list[SavedProposal]:
    data = json.loads(trace.read_text())
    proposals = []
    for n, p in enumerate(data.get("proposals", []), start=1):
        raw = p.get("proposed_at")
        proposals.append(
            SavedProposal(
                proposal_id=f"{trace.stem}#{n}",
                alert=str(data.get("alert", "")),
                action=str(p["action"]),
                service=str(p["service"]),
                reason=str(p["reason"]),
                proposed_at=datetime.fromisoformat(raw) if raw else None,
            )
        )
    return proposals


def refusal(
    p: SavedProposal, *, now: datetime, approved: set[str], max_age: timedelta = MAX_AGE
) -> str | None:
    """Why this proposal must not be applied now, or None if it may be."""
    if p.proposal_id in approved:
        return f"{p.proposal_id} was already approved: see {LEDGER}"
    if p.proposed_at is None:
        return "it has no timestamp, so its age is unknown: investigate again"
    age = now - p.proposed_at
    if age > max_age:
        return f"it is {_minutes(age)} old (limit {_minutes(max_age)}): investigate again"
    if age < -timedelta(minutes=1):
        return "it is dated in the future: check the clock"
    return None


def _minutes(delta: timedelta) -> str:
    return f"{delta.total_seconds() / 60:.0f} min"


# --------------------------------------------------------------------- ledger
class Ledger:
    """Append-only JSON lines. `open()` holds an exclusive lock, so two
    approvers can't both pass the "already approved?" check."""

    def __init__(self, path: Path = LEDGER) -> None:
        self.path = path

    @contextmanager
    def open(self) -> Iterator[LedgerSession]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                yield LedgerSession(f, [json.loads(line) for line in f if line.strip()])
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


class LedgerSession:
    def __init__(self, f: Any, entries: list[dict[str, Any]]) -> None:
        self._f, self.entries = f, entries

    def approved(self) -> set[str]:
        """Proposals that count as done. A failed attempt may be retried."""
        return {e["proposal_id"] for e in self.entries if e["outcome"] != "failed"}

    def record(self, decision: Decision) -> None:
        self._f.write(json.dumps(asdict(decision)) + "\n")
        self._f.flush()


# ------------------------------------------------------------------ execution
class Controls(Protocol):
    async def auto_scaling(self) -> bool: ...
    async def set_auto_scaling(self, enabled: bool) -> None: ...


class AegisControls:
    """AegisScale's operator controls. PATCH sends only the knob that moves,
    so it can't revert another operator's change to alpha."""

    def __init__(
        self, base_url: str, api_key: str, client: httpx.AsyncClient | None = None
    ) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=10.0)
        self._client.headers["X-API-Key"] = api_key

    async def auto_scaling(self) -> bool:
        response = await self._client.get("/api/v1/controls")
        response.raise_for_status()
        return bool(response.json()["auto_scaling"])

    async def set_auto_scaling(self, enabled: bool) -> None:
        response = await self._client.patch("/api/v1/controls", json={"auto_scaling": enabled})
        response.raise_for_status()

    async def aclose(self) -> None:
        await self._client.aclose()


async def execute(p: SavedProposal, controls: Controls | None) -> tuple[Outcome, str]:
    if p.action == "no_action":
        return "acknowledged", "nothing to change"
    if p.action in MANUAL_STEPS:
        return "manual", "run: " + MANUAL_STEPS[p.action].format(service=p.service)
    if p.action not in SWITCHES:
        return "failed", f"unknown action {p.action!r}"
    if controls is None:
        return "failed", "set OPSAGENT_AEGIS_API_KEY to change AegisScale's controls"
    want = SWITCHES[p.action]
    try:
        if await controls.auto_scaling() == want:
            return "already_in_state", f"auto-scaling is already {'on' if want else 'off'}"
        await controls.set_auto_scaling(want)
        if await controls.auto_scaling() != want:  # read back: did it take effect?
            return "failed", "the API accepted the change but the switch didn't move"
    except httpx.HTTPError as exc:
        return "failed", f"AegisScale API: {exc}"
    return "applied", f"auto-scaling turned {'on' if want else 'off'}"


async def approve(
    p: SavedProposal,
    *,
    controls: Controls | None,
    ledger: Ledger,
    approver: str,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Decision:
    """Check, apply and record one proposal, under the ledger lock.
    Raises Refused instead of applying anything the guardrails reject."""
    with ledger.open() as session:
        reason = refusal(p, now=now(), approved=session.approved())
        if reason is not None:
            raise Refused(reason)
        outcome, detail = await execute(p, controls)
        decision = Decision(
            p.proposal_id, p.action, p.service, approver, now().isoformat(), outcome, detail
        )
        session.record(decision)
        return decision


class Refused(Exception):
    pass


def describe(p: SavedProposal, now: datetime) -> str:
    age = "unknown age" if p.proposed_at is None else _minutes(now - p.proposed_at) + " ago"
    lines = [
        f"{p.proposal_id}: {p.action} {p.service} ({age})",
        f"  alert:  {p.alert}",
        f"  reason: {p.reason}",
    ]
    if p.action in SWITCHES:
        lines.append("  note:   AegisScale's auto-scaling switch is global: all services")
    return "\n".join(lines)
