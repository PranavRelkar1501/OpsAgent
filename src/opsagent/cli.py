"""Command line.

    python -m opsagent.cli investigate "order-api CPU alert" --service order-api
    python -m opsagent.cli investigate "..." --fixture evals/scenarios/flash-sale.json --no-file
    python -m opsagent.cli approve runs/<trace>.json        # list its proposals
    python -m opsagent.cli approve runs/<trace>.json 1      # approve proposal 1

The aegis-ops MCP server is started as a subprocess and spoken to over stdio,
exactly as Claude Desktop or an IDE would. Every run is saved to runs/ as JSON.
"""

import argparse
import asyncio
import getpass
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from opsagent.adapters.cms_sink import OpsCmsSink
from opsagent.adapters.gemini_tools import GeminiToolLLM
from opsagent.adapters.mcp_toolbox import connect, stdio_server
from opsagent.agent import Agent, Limits
from opsagent.approve import (
    AegisControls,
    Decision,
    Ledger,
    Refused,
    SavedProposal,
    approve,
    describe,
    load_proposals,
)
from opsagent.domain import Investigation
from opsagent.settings import Settings, get_settings


def server_env(settings: Settings, fixture: Path | None) -> dict[str, str]:
    if fixture:
        return {"OPSAGENT_FIXTURE": str(fixture.resolve())}
    if settings.aegis_api_key is None:
        raise SystemExit("Set OPSAGENT_AEGIS_API_KEY (or use --fixture)")
    env = {
        "OPSAGENT_AEGIS_URL": settings.aegis_url,
        "OPSAGENT_AEGIS_API_KEY": settings.aegis_api_key.get_secret_value(),
    }
    if settings.documind_url:
        env["OPSAGENT_DOCUMIND_URL"] = settings.documind_url
    return env


def save_trace(run: Investigation) -> Path:
    out = Path("runs") / f"{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps({**asdict(run), "report_complete": run.report_complete}, indent=1, default=str)
    )
    return out


async def investigate(args: argparse.Namespace) -> None:
    settings = get_settings()
    if settings.gemini_api_key is None:
        raise SystemExit("Set OPSAGENT_GEMINI_API_KEY (free at aistudio.google.com)")
    llm = GeminiToolLLM(settings.gemini_api_key.get_secret_value(), settings.gemini_model)
    limits = Limits(max_steps=settings.max_steps, max_tool_calls=settings.max_tool_calls)
    try:
        async with connect(stdio_server(server_env(settings, args.fixture))) as toolbox:
            run = await Agent(llm, toolbox, limits).investigate(args.alert)
    finally:
        await llm.aclose()

    print(run.report, "\n")
    for p in run.proposals:
        print(f"PROPOSED (needs approval): {p.action} {p.service}: {p.reason}")
    print(
        f"\n{run.stop_reason}; {run.model_calls} model calls; {len(run.steps)} tool calls; "
        f"tokens {run.usage.input_tokens}/{run.usage.output_tokens}; trace: {save_trace(run)}"
    )

    if not args.no_file and settings.cms_email and settings.cms_password:
        sink = OpsCmsSink(
            settings.cms_url,
            settings.cms_email,
            settings.cms_password.get_secret_value(),
            settings.cms_space,
        )
        try:
            print("Filed for review:", await sink.file(run, args.service))
        finally:
            await sink.aclose()


def approve_cmd(args: argparse.Namespace) -> None:
    proposals = load_proposals(args.trace)
    now = datetime.now(UTC)
    if args.number is None:
        for p in proposals:
            print(describe(p, now), "\n")
        print(f"{len(proposals)} proposal(s). Approve one with: opsagent approve {args.trace} <n>")
        return
    if not 1 <= args.number <= len(proposals):
        raise SystemExit(f"no proposal {args.number}: this trace has {len(proposals)}")
    proposal = proposals[args.number - 1]
    print(describe(proposal, now))
    if not args.yes and input(f"Type {proposal.service} to approve: ").strip() != proposal.service:
        raise SystemExit("not approved")

    try:
        decision = asyncio.run(apply_one(proposal, args.by))
    except Refused as exc:
        raise SystemExit(f"refused: {exc}") from None
    print(f"{decision.outcome}: {decision.detail}  (recorded, approved by {decision.approved_by})")
    if decision.outcome == "failed":
        raise SystemExit(1)


async def apply_one(proposal: SavedProposal, approver: str) -> Decision:
    settings = get_settings()
    key = settings.aegis_api_key
    controls = AegisControls(settings.aegis_url, key.get_secret_value()) if key else None
    try:
        return await approve(proposal, controls=controls, ledger=Ledger(), approver=approver)
    finally:
        if controls is not None:
            await controls.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="opsagent")
    sub = parser.add_subparsers(dest="command", required=True)
    inv = sub.add_parser("investigate", help="investigate an alert and write a report")
    inv.add_argument("alert")
    inv.add_argument("--service", choices=["auth-service", "payment-gateway", "order-api"])
    inv.add_argument("--fixture", type=Path, help="replay a recorded scenario instead of live APIs")
    inv.add_argument("--no-file", action="store_true", help="don't file the report in OpsCMS")
    app = sub.add_parser("approve", help="apply one proposal from a saved investigation")
    app.add_argument("trace", type=Path, help="a runs/*.json file from `investigate`")
    app.add_argument("number", type=int, nargs="?", help="which proposal (omit to list them)")
    app.add_argument("--by", default=getpass.getuser(), help="who is approving (recorded)")
    app.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    args = parser.parse_args()
    if args.command == "investigate":
        asyncio.run(investigate(args))
    else:
        approve_cmd(args)


if __name__ == "__main__":
    main()
