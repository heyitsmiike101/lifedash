"""NHC GIS layers for the storm map: cone, forecast track, watches/warnings,
current wind field and past (best) track, from the KMZ files that
`CurrentStorms.json` links for every storm.

A KMZ is a zip holding one .kml (plus icon PNGs we never touch). Like
`nhc_models`, this module does no I/O: bytes in, compact JSON text out, so the
cache layer stores only the REDUCED shape on every path (see
`weather.fetch_storm_layers`) and each rule here is testable on a saved file.

Reduced payloads (all `{"v": 1, ...}`, lon/lat rounded to 2 dp):

* cone  -> {"rings": [[[lon, lat], ...], ...]}
* track -> {"points": [{lon, lat, tau, label, kt, type}], "line": [[lon, lat], ...]}
* ww    -> {"items": [{"kind": hurricane_warning|hurricane_watch|ts_warning|
           ts_watch, "lines": [[[lon, lat], ...], ...]}]}   (may be empty)
* wind  -> {"rings": {"34": [...], "50": [...], "64": [...]}}
* best  -> {"points": [{lon, lat, label, cat, kt, t}]}

Security: the KML is untrusted XML from a remote host. Compressed and
uncompressed sizes are capped, a document carrying a DOCTYPE or ENTITY
declaration is refused BEFORE it reaches the parser (no entity expansion, no
external references), and only https://www.nhc.noaa.gov/ URLs are ever fetched.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from html import unescape

log = logging.getLogger("lifedash.weather")

ALLOWED_URL_PREFIX = "https://www.nhc.noaa.gov/"
STORM_ID_RE = re.compile(r"^(al|ep|cp)\d{6}$")
PAYLOAD_VERSION = 1
CACHE_VERSION = "gis:v1"
ADVISORY_TTL = 6 * 3600       # advisory-specific KMZ URLs are immutable
BEST_TRACK_TTL = 1800         # the best-track URL is constant and grows

MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
MAX_KML_BYTES = 16 * 1024 * 1024
MAX_ZIP_ENTRIES = 64
MAX_RING_POINTS = 140         # per ring after thinning
MAX_CONE_POINTS = 260
MAX_LINE_POINTS = 400
MAX_BEST_POINTS = 120
MAX_WW_POINTS = 600

LAYERS = ("cone", "track", "ww", "wind", "best")
WW_KINDS = ("hurricane_warning", "hurricane_watch", "ts_warning", "ts_watch")
CATS = ("td", "ts", "cat1", "cat2", "cat3", "cat4", "cat5", "ex")
_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), 1)}
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# ---------------------------------------------------------------- URLs / keys


def valid_url(url) -> str | None:
    """The URL when it is a plain https://www.nhc.noaa.gov/ .kmz link, else None.
    The URL comes out of a remote JSON feed and is fetched with our User-Agent,
    so it is checked against one exact host prefix -- no other scheme, host,
    userinfo, backslash, whitespace or path-climbing is accepted."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u.startswith(ALLOWED_URL_PREFIX) or len(u) > 300:
        return None
    rest = u[len(ALLOWED_URL_PREFIX):]
    if not rest or any(c in rest for c in ("\\", "?", "#", "@", " ", "\t", "\r", "\n", "%")):
        return None
    if ".." in rest or not rest.lower().endswith(".kmz"):
        return None
    if not re.match(r"^[A-Za-z0-9_./+-]+$", rest):
        return None
    return u


def cache_key(layer: str, storm_id: str, advisory: str) -> str:
    return f"{CACHE_VERSION}:{layer}:{storm_id.strip().lower()}:{advisory}"


def advisory_id(adv_num, url: str) -> str:
    """A short cache-key token for the advisory of one product."""
    token = re.sub(r"[^0-9A-Za-z]", "", str(adv_num or ""))[:8]
    if token:
        return token
    import hashlib
    return "u" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


# ----------------------------------------------------------------- KMZ -> KML


