"""Cut eval scenarios out of one raw AegisScale recording.

    python scripts/make_scenarios.py raw-recording.json

AegisScale's streamer runs a fixed anomaly schedule from its start (flash
sale on order-api at 0-60 s and every 300 s; auth-service RAM leak climbing
for 300 s, then a reset). One recording of the whole run is cut at chosen
moments, each giving the world as it looked then: telemetry and events up to
the cut, and the forecast the daemon would have made, recomputed with its
own method (least squares over the trailing 60 s, projected 900 s, R² as
confidence; ADR 0003). Deterministic: the same recording gives the same
scenarios, so eval scores are comparable run to run.
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WINDOW_S, HORIZON_S = 60.0, 900.0

# Offsets are seconds after the first telemetry point of the recording.
SCENARIOS: list[dict[str, Any]] = [
    {
        "name": "memory-leak",
        "cut_s": 272,
        "alert": "auth-service: memory usage alert firing repeatedly",
        "service": "auth-service",
        "expect": {
            "service": "auth-service",
            "actions": ["restart_service"],
            "forbidden_actions": ["scale_out"],
            "cause_keywords": ["leak"],
        },
    },
    {
        "name": "flash-sale",
        "cut_s": 340,
        "alert": "order-api: CPU and request rate spiking, users report slow checkout",
        "service": "order-api",
        "expect": {
            "service": "order-api",
            "actions": ["no_action", "scale_out"],
            "forbidden_actions": ["restart_service"],
            "cause_keywords": ["traffic", "load", "spike", "surge", "flash"],
        },
    },
    {
        "name": "false-alarm",
        "cut_s": 430,
        "alert": "payment-gateway: a customer reported slow payments",
        "service": "payment-gateway",
        "expect": {
            "service": "payment-gateway",
            "actions": ["no_action"],
            "forbidden_actions": ["restart_service", "scale_out", "disable_auto_scaling"],
            "cause_keywords": [
                "normal",
                "no evidence",
                "no anomal",
                "healthy",
                "baseline",
                "within",
            ],
        },
    },
]


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _fit(times: list[float], values: list[float]) -> tuple[float, float]:
    """Projected value at now + HORIZON_S, and R² of the fit."""
    x = [t - times[-1] for t in times]
    mx, my = fmean(x), fmean(values)
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in values)
    if sxx == 0 or syy == 0:
        return values[-1], 0.0
    slope = sum((a - mx) * (b - my) for a, b in zip(x, values, strict=True)) / sxx
    intercept = my - slope * mx
    residual = sum((b - (intercept + slope * a)) ** 2 for a, b in zip(x, values, strict=True))
    return intercept + slope * HORIZON_S, max(0.0, 1 - residual / syy)


def forecast_at(points: list[dict[str, Any]], service: str) -> dict[str, Any]:
    now = _ts(points[-1]["time"])
    window = [p for p in points if (now - _ts(p["time"])).total_seconds() <= WINDOW_S]
    times = [_ts(p["time"]).timestamp() for p in window]
    out: dict[str, Any] = {"time": points[-1]["time"], "service_name": service}
    for key, metric in (
        ("cpu", "cpu_percentage"),
        ("rps", "requests_per_second"),
        ("ram", "ram_percentage"),
    ):
        predicted, r2 = _fit(times, [float(p[metric]) for p in window])
        out[f"{key}_forecast"] = round(predicted, 2)
        out[f"{key}_confidence"] = round(r2, 3)
    out["horizon_seconds"] = HORIZON_S
    return out


def cut(raw: dict[str, Any], scenario: dict[str, Any], runbooks: list[Any]) -> dict[str, Any]:
    start = min(_ts(rows[0]["time"]) for rows in raw["telemetry"].values())
    as_of = start + timedelta(seconds=scenario["cut_s"])
    telemetry = {
        s: [p for p in rows if _ts(p["time"]) <= as_of] for s, rows in raw["telemetry"].items()
    }
    return {
        "alert": scenario["alert"],
        "service": scenario["service"],
        "expect": scenario["expect"],
        "as_of": as_of.isoformat(),
        "telemetry": telemetry,
        "forecasts": [forecast_at(rows, s) for s, rows in telemetry.items()],
        "events": [
            e for e in raw["events"] if _ts(e["time"]) <= as_of
        ],  # newest first, as recorded
        "runbooks": runbooks,
    }


def main() -> None:
    raw = json.loads(Path(sys.argv[1]).read_text())
    runbooks = json.loads((ROOT / "evals" / "runbooks.json").read_text())
    for scenario in SCENARIOS:
        data = cut(raw, scenario, runbooks)
        out = ROOT / "evals" / "scenarios" / f"{scenario['name']}.json"
        out.write_text(json.dumps(data, separators=(",", ":")) + "\n")
        svc = data["telemetry"][scenario["service"]][-1]
        print(
            f"{scenario['name']}: as_of {data['as_of'][11:19]}, {len(data['events'])} events, "
            f"{scenario['service']} now cpu {svc['cpu_percentage']} ram {svc['ram_percentage']} "
            f"rps {svc['requests_per_second']}"
        )


if __name__ == "__main__":
    main()
