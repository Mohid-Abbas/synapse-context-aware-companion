"""Custom A* over a NetworkX graph with geographic node coordinates.

Heuristic : great-circle (haversine) distance from a node to the goal.
Edge cost : 'length' attribute in metres (as provided by OSMnx).
"""
from __future__ import annotations

import heapq
import math
from typing import Hashable, Iterable, Optional

import networkx as nx


def haversine_m(lat1: float, lon1: float,
                lat2: float, lon2: float) -> float:
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * R * math.asin(math.sqrt(a))


def node_latlon(graph: nx.Graph, node: Hashable) -> tuple[float, float]:
    """OSMnx node convention: y = lat, x = lon."""
    d = graph.nodes[node]
    return float(d["y"]), float(d["x"])


def _edge_length(graph: nx.Graph, u: Hashable, v: Hashable) -> float:
    data = graph.get_edge_data(u, v)
    if data is None:
        return math.inf
    # MultiDiGraph: data == {key: edge_attrs}; pick the shortest parallel edge.
    if isinstance(data, dict) and data and isinstance(next(iter(data.values())), dict):
        return min(float(e.get("length", math.inf)) for e in data.values())
    return float(data.get("length", math.inf))


def astar(graph: nx.Graph, start: Hashable, goal: Hashable) -> Optional[list]:
    """Returns the list of node IDs from start to goal, or None if unreachable."""
    if start == goal:
        return [start]

    goal_lat, goal_lon = node_latlon(graph, goal)

    counter = 0
    open_heap: list[tuple[float, int, Hashable]] = [(0.0, counter, start)]
    came_from: dict[Hashable, Hashable] = {}
    g_score:   dict[Hashable, float]    = {start: 0.0}
    closed: set = set()

    while open_heap:
        _, _, current = heapq.heappop(open_heap)
        if current in closed:
            continue
        if current == goal:
            return _reconstruct(came_from, current)
        closed.add(current)

        neighbours: Iterable
        neighbours = (graph.successors(current) if graph.is_directed()
                      else graph.neighbors(current))

        for nb in neighbours:
            if nb in closed:
                continue
            tentative = g_score[current] + _edge_length(graph, current, nb)
            if tentative < g_score.get(nb, math.inf):
                came_from[nb] = current
                g_score[nb]   = tentative
                lat_nb, lon_nb = node_latlon(graph, nb)
                h = haversine_m(lat_nb, lon_nb, goal_lat, goal_lon)
                counter += 1
                heapq.heappush(open_heap, (tentative + h, counter, nb))
    return None


def _reconstruct(came_from: dict, current) -> list:
    path = [current]
    while current in came_from:
        current = came_from[current]
        path.append(current)
    return list(reversed(path))
