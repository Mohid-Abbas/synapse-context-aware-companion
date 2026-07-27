"""Drive the navigation pipeline end-to-end.

Loads the cached OSM graph (fetching once on first run), runs custom A*,
prints the turn-by-turn step list, and optionally publishes each step to
the bracelet OLED with a configurable delay between steps.

Examples (use real lat/lon from the campus):

    # Print the route only.
    python -m hub.tools.test_nav --from 33.6500,73.0220 --to 33.6512,73.0245

    # Print and stream to the bracelet at 2-second intervals.
    python -m hub.tools.test_nav --from 33.6500,73.0220 --to 33.6512,73.0245 --emit
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import yaml

from hub.transport import MqttBus
from hub.ui.bracelet_dispatcher import BraceletDispatcher
from hub.nav.osm_graph import load_or_fetch
from hub.nav.navigator import route


async def amain():
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="src", required=True,
                   help="Start as 'lat,lon' (e.g. 33.6500,73.0220)")
    p.add_argument("--to", dest="dst", required=True,
                   help="Destination as 'lat,lon'")
    p.add_argument("--config", default="hub/config.yaml")
    p.add_argument("--emit", action="store_true",
                   help="Publish each nav step to the bracelet via MQTT")
    p.add_argument("--step-delay", type=float, default=2.0,
                   help="Seconds between emitted nav steps")
    args = p.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    src_lat, src_lon = map(float, args.src.split(","))
    dst_lat, dst_lon = map(float, args.dst.split(","))

    graph = load_or_fetch(cfg["nav"])
    steps = route(graph, src_lat, src_lon, dst_lat, dst_lon)

    if not steps:
        print("No route found.")
        return
    print(f"Computed {len(steps)} nav step(s):")
    for i, s in enumerate(steps):
        print(f"  [{i:2d}] {s.arrow:<6}  {s.distance_m:4d} m   {s.instruction}")

    if not args.emit:
        return

    bus = MqttBus(cfg["mqtt"]["host"], cfg["mqtt"]["port"])
    async with bus.session() as b:
        d = BraceletDispatcher(b)
        await d.set_page("nav")
        for s in steps:
            await d.show_nav(s.arrow, s.distance_m, s.instruction[:38])
            await asyncio.sleep(args.step_delay)
        await asyncio.sleep(0.5)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(amain())
