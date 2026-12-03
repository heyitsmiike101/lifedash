"""The hurricane storm map: a server-rendered inline SVG, no JS, no tiles.

Inputs: the reduced model payload from `nhc_models` (lines of [hour, lat,
lon]) and/or the reduced NHC GIS layers from `nhc_gis` (cone, forecast track,
watches/warnings, wind field, past track), plus the storm's current position
and the viewed location. The map renders when ANY of them exists. Output is a
dict the `wx_storms.html` card renders: the `<svg>`, the legend rows and copy.

Draw order, bottom to top: ocean, graticule, land, borders, cone, wind field,
watches/warnings, past track, [statistical, GEFS, model lines], official
track (the advisory's KMZ track when present, else the a-deck OFCL -- never
both), current position, home.

Drawing rules worth knowing before changing anything:

* Longitudes are UNWRAPPED around the storm's current longitude, so a storm
  that crosses the dateline is one continuous track (172E -> 178W becomes
  172 -> 182), and the basemap (which stops at 180 / starts at -180) is drawn
  shifted by +-360 where needed.
* Projection is equirectangular with x scaled by cos(mid-latitude); the
  viewBox is a fixed 800 units wide, so text and marker sizes mean the same
  thing on every storm. Line WIDTHS are screen pixels (non-scaling-stroke in
  the CSS), so a 375px phone and a 1920px monitor both get hairlines.
* The viewBox frames the cone, the official track, the model lines and the
  storm. The GEFS ensemble and the statistical aids do NOT widen it -- one wild
  member must not shrink everything else to a dot -- they simply clip at the
  frame. The past track counts only for its last PAST_FRAME_HOURS, so a storm
  with a long history can't shrink the forecast; older dots just clip.
* HOME: drawn (as a labelled marker) only when including it keeps the frame at
  or under MAX_HOME_SPAN degrees on both axes; otherwise it is left off the
  map entirely and the legend notes how far away it is. There is no arrow.
* Every layer is its own `<g class="wx-layer-<name>">`. Ensemble and
  statistical are hidden until `wx-show-<name>` flips on the card's own
  `.wx-map`; cone, wind, ww, past and models are shown until `wx-hide-<name>`
  does (app.js, delegated), so each toggle is self-contained and survives an
  htmx out-of-band swap.
* Node count is bounded: land and borders are one `<path>` each, there is one
  `<polyline>` (+ `<title>`) per line, at most ~60 lines.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime
from html import escape
from pathlib import Path

from markupsafe import Markup

from app.services import geo, nhc_gis

log = logging.getLogger("lifedash.weather")

BASEMAP_PATH = Path(__file__).resolve().parent.parent / "data" / "basemap.json"
VIEW_W = 800.0
PAD_DEG = 2.0
MIN_SPAN_DEG = 10.0
MAX_HOME_SPAN = 40.0       # frame may not exceed this (deg) just to fit home
MIN_ASPECT, MAX_ASPECT = 0.55, 1.6      # height / width of the frame
CLIP_MARGIN = 1.0           # basemap is clipped a little beyond the frame
MIN_POINT_GAP = 0.7         # drop vertices closer than this many view units
MIN_POLY_EXTENT = 1.5
OFCL_DOTS = (12, 24, 48, 72, 96, 120)
OFCL_LABELS = (24, 48, 72, 96, 120)
PAST_FRAME_HOURS = 120      # only the last 5 days of best track widen the frame
MAX_PAST_DOTS = 80
GFX_BY_LAYER = {"cone": "cone", "wind": "current_wind", "best": "wind_history"}
WW_LABELS = {
    "hurricane_warning": "Hurricane warning", "hurricane_watch": "Hurricane watch",
    "ts_warning": "Tropical storm warning", "ts_watch": "Tropical storm watch",
}
CAT_LABELS = {
    "td": "Depression", "ts": "Tropical storm", "cat1": "Cat 1", "cat2": "Cat 2",
    "cat3": "Cat 3", "cat4": "Cat 4", "cat5": "Cat 5", "ex": "Other / post-tropical",
}
CATS = nhc_gis.CATS
FC_LABELS = {"d": "Depression", "s": "Tropical storm", "h": "Hurricane (Cat 1-2)",
             "m": "Major hurricane (Cat 3+)", "l": "Remnant low", "x": "Post-tropical"}

_basemap: dict | None = None


def _decode(flat: list[int]) -> list[tuple[float, float]]:
    pts, x, y = [], 0, 0
    for i in range(0, len(flat) - 1, 2):
        x += flat[i]
        y += flat[i + 1]
        pts.append((x / 100.0, y / 100.0))
    return pts


def basemap() -> dict:
    """Decoded land/border geometry, read once (it is static data shipped with
    the app -- not a setting -- so a module-level cache is correct here)."""
    global _basemap
    if _basemap is None:
        raw = json.loads(BASEMAP_PATH.read_text(encoding="utf-8"))
        land = []
        for rings in raw["land"]:
            decoded = [_decode(r) for r in rings]
            xs = [p[0] for p in decoded[0]]
            ys = [p[1] for p in decoded[0]]
            land.append((min(xs), min(ys), max(xs), max(ys), decoded))
        borders = []
        for line in raw["borders"]:
            pts = _decode(line)
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            borders.append((min(xs), min(ys), max(xs), max(ys), pts))
        _basemap = {"land": land, "borders": borders}
    return _basemap


# ------------------------------------------------------------------ geometry


def unwrap(lon: float, ref: float) -> float:
    """`lon` shifted by a multiple of 360 to sit within 180 of `ref`."""
    return ((lon - ref + 180.0) % 360.0) - 180.0 + ref


def signed_lon(lon: float) -> float:
    return ((lon + 180.0) % 360.0) - 180.0


def _clip_ring(ring, x0, y0, x1, y1):
    """Sutherland-Hodgman against a rectangle (degrees)."""
    def edge(pts, inside, cut):
        out = []
        if not pts:
            return out
        prev = pts[-1]
        for cur in pts:
            if inside(cur):
                if not inside(prev):
                    out.append(cut(prev, cur))
                out.append(cur)
            elif inside(prev):
                out.append(cut(prev, cur))
            prev = cur
        return out

    def cx(ex):
        return lambda a, b: (ex, a[1] + (b[1] - a[1]) * (ex - a[0]) / (b[0] - a[0]))

    def cy(ey):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (ey - a[1]) / (b[1] - a[1]), ey)

    pts = ring
    for inside, cut in (
        (lambda p: p[0] >= x0, cx(x0)), (lambda p: p[0] <= x1, cx(x1)),
        (lambda p: p[1] >= y0, cy(y0)), (lambda p: p[1] <= y1, cy(y1)),
    ):
        pts = edge(pts, inside, cut)
        if not pts:
            return []
    return pts


class Frame:
    """Equirectangular projection of a lon/lat window into the fixed viewBox."""

    def __init__(self, lon0: float, lat0: float, lon1: float, lat1: float):
        self.lon0, self.lat0, self.lon1, self.lat1 = lon0, lat0, lon1, lat1
        mid = (lat0 + lat1) / 2.0
        self.cos = max(0.2, math.cos(math.radians(mid)))
        self.scale = VIEW_W / ((lon1 - lon0) * self.cos)
        self.w = VIEW_W
        self.h = (lat1 - lat0) * self.scale

    def xy(self, lon: float, lat: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self.cos * self.scale, (self.lat1 - lat) * self.scale)


def make_frame(pts: list[tuple[float, float]]) -> Frame:
    """pts = [(unwrapped lon, lat)]; pad, enforce minimum span and aspect."""
    lons = [p[0] for p in pts]
    lats = [p[1] for p in pts]
    lon0, lon1 = min(lons) - PAD_DEG, max(lons) + PAD_DEG
    lat0, lat1 = min(lats) - PAD_DEG, max(lats) + PAD_DEG

    def widen(a, b, span):
        mid = (a + b) / 2.0
        return mid - span / 2.0, mid + span / 2.0

    if lon1 - lon0 < MIN_SPAN_DEG:
        lon0, lon1 = widen(lon0, lon1, MIN_SPAN_DEG)
    if lat1 - lat0 < MIN_SPAN_DEG:
        lat0, lat1 = widen(lat0, lat1, MIN_SPAN_DEG)
    for _ in range(2):      # the cos factor moves with the latitude window
        cos = max(0.2, math.cos(math.radians((lat0 + lat1) / 2.0)))
        width_proj = (lon1 - lon0) * cos
        height = lat1 - lat0
        if height / width_proj < MIN_ASPECT:
            lat0, lat1 = widen(lat0, lat1, width_proj * MIN_ASPECT)
        elif height / width_proj > MAX_ASPECT:
            span = height / MAX_ASPECT / cos
            lon0, lon1 = widen(lon0, lon1, span)
    lat0, lat1 = max(lat0, -85.0), min(lat1, 85.0)
    return Frame(lon0, lat0, lon1, lat1)


# -------------------------------------------------------------------- labels


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def cycle_label(cycle: str, weekday: bool = False) -> str:
    """'2026100800' -> '00Z Oct 8' (or '00Z Thu Oct 8'); UTC, as the models are."""
    try:
        dt = datetime.strptime(cycle, "%Y%m%d%H")
    except (TypeError, ValueError):
        return cycle or ""
    day = f"{_DAYS[dt.weekday()]} " if weekday else ""
    return f"{dt.hour:02d}Z {day}{_MONTHS[dt.month - 1]} {dt.day}"


def _deg(v: float, pos: str, neg: str) -> str:
    return f"{abs(int(round(v)))}°{pos if v >= 0 else neg}"


# ----------------------------------------------------------------- svg paths


def _rel_path(rings: list[list[tuple[float, float]]], closed: bool) -> str:
    """Rings of (x, y) view-unit points -> one compact relative-coordinate path."""
    parts = []
    for ring in rings:
        pts = []
        for x, y in ring:
            q = (round(x, 1), round(y, 1))
            if pts and abs(q[0] - pts[-1][0]) + abs(q[1] - pts[-1][1]) < MIN_POINT_GAP:
                continue
            pts.append(q)
        if len(pts) < (3 if closed else 2):
            continue
        if closed:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            if max(xs) - min(xs) < MIN_POLY_EXTENT and max(ys) - min(ys) < MIN_POLY_EXTENT:
                continue
        seg = [f"M{pts[0][0]:g} {pts[0][1]:g}l"]
        px, py = pts[0]
        deltas = []
        for x, y in pts[1:]:
            deltas.append(f"{x - px:.1f} {y - py:.1f}".replace(".0 ", " ").replace(".0", ""))
            px, py = x, y
        seg.append(" ".join(deltas))
        if closed:
            seg.append("z")
        parts.append("".join(seg))
    return "".join(parts)


def _basemap_paths(frame: Frame, ref_lon: float) -> tuple[str, str]:
    bm = basemap()
    x0, x1 = frame.lon0 - CLIP_MARGIN, frame.lon1 + CLIP_MARGIN
    y0, y1 = frame.lat0 - CLIP_MARGIN, frame.lat1 + CLIP_MARGIN
    land_rings, border_lines = [], []
    for shift in (-360.0, 0.0, 360.0):
        for bx0, by0, bx1, by1, rings in bm["land"]:
            if bx1 + shift < x0 or bx0 + shift > x1 or by1 < y0 or by0 > y1:
                continue
            for ring in rings:
                pts = [(lon + shift, lat) for lon, lat in ring]
                clipped = _clip_ring(pts, x0, y0, x1, y1)
                if len(clipped) >= 3:
                    land_rings.append([frame.xy(lon, lat) for lon, lat in clipped])
        for bx0, by0, bx1, by1, pts in bm["borders"]:
            if bx1 + shift < x0 or bx0 + shift > x1 or by1 < y0 or by0 > y1:
                continue
            run = []
            for lon, lat in pts:
                lon += shift
                if x0 <= lon <= x1 and y0 <= lat <= y1:
                    run.append(frame.xy(lon, lat))
                elif run:
                    border_lines.append(run)
                    run = []
            if run:
                border_lines.append(run)
    return _rel_path(land_rings, True), _rel_path(border_lines, False)


def _graticule(frame: Frame) -> tuple[str, list[str]]:
    span = max(frame.lon1 - frame.lon0, frame.lat1 - frame.lat0)
    step = 5 if span <= 40 else 10
    d, labels = [], []
    lat = math.ceil(frame.lat0 / step) * step
    while lat <= frame.lat1:
        _, y = frame.xy(frame.lon0, lat)
        d.append(f"M0 {y:.1f}h{frame.w:g}")
        labels.append(
            f'<text class="wx-grat-lbl" x="4" y="{y - 3:.1f}">{_deg(lat, "N", "S")}</text>')
        lat += step
    lon = math.ceil(frame.lon0 / step) * step
    while lon <= frame.lon1:
        x, _ = frame.xy(lon, frame.lat0)
        d.append(f"M{x:.1f} 0v{frame.h:.1f}")
        labels.append(
            f'<text class="wx-grat-lbl" x="{x + 3:.1f}" y="{frame.h - 5:.1f}">'
            f'{_deg(signed_lon(lon), "E", "W")}</text>')
        lon += step
    return "".join(d), labels


# ---------------------------------------------------------------------- build


def _short_label(label: str) -> str:
    """'Thu 1 PM CDT' -> 'Thu 1PM' (the map has little room)."""
    toks = label.split()
    if len(toks) >= 3 and toks[-1].isalpha() and toks[-1].isupper() and toks[-1] not in ("AM", "PM"):
        toks = toks[:-1]
    return " ".join(toks).replace(" AM", "AM").replace(" PM", "PM")


def _fc_class(ty: str) -> tuple[str, str]:
    """NHC track-point type ('h', 'xd', 'initial'...) -> (letter, css key)."""
    base = ty.lstrip("x")
    letter = base[:1].upper() if base[:1] in ("d", "s", "h", "m", "l") else ""
    return letter, ("x" if ty.startswith("x") else (base[:1] if letter else "o"))


def _best_recent(points: list[dict]) -> list[dict]:
    """The best-track points allowed to widen the frame (last PAST_FRAME_HOURS)."""
    stamps = []
    for p in points:
        try:
            stamps.append(datetime.strptime(p.get("t") or "", "%Y%m%d%H"))
        except ValueError:
            stamps.append(None)
    known = [t for t in stamps if t]
    if not known:
        return points[-20:]
    newest = max(known)
    return [p for p, t in zip(points, stamps)
            if t and (newest - t).total_seconds() <= PAST_FRAME_HOURS * 3600]


def build_map(model_tracks: dict | None, lat: float | None, lon: float | None,
              home: tuple[float, float] | None = None,
              layers: dict | None = None) -> dict | None:
    """The card context for one storm, or None when there is nothing to draw."""
    if lat is None or lon is None:
        return None
    layers = layers if isinstance(layers, dict) else {}
    cone = nhc_gis.clean("cone", layers.get("cone"))
    track = nhc_gis.clean("track", layers.get("track"))
    ww = nhc_gis.clean("ww", layers.get("ww"))
    wind = nhc_gis.clean("wind", layers.get("wind"))
    best = nhc_gis.clean("best", layers.get("best"))
    if not isinstance(model_tracks, dict):
        model_tracks = None
    lines = (model_tracks or {}).get("lines")
    lines = lines if isinstance(lines, list) else []

    ref = float(lon)

    def uw(o: float) -> float:
        return unwrap(o, ref)

    prepared = []
    for ln in lines:
        try:
            if track and ln["group"] == "official":
                continue              # the advisory's own KMZ track replaces the a-deck OFCL
            pts = [(t, uw(o), a) for t, a, o in ln["points"]]
            ln["key"], ln["model"], ln["label"], ln["cycle"]     # noqa: B018 -- must all exist
        except (KeyError, TypeError, ValueError):
            continue                  # a malformed model line costs only itself
        prepared.append((ln, pts))
    if not prepared and not (cone or track or ww or wind or best):
        return None

    frame_pts = [(ref, float(lat))]
    for ln, pts in prepared:
        if ln["group"] in ("official", "model"):
            frame_pts += [(o, a) for _, o, a in pts]
    if cone:
        frame_pts += [(uw(lo), la) for ring in cone["rings"] for lo, la in ring]
    if track:
        frame_pts += [(uw(lo), la) for lo, la in track["line"]]
        frame_pts += [(uw(p["lon"]), p["lat"]) for p in track["points"]]
    if best:
        frame_pts += [(uw(p["lon"]), p["lat"]) for p in _best_recent(best["points"])]

    home_xy = None
    home_note = None
    if home is not None:
        hlon = uw(home[1])
        with_home = frame_pts + [(hlon, home[0])]
        lons = [p[0] for p in with_home]
        lats = [p[1] for p in with_home]
        if max(lons) - min(lons) <= MAX_HOME_SPAN and max(lats) - min(lats) <= MAX_HOME_SPAN:
            frame_pts = with_home
            home_xy = (hlon, home[0])
        else:
            miles = geo.haversine_mi(home[0], home[1], float(lat), float(lon))
            home_note = f"Home is about {int(round(miles)):,} mi away, off this map."

    frame = make_frame(frame_pts)
    land_d, border_d = _basemap_paths(frame, ref)
    grat_d, grat_labels = _graticule(frame)

    def xy(lo: float, la: float) -> tuple[float, float]:
        return frame.xy(uw(lo), la)

    def gis_path(rings, closed: bool) -> str:
        return _rel_path([[xy(lo, la) for lo, la in r] for r in rings], closed)

    def poly(pts):
        return " ".join("%.1f,%.1f" % frame.xy(o, a) for _, o, a in pts)

    def title(ln):
        return escape(f"{ln['model']} ({ln['label']}) — {cycle_label(ln['cycle'])}")

    out = [
        f'<svg class="wx-svg" viewBox="0 0 {frame.w:g} {frame.h:.0f}" role="img" '
        f'aria-label="Storm track, forecast cone and model tracks" preserveAspectRatio="xMidYMid meet">',
        '<rect class="wx-ocean" width="100%" height="100%"/>',
        f'<path class="wx-grat" d="{grat_d}"/>',
        f'<path class="wx-land" fill-rule="evenodd" d="{land_d}"/>',
        f'<path class="wx-borders" d="{border_d}"/>',
    ]
    drawn: set[str] = set()
    extra: dict = {}

    # -- cone
    if cone:
        d = gis_path(cone["rings"], True)
        if d:
            out.append('<g class="wx-layer-cone"><path class="wx-cone" d="%s">'
                       '<title>Forecast cone: the center is expected to stay inside it about '
                       'two-thirds of the time; winds and rain reach well beyond it</title>'
                       '</path></g>' % d)
            drawn.add("cone")

    # -- wind field (34 largest first, so 50 and 64 sit on top)
    if wind:
        parts, speeds = [], []
        for spd in ("34", "50", "64"):
            d = gis_path(wind["rings"][spd], True) if spd in wind["rings"] else ""
            if d:
                speeds.append(spd)
                parts.append(f'<path class="wx-wind wx-w{spd}" d="{d}"><title>{spd}-knot wind extent</title></path>')
        if parts:
            out.append('<g class="wx-layer-wind">' + "".join(parts) + "</g>")
            drawn.add("wind")
            extra["wind_legend"] = [{"kt": k} for k in speeds]

    # -- watches and warnings (warnings last = on top)
    if ww:
        parts, kinds = [], []
        for kind in ("ts_watch", "ts_warning", "hurricane_watch", "hurricane_warning"):
            item = next((i for i in ww["items"] if i["kind"] == kind), None)
            d = gis_path(item["lines"], False) if item else ""
            if d:
                kinds.append(kind)
                parts.append(f'<path class="wx-ww wx-ww-{kind}" d="{d}"><title>{WW_LABELS[kind]}</title></path>')
        if parts:
            out.append('<g class="wx-layer-ww">' + "".join(parts) + "</g>")
            drawn.add("ww")
            extra["ww_legend"] = [{"kind": k, "label": WW_LABELS[k]} for k in reversed(kinds)]

    # -- past track
    if best:
        pts = best["points"]
        d = _rel_path([[xy(p["lon"], p["lat"]) for p in pts]], False)
        dots, cats = [], []
        x0, x1 = frame.lon0 - 1, frame.lon1 + 1
        y0, y1 = frame.lat0 - 1, frame.lat1 + 1
        shown = [p for p in pts if x0 <= uw(p["lon"]) <= x1 and y0 <= p["lat"] <= y1][-MAX_PAST_DOTS:]
        for p in shown:
            x, y = xy(p["lon"], p["lat"])
            kt = f", {p['kt']} kt" if p.get("kt") is not None else ""
            dots.append(f'<circle class="wx-bt wx-bt-{p["cat"]}" cx="{x:.1f}" cy="{y:.1f}" r="3.4">'
                        f'<title>{escape(p["label"])} — {CAT_LABELS[p["cat"]]}{kt}</title></circle>')
            if p["cat"] not in cats:
                cats.append(p["cat"])
        if d or dots:
            out.append('<g class="wx-layer-past">' + (f'<path class="wx-past" d="{d}"/>' if d else "")
                       + "".join(dots) + "</g>")
            drawn.add("best")
            extra["past_legend"] = [{"cat": c, "label": CAT_LABELS[c]} for c in CATS if c in cats]

    legend = []
    stat_lines, ens_lines, model_lines, ofcl = [], [], [], None
    for ln, pts in prepared:
        if len(pts) < 2:
            continue
        if ln["group"] == "stat":
            stat_lines.append((ln, pts))
        elif ln["group"] == "ensemble":
            ens_lines.append((ln, pts))
        elif ln["group"] == "official" and ofcl is None:
            ofcl = (ln, pts)
        else:
            model_lines.append((ln, pts))

    if stat_lines:
        out.append('<g class="wx-layer-stat">')
        for ln, pts in stat_lines:
            out.append(f'<polyline class="wx-line wx-stat wx-l-{escape(ln["key"])}" '
                       f'points="{poly(pts)}"><title>{title(ln)}</title></polyline>')
        out.append("</g>")
    if ens_lines:
        out.append('<g class="wx-layer-ens">')
        for ln, pts in ens_lines:
            out.append(f'<polyline class="wx-ens" points="{poly(pts)}">'
                       f'<title>{title(ln)}</title></polyline>')
        out.append("</g>")
    if model_lines:
        out.append('<g class="wx-layer-models">')
        for ln, pts in model_lines:
            out.append(f'<polyline class="wx-line wx-l-{escape(ln["key"])}" '
                       f'points="{poly(pts)}"><title>{title(ln)}</title></polyline>')
        out.append("</g>")

    official_source = None
    adv = layers.get("advisory")
    if track:
        official_source = "kmz"
        tl = " ".join("%.1f,%.1f" % xy(lo, la) for lo, la in track["line"])
        adv_txt = f" (advisory {escape(str(adv))})" if adv else ""
        out.append(f'<polyline class="wx-ofcl-halo" points="{tl}"/>')
        out.append(f'<polyline class="wx-line wx-ofcl" points="{tl}">'
                   f'<title>Official NHC forecast track{adv_txt}</title></polyline>')
        fc_types: list[str] = []
        for p in track["points"]:
            if p["tau"] <= 0:
                continue
            x, y = xy(p["lon"], p["lat"])
            letter, key = _fc_class(p["type"])
            kt = f", {p['kt']} kt" if p["kt"] is not None else ""
            out.append(f'<circle class="wx-fc wx-fc-{key}" cx="{x:.1f}" cy="{y:.1f}" r="7.5">'
                       f'<title>+{p["tau"]} h · {escape(p["label"])}{kt}</title></circle>')
            if letter:
                out.append(f'<text class="wx-fc-ltr" x="{x:.1f}" y="{y + 4:.1f}" '
                           f'text-anchor="middle">{letter}</text>')
                if key not in fc_types:
                    fc_types.append(key)
            if p["tau"] % 24 == 0 and p["label"]:
                out.append(f'<text class="wx-ofcl-lbl" x="{x + 11:.1f}" y="{y - 9:.1f}">'
                           f'{escape(_short_label(p["label"]))}</text>')
        extra["track_legend"] = [
            {"key": k, "label": FC_LABELS[k]} for k in ("d", "s", "h", "m", "l", "x") if k in fc_types]
    elif ofcl:
        official_source = "adeck"
        ln, pts = ofcl
        out.append(f'<polyline class="wx-ofcl-halo" points="{poly(pts)}"/>')
        out.append(f'<polyline class="wx-line wx-ofcl" points="{poly(pts)}">'
                   f'<title>{title(ln)}</title></polyline>')
        for tau, o, a in pts:
            if tau in OFCL_DOTS:
                x, y = frame.xy(o, a)
                out.append(f'<circle class="wx-ofcl-dot" cx="{x:.1f}" cy="{y:.1f}" r="4.5">'
                           f'<title>OFCL +{tau}h</title></circle>')
                if tau in OFCL_LABELS:
                    out.append(f'<text class="wx-ofcl-lbl" x="{x + 7:.1f}" y="{y - 6:.1f}">{tau}h</text>')

    cx, cy = frame.xy(ref, float(lat))
    out.append(f'<circle class="wx-now" cx="{cx:.1f}" cy="{cy:.1f}" r="7"><title>Current position</title></circle>')
    if home_xy:
        hx, hy = frame.xy(*home_xy)
        anchor = "end" if hx > frame.w - 70 else "start"
        tx = hx - 9 if anchor == "end" else hx + 9
        out.append(f'<rect class="wx-home" x="{hx - 5:.1f}" y="{hy - 5:.1f}" width="10" height="10" '
                   f'transform="rotate(45 {hx:.1f} {hy:.1f})"><title>Home</title></rect>')
        out.append(f'<text class="wx-home-lbl" x="{tx:.1f}" y="{hy + 4:.1f}" text-anchor="{anchor}">Home</text>')
    out.extend(grat_labels)
    out.append("</svg>")

    # Legend: official, then models, then the optional layers.
    if official_source == "kmz":
        legend.append({"key": "ofcl", "model": "OFCL", "label": "Official NHC forecast track",
                       "cycle": f"Advisory {adv}" if adv else "", "official": True})
    elif ofcl:
        legend.append(_leg(ofcl[0]))
    legend += [_leg(ln) for ln, _ in model_lines]
    stat_legend = [_leg(ln) for ln, _ in stat_lines]
    ens_cycle = ens_lines[0][0]["cycle"] if ens_lines else None

    return {
        "svg": Markup("".join(out)),
        "legend": legend,
        "stat_legend": stat_legend,
        "ensemble_count": len(ens_lines),
        "ensemble_cycle": cycle_label(ens_cycle) if ens_cycle else None,
        "stat_count": len(stat_lines),
        "newest_label": cycle_label((model_tracks or {}).get("newest_cycle") or "", weekday=True),
        "source_url": (model_tracks or {}).get("source_url"),
        "home_note": home_note,
        "has_home": home_xy is not None,
        "has_models": bool(model_lines or ens_lines or stat_lines),
        "has_model_lines": bool(model_lines),
        "has_cone": "cone" in drawn, "has_wind": "wind" in drawn,
        "has_ww": "ww" in drawn, "has_past": "best" in drawn,
        "official_source": official_source,
        "advisory": adv,
        # NHC graphics this map redraws; the card hides exactly these.
        "redrawn": [GFX_BY_LAYER[k] for k in ("cone", "wind", "best") if k in drawn],
        "wind_legend": extra.get("wind_legend", []),
        "ww_legend": extra.get("ww_legend", []),
        "past_legend": extra.get("past_legend", []),
        "track_legend": extra.get("track_legend", []),
    }


def _leg(ln: dict) -> dict:
    return {
        "key": ln["key"], "model": ln["model"], "label": ln["label"],
        "cycle": cycle_label(ln["cycle"]), "official": ln["group"] == "official",
    }


def safe_model_map(storm: dict, coords: dict | None = None) -> dict | None:
    """Template entry point (`model_map(storm, weather.coords)`): a rendering
    failure omits the map, it never takes the storm card or the page with it."""
    try:
        home = (float(coords["lat"]), float(coords["lon"])) if coords else None
        return build_map(storm.get("model_tracks"), storm.get("lat"), storm.get("lon"), home,
                         storm.get("storm_layers"))
    except Exception as exc:  # noqa: BLE001
        log.warning("model map render failed for %s: %s", storm.get("storm_id"), exc)
        return None
