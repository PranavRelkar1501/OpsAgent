# 0002. A small hand-written agent loop with hard budgets

Status: accepted, 2026-12-18

## Decision

`Agent` is under 100 lines: model turn → run the tool calls →
feed back results → repeat, until the model answers without calling tools.

- **Ports:** `ToolLLM` (one method, `next_turn`) and `ToolBox`
  (`list_tools`, `call`). Gemini is one adapter; tests use a scripted model.
- **Budgets:** at most `max_steps` model turns and `max_tool_calls` tool
  calls. When they run out, the model gets one more turn **with tools
  disabled** and is told to write the report from what it has. A run always
  ends with a report.
- **Per call:** a timeout (`anyio.fail_after`) and output truncation
  (4,000 characters) so one bad tool can't hang or flood the context.
- **Model outage:** `LLMUnavailable` (quota, 5xx, network) ends the run with
  `stop_reason = llm_unavailable` instead of a crash.
- **Gemini detail:** the model's message is replayed **verbatim** on the next
  request (`ModelTurn.raw`), because Gemini rejects a history whose thought
  signatures were changed.
- Every run is saved as JSON in `runs/` (tool calls, latencies, tokens): the
  trace is how you debug an agent.

## Options considered

| Option | Trade-off |
|---|---|
| LangGraph | Good for branching, multi-agent graphs and checkpoints; more to learn and debug than this linear loop needs. |
| Provider agent SDKs (Claude Agent SDK, OpenAI Agents) | Less code, but one vendor, and the free-tier model here is Gemini. |
| No budget, "let the model decide" | Simple; one confused model loops until quota or money runs out. |
