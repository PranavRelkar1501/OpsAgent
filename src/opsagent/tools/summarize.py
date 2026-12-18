"""Turn raw telemetry into something a model can read cheaply and correctly.

AegisScale emits one point per service per second: 15 minutes is 900 rows,
roughly 60k tokens of JSON. The model needs the shape (levels, extremes,
trend), not the rows, so the tool summarises server-side: ~40 lines instead.
Doing the arithmetic here also means the model never has to add up numbers,
which LLMs do unreliably.
"""

from collections import defaultdict
from datetime import datetime
from statistics import fmean
from typing import Any

METRICS = ("cpu_percentage", "ram_percentage", "requests_per_second")


def _slope_per_minute(times: list[float], values: list[float]) -> float:
    """Least-squares slope, in units per minute."""
    if len(values) < 2:
        return 0.0
    mean_t, mean_v = fmean(times), fmean(values)
    var = sum((t - mean_t) ** 2 for t in times)
    if var == 0:
        return 0.0
    cov = sum((t - mean_t) * (v - mean_v) for t, v in zip(times, values, strict=True))
    return cov / var * 60


def summarize_telemetry(points: list[dict[str, Any]], per_minute: int = 15) -> dict[str, Any]:
    """Summary of one service's telemetry points (any order)."""
    if not points:
        return {"points": 0, "note": "no telemetry in this window"}
    rows = sorted(points, key=lambda p: p["time"])
    times = [
        datetime.fromisoformat(str(p["time"]).replace("Z", "+00:00")).timestamp() for p in rows
    ]
    summary: dict[str, Any] = {
        "points": len(rows),
        "from": rows[0]["time"],
        "to": rows[-1]["time"],
    }
    for metric in METRICS:
        values = [float(p[metric]) for p in rows]
        summary[metric] = {
            "last": round(values[-1], 1),
            "min": round(min(values), 1),
            "avg": round(fmean(values), 1),
            "max": round(max(values), 1),
            "trend_per_minute": round(_slope_per_minute(times, values), 2),
        }
    replicas = [p.get("current_replicas") for p in rows if p.get("current_replicas") is not None]
    if replicas:
        summary["replicas_now"] = replicas[-1]

    # Per-minute averages of the most recent minutes: the shape over time.
    buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for t, p in zip(times, rows, strict=True):
        buckets[int(t // 60)].append(p)
    recent = sorted(buckets)[-per_minute:]
    summary["per_minute"] = [
        {
            "minute": datetime.fromtimestamp(m * 60).strftime("%H:%M"),
            **{
                metric.split("_")[0]: round(fmean(float(p[metric]) for p in buckets[m]), 1)
                for metric in METRICS
            },
        }
        for m in recent
    ]
    return summary


EVENT_FIELDS = (
    "time",
    "target_service",
    "scaling_action",
    "system_status",
    "replicas_before",
    "replicas_after",
    "predicted_breach_time",
    "metric_context",
)


def compact_events(events: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    """Newest events first, only the fields that matter, plus counts by kind."""
    counts: dict[str, int] = defaultdict(int)
    for event in events:
        counts[f"{event.get('scaling_action')}/{event.get('system_status')}"] += 1
    return {
        "total": len(events),
        "by_kind": dict(counts),
        "newest": [{k: e.get(k) for k in EVENT_FIELDS} for e in events[:limit]],
    }
