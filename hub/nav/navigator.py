"""Turn-by-turn navigator built on astar + osm_graph.

Given start (lat, lon) and destination (lat, lon), computes an A* path on
the cached campus graph and converts each triplet of consecutive nodes
into a NavStep with an arrow (up/left/right/uturn), distance, and short
English instruction. The hub feeds these to the bracelet's OLED.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import List

import networkx as nx

from .astar import astar, haversine_m, node_latlon
from .osm_graph import nearest_node

log = logging.getLogger(__name__)


@dataclass
class NavStep:
    arrow: str              # up | left | right | uturn
    distance_m: int         # metres from previous point to this maneuver
    instruction: str
    lat: float
    lon: float


def bearing_deg(lat1: float, lon1: float,
                lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = (math.cos(p1) * math.sin(p2)
         - math.sin(p1) * math.cos(p2) * math.cos(dl))
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def _classify_turn(delta_deg: float) -> tuple[str, str]:
    # delta in (-180, 180]
    if abs(delta_deg) < 25:
        return "up", "Continue straight"
    if 25 <= delta_deg < 150:
        return "right", "Turn right"
    if -150 < delta_deg <= -25:
        return "left", "Turn left"
    return "uturn", "Make a U-turn"


def route(graph: nx.MultiDiGraph,
          start_lat: float, start_lon: float,
          dest_lat: float, dest_lon: float) -> List[NavStep]:
    """Compute a turn-by-turn route from start to destination."""
    s = nearest_node(graph, start_lat, start_lon)
    g = nearest_node(graph, dest_lat,  dest_lon)
    path = astar(graph, s, g)
    if not path:
        log.warning("No A* path from node %s to %s", s, g)
        return []

    coords = [node_latlon(graph, n) for n in path]
    steps: List[NavStep] = []

    for i in range(1, len(coords) - 1):
        a, b, c = coords[i - 1], coords[i], coords[i + 1]
        seg_m = int(haversine_m(*a, *b))
        b_in  = bearing_deg(*a, *b)
        b_out = bearing_deg(*b, *c)
        delta = ((b_out - b_in + 540.0) % 360.0) - 180.0
        arrow, instr = _classify_turn(delta)
        steps.append(NavStep(arrow=arrow, distance_m=seg_m,
                             instruction=instr, lat=b[0], lon=b[1]))

    # Final hop to destination.
    last_d = int(haversine_m(*coords[-2], *coords[-1])) if len(coords) >= 2 else 0
    steps.append(NavStep(arrow="up", distance_m=last_d,
                         instruction="Arrive at destination",
                         lat=coords[-1][0], lon=coords[-1][1]))
    return steps
