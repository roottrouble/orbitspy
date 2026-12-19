"""World map land polygons: downloaded from Natural Earth and cached locally."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from . import __version__
from ._fallback_land import polygons as fallback_polygons
from .config import Paths, atomic_write
from .fetch import ssl_context

LAND_URLS = [
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_land.geojson",
    "https://cdn.jsdelivr.net/gh/nvkelso/natural-earth-vector@master/geojson/ne_110m_land.geojson",
]
MAX_AGE_DAYS = 180


def geojson_to_polygons(data: Dict[str, Any]) -> List[List[List[List[float]]]]:
    """Convert (Multi)Polygon GeoJSON into ``[[ring, ring, ...], ...]`` with 2-decimal coordinates."""
    out: List[List[List[List[float]]]] = []

    def add_poly(coords):
        rings = []
        for r in coords:
            ring = [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in r]
            if len(ring) >= 4:
                rings.append(ring)
        if rings:
            out.append(rings)

    def walk(geom):
        if not geom:
            return
        t = geom.get("type")
        if t == "Polygon":
            add_poly(geom["coordinates"])
        elif t == "MultiPolygon":
            for c in geom["coordinates"]:
                add_poly(c)
        elif t == "GeometryCollection":
            for g in geom.get("geometries", []):
                walk(g)

    t = data.get("type")
    if t == "FeatureCollection":
        for f in data.get("features", []):
            walk(f.get("geometry"))
    elif t == "Feature":
        walk(data.get("geometry"))
    else:
        walk(data)
    return out


def load_land(paths: Paths) -> Dict[str, Any]:
    try:
        d = json.loads(paths.land_file.read_text(encoding="utf-8"))
        if d.get("polys"):
            return d
    except (OSError, ValueError):
        pass
    return {"source": "built-in (coarse)", "fetched": 0, "polys": fallback_polygons()}


def needs_refresh(paths: Paths) -> bool:
    try:
        d = json.loads(paths.land_file.read_text(encoding="utf-8"))
        return time.time() - float(d.get("fetched", 0)) > MAX_AGE_DAYS * 86400
    except (OSError, ValueError):
        return True


def refresh(paths: Paths, urls: Optional[List[str]] = None, timeout: float = 30.0) -> str:
    """Download and cache detailed land data. Returns the URL used; raises on failure."""
    last: Optional[Exception] = None
    ctx = ssl_context()
    for url in urls or LAND_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"OrbitSpy/{__version__}"})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                raw = r.read(20 * 1024 * 1024)
            polys = geojson_to_polygons(json.loads(raw))
            if len(polys) < 5:
                raise ValueError("map data looks incomplete")
            doc = {"source": url, "fetched": time.time(), "polys": polys}
            atomic_write(paths.land_file, json.dumps(doc, separators=(",", ":")).encode("utf-8"))
            return url
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = exc
    raise RuntimeError(f"could not download map data: {last}")
