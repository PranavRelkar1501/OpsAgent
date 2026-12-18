"""The aegis-ops MCP server, spoken to through a real MCP client (in-process)."""

import json
from pathlib import Path

import pytest

from opsagent.adapters.mcp_toolbox import connect
from opsagent.tools.server import build_server
from opsagent.tools.sources import FixtureData
from opsagent.tools.summarize import compact_events, summarize_telemetry


def _points(n: int, ram_start: float, ram_step: float) -> list[dict[str, object]]:
    return [
        {
            "time": f"2026-12-18T10:{i // 60:02d}:{i % 60:02d}+00:00",
            "service_name": "auth-service",
            "cpu_percentage": 30.0,
            "ram_percentage": ram_start + ram_step * i,
            "requests_per_second": 200.0,
            "current_replicas": 2,
        }
        for i in range(n)
    ]


@pytest.fixture
def fixture_path(tmp_path: Path) -> Path:
    data = {
        "telemetry": {"auth-service": _points(180, 40.0, 0.2)},
        "forecasts": [
            {"service_name": "auth-service", "ram_forecast": 97.0, "ram_confidence": 0.98}
        ],
        "events": [
            {
                "time": "2026-12-18T10:02:00+00:00",
                "target_service": "auth-service",
                "scaling_action": "ALERT_MEMORY_PRESSURE",
                "system_status": "ANOMALY_LOGGED",
                "replicas_before": 2,
                "replicas_after": 2,
                "event_id": "x",
            }
        ],
        "runbooks": [
            {
                "title": "Scaling policy",
                "heading": "Decision",
                "excerpt": "Memory leak: restart the service.",
            }
        ],
    }
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(data))
    return path


def test_summary_reports_shape_not_rows() -> None:
    summary = summarize_telemetry(_points(180, 40.0, 0.2))
    ram = summary["ram_percentage"]
    assert (ram["min"], ram["max"]) == (40.0, 75.8)
    assert ram["trend_per_minute"] == pytest.approx(12.0)  # 0.2 per second
    assert summary["cpu_percentage"]["trend_per_minute"] == 0.0
    assert len(summary["per_minute"]) == 3
    assert summary["replicas_now"] == 2
    assert summarize_telemetry([]) == {"points": 0, "note": "no telemetry in this window"}


def test_events_are_compacted_with_counts() -> None:
    events = [
        {"scaling_action": "SCALE_OUT", "system_status": "EXECUTED_SUCCESSFULLY", "extra": 1}
    ] * 3
    compact = compact_events(events, limit=2)
    assert compact["total"] == 3
    assert compact["by_kind"] == {"SCALE_OUT/EXECUTED_SUCCESSFULLY": 3}
    assert len(compact["newest"]) == 2
    assert "extra" not in compact["newest"][0]


async def test_server_tools_over_mcp(fixture_path: Path) -> None:
    data = FixtureData(fixture_path)
    async with connect(build_server(data, data)) as box:
        tools = {t.name: t for t in await box.list_tools()}
        assert set(tools) == {
            "list_services",
            "service_health",
            "forecast",
            "scaling_events",
            "search_runbooks",
        }
        assert all(t.read_only for t in tools.values())
        # The service argument is an enum in the schema the model sees.
        assert "order-api" in json.dumps(tools["service_health"].schema)

        ok, content = await box.call("service_health", {"service": "auth-service"})
        assert ok
        assert json.loads(content)["ram_percentage"]["max"] == 75.8

        ok, content = await box.call("scaling_events", {"service": "auth-service"})
        assert json.loads(content)["by_kind"] == {"ALERT_MEMORY_PRESSURE/ANOMALY_LOGGED": 1}

        ok, content = await box.call("search_runbooks", {"query": "memory leak restart"})
        assert "restart the service" in content


async def test_bad_arguments_come_back_as_tool_errors(fixture_path: Path) -> None:
    data = FixtureData(fixture_path)
    async with connect(build_server(data, data)) as box:
        ok, content = await box.call("service_health", {"service": "mainframe"})
        assert not ok
        assert "mainframe" in content or "validation" in content.lower()


async def test_runbook_search_unconfigured_is_a_clear_error(fixture_path: Path) -> None:
    async with connect(build_server(FixtureData(fixture_path), None)) as box:
        ok, content = await box.call("search_runbooks", {"query": "memory leak"})
        assert not ok
        assert "not configured" in content
