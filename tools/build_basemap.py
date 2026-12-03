#!/usr/bin/env python3
"""Build app/data/basemap.json, the coastline the hurricane model-track map draws.

Source: Natural Earth (https://www.naturalearthdata.com), 1:50m physical and
cultural vectors, PUBLIC DOMAIN (no attribution required; credited anyway):
  * ne_50m_land.geojson              (physical / Land)
  * ne_50m_admin1_lines.geojson      (cultural / Admin 1 - States, Provinces; lines)
Downloaded from https://github.com/nvkelso/natural-earth-vector (geojson/
directory), which mirrors naturalearthdata.com's 1:50m releases.

The app NEVER reads the raw geojson at runtime -- this script is the only
thing that touches it, and its output (app/data/basemap.json, committed) is
what ships. Regenerate with:

    python tools/build_basemap.py PATH/TO/ne_50m_land.geojson PATH/TO/ne_50m_admin1_lines.geojson [out.json]

What it keeps
  * land for lon -180..-5 / lat -5..65 (the Atlantic, Gulf, Caribbean and the
    eastern/central Pacific) PLUS lon 160..180 (the dateline side, for central
    Pacific storms that cross 180). Polygons are clipped to those windows
    (Sutherland-Hodgman), simplified (Douglas-Peucker, 0.03 deg) and dropped if
    smaller than ~100 km2.
  * admin-1 (state / province) lines for the United States, Mexico and Canada
    only, clipped and simplified the same way.

File format (all integers are hundredths of a degree, so 2-decimal precision):
  {"v": 1, "land": [ [ring, ring, ...], ... ], "borders": [line, ...]}
  A ring or line is a flat delta-encoded list [x0, y0, dx1, dy1, dx2, dy2, ...]
  (first pair absolute). The first ring of a land polygon is its outline, the
  rest are holes. The loader (app/services/model_map.py) decodes once.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

SIMPLIFY_DEG = 0.03
MIN_AREA_DEG2 = 0.008          # ~100 km2 at these latitudes
WINDOWS = [                    # (lon_min, lat_min, lon_max, lat_max)
    (-180.0, -5.0, -5.0, 65.0),
    (160.0, -5.0, 180.0, 65.0),
]
KEEP_ADM0 = {"USA", "MEX", "CAN"}


def _clip_edge(pts, inside, intersect):
    out = []
    if not pts:
        return out
    prev = pts[-1]
    for cur in pts:
        if inside(cur):
            if not inside(prev):
                out.append(intersect(prev, cur))
            out.append(cur)
        elif inside(prev):
            out.append(intersect(prev, cur))
        prev = cur
    return out


def clip_ring(ring, win):
    """Sutherland-Hodgman against an axis-aligned rectangle."""
    x0, y0, x1, y1 = win

    def ix(edge_x):
        return lambda a, b: (edge_x, a[1] + (b[1] - a[1]) * (edge_x - a[0]) / (b[0] - a[0]))

    def iy(edge_y):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (edge_y - a[1]) / (b[1] - a[1]), edge_y)

    pts = [tuple(p[:2]) for p in ring]
    for inside, inter in (
        (lambda p: p[0] >= x0, ix(x0)), (lambda p: p[0] <= x1, ix(x1)),
        (lambda p: p[1] >= y0, iy(y0)), (lambda p: p[1] <= y1, iy(y1)),
    ):
        pts = _clip_edge(pts, inside, inter)
        if not pts:
            return []
    return pts


def clip_line(line, win):
    """Split a polyline into the runs of vertices inside the window."""
    x0, y0, x1, y1 = win
    runs, cur = [], []
    for p in line:
        x, y = p[0], p[1]
        if x0 <= x <= x1 and y0 <= y <= y1:
            cur.append((x, y))
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return [r for r in runs if len(r) >= 2]


def dp(points, eps):
    """Iterative Douglas-Peucker."""
    n = len(points)
    if n < 3:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = points[a], points[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = points[i]
            if norm == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * (px - ax) - dx * (py - ay)) / norm
            if d > best:
                best, idx = d, i
        if best > eps and idx > 0:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(points, keep) if k]


def area(ring):
    s = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def encode(points):
    """Hundredths of a degree, delta-encoded, flat."""
    out, px, py = [], 0, 0
    for i, (x, y) in enumerate(points):
        xi, yi = round(x * 100), round(y * 100)
        if i == 0:
            out += [xi, yi]
        else:
            out += [xi - px, yi - py]
        px, py = xi, yi
    return out


def _dedupe(points):
    out = []
    for x, y in points:
        q = (round(x * 100), round(y * 100))
        if not out or q != out[-1]:
            out.append(q)
    return [(x / 100, y / 100) for x, y in out]


def polygons(geom):
    if geom["type"] == "Polygon":
        yield geom["coordinates"]
    elif geom["type"] == "MultiPolygon":
        yield from geom["coordinates"]


def lines(geom):
    if geom["type"] == "LineString":
        yield geom["coordinates"]
    elif geom["type"] == "MultiLineString":
        yield from geom["coordinates"]


def build(land_path: Path, admin1_path: Path) -> dict:
    land_json = json.loads(land_path.read_text(encoding="utf-8"))
    adm_json = json.loads(admin1_path.read_text(encoding="utf-8"))
    land = []
    for feat in land_json["features"]:
        for poly in polygons(feat["geometry"]):
            for win in WINDOWS:
                rings = []
                for i, ring in enumerate(poly):
                    clipped = clip_ring(ring, win)
                    if len(clipped) < 3:
                        if i == 0:
                            break
                        continue
                    simp = _dedupe(dp(clipped + [clipped[0]], SIMPLIFY_DEG)[:-1])
                    if len(simp) < 3 or area(simp) < MIN_AREA_DEG2:
                        if i == 0:
                            break
                        continue
                    rings.append(simp)
                if rings:
                    land.append([encode(r) for r in rings])
    borders = []
    for feat in adm_json["features"]:
        if (feat["properties"].get("ADM0_A3") or "") not in KEEP_ADM0:
            continue
        for line in lines(feat["geometry"]):
            for win in WINDOWS:
                for run in clip_line(line, win):
                    simp = _dedupe(dp(run, SIMPLIFY_DEG))
                    if len(simp) >= 2:
                        borders.append(encode(simp))
    return {"v": 1, "land": land, "borders": borders}


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    default_out = Path(__file__).resolve().parent.parent / "app" / "data" / "basemap.json"
    out = Path(argv[3]) if len(argv) > 3 else default_out
    data = build(Path(argv[1]), Path(argv[2]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size} bytes, {len(data['land'])} land polygons, "
          f"{len(data['borders'])} border lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
