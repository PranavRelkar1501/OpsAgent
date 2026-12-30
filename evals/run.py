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
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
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


async def run_one(
    path: Path, live: bool, model: str | None = None
) -> tuple[Grade, Investigation, float]:
    scenario = json.loads(await anyio.Path(path).read_text())
    data = FixtureData(path)
    llm: ToolLLM
    if live:
        from opsagent.adapters.gemini_tools import GeminiToolLLM
        from opsagent.settings import get_settings

        settings = get_settings()
        if settings.gemini_api_key is None:
            raise SystemExit("--live needs OPSAGENT_GEMINI_API_KEY")
        llm = GeminiToolLLM(
            settings.gemini_api_key.get_secret_value(), model or settings.gemini_model
        )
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


DECISION = ("expected_action", "no_forbidden_action", "right_service_targeted")


def summarize(rows: list[tuple[Grade, Investigation, float]]) -> list[str]:
    """Per scenario: runs the model answered, how many got the decision right,
    how many passed every check (budget too), and the checks that failed most.
    A run with no answer (quota, outage) is the provider's failure, not the
    model's, so it is counted apart rather than scored."""
    lines = []
    for name in sorted({g.scenario for g, _, _ in rows}):
        mine = [(g, run, s) for g, run, s in rows if g.scenario == name]
        answered = [(g, run, s) for g, run, s in mine if run.stop_reason != "llm_unavailable"]
        right = sum(all(g.checks[c] for c in DECISION) for g, _, _ in answered)
        passed = sum(g.passed for g, _, _ in answered)
        failed = Counter(c for g, _, _ in answered for c, ok in g.checks.items() if not ok)
        tokens = [r.usage.input_tokens + r.usage.output_tokens for _, r, _ in answered] or [0]
        seconds = [s for _, _, s in answered] or [0.0]
        line = (
            f"{name:<13} decision {right}/{len(answered)}  full pass {passed}/{len(answered)}"
            f"  no answer {len(mine) - len(answered)}"
            f"  | median {median(seconds):5.1f}s, {median(tokens):>6,.0f} tokens"
        )
        if failed:
            line += f"  | failed: {', '.join(f'{c} x{n}' for c, n in failed.most_common())}"
        lines.append(line)
    answered_all = [g for g, run, _ in rows if run.stop_reason != "llm_unavailable"]
    right_all = sum(all(g.checks[c] for c in DECISION) for g in answered_all)
    n = len(answered_all)
    lines.append(
        f"\nAnswered {n}/{len(rows)}: decision right {right_all}/{n}, "
        f"full pass {sum(g.passed for g in answered_all)}/{n}"
    )
    return lines


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use Gemini instead of the playbook")
    parser.add_argument("--repeat", type=int, default=1, help="runs per scenario (LLMs vary)")
    parser.add_argument("--model", help="Gemini model (default: OPSAGENT_GEMINI_MODEL)")
    parser.add_argument("--only", help="run only scenarios whose name contains this")
    parser.add_argument(
        "--pause", type=float, default=None, help="seconds between runs (default: 10 live, 0)"
    )
    args = parser.parse_args()
    pause = args.pause if args.pause is not None else (10.0 if args.live else 0.0)
    paths = [p for p in SCENARIOS if not args.only or args.only in p.stem]

    rows: list[tuple[Grade, Investigation, float]] = []
    for attempt in range(1, args.repeat + 1):
        for path in paths:
            if rows and pause:
                await asyncio.sleep(pause)  # stay inside the free tier's per-minute quota
            g, run, seconds = await run_one(path, args.live, args.model)
            rows.append((g, run, seconds))
            mark = "PASS" if g.passed else "FAIL"
            print(
                f"{mark}  {g.scenario:<12} #{attempt} {len(run.steps)} tools, "
                f"{run.model_calls} model calls, "
                f"{run.usage.input_tokens}/{run.usage.output_tokens} tokens, {seconds:.1f}s"
            )
            for check, ok in g.checks.items():
                if not ok:
                    print(f"      ✗ {check}")
            for note in g.notes:
                print(f"      {note}")

    who = f"gemini ({args.model or 'default model'})" if args.live else "playbook"
    print(f"\n{who}, {args.repeat} run(s) per scenario")
    print("\n".join(summarize(rows)))
    passed = sum(g.passed for g, _, _ in rows)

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
