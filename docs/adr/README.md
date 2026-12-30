# Architecture Decision Records

| # | Decision |
|---|---|
| [0001](0001-tools-over-mcp.md) | Tools live in an MCP server; the agent discovers them at runtime |
| [0002](0002-hand-written-agent-loop.md) | A small hand-written agent loop with hard budgets, not a framework |
| [0003](0003-read-only-tools-and-human-approval.md) | Read-only tools; actions are proposals a human approves |
| [0004](0004-summarize-server-side-and-replay-evals.md) | Summarize telemetry server-side; evaluate by replaying recorded incidents |
| [0005](0005-approve-command.md) | `opsagent approve`: a human applies one proposal, with expiry, once-only and audit |
| [0006](0006-live-evals-on-the-free-tier.md) | Live evals on Gemini's free tier: two bugs found, decision vs full pass vs no answer |
