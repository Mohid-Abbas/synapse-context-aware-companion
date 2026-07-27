"""OSMnx campus walking-graph loader with disk caching.

First call fetches from OpenStreetMap (needs internet); subsequent calls
read the cached GraphML file. The cache lives at the path given in
config.yaml under `nav.cache_path`.

Two ways to specify the area to fetch:
  - Point-based (preferred):  nav.center: [lat, lon] + nav.radius_m: 3000
                              Uses ox.graph_from_point - works for ANY
                              coordinate; doesn't need a Nominatim polygon.
  - Place-based (fallback):   nav.place: "Some Place Name"
                              Uses ox.graph_from_place - only works when
                              Nominatim returns a (Multi)Polygon for the
                              place name. Many campus names resolve to a
                              point and fail here.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import networkx as nx

log = logging.getLogger(__name__)


def load_or_fetch(cfg_or_place, cache_path: Optional[str] = None) -> nx.MultiDiGraph:
    """Load the cached walking graph; fetch from OSM if absent.

    Call styles:
      load_or_fetch(cfg_nav)               # cfg_nav = config['nav'] dict
      load_or_fetch(place_name, cache_path) # legacy positional
    """
    import osmnx as ox

    if isinstance(cfg_or_place, dict):
        cfg = cfg_or_place
        cache  = Path(cfg["cache_path"])
        center = cfg.get("center")
        radius = cfg.get("radius_m")
        place  = cfg.get("place")
    else:
        if cache_path is None:
            raise ValueError("legacy call needs cache_path")
        cache  = Path(cache_path)
        center = None
        radius = None
        place  = cfg_or_place

    if cache.exists():
        log.info("Loading cached OSM graph from %s", cache)
        return ox.load_graphml(cache)

    if center and radius:
        lat, lon = float(center[0]), float(center[1])
        log.info("Fetching OSM walking graph around (%.6f, %.6f), r=%d m",
                 lat, lon, int(radius))
        graph = ox.graph_from_point((lat, lon),
                                    dist=int(radius),
                                    network_type="walk")
    elif place:
        log.info("Fetching OSM walking graph for place: %s", place)
        try:
            graph = ox.graph_from_place(place, network_type="walk")
        except Exception as e:
            raise RuntimeError(
                f"OSMnx couldn't resolve {place!r} to a polygon. Switch to "
                f"point-based fetching by setting nav.center and "
                f"nav.radius_m in config.yaml. ({e})"
            ) from e
    else:
        raise ValueError(
            "nav config needs either 'center'+'radius_m' or 'place'")

    cache.parent.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(graph, cache)
    log.info("Cached OSM graph -> %s  (%d nodes, %d edges)",
             cache, graph.number_of_nodes(), graph.number_of_edges())
    return graph


def nearest_node(graph: nx.MultiDiGraph, lat: float, lon: float):
    """Return the OSM node ID nearest to (lat, lon)."""
    import osmnx as ox
    return ox.nearest_nodes(graph, X=lon, Y=lat)
