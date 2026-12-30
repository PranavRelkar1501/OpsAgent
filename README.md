# OpsAgent

An incident-triage AI agent for [AegisScale](https://github.com/PranavRelkar1501/AegisScale).
Given an alert, it investigates through **MCP tools**, writes an evidenced
report, **proposes** a fix for a human to approve, and files the report in
[OpsCMS](https://github.com/PranavRelkar1501/OpsCMS) for review. Once an editor
publishes it, [DocuMind](https://github.com/PranavRelkar1501/DocuMind) indexes
it, so the next investigation can find it.

```
alert ─▶ Agent loop ──(MCP, stdio)──▶ aegis-ops server ─▶ AegisScale API (telemetry, forecasts, events)
           │   ▲                                      └─▶ DocuMind /search (runbooks, ADRs)
           ▼   │ Gemini (function calling)
        report + proposals ─▶ OpsCMS (author account: submit, never publish)
```

## What it guarantees

- **Read-only.** The model is only offered tools annotated `readOnlyHint`;
  anything else is refused and recorded. Remediation is a *proposal*, never executed.
- **Bounded.** Step and tool-call budgets, per-call timeouts, truncated tool
  output. When the budget runs out, it still writes a report.
- **Grounded.** Every number must come from a tool; tool and runbook text
  are treated as data, not instructions.
- **Traceable.** Each run is saved to `runs/` with every tool call, latency and token count.

## Evaluated on recorded incidents

Three moments cut from a real AegisScale recording, replayed through the real
MCP server and graded with deterministic checks
([ADR 0004](docs/adr/0004-summarize-server-side-and-replay-evals.md)):

| Scenario | Must propose | Must not propose |
|---|---|---|
| memory-leak (auth-service) | restart_service | scale_out |
| flash-sale (order-api) | no_action or scale_out | restart_service |
| false-alarm (payment-gateway) | no_action | any change |

```bash
PYTHONPATH=src python -m evals.run          # scripted model: checks the harness (runs in CI)
PYTHONPATH=src python -m evals.run --live   # Gemini: checks the agent's judgement
PYTHONPATH=src python -m evals.run --live --model gemini-flash-lite-latest --repeat 2
```

**Live results so far** ([ADR 0006](docs/adr/0006-live-evals-on-the-free-tier.md)):
the right decision in **5/5** answered runs across two Gemini models; **3/5**
also stayed within the step budget (the false alarm takes too many steps).
The first live runs found two bugs the scripted model never could: a
step-limited investigation couldn't propose anything, and the adapter didn't
retry or read Google's quota delay. The free tier allows 20 requests per
model per day, so results build up over several days.

## Run it

```bash
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements-dev.txt
cp .env.example .env   # add OPSAGENT_GEMINI_API_KEY (free at aistudio.google.com)

# Replay a recorded incident (no other services needed):
PYTHONPATH=src .venv/bin/python -m opsagent.cli investigate \
  "auth-service: memory usage alert firing repeatedly" \
  --service auth-service --fixture evals/scenarios/memory-leak.json --no-file

# Against a running AegisScale (and DocuMind, OpsCMS if configured):
PYTHONPATH=src .venv/bin/python -m opsagent.cli investigate "order-api CPU alert" --service order-api
```

## Approve a proposal

Nothing the agent proposes runs until a person approves it
([ADR 0005](docs/adr/0005-approve-command.md)):

```bash
PYTHONPATH=src .venv/bin/python -m opsagent.cli approve runs/<trace>.json     # list proposals
PYTHONPATH=src .venv/bin/python -m opsagent.cli approve runs/<trace>.json 1   # type the service to confirm
```

The auto-scaling switch is applied through AegisScale's API and read back;
`scale_out` and `restart_service` are recorded and the `kubectl` command is
printed, because the autoscaler owns replica counts. A proposal older than
30 min is refused, none can be applied twice, and every decision is
recorded with who approved it in `runs/approvals.jsonl`.

The `aegis-ops` server also works on its own in any MCP client (Claude Desktop,
Claude Code, an IDE): `python -m opsagent.tools.server`, with
`OPSAGENT_AEGIS_URL` and `OPSAGENT_AEGIS_API_KEY` set.

## Design

Decisions, with the options considered, are in [docs/adr](docs/adr/README.md):
tools over MCP, a hand-written loop with budgets, read-only tools with human
approval, server-side summaries and replay evals, and the approve command.

## Develop

```bash
.venv/bin/pre-commit install
PYTHONPATH=src .venv/bin/pytest        # unit, MCP and adapter tests (no network)
.venv/bin/ruff check . && .venv/bin/mypy
scripts/lock.sh                         # re-pin dependencies (needs uv)
```

CI: lint and types, tests, scenario replay, and a Docker image check
(non-root; the MCP server answers over stdio with no network).

## Limitations

Three scenarios is a small eval set. Approvals are recorded in a local file (one
operator; a team needs a shared store). Gemini's free tier has small, changing quotas.