def read_kml(data: bytes) -> bytes:
    """The .kml inside a KMZ, size-capped and DOCTYPE/ENTITY-free, or raises."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError("KMZ download too large")
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    except zipfile.BadZipFile as exc:
        raise ValueError("not a KMZ (zip) file") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError("KMZ holds too many files")
        kml_infos = [i for i in infos if i.filename.lower().endswith(".kml") and not i.is_dir()]
        if not kml_infos:
            raise ValueError("KMZ holds no .kml")
        info = kml_infos[0]
        if info.file_size > MAX_KML_BYTES:
            raise ValueError("KML too large when unzipped")
        with zf.open(info) as fh:
            raw = fh.read(MAX_KML_BYTES + 1)     # the declared size can lie
    if len(raw) > MAX_KML_BYTES:
        raise ValueError("KML too large when unzipped")
    # NULs stripped so a UTF-16 document can't hide the marker from the probe.
    probe = raw.replace(b"\x00", b"").lower()
    if b"<!doctype" in probe or b"<!entity" in probe:
        raise ValueError("KML with a DOCTYPE/ENTITY declaration refused")
    return raw


def _parse(data: bytes) -> ET.Element:
    try:
        return ET.fromstring(read_kml(data))
    except ET.ParseError as exc:
        raise ValueError(f"KML is not well-formed: {exc}") from exc


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _descendants(el, name):
    return [c for c in el.iter() if _local(c.tag) == name]


def _text(el, name) -> str:
    for c in _descendants(el, name):
        return (c.text or "").strip()
    return ""


def _placemarks(root):
    return _descendants(root, "Placemark")


# ---------------------------------------------------------------- geometry


def _coords(text: str | None) -> list[list[float]]:
    """'lon,lat[,alt] lon,lat ...' -> [[lon, lat]] (2 dp); bad tuples skipped."""
    out: list[list[float]] = []
    for tup in (text or "").split():
        parts = tup.split(",")
        if len(parts) < 2:
            continue
        try:
            lon, lat = float(parts[0]), float(parts[1])
        except ValueError:
            continue
        if not (math.isfinite(lon) and math.isfinite(lat)) or abs(lat) > 90 or abs(lon) > 360:
            continue
        out.append([round(lon, 2), round(lat, 2)])
    return out


def _thin(pts: list, limit: int) -> list:
    """Even decimation to at most `limit` vertices, keeping the first and last."""
    if len(pts) <= limit or limit < 2:
        return pts
    step = (len(pts) - 1) / (limit - 1)
    return [pts[int(round(i * step))] for i in range(limit)]


def _dedupe(pts: list) -> list:
    out: list = []
    for p in pts:
        if not out or p != out[-1]:
            out.append(p)
    return out


def _polygon_rings(el) -> list[list[list[float]]]:
    """Outer boundaries of every Polygon under `el` (MultiGeometry included).
    Holes are not drawn: none of NHC's layers has one."""
    rings = []
    for poly in _descendants(el, "Polygon"):
        for outer in _children(poly, "outerBoundaryIs"):
            for ring in _descendants(outer, "coordinates"):
                pts = _dedupe(_coords(ring.text))
                if len(pts) >= 3:
                    rings.append(pts)
    return rings


def _lines(el) -> list[list[list[float]]]:
    out = []
    for ls in _descendants(el, "LineString"):
        pts = _dedupe(_coords(_text(ls, "coordinates")))
        if len(pts) >= 2:
            out.append(pts)
    return out


def _points(el) -> list[list[float]]:
    out = []
    for pt in _descendants(el, "Point"):
        c = _coords(_text(pt, "coordinates"))
        if c:
            out.append(c[0])
    return out


def _style(pm) -> str:
    return _text(pm, "styleUrl").lstrip("#").strip().lower()


def _json(payload: dict) -> str:
    payload = {"v": PAYLOAD_VERSION, **payload}
    return json.dumps(payload, separators=(",", ":"))


# ------------------------------------------------------------------ parsers


