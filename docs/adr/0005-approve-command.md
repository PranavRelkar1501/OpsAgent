# 0005. `opsagent approve`: a human applies one proposal, with guardrails

Status: accepted, 2026-12-30. Completes the "not done yet" of ADR 0003.

## Context

The agent only *proposes* (ADR 0003). Until now an operator read the
proposal and changed things by hand, with no record of who approved what.
Five actions can be proposed; AegisScale's API supports one change: the
global auto-scaling switch (`PATCH /api/v1/controls`).

## Decision

`opsagent approve runs/<trace>.json [n]` lists a saved investigation's
proposals, or approves proposal *n* after the operator types the service
name to confirm (like GitHub's delete confirmation; `--yes` for scripts).

| Proposed | What approving does |
|---|---|
| `disable_auto_scaling`, `enable_auto_scaling` | applied through `PATCH /api/v1/controls` (only that knob, so it can't revert another operator's alpha), then read back |
| `scale_out`, `restart_service` | recorded as approved; the exact `kubectl` command is printed for the operator |
| `no_action` | recorded as acknowledged |

Guardrails, each with a test that fails without it:

- **Expiry:** a proposal older than 30 min is refused; so is one with no
  timestamp (traces from before this change) and one dated in the future.
  The system has moved on: investigate again.
- **Once only:** an append-only ledger (`runs/approvals.jsonl`), held under
  an exclusive file lock from the check to the write, so two approvers
  can't both pass "already approved?". A *failed* attempt may be retried.
- **Live state first:** if the switch is already where the proposal wants
  it, nothing is written (`already_in_state`).
- **Read back:** after the PATCH the switch is read again; an accepted
  request that didn't take effect is recorded as `failed`, not `applied`.
- **Audit:** every decision records the proposal, who approved it
  (`--by`, default the OS user), when, the outcome and the detail.
  AegisScale also records the change in its own `operator_controls`.

## Why not execute `scale_out` and `restart_service`?

- **The autoscaler owns the replica count.** A second writer fights it:
  AegisScale's Helm chart hit exactly this (Helm and the daemon both
  claimed `.spec.replicas`). A manual scale is a deliberate override, so the
  printed command says to disable auto-scaling first to hold it.
- **Least privilege.** OpsAgent's credentials stay read-only plus one
  switch. Restarting pods would need Kubernetes write access for an agent
  that runs a language model; the blast radius isn't worth it here.

## Consequences

- Verified against the real AegisScale API: list, refused wrong
  confirmation, applied (read back `auto_scaling=false`), refused second
  approval, manual restart recorded.
- Limits: the ledger is a local file, fine for one operator's CLI; a team
  needs a shared store with a unique constraint on the proposal id.
  AegisScale has a single API key, so the read/write split is in OpsAgent's
  code, not in the credential; a real deployment would issue a separate,
  narrower key for approvals.
