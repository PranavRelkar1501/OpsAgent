# 0004. Summarize telemetry server-side; evaluate by replaying recorded incidents

Status: accepted, 2026-12-18

## Decision

**Summarize in the tool, not the model.** AegisScale stores one point per
service per second: 15 minutes is ~900 rows, roughly 60k tokens. The
`service_health` tool returns last/min/avg/max, a least-squares trend per
minute and per-minute averages (~40 lines). Scaling events are compacted to
counts plus the newest few. This saves free-tier quota, and the model never
does arithmetic, which LLMs do unreliably.

**Evaluate on recorded incidents.** `scripts/record_scenario.py` captured a
real AegisScale run; `scripts/make_scenarios.py` cut it into three frozen
moments:

| Scenario | What happened | Must propose | Must not propose |
|---|---|---|---|
| memory-leak | auth-service RAM climbing, traffic flat | restart_service | scale_out |
| flash-sale | order-api traffic and CPU surge; autoscaler already scaling | no_action or scale_out | restart_service |
| false-alarm | a customer complaint; payment-gateway is normal | no_action | any change |

`evals/run.py` replays each one through the real MCP server and grades
it with deterministic checks (`evals/grade.py`): right service, cause named,
expected action, no forbidden action, complete report, no refused tools.
The grader has its own tests, including that scaling out a leak fails.

- **CI** runs the replay with a scripted model: it checks the plumbing
  (MCP, fixtures, guardrails, report format, grading) for free.
- **`--live`** runs the same scenarios with Gemini and measures the agent's
  judgement. Run by hand, because it spends quota.

## Options considered

| Option | Trade-off |
|---|---|
| LLM-as-judge | Grades free-text quality; costs quota and is itself non-deterministic. Worth adding for report quality later. |
| Live stack in CI | Most realistic; slow, flaky and RAM-heavy (Redpanda, Postgres, daemon). |
| Raw rows to the model | No summarizing code; ~60k tokens per call and wrong sums. |