def parse_cone(data: bytes) -> dict:
    rings = _polygon_rings(_parse(data))
    if not rings:
        raise ValueError("cone KMZ holds no polygon")
    per = max(8, MAX_CONE_POINTS // len(rings))
    return {"rings": [_thin(r, per) for r in rings]}


def parse_wind(data: bytes) -> dict:
    out: dict[str, list] = {}
    for pm in _placemarks(_parse(data)):
        m = re.match(r"\s*(34|50|64)\b", _text(pm, "name"))
        if not m:
            continue
        for ring in _polygon_rings(pm):
            out.setdefault(m.group(1), []).append(_thin(ring, MAX_RING_POINTS))
    if not out:
        raise ValueError("wind-field KMZ holds no 34/50/64 kt polygon")
    return {"rings": out}


def _ww_kind(name: str, style: str) -> str | None:
    n = name.lower()
    if "surge" in n:
        return None
    if "hurricane" in n or "typhoon" in n:
        if "warning" in n:
            return "hurricane_warning"
        if "watch" in n:
            return "hurricane_watch"
    if "tropical storm" in n:
        if "warning" in n:
            return "ts_warning"
        if "watch" in n:
            return "ts_watch"
    return {"hwr": "hurricane_warning", "hwa": "hurricane_watch",
            "twr": "ts_warning", "twa": "ts_watch"}.get(style)


def parse_ww(data: bytes) -> dict:
    """An empty result is VALID (a storm with no watches or warnings)."""
    by_kind: dict[str, list] = {}
    budget = MAX_WW_POINTS
    for pm in _placemarks(_parse(data)):
        kind = _ww_kind(_text(pm, "name"), _style(pm))
        if kind is None:
            continue
        for ln in _lines(pm):
            if budget <= 0:
                break
            ln = _thin(ln, 120)
            budget -= len(ln)
            by_kind.setdefault(kind, []).append(ln)
    return {"items": [{"kind": k, "lines": by_kind[k]} for k in WW_KINDS if k in by_kind]}


_VALID_RE = re.compile(
    r"Valid at:\s*(\d{1,2}):(\d{2})\s*([AP]M)\s*([A-Za-z]{2,5})?\s+([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})")


def _valid_label(desc: str) -> str:
    """'Valid at: 1:00 PM CDT October 08, 2026' -> 'Thu 1 PM CDT' ('' if absent)."""
    m = _VALID_RE.search(desc)
    if not m:
        return ""
    hh, mm, ap, tz, month, day, year = m.groups()
    mon = _MONTHS.get(month.lower())
    if not mon:
        return ""
    try:
        dow = _DAYS[datetime(int(year), mon, int(day)).weekday()]
    except ValueError:
        return ""
    clock = f"{int(hh)}" + (f":{mm}" if mm != "00" else "") + f" {ap}"
    return f"{dow} {clock}" + (f" {tz}" if tz else "")


def parse_track(data: bytes) -> dict:
    root = _parse(data)
    points = []
    lines = []
    for pm in _placemarks(root):
        pts = _points(pm)
        if pts:
            plain = re.sub(r"<[^>]+>", " ", unescape(_text(pm, "description")))
            plain = re.sub(r"\s+", " ", plain)
            style = _style(pm)
            ty = re.sub(r"[^a-z]", "", style.replace("_point", ""))[:8]
            m = re.search(r"(\d+)\s*hr Forecast", plain)
            tau = int(m.group(1)) if m else (0 if ty == "initial" else None)
            if tau is None or tau > 240:
                continue
            kt = re.search(r"Maximum Wind:\s*(\d+)\s*knots", plain)
            points.append({
                "lon": pts[0][0], "lat": pts[0][1], "tau": tau,
                "label": _valid_label(plain),
                "kt": int(kt.group(1)) if kt else None, "type": ty,
            })
        else:
            lines += _lines(pm)
    if not points and not lines:
        raise ValueError("track KMZ holds no points or line")
    points.sort(key=lambda p: p["tau"])
    if lines:
        line = max(lines, key=len)
    else:
        line = [[p["lon"], p["lat"]] for p in points]
    return {"points": points[:24], "line": _thin(line, MAX_LINE_POINTS)}


def _cat_for(style: str, kt: int | None) -> str:
    if style in ("td", "sd"):
        return "td"
    if style in ("ts", "ss"):
        return "ts"
    if re.fullmatch(r"cat[1-5]", style):
        return style
    if style in ("ty", "sty", "hu", "h") and kt is not None:
        for limit, cat in ((34, "td"), (64, "ts"), (83, "cat1"), (96, "cat2"),
                           (113, "cat3"), (137, "cat4")):
            if kt < limit:
                return cat
        return "cat5"
    return "ex"


def parse_best(data: bytes) -> dict:
    points = []
    for pm in _placemarks(_parse(data)):
        pts = _points(pm)
        if not pts:
            continue
        try:
            kt = int(float(_text(pm, "intensity")))
        except ValueError:
            kt = None
        dtg = _text(pm, "atcfdtg")
        points.append({
            "lon": pts[0][0], "lat": pts[0][1], "label": _text(pm, "name")[:24],
            "cat": _cat_for(_style(pm), kt), "kt": kt,
            "t": dtg if re.fullmatch(r"\d{10}", dtg) else "",
        })
    if not points:
        raise ValueError("best-track KMZ holds no points")
    return {"points": points[-MAX_BEST_POINTS:]}


PARSERS = {"cone": parse_cone, "track": parse_track, "ww": parse_ww,
           "wind": parse_wind, "best": parse_best}


def reducer_for(layer: str):
    """bytes -> JSON text for `fetch_with_cache(reducer=...)`. RAISES on a bad
    or empty file, so the cache keeps the previous good payload."""
    parser = PARSERS[layer]

    def reduce(data: bytes) -> str:
        return _json(parser(data))

    return reduce


# ------------------------------------------------------------ cached payloads


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _clean_line(line) -> list[list[float]]:
    out = []
    for p in line if isinstance(line, list) else []:
        try:
            lon, lat = _num(p[0]), _num(p[1])
        except (TypeError, IndexError, KeyError):
            continue
        if lon is not None and lat is not None and abs(lat) <= 90:
            out.append([lon, lat])
    return out


def _clean_rings(rings, minimum=3) -> list[list[list[float]]]:
    cleaned = [_clean_line(r) for r in rings] if isinstance(rings, list) else []
    return [r for r in cleaned if len(r) >= minimum]


def clean(layer: str, obj) -> dict | None:
    """A defensively validated layer payload, or None for anything not ours."""
    if not isinstance(obj, dict) or obj.get("v", PAYLOAD_VERSION) != PAYLOAD_VERSION:
        return None
    try:
        if layer == "cone":
            rings = _clean_rings(obj.get("rings"))
            return {"rings": rings} if rings else None
        if layer == "wind":
            raw = obj.get("rings")
            if not isinstance(raw, dict):
                return None
            rings = {k: _clean_rings(raw.get(k)) for k in ("34", "50", "64")}
            rings = {k: v for k, v in rings.items() if v}
            return {"rings": rings} if rings else None
        if layer == "ww":
            items = []
            for it in obj.get("items") or []:
                if it.get("kind") not in WW_KINDS:
                    continue
                lines = _clean_rings(it.get("lines"), minimum=2)
                if lines:
                    items.append({"kind": it["kind"], "lines": lines})
            return {"items": items} if items else None
        if layer == "track":
            pts = []
            for p in obj.get("points") or []:
                lon, lat, tau = _num(p.get("lon")), _num(p.get("lat")), _num(p.get("tau"))
                if lon is None or lat is None or tau is None:
                    continue
                kt = _num(p.get("kt"))
                pts.append({
                    "lon": lon, "lat": lat, "tau": int(tau), "label": str(p.get("label") or ""),
                    "kt": int(kt) if kt is not None else None,
                    "type": re.sub(r"[^a-z]", "", str(p.get("type") or "").lower())[:8],
                })
            line = _clean_line(obj.get("line"))
            if len(line) < 2:
                line = [[p["lon"], p["lat"]] for p in pts]
            if len(line) < 2:
                return None
            return {"points": sorted(pts, key=lambda p: p["tau"]), "line": line}
        if layer == "best":
            pts = []
            for p in obj.get("points") or []:
                lon, lat = _num(p.get("lon")), _num(p.get("lat"))
                if lon is None or lat is None:
                    continue
                kt = _num(p.get("kt"))
                cat = p.get("cat") if p.get("cat") in CATS else "ex"
                t = str(p.get("t") or "")
                pts.append({"lon": lon, "lat": lat, "label": str(p.get("label") or ""),
                            "cat": cat, "kt": int(kt) if kt is not None else None,
                            "t": t if re.fullmatch(r"\d{10}", t) else ""})
            return {"points": pts} if pts else None
    except (AttributeError, TypeError, ValueError):
        return None
    return None


def load_layer(layer: str, text: str | None) -> dict | None:
    if not text:
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    return clean(layer, data)
