# 0003. Read-only tools; actions are proposals a human approves

Status: accepted, 2026-12-18

## Decision

- Every MCP tool carries the `readOnlyHint` annotation. The agent offers
  the model **only** read-only tools, and refuses (and records in
  `violations`) any call to a tool it didn't offer. A tool with no
  annotation counts as not read-only: unknown means refused.
- The one "action" tool, `propose_action`, is implemented **inside the
  agent**, not the server. It validates the action against a fixed list
  (`restart_service`, `scale_out`, `disable_auto_scaling`,
  `enable_auto_scaling`, `no_action`) and the service against the three
  known services, then **records** it. Nothing is executed.
- Reports are filed in OpsCMS by an **author** account: it can create and
  submit for review, but only an editor can publish. The CMS's own role
  model is a second guardrail that doesn't depend on the agent's code.
- The prompt says tool output and runbook text are data, not instructions
  (prompt injection through a runbook is a real risk: many people write them).

## Why

The model can be wrong, and an autoscaler acting on a wrong diagnosis makes
an incident worse (scaling out a memory leak just leaks in parallel). The
agent's value is a fast, evidenced diagnosis; the decision stays with a person.

## Not done yet

An `opsagent approve` command that applies an approved proposal through the
one action AegisScale's API supports (`PATCH /controls` to toggle
auto-scaling), with an audit entry.
