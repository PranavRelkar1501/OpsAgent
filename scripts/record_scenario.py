"""Record a live AegisScale run, raw, for make_scenarios.py to cut up.

    AEGIS_API_KEY=... python scripts/record_scenario.py --url http://127.0.0.1:8000 \
        --out evals/raw/aegis-run-YYYY-MM-DD.json

Run it 7-14 minutes after AegisScale's streamer starts: the last 15 minutes of
telemetry then hold the whole anomaly schedule. Data is stored exactly as the
API returns it, so a replayed investigation sees what a live one would.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from opsagent.tools.server import SERVICES
from opsagent.tools.sources import LiveAegis


async def record(url: str, key: str) -> dict[str, object]:
    aegis = LiveAegis(url, key)
    return {
        "telemetry": {s: await aegis.telemetry(s, 15) for s in SERVICES},
        "forecasts": [f for s in SERVICES for f in await aegis.forecasts(s)],
        "events": await aegis.events(None, 60),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = asyncio.run(record(args.url, os.environ["AEGIS_API_KEY"]))
    args.out.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
