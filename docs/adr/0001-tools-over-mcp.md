# 0001. Tools live in an MCP server; the agent discovers them at runtime

Status: accepted, 2026-12-18

## Decision

- The observability tools (`service_health`, `forecast`, `scaling_events`,
  `search_runbooks`, `list_services`) are an **MCP server**, `aegis-ops`,
  built with the official `mcp` SDK. The agent is an MCP **client**.
- The agent calls `list_tools` at the start of every investigation and
  turns each MCP tool into a provider-neutral `ToolSpec`. Nothing about the
  tools is hard-coded in the agent.
- Real use: the server runs as a subprocess over **stdio**. Tests and evals:
  the same server, **in-process**, through the same client. One code path.
- Data sources sit behind two small Protocols (`AegisData`, `RunbookSearch`):
  live HTTP adapters (AegisScale API, DocuMind `/search`) or a recorded
  fixture. The server doesn't know which.

## Why

The same server also works in Claude Desktop, Claude Code or an IDE with no
change, so a human on call gets the same tools the agent has. Adding a tool
is a change to the server only.

## Options considered

| Option | Trade-off |
|---|---|
| Functions registered directly with the LLM SDK | Simplest; tools are locked to one agent and one provider. |
| LangChain / LlamaIndex tools | Large dependency; abstractions hide the request the model actually sees. |
| MCP over HTTP (streamable HTTP) | Needed for remote or shared servers; stdio is enough for one machine and has no port to secure. |
