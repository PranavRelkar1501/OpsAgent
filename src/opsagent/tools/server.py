"""MCP server "aegis-ops": read-only tools for investigating AegisScale.

Every tool is annotated read_only_hint=True, and the agent refuses any tool
that isn't (defence in depth: a future write tool added here can't be called
by accident). Run standalone over stdio:

    OPSAGENT_AEGIS_URL=http://127.0.0.1:8000 OPSAGENT_AEGIS_API_KEY=... \
        python -m opsagent.tools.server

Any MCP client can use it (Claude Desktop, an IDE, this project's agent).
"""

import os
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from opsagent.tools.sources import AegisData, FixtureData, LiveAegis, LiveRunbooks, RunbookSearch
from opsagent.tools.summarize import compact_events, summarize_telemetry

Service = Literal["auth-service", "payment-gateway", "order-api"]
SERVICES: tuple[str, ...] = ("auth-service", "payment-gateway", "order-api")
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def build_server(aegis: AegisData, runbooks: RunbookSearch | None) -> MCPServer:
    server = MCPServer(
        "aegis-ops",
        instructions="Read-only observability tools for the AegisScale autoscaler.",
    )

    @server.tool(annotations=READ_ONLY)
    async def list_services() -> dict[str, Any]:
        """List the services AegisScale manages. Start here if unsure which service is affected."""
        return {"services": list(SERVICES)}

    @server.tool(annotations=READ_ONLY)
    async def service_health(
        service: Service,
        window_minutes: Annotated[int, Field(ge=1, le=60, description="How far back to look")] = 15,
    ) -> dict[str, Any]:
        """CPU %, RAM %, requests/s and replicas for one service: last, min, avg, max,
        trend per minute, and per-minute averages. Use it to see what is abnormal."""
        return summarize_telemetry(await aegis.telemetry(service, window_minutes))

    @server.tool(annotations=READ_ONLY)
    async def forecast(service: Service) -> dict[str, Any]:
        """The autoscaler's latest 15-minute-ahead forecast for a service, with R²
        confidence per metric (low confidence means the trend is unreliable)."""
        rows = await aegis.forecasts(service)
        return rows[-1] if rows else {"note": "no forecast yet"}

    @server.tool(annotations=READ_ONLY)
    async def scaling_events(
        service: Service | None = None,
        window_minutes: Annotated[int, Field(ge=1, le=1440)] = 60,
        limit: Annotated[int, Field(ge=1, le=20)] = 8,
    ) -> dict[str, Any]:
        """Scale-outs and alerts the autoscaler raised, newest first, with counts by kind.
        ALERT_MEMORY_PRESSURE means RAM climbing (a leak signature), not load."""
        return compact_events(await aegis.events(service, window_minutes), limit)

    @server.tool(annotations=READ_ONLY)
    async def search_runbooks(
        query: Annotated[str, Field(min_length=3, max_length=200)],
    ) -> dict[str, Any]:
        """Search the team's runbooks and design records (via DocuMind) for known
        causes and fixes. Returns titles, sections and short excerpts."""
        if runbooks is None:
            raise ToolError("Runbook search is not configured")
        hits = await runbooks.search(query, 3)
        return {
            "results": [
                {
                    "title": h["title"],
                    "section": h.get("heading", ""),
                    "excerpt": h["excerpt"][:400],
                }
                for h in hits
            ]
        }

    return server


def main() -> None:
    fixture = os.environ.get("OPSAGENT_FIXTURE")
    if fixture:
        data = FixtureData(Path(fixture))
        build_server(data, data).run("stdio")
        return
    documind = os.environ.get("OPSAGENT_DOCUMIND_URL")
    aegis = LiveAegis(os.environ["OPSAGENT_AEGIS_URL"], os.environ["OPSAGENT_AEGIS_API_KEY"])
    build_server(aegis, LiveRunbooks(documind) if documind else None).run("stdio")


if __name__ == "__main__":
    main()
