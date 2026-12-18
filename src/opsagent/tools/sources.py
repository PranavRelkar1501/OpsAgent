"""Where the tools get data: live HTTP APIs, or recorded fixtures for evals.

Both implement the same small Protocols, so the MCP server and its tests
don't care which one they have.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx

Json = Any


class AegisData(Protocol):
    async def telemetry(self, service: str, window_minutes: int) -> list[dict[str, Json]]: ...
    async def forecasts(self, service: str) -> list[dict[str, Json]]: ...
    async def events(self, service: str | None, window_minutes: int) -> list[dict[str, Json]]: ...


class RunbookSearch(Protocol):
    async def search(self, query: str, limit: int) -> list[dict[str, Json]]: ...


class LiveAegis:
    """AegisScale's REST API (read-only endpoints, X-API-Key)."""

    def __init__(
        self, base_url: str, api_key: str, client: httpx.AsyncClient | None = None
    ) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=10.0)
        self._client.headers["X-API-Key"] = api_key

    async def _get(self, path: str, **params: Json) -> list[dict[str, Json]]:
        response = await self._client.get(
            path, params={k: v for k, v in params.items() if v is not None}
        )
        response.raise_for_status()
        data: list[dict[str, Json]] = response.json()
        return data

    async def telemetry(self, service: str, window_minutes: int) -> list[dict[str, Json]]:
        return await self._get("/api/v1/telemetry", service=service, window_minutes=window_minutes)

    async def forecasts(self, service: str) -> list[dict[str, Json]]:
        return await self._get("/api/v1/forecasts", service=service)

    async def events(self, service: str | None, window_minutes: int) -> list[dict[str, Json]]:
        return await self._get(
            "/api/v1/events", service=service, window_minutes=window_minutes, limit=200
        )


class LiveRunbooks:
    """DocuMind's retrieval endpoint: no LLM call, so it costs no quota."""

    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=10.0)

    async def search(self, query: str, limit: int) -> list[dict[str, Json]]:
        response = await self._client.get("/api/v1/search", params={"q": query, "limit": limit})
        response.raise_for_status()
        results: list[dict[str, Json]] = response.json()["results"]
        return results


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class FixtureData:
    """A recorded scenario (evals/scenarios/*.json): the world frozen at `as_of`,
    answering the same way every run, so investigations can be replayed and scored."""

    def __init__(self, path: Path) -> None:
        self._data: dict[str, Json] = json.loads(path.read_text())
        self._now = _ts(self._data["as_of"]) if "as_of" in self._data else None

    def _within(self, rows: list[dict[str, Json]], minutes: int) -> list[dict[str, Json]]:
        if self._now is None:
            return rows
        since = self._now - timedelta(minutes=minutes)
        return [r for r in rows if _ts(r["time"]) >= since]

    async def telemetry(self, service: str, window_minutes: int) -> list[dict[str, Json]]:
        return self._within(self._data["telemetry"].get(service, []), window_minutes)

    async def forecasts(self, service: str) -> list[dict[str, Json]]:
        return [f for f in self._data["forecasts"] if f["service_name"] == service]

    async def events(self, service: str | None, window_minutes: int) -> list[dict[str, Json]]:
        events = [
            e for e in self._data["events"] if service is None or e["target_service"] == service
        ]
        return self._within(events, window_minutes)

    async def search(self, query: str, limit: int) -> list[dict[str, Json]]:
        """Crude keyword overlap: stands in for DocuMind so evals need no database."""
        runbooks: list[dict[str, Json]] = self._data.get("runbooks", [])
        words = {w.strip(".,:?").lower() for w in query.split() if len(w) > 3}
        scored = [(sum(w in r["excerpt"].lower() for w in words), r) for r in runbooks]
        return [r for score, r in sorted(scored, key=lambda s: -s[0]) if score][:limit]
