"""Replay every recorded scenario through the real MCP server and grade the result.

    PYTHONPATH=src python -m evals.run          # scripted model: checks the harness (CI, free)
    PYTHONPATH=src python -m evals.run --live   # Gemini: checks the agent's judgement (uses quota)

The scripted model follows a fixed, sensible playbook. It proves the plumbing
(MCP server, fixtures, guardrails, report format, grading) end to end, but says
nothing about model quality: that is what --live measures. Results are written
to evals/results/ so runs can be compared over time.
"""

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio

from evals.grade import Grade, grade
from opsagent.adapters.mcp_toolbox import connect
from opsagent.agent import Agent, Limits
from opsagent.domain import Investigation, ModelTurn, ToolCall, Usage
from opsagent.ports import ToolLLM
from opsagent.tools.server import build_server
from opsagent.tools.sources import FixtureData

HERE = Path(__file__).parent
SCENARIOS = sorted((HERE / "scenarios").glob("*.json"))


class PlaybookLLM:
    """Health → events → runbooks → propose → report, for the alerted service."""

    def __init__(self, service: str, action: str, cause: str) -> None:
        self._service, self._action, self._cause = service, action, cause
        self._step = 0

    async def next_turn(self, *_: Any, **__: Any) -> ModelTurn:
        s, self._step = self._step, self._step + 1
        calls = [
            [ToolCall("1", "service_health", {"service": self._service})],
            [ToolCall("2", "scaling_events", {"service": self._service})],
            [ToolCall("3", "search_runbooks", {"query": f"{self._service} {self._cause}"})],
            [
                ToolCall(
                    "4",
                    "propose_action",
                    {"action": self._action, "service": self._service, "reason": self._cause},
                )
            ],
        ]
        if s < len(calls):
            return ModelTurn("", calls[s], Usage(0, 0))
        report = (
            f"## Summary\n{self._service}: {self._cause}.\n## Evidence\nSee tool results.\n"
            f"## Likely cause\n{self._cause}.\n## Recommended actions\n{self._action}.\n"
            "## Confidence\nLow: scripted playbook."
        )
        return ModelTurn(report, [], Usage(0, 0))


def scripted(scenario: dict[str, Any]) -> ToolLLM:
    expect = scenario["expect"]
    return PlaybookLLM(expect["service"], expect["actions"][0], expect["cause_keywords"][0])


async def run_one(path: Path, live: bool) -> tuple[Grade, Investigation, float]:
    scenario = json.loads(await anyio.Path(path).read_text())
    data = FixtureData(path)
    llm: ToolLLM
    if live:
        from opsagent.adapters.gemini_tools import GeminiToolLLM
        from opsagent.settings import get_settings

        settings = get_settings()
        if settings.gemini_api_key is None:
            raise SystemExit("--live needs OPSAGENT_GEMINI_API_KEY")
        llm = GeminiToolLLM(settings.gemini_api_key.get_secret_value(), settings.gemini_model)
    else:
        llm = scripted(scenario)
    started = time.perf_counter()
    try:
        async with connect(build_server(data, data)) as toolbox:
            run = await Agent(llm, toolbox, Limits()).investigate(scenario["alert"])
    finally:
        if live:
            await llm.aclose()  # type: ignore[attr-defined]
    return grade(path.stem, scenario["expect"], run), run, time.perf_counter() - started


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use Gemini instead of the playbook")
    args = parser.parse_args()

    rows = []
    for path in SCENARIOS:
        g, run, seconds = await run_one(path, args.live)
        rows.append((g, run, seconds))
        mark = "PASS" if g.passed else "FAIL"
        print(
            f"{mark}  {g.scenario:<12} {len(run.steps)} tools, {run.model_calls} model calls, "
            f"{run.usage.input_tokens}/{run.usage.output_tokens} tokens, {seconds:.1f}s"
        )
        for check, ok in g.checks.items():
            if not ok:
                print(f"      ✗ {check}")
        for note in g.notes:
            print(f"      {note}")

    passed = sum(g.passed for g, _, _ in rows)
    print(f"\n{passed}/{len(rows)} scenarios passed ({'gemini' if args.live else 'playbook'})")

    out = (
        HERE
        / "results"
        / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{'live' if args.live else 'playbook'}.json"
    )
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps(
            [
                {**asdict(g), "passed": g.passed, "run": asdict(run), "seconds": round(s, 2)}
                for g, run, s in rows
            ],
            indent=1,
            default=str,
        )
    )
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
