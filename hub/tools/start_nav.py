"""Live navigation driver - follows the Locket's actual GPS in real time.

Flow:
  1. Resolve destination (lat,lon string OR a place name via OSMnx geocoder).
  2. Wait for the Locket to publish its first valid GPS fix.
  3. Load the cached campus walking graph (or fetch from OSM on first run).
  4. Run custom A* from current position to destination.
  5. Send the first turn-by-turn step to the bracelet OLED + start vibration.
  6. Stream each subsequent GPS update:
       - advance to the next nav step once the wearer reaches the waypoint
       - keep the OLED's "distance" field live (current GPS -> next waypoint)
       - on arrival (< ARRIVE_RADIUS m from destination), buzz + exit.

Usage:
    python -m hub.tools.start_nav --to "Library"
    python -m hub.tools.start_nav --to "33.6502,73.0245"
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import yaml

from hub.transport import MqttBus, protocol as P
from hub.ui.bracelet_dispatcher import BraceletDispatcher
from hub.nav.osm_graph import load_or_fetch
from hub.nav.navigator import route
from hub.nav.astar import haversine_m


ARRIVE_RADIUS_M   = 10      # within this many metres of destination -> arrived
WAYPOINT_RADIUS_M = 8       # advance to next step once we're this close
GPS_FIX_TIMEOUT_S = 90      # max wait for first fix before giving up


def parse_destination(arg: str, place_context: str):
    """Resolve --to argument to (lat, lon). Accepts 'lat,lon' or a place name."""
    if "," in arg:
        try:
            lat_str, lon_str = arg.split(",", 1)
            return float(lat_str.strip()), float(lon_str.strip())
        except ValueError:
            pass
    # Fall through: try OSMnx geocode with campus context.
    print(f"Geocoding {arg!r} ...")
    import osmnx as ox
    try:
        lat, lon = ox.geocode(f"{arg}, {place_context}")
        return float(lat), float(lon)
    except Exception as e:
        print(f"Geocode failed: {e}")
        return None


async def wait_for_fix(bus: MqttBus, timeout_s: float):
    """Block until the Locket publishes its first fix-true GPS message."""
    print(f"Waiting up to {timeout_s:.0f}s for first GPS fix ...")
    deadline = asyncio.get_event_loop().time() + timeout_s

    async def _consume():
        async for topic, payload in bus.messages():
            if topic == P.T_LOCKET_GPS and isinstance(payload, dict) and payload.get("fix"):
                return payload
        return None

    try:
        remaining = max(0.5, deadline - asyncio.get_event_loop().time())
        return await asyncio.wait_for(_consume(), timeout=remaining)
    except asyncio.TimeoutError:
        return None


async def amain():
    p = argparse.ArgumentParser(description="Live navigation driver")
    p.add_argument("--to", required=True,
                   help="Destination: 'lat,lon' or a place name to geocode")
    p.add_argument("--config", default="hub/config.yaml")
    args = p.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    dest_coords = parse_destination(args.to, cfg["nav"]["place"])
    if dest_coords is None:
        print(f"Could not resolve destination {args.to!r}")
        return
    dest_lat, dest_lon = dest_coords
    print(f"Destination: {dest_lat:.6f}, {dest_lon:.6f}")

    bus = MqttBus(host=cfg["mqtt"]["host"], port=cfg["mqtt"]["port"],
                  identifier="synapse-navigator")
    async with bus.session() as b:
        await b.subscribe(P.T_LOCKET_GPS)
        d = BraceletDispatcher(b)

        fix = await wait_for_fix(b, GPS_FIX_TIMEOUT_S)
        if fix is None:
            print("Timed out waiting for GPS fix. Try outdoors with sky view.")
            await d.show_nav("uturn", 0, "No GPS fix")
            return
        start_lat = float(fix["lat"])
        start_lon = float(fix["lon"])
        print(f"Start fix: {start_lat:.6f}, {start_lon:.6f}  "
              f"(sats={fix.get('sats')}, hdop={fix.get('hdop')})")

        # Load the cached OSM graph; fetch from network the first time.
        graph = load_or_fetch(cfg["nav"])
        steps = route(graph, start_lat, start_lon, dest_lat, dest_lon)
        if not steps:
            print("No A* path found between start and destination.")
            await d.show_nav("uturn", 0, "No route")
            return

        print(f"Computed {len(steps)} step(s):")
        for i, s in enumerate(steps):
            print(f"  [{i:2d}] {s.arrow:<6} {s.distance_m:>4} m  {s.instruction}")

        # Begin nav: show first step + initial buzz so the wearer knows it's live.
        cur = 0
        step = steps[cur]
        await d.set_page("nav")
        await d.show_nav(step.arrow, step.distance_m, step.instruction[:38])
        await d.vibrate("double", 250)

        print("\nFollowing live GPS. Walk toward the destination.\n")

        async for topic, payload in b.messages():
            if topic != P.T_LOCKET_GPS or not isinstance(payload, dict):
                continue
            if not payload.get("fix"):
                continue
            lat = float(payload["lat"])
            lon = float(payload["lon"])

            dist_to_dest = haversine_m(lat, lon, dest_lat, dest_lon)
            if dist_to_dest < ARRIVE_RADIUS_M:
                await d.show_nav("up", 0, "Arrived!")
                await d.vibrate("triple", 400)
                print(f"ARRIVED  ({dist_to_dest:.1f} m from destination)")
                break

            step = steps[cur]
            dist_to_wp = haversine_m(lat, lon, step.lat, step.lon)

            if dist_to_wp < WAYPOINT_RADIUS_M and cur < len(steps) - 1:
                cur += 1
                step = steps[cur]
                print(f"-> step {cur}: {step.arrow} {step.distance_m} m  "
                      f"{step.instruction}")
                await d.show_nav(step.arrow, step.distance_m,
                                 step.instruction[:38])
                await d.vibrate("single", 200)
            else:
                # Live distance to the upcoming maneuver.
                await d.show_nav(step.arrow, int(dist_to_wp),
                                 step.instruction[:38])

        await asyncio.sleep(0.5)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        print("\nNavigation stopped.")
