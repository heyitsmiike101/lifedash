"""Hurricane model guidance ("spaghetti") from NHC's ATCF a-deck.

The a-deck is the public archive of every forecast track NHC's tools saw for
one storm: `https://ftp.nhc.noaa.gov/atcf/aid_public/a{storm_id}.dat.gz`, one
CSV row per (cycle, technique, forecast hour, wind radius):

    BASIN, CY, YYYYMMDDHH, TECHNUM, TECH, TAU, LatN/S, LonE/W, VMAX, MSLP, TY, RAD, ...
    AL, 09, 2026100718, 03, OFCL, 12, 231N, 918W, 40, 0, TS, 34, ...

A full deck is 15k+ rows and ~200 KB gzipped, almost all of it irrelevant to a
picture of where the models think the storm goes. So this module turns it into a
REDUCED payload (a few dozen lines of [hour, lat, lon] points) and that
reduced JSON is the only thing the app ever caches -- see
`weather.fetch_model_tracks`, which hands `reduce_gz` to the cache layer so
the cold (blocking) fetch and the background refresh store the same shape.

No I/O here: bytes in, JSON text out, so every rule below is testable on a
saved deck.

The selection rules, in one place because they are the whole point:

* ONE WHOLE RUN PER FAMILY. A line is one technique's track from one cycle.
  Cycles are never spliced: a model whose newest run is missing or too short
  falls back to its previous complete run, it does not borrow the tail of one.
* "VIABLE" = at least 3 distinct forecast hours including one past hour 0,
  all with valid coordinates.
* STALE runs (cycle more than 18 h behind the deck's newest cycle) are
  dropped: a day-old run is a different forecast, not a late one.
* The GEFS ensemble is its own layer: members AP01..AP30 from the newest cycle
  with at least 10 viable members. The ensemble mean is an ordinary line.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import re
from datetime import datetime, timedelta

log = logging.getLogger("lifedash.weather")

# `al092026` / `ep012026` / `cp012026`. Validated before a URL is built: the id
# comes out of a remote JSON feed and ends up in a request path.
STORM_ID_RE = re.compile(r"^(al|ep|cp)\d{6}$")
ADECK_URL = "https://ftp.nhc.noaa.gov/atcf/aid_public/a{storm_id}.dat.gz"
MODELS_TTL = 1800
# Bumping the version orphans every cached row of the old shape instead of
# having new code parse old JSON; old rows age out with the rest of the cache.
CACHE_VERSION = "models:v1"
PAYLOAD_VERSION = 1

MAX_TAU = 168
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024      # a gzip bomb is not a hurricane
MAX_UNZIPPED_BYTES = 64 * 1024 * 1024
STALE_AFTER = timedelta(hours=18)
MIN_POINTS = 3
MIN_ENSEMBLE_MEMBERS = 10
MAX_OTHER_LINES = 20            # ensemble (<= 30) is on top of this
ENSEMBLE_STEP_H = 12            # members are thinned: 30 lines at 6 h is mostly ink

# label -> candidate technique codes, best first. Group "official" is drawn
# thick and on top; "model" are the per-family lines; "stat" are the
# statistical/trajectory baselines, hidden by default in the UI.
# The "I" suffix is the interpolated ("early") version a forecaster actually
# saw; the 2 / plain codes are the late runs of the same model.
FAMILIES: list[tuple[str, str, str, tuple[str, ...]]] = [
    # (key, label, group, candidate codes)
    ("ofcl", "Official NHC", "official", ("OFCL", "OFCI")),
    ("tvcn", "Consensus (TVCN)", "model", ("TVCN",)),
    ("hcca", "Consensus (HCCA)", "model", ("HCCA",)),
    ("gfs", "GFS", "model", ("AVNI", "AVN2", "AVNO")),
    ("ecmwf", "ECMWF", "model", ("EMXI", "EMX2", "EMX")),
    ("cmcens", "Canadian ensemble mean", "model", ("CEMI", "CEM2", "CEMN")),
    ("ukmet", "UKMET", "model", ("UKXI", "UKX2", "UKX", "EGRI", "EGR2", "EGRR")),
    ("cmc", "Canadian", "model", ("CMCI", "CMC2", "CMC")),
    ("navgem", "NAVGEM", "model", ("NVGI", "NVG2", "NVGM", "NGXI", "NGX2", "NGX")),
    ("hwrf", "HWRF", "model", ("HWFI", "HWF2", "HWRF")),
    ("hmon", "HMON", "model", ("HMNI", "HMN2", "HMON")),
    ("hafsa", "HAFS-A", "model", ("HFAI", "HFA2", "HFSA", "HAFA")),
    ("hafsb", "HAFS-B", "model", ("HFBI", "HFB2", "HFSB", "HAFB")),
    ("coamps", "COAMPS-TC", "model", ("CTCI", "CTCX")),
    ("gdm", "Google DeepMind", "model", ("GDMI", "GDM2", "GDMN")),
    ("gefsmean", "GEFS mean", "model", ("AEMI", "AEMN")),
    ("tabs", "TABS (shallow BAM)", "stat", ("TABS",)),
    ("tabm", "TABM (medium BAM)", "stat", ("TABM",)),
    ("tabd", "TABD (deep BAM)", "stat", ("TABD",)),
    ("clp5", "CLIPER5 (climatology)", "stat", ("CLP5",)),
    ("xtrp", "Extrapolation", "stat", ("XTRP",)),
]
FAMILY_BY_KEY = {f[0]: f for f in FAMILIES}
ENSEMBLE_CODES = tuple(f"AP{i:02d}" for i in range(1, 31))
_WANTED = {c for f in FAMILIES for c in f[3]} | set(ENSEMBLE_CODES)

_COORD_RE = re.compile(r"^(\d{1,4})([NSEW])$")


def adeck_url(storm_id) -> str | None:
    """The a-deck URL for a storm, or None when the id is not a plain NHC id."""
    sid = (storm_id or "").strip().lower() if isinstance(storm_id, str) else ""
    if not STORM_ID_RE.match(sid):
        return None
    return ADECK_URL.format(storm_id=sid)


def cache_key(storm_id: str) -> str:
    return f"{CACHE_VERSION}:{storm_id.strip().lower()}"


def _coord(text: str, positive: str, limit: float) -> float | None:
    m = _COORD_RE.match(text.strip().upper())
    if not m:
        return None
    value = int(m.group(1)) / 10.0
    if m.group(2) != positive:
        value = -value
    if value == 0 or abs(value) > limit:
        return None     # 0N/0W is how the deck says "no position"
    return value


def _lat(text: str) -> float | None:
    m = _COORD_RE.match(text.strip().upper())
    if not m or m.group(2) not in "NS":
        return None
    v = _coord(text, "N", 90.0)
    return v


def _lon(text: str) -> float | None:
    m = _COORD_RE.match(text.strip().upper())
    if not m or m.group(2) not in "EW":
        return None
    return _coord(text, "E", 180.0)


def parse_adeck(text: str) -> dict[tuple[str, str], dict[int, tuple[float, float]]]:
    """{(cycle, tech): {tau: (lat, lon)}} for the techniques this module draws.

    Rows repeat once per wind radius (34/50/64 kt) with identical positions, so
    the dict key (cycle, tech, tau) is the dedupe. Rows with a blank/garbled
    TAU or invalid coordinates are skipped. Negative hours (CARQ analyses) and
    hours beyond MAX_TAU are skipped too.
    """
    out: dict[tuple[str, str], dict[int, tuple[float, float]]] = {}
    for line in text.splitlines():
        f = line.split(",")
        if len(f) < 8:
            continue
        tech = f[4].strip().upper()
        if tech not in _WANTED:
            continue
        cycle = f[2].strip()
        if len(cycle) != 10 or not cycle.isdigit():
            continue
        tau_s = f[5].strip()
        if not tau_s.lstrip("-").isdigit():
            continue
        tau = int(tau_s)
        if tau < 0 or tau > MAX_TAU:
            continue
        lat, lon = _lat(f[6]), _lon(f[7])
        if lat is None or lon is None:
            continue
        out.setdefault((cycle, tech), {}).setdefault(tau, (lat, lon))
    return out


def _cycle_dt(cycle: str) -> datetime | None:
    try:
        return datetime.strptime(cycle, "%Y%m%d%H")
    except ValueError:
        return None


def _viable(track: dict[int, tuple[float, float]] | None) -> bool:
    return bool(track) and len(track) >= MIN_POINTS and any(t > 0 for t in track)


def _points(track: dict[int, tuple[float, float]], step: int = 0) -> list[list]:
    return [
        [tau, round(lat, 1), round(lon, 1)]
        for tau, (lat, lon) in sorted(track.items())
        if not step or tau % step == 0
    ]


def select(parsed: dict, newest_cycle: str | None = None) -> dict | None:
    """Pick the lines to draw from a parsed deck -> the reduced payload.

    `newest_cycle` is the newest cycle of ANY model row in the deck (not just
    the ones drawn); the staleness cut is measured against it. Returns None
    when nothing viable survives.
    """
    cycles = sorted({c for c, _ in parsed})
    if not cycles:
        return None
    newest = newest_cycle or cycles[-1]
    newest_dt = _cycle_dt(newest)
    if newest_dt is None:
        return None

    def fresh(cycle: str) -> bool:
        dt = _cycle_dt(cycle)
        return dt is not None and newest_dt - dt <= STALE_AFTER

    live_cycles = [c for c in reversed(cycles) if fresh(c)]

    lines: list[dict] = []
    for key, label, group, codes in FAMILIES:
        picked = None
        for cycle in live_cycles:                     # newest first
            for code in codes:                        # priority within the cycle
                track = parsed.get((cycle, code))
                if _viable(track):
                    picked = (cycle, code, track)
                    break
            if picked:
                break
        if picked:
            cycle, code, track = picked
            lines.append({
                "key": key, "model": code, "label": label, "group": group,
                "cycle": cycle, "points": _points(track),
            })

    # Official first, then models, then stat; the cap drops stat first.
    order = {"official": 0, "model": 1, "stat": 2}
    lines.sort(key=lambda ln: order[ln["group"]])      # stable: FAMILIES order kept
    lines = lines[:MAX_OTHER_LINES]

    for cycle in live_cycles:
        members = [
            (code, parsed[(cycle, code)]) for code in ENSEMBLE_CODES
            if _viable(parsed.get((cycle, code)))
        ]
        if len(members) >= MIN_ENSEMBLE_MEMBERS:
            for code, track in members:
                lines.append({
                    "key": "ens", "model": code, "label": f"GEFS member {code[2:]}",
                    "group": "ensemble", "cycle": cycle,
                    "points": _points(track, ENSEMBLE_STEP_H),
                })
            break

    if not lines:
        return None
    return {"v": PAYLOAD_VERSION, "newest_cycle": newest, "lines": lines}


def reduce_text(text: str) -> dict | None:
    parsed = parse_adeck(text)
    # The newest cycle of any deck row -- CARQ (the analysis) excluded, which
    # shows up the moment a cycle starts, long before any model has run.
    newest = None
    for line in text.splitlines():
        f = line.split(",")
        if len(f) < 5 or f[4].strip().upper() == "CARQ":
            continue
        cycle = f[2].strip()
        if len(cycle) == 10 and cycle.isdigit() and (newest is None or cycle > newest):
            newest = cycle
    return select(parsed, newest)


def gunzip(data: bytes) -> str:
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError("a-deck download too large")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        raw = gz.read(MAX_UNZIPPED_BYTES + 1)
    if len(raw) > MAX_UNZIPPED_BYTES:
        raise ValueError("a-deck too large when unzipped")
    return raw.decode("utf-8", "replace")


def reduce_gz(data: bytes) -> str:
    """Downloaded bytes -> the compact JSON the cache stores.

    RAISES when the bytes are not a gzip a-deck or hold no usable track at all.
    That is deliberate: the cache layer treats an exception as "keep what we
    had", so garbage or an empty deck can never overwrite a good payload.
    """
    payload = reduce_text(gunzip(data))
    if payload is None:
        raise ValueError("a-deck holds no viable model tracks")
    return json.dumps(payload, separators=(",", ":"))


def load_payload(text: str | None) -> dict | None:
    """Parse a cached payload defensively; None for anything that is not ours."""
    if not text:
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("v") != PAYLOAD_VERSION:
        return None
    lines = data.get("lines")
    if not isinstance(lines, list) or not lines:
        return None
    clean = []
    for ln in lines:
        try:
            pts = [[int(t), float(a), float(o)] for t, a, o in ln["points"]]
            clean.append({
                "key": str(ln.get("key") or ""), "model": str(ln["model"]), "label": str(ln["label"]),
                "group": str(ln["group"]), "cycle": str(ln["cycle"]),
                "points": pts,
            })
        except (KeyError, TypeError, ValueError):
            continue
    if not clean:
        return None
    return {"v": PAYLOAD_VERSION, "newest_cycle": str(data.get("newest_cycle") or ""), "lines": clean}
