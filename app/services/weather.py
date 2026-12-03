"""Hurricane tracking: fetch, cache, parse, assess.

Non-negotiable property: the dashboard must never 500 because a storm exists
-- that's precisely when it's needed. Every network call is wrapped, and a
failure falls back to the last good cached payload (however old) with a
`stale` flag, never an exception.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import session_scope
from app.models import KVSetting, StormSnapshot, WeatherCache, utcnow
from app.services import geo
from app.services import nhc_gis
from app.services import nhc_models
from app.services import nhc_two
from app.services.nhc_parser import parse_advisory, strip_html
from app.util import ensure_utc, strftime

log = logging.getLogger("lifedash.weather")

CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
CURRENT_STORMS_TTL = 900
ADVISORY_TTL = 900
GRAPHICS_TTL = 900
NWS_ALERTS_TTL = 300
NWS_POINTS_TTL = 30 * 86400  # a lat/lon's gridpoint mapping never changes
NWS_FORECAST_TTL = 1800
AIR_QUALITY_TTL = 3600      # AQI moves slowly; hourly is plenty
POLLEN_TTL = 6 * 3600       # pollen.com publishes a daily index
SUN_TTL = 6 * 3600          # sunrise/sunset move by seconds a day
MONTH_AHEAD_TTL = 3 * 3600      # Open-Meteo re-runs its models a few times a day
NORMALS_TTL = 30 * 86400    # ten years of history does not move in a month

# How far out anything is worth showing, and where the honesty line sits.
#
# 16 is not a design choice, it is the ceiling: Open-Meteo refuses a request
# for more ("Forecast days is invalid. Allowed range 0 to 16"), and no service
# publishes skilful DAILY highs, lows and rain chances beyond about two weeks
# because the atmosphere stops being predictable at that range. So the strip
# runs to 30 days in two halves that are drawn differently and never mixed:
# a real forecast, and then what that date is normally like, worked out from
# the last ten years of observations for this spot.
MONTH_FORECAST_DAYS = 16
MONTH_TOTAL_DAYS = 30
NORMALS_YEARS = 10
NORMALS_WINDOW_DAYS = 3     # a date's "normal" pools a week around it each year
# 1mm. Every gridded dataset records a trace of drizzle on a great many days,
# so counting "any precipitation at all" answers a question nobody asked --
# this is the threshold for a day someone would describe as having rained.
NORMALS_WET_INCHES = 0.04
MAX_STORM_DISTANCE_MI = 1500  # don't bother parsing a storm nowhere near Florida

# NHC publishes several products per storm on its graphics gallery page, each
# linked as a small ("_sm") thumbnail, e.g.
#   /storm_graphics/AT02/refresh/AL022026_5day_cone_sm+png/212348_5day_cone_sm.png
# The full-size official graphic drops "_sm" from BOTH the directory and the
# filename segments. The timestamp changes every advisory, so it can only be
# read out of the live page, never hardcoded. All products share this exact
# transform, so one regex (parameterized by the product "slug") covers them all.
# Slugs below are the literal filename segments, validated against a saved real
# page (tests/fixtures/nhc_graphics_page.html). Order = display order.
STORM_GRAPHICS: list[tuple[str, str, str]] = [
    ("cone", "5day_cone", "5-day track & cone"),
    ("current_wind", "current_wind", "Current wind extent"),
    ("key_messages", "key_messages", "Key messages"),
    ("arrival_of_winds", "earliest_reasonable_toa_no_wsp_34",
     "Earliest arrival of tropical-storm-force winds"),
    ("wind_probabilities", "wind_probs_34_F120",
     "Tropical-storm-force wind probability (5-day)"),
    ("peak_surge", "peak_surge", "Peak storm surge"),
    ("wind_history", "wind_history", "Past track & intensity"),
    # "spanish_key_messages" (the same key_messages graphic in Spanish) is a
    # real slug too but deliberately not added here: it is a duplicate of
    # key_messages for a page with no language switch, not a different
    # graphic about the storm.
]

THREAT_LEVELS = ["none", "watch", "elevated", "high", "severe"]
# NHC's own average official track error by lead time, in miles. Subtracting
# this from raw closest-approach distance is what stops "200 mi out at 96h"
# from reading as safe -- a single point on a map is not a promise.
TRACK_ERROR_MI = {12: 25, 24: 45, 36: 70, 48: 100, 72: 135}


# --------------------------------------------------------------- cache layer


def _cache_get(session: Session, key: str) -> tuple[str | None, bool, bool]:
    """(payload, expired, over_expired).

    `over_expired` is "expired by more than one full TTL" -- the difference
    between a copy whose refresh is presumably in flight right now and a copy
    the refresher has evidently been FAILING to replace for a whole cycle.
    The stale badges in the UI hang off the second, not the first: "using
    cached data" has to keep meaning "the source is unreachable", because a
    badge that also fired during every routine background refresh would train
    everyone to ignore the one that matters."""
    row = session.get(WeatherCache, key)
    if row is None:
        return None, True, True
    age = (utcnow() - ensure_utc(row.fetched_at)).total_seconds()
    return row.payload, age > row.ttl_s, age > 2 * row.ttl_s


def cache_badge_info(session: Session, key: str) -> dict:
    """(16D) What the cache badge on section_weather.html / storm_banner.html
    needs about ONE cache row: when it was fetched, and whether its TTL has
    actually expired -- the ordinary single-TTL sense, deliberately NOT
    `_cache_get`'s `over_expired` (that one only fires after a whole extra
    cycle of failed refreshes and is what `weather.stale` still means).
    the owner's own ask was simpler than the outage badge: say when the cache is
    from, and once its TTL is up, offer a click to refresh -- so `expired`
    here is age > ttl_s, true on ordinary routine expiry, not just an outage.

    `fetched_at` is an ISO string (None on a database that has never fetched
    this key), matching the ISO-string convention NWS/NHC payloads already
    use everywhere else in this module -- so the template's `local_time`
    filter renders it exactly the way it renders those.
    """
    row = session.get(WeatherCache, key)
    if row is None:
        return {"fetched_at": None, "ttl_s": None, "expired": True}
    age_s = (utcnow() - ensure_utc(row.fetched_at)).total_seconds()
    return {
        "fetched_at": ensure_utc(row.fetched_at).isoformat(),
        "ttl_s": row.ttl_s,
        "expired": age_s > row.ttl_s,
    }


def force_refresh_current_storms(session: Session) -> bool:
    """The cache badge's click-to-refresh button (16D): a SYNCHRONOUS live
    fetch of the primary storms feed, on the request's own session -- unlike
    `_refresh_cache_key`'s background-thread cousin, a manual click has to
    know whether it worked before the route replies with the new (or still
    old) fetched-ago time. Returns False and leaves the existing cached row
    exactly as it was on any failure: the button is a "try again" gesture,
    never a way to make an outage worse by clearing what's already known.

    (17D) Shares `fetch_with_cache`'s own `_refresh_in_flight` marker so a
    click landing while THAT function's background thread is already
    mid-fetch for this exact key doesn't fire a second live request at NHC
    for data that's already on its way -- reported as success, since the
    in-flight fetch is a real one and `get_weather_assessment`'s own re-read
    right after this call will pick up whatever it lands with a moment
    later (possibly still the old row, if the in-flight fetch hasn't landed
    yet -- no different from clicking a beat too early)."""
    with _refresh_lock:
        already_running = "current_storms" in _refresh_in_flight
        if not already_running:
            _refresh_in_flight.add("current_storms")
    if already_running:
        return True
    try:
        text = _fetch_live(CURRENT_STORMS_URL, None)
    except Exception as exc:  # noqa: BLE001 -- report it, keep the old cache
        log.warning("weather manual refresh failed: %s", exc)
        return False
    finally:
        with _refresh_lock:
            _refresh_in_flight.discard("current_storms")
    _cache_set(session, "current_storms", text, CURRENT_STORMS_TTL)
    return True


def _cache_age_minutes(session: Session, key: str) -> int | None:
    """Minutes since a cache key was last actually fetched, or None when
    there's no row yet. The radar caption uses this against the points
    lookup that carried the station id -- it's not the radar image's own
    freshness (that's hotlinked from radar.weather.gov, never cached here),
    but it's the honest answer to "how stale is what THIS page knows"."""
    row = session.get(WeatherCache, key)
    if row is None:
        return None
    return max(0, int((utcnow() - ensure_utc(row.fetched_at)).total_seconds() // 60))


def _cache_set(session: Session, key: str, payload: str, ttl_s: int) -> None:
    row = session.get(WeatherCache, key)
    if row is None:
        # session.get() does not see a row added earlier in THIS transaction
        # and not yet flushed -- pending objects live in session.new, not the
        # identity map. Without this second look, one request that writes the
        # same key twice INSERTs it twice and dies on commit with "UNIQUE
        # constraint failed: weather_cache.key".
        #
        # Which is not hypothetical: peeking at another ZIP runs a whole second
        # weather assessment in the same request, and several of the keys are
        # location-INDEPENDENT (the storm feed, the tropical outlook), so both
        # passes write them. It only surfaced when those keys were cold, which
        # is why it looked like "some ZIPs crash and some don't".
        row = next(
            (obj for obj in session.new
             if isinstance(obj, WeatherCache) and obj.key == key),
            None,
        )
    if row is None:
        session.add(WeatherCache(key=key, payload=payload, ttl_s=ttl_s, fetched_at=utcnow()))
    else:
        row.payload = payload
        row.ttl_s = ttl_s
        row.fetched_at = utcnow()


# Most cache keys are a fixed set that gets overwritten in place. Two are not:
# `advisory:<url>` and `graphics:<url>` embed a per-storm URL, so every storm of
# every season leaves rows behind that nothing ever reads or replaces again.
CACHE_MAX_AGE_DAYS = 30
# A snapshot series is what draws the closest-approach trend, and storm_trend
# only ever reads the last 24 for one storm. A year keeps a whole season
# reachable while still being a bound.
SNAPSHOT_MAX_AGE_DAYS = 365


def purge_weather_history(session: Session) -> int:
    """Drop cache rows and storm snapshots too old to be worth anything.

    Opportunistic, like the notes archive purge -- this app runs no cron.

    The cache doubles as the stale-while-error fallback, which is why it is
    aged out rather than emptied: a key still in use is refetched on its own
    TTL, and a month-old advisory is not a fallback anyone wants served during
    an outage. Never raises -- a full table is a slow problem, a 500 on the
    weather page during a storm is a fast one.
    """
    try:
        cutoff = utcnow() - timedelta(days=CACHE_MAX_AGE_DAYS)
        rows = session.scalars(
            select(WeatherCache).where(WeatherCache.fetched_at < cutoff)
        ).all()
        snap_cutoff = utcnow() - timedelta(days=SNAPSHOT_MAX_AGE_DAYS)
        snaps = session.scalars(
            select(StormSnapshot).where(StormSnapshot.captured_at < snap_cutoff)
        ).all()
        for row in (*rows, *snaps):
            session.delete(row)
        if rows or snaps:
            session.flush()
        return len(rows) + len(snaps)
    except Exception as exc:  # noqa: BLE001
        log.warning("weather history purge failed: %s", exc)
        return 0


# Whether REFRESH_IN_BACKGROUND spawns a thread for a stale key or runs the
# refresh inline before returning. Tests want the second: a thread racing the
# assertions after it is exactly the kind of flake nobody can reproduce, so
# the whole suite pins this False (see tests/conftest.py) and gets today's
# synchronous behaviour back.
REFRESH_IN_BACKGROUND = True

# Per-key dedupe for background refreshes, guarded by _refresh_lock because
# threads add and remove themselves from it concurrently. Without this, a page
# load with several panels reading the same expired key (current_storms is
# read by every storm on the page) would fire off one refresh thread per
# reader instead of one for the key.
_refresh_in_flight: set[str] = set()
_refresh_lock = threading.Lock()
# key -> monotonic time before which a NON-BLOCKING cold fetch won't be retried.
# Only set by a failed refresh; it exists so an optional source (the model
# a-deck) that is down doesn't spawn a fresh 10 s download on every page load.
_cold_retry_after: dict[str, float] = {}
COLD_RETRY_COOLDOWN_S = 600


# Hard ceiling on any binary download (a-deck, NHC GIS KMZ), enforced WHILE
# reading: the reducers' own, tighter caps only run after the body is in
# memory, so without this an oversized response would be buffered whole first.
MAX_BINARY_DOWNLOAD_BYTES = 8 * 1024 * 1024


def _client(headers: dict | None) -> httpx.Client:
    """The one place that builds the HTTP client for weather sources, so there
    is exactly one spot to remember the User-Agent and the timeout instead of
    copies that can drift apart."""
    request_headers = {"User-Agent": settings.user_agent, **(headers or {})}
    return httpx.Client(timeout=10.0, headers=request_headers, follow_redirects=True)


def _http_get(url: str, headers: dict | None) -> httpx.Response:
    """A plain GET through `_client` (text sources)."""
    with _client(headers) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp


def _fetch_live(url: str, headers: dict | None) -> str:
    """Text sources. Both the blocking (no-cache-yet) path and the
    background-refresh path call this (via `_fetch_cacheable`)."""
    return _http_get(url, headers).text


def _fetch_live_bytes(url: str, headers: dict | None) -> bytes:
    """Binary sources (the gzipped ATCF a-deck, NHC GIS KMZ). Streamed, and
    abandoned as soon as the body passes MAX_BINARY_DOWNLOAD_BYTES (or its
    Content-Length says it will), so a runaway response never sits in memory."""
    with _client(headers) as client, client.stream("GET", url) as resp:
        resp.raise_for_status()
        declared = resp.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BINARY_DOWNLOAD_BYTES:
            raise ValueError(f"download too large ({declared} bytes): {url}")
        chunks, total = [], 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > MAX_BINARY_DOWNLOAD_BYTES:
                raise ValueError(f"download exceeded {MAX_BINARY_DOWNLOAD_BYTES} bytes: {url}")
            chunks.append(chunk)
        return b"".join(chunks)


def _fetch_cacheable(url: str, headers: dict | None, reducer=None) -> str:
    """What gets stored in the cache for a key: the response text, or -- for a
    source too big or too binary to cache as-is -- whatever `reducer` makes of
    the raw bytes. The cold path and the background refresh BOTH come through
    here, so a key can never be stored in two different shapes depending on
    which path wrote it. A reducer that raises (not a gzip, no usable data)
    propagates like a failed download: the caller keeps the previous payload."""
    if reducer is None:
        return _fetch_live(url, headers)
    return reducer(_fetch_live_bytes(url, headers))


def _refresh_cache_key(
    key: str, url: str, ttl_s: int, headers: dict | None, reducer=None,
) -> None:
    """Runs off the request thread (or inline under REFRESH_IN_BACKGROUND=False).
    It cannot touch the request's Session -- SQLAlchemy sessions are not
    thread-safe, and the request may have already returned and closed it by
    the time a background thread gets scheduled -- so it opens its own scope
    and commits independently. Every failure is swallowed: the caller already
    got an answer (the stale copy), so there is no one left to raise to."""
    try:
        text = _fetch_cacheable(url, headers, reducer) if reducer else _fetch_live(url, headers)
        with session_scope() as refresh_session:
            _cache_set(refresh_session, key, text, ttl_s)
    except Exception as exc:  # noqa: BLE001 -- best-effort refresh, no caller left to raise to
        log.warning("weather background refresh failed for %s: %s", url, exc)
        with _refresh_lock:
            _cold_retry_after[key] = time.monotonic() + COLD_RETRY_COOLDOWN_S
    finally:
        with _refresh_lock:
            _refresh_in_flight.discard(key)


def _start_refresh(key: str, url: str, ttl_s: int, headers: dict | None, reducer=None) -> None:
    """Kick off a refresh of one key unless one is already in flight: a daemon
    thread normally, inline under REFRESH_IN_BACKGROUND=False (the test seam)."""
    with _refresh_lock:
        if key in _refresh_in_flight:
            return
        _refresh_in_flight.add(key)
    if REFRESH_IN_BACKGROUND:
        try:
            threading.Thread(
                target=_refresh_cache_key, args=(key, url, ttl_s, headers, reducer), daemon=True,
            ).start()
        except Exception:  # noqa: BLE001
            # Thread creation failing is a machine in real trouble --
            # but a key left in the in-flight set is a key that never
            # refreshes again for the life of the process, which turns
            # a bad moment into a permanently silent weather panel.
            with _refresh_lock:
                _refresh_in_flight.discard(key)
    else:
        _refresh_cache_key(key, url, ttl_s, headers, reducer)


def fetch_with_cache(
    session: Session, key: str, url: str, ttl_s: int, headers: dict | None = None,
    reducer=None, cold_nonblocking: bool = False,
) -> tuple[str | None, bool, bool]:
    """(text, stale, fresh).

    A page load can hit several expired cache keys at once, and each one used
    to block the request on a live fetch with a 10s timeout -- 5.5s observed
    for a handful of expired keys, and an NWS outage turned that into minutes.
    So an expired key that still has a cached copy is answered from that copy
    IMMEDIATELY, and a refresh of just that key is kicked off behind the
    response (REFRESH_IN_BACKGROUND=True: a daemon thread; False: inline,
    the test seam -- see tests/conftest.py). Only a key with NOTHING cached
    yet (first boot, before anything has ever been fetched) blocks the caller,
    because there is nothing else it could possibly serve.

    `fresh` is True only when a live HTTP call actually happened and
    succeeded ON THIS CALL -- which after the above is now essentially "first
    boot" or REFRESH_IN_BACKGROUND=False. Callers that used to persist a
    snapshot per fetch (StormSnapshot) can no longer use `fresh` to mean "new
    data arrived this request"; see `_snapshot_changed` instead.

    `reducer` (bytes -> str) is for a source that is binary or far bigger than
    anything worth caching (the gzipped a-deck): the download is handed to it
    and only ITS output is cached, on every path. A reducer that raises counts
    as a failed fetch, so a previous good payload is never overwritten.

    `cold_nonblocking` is for an OPTIONAL source (model guidance) whose absence
    is not worth making anyone wait for: with nothing cached it starts the
    fetch behind the response and answers None now, instead of blocking the
    page and the API on a slow or dead host. A failed attempt is not retried
    for COLD_RETRY_COOLDOWN_S."""
    cached, expired, over_expired = _cache_get(session, key)
    if cached is not None and not expired:
        return cached, False, False

    if cached is None and cold_nonblocking:
        with _refresh_lock:
            if time.monotonic() < _cold_retry_after.get(key, 0.0):
                return None, True, False
        _start_refresh(key, url, ttl_s, headers, reducer)
        if REFRESH_IN_BACKGROUND:
            return None, False, False
        cached, _, _ = _cache_get(session, key)  # inline (test seam): it already ran
        return cached, cached is None, cached is not None

    if cached is not None:
        _start_refresh(key, url, ttl_s, headers, reducer)
        # `over_expired`, not True: an ordinarily-expired copy is minutes old
        # with its replacement already on the way, and reporting it stale
        # would light the "using cached data" badges on every routine TTL
        # expiry. The badge is reserved for a copy a full refresh cycle
        # overdue -- which means the refreshes themselves keep failing.
        return cached, over_expired, False

    try:
        text = _fetch_cacheable(url, headers, reducer) if reducer else _fetch_live(url, headers)
        _cache_set(session, key, text, ttl_s)
        return text, False, True
    except Exception as exc:  # noqa: BLE001 -- any failure degrades, never raises
        log.warning("weather fetch failed for %s: %s", url, exc)
        return None, True, False


# ------------------------------------------------------------------ threat


def track_error_for_lead_hours(hours: float) -> float:
    """Linear interpolation over NHC's published average error table. Flat
    at the table's edges: 0 at t=0 scaling up to the 12h figure, held at the
    72h figure for anything further out (no data to extrapolate further)."""
    if hours <= 0:
        return 0.0
    keys = sorted(TRACK_ERROR_MI)
    if hours <= keys[0]:
        return TRACK_ERROR_MI[keys[0]] * (hours / keys[0])
    if hours >= keys[-1]:
        return float(TRACK_ERROR_MI[keys[-1]])
    for lo, hi in zip(keys, keys[1:]):
        if lo <= hours <= hi:
            frac = (hours - lo) / (hi - lo)
            return TRACK_ERROR_MI[lo] + frac * (TRACK_ERROR_MI[hi] - TRACK_ERROR_MI[lo])
    return float(TRACK_ERROR_MI[keys[-1]])  # pragma: no cover -- unreachable given the checks above


def classify_threat(
    effective_mi: float, lead_hours: float, wind_kt: int | None,
    nws_warning: bool = False, nws_watch: bool = False,
) -> str:
    """severe <=50mi or an active Warning; high <=100mi&lead<=72h or a Watch;
    elevated <=200mi&lead<=96h; watch <=400mi; else none. Cat3+ (wind>=96kt)
    at closest approach bumps one level. Layered least-to-most-severe so each
    stricter check only ever upgrades, never downgrades, the running level."""
    level = "none"
    if effective_mi <= 400:
        level = "watch"
    if effective_mi <= 200 and lead_hours <= 96:
        level = "elevated"
    if effective_mi <= 100 and lead_hours <= 72:
        level = "high"
    if effective_mi <= 50:
        level = "severe"

    if nws_watch and THREAT_LEVELS.index(level) < THREAT_LEVELS.index("high"):
        level = "high"
    if nws_warning:
        level = "severe"

    if wind_kt is not None and wind_kt >= 96:
        idx = min(THREAT_LEVELS.index(level) + 1, len(THREAT_LEVELS) - 1)
        level = THREAT_LEVELS[idx]
    return level


def assess_track(track_points: list[dict], home_lat: float, home_lon: float, now: datetime) -> dict:
    """Pure geometry: closest approach, lead time, and the error-adjusted
    'effective' distance threat is judged on. No I/O, so synthetic tracks can
    exercise every threshold directly."""
    if not track_points:
        return {
            "closest_mi": None, "closest_at": None, "closest_point": None,
            "effective_mi": None, "lead_hours": None, "wind_kt_at_closest": None,
        }
    samples = geo.interpolate_track(track_points)
    best = min(samples, key=lambda s: geo.haversine_mi(home_lat, home_lon, s["lat"], s["lon"]))
    closest_mi = geo.haversine_mi(home_lat, home_lon, best["lat"], best["lon"])
    lead_hours = max(0.0, (best["valid_at"] - now).total_seconds() / 3600)
    effective_mi = max(0.0, closest_mi - track_error_for_lead_hours(lead_hours))
    return {
        "closest_mi": round(closest_mi, 1), "closest_at": best["valid_at"],
        "closest_point": {"lat": best["lat"], "lon": best["lon"], "wind_kt": best.get("wind_kt")},
        "effective_mi": round(effective_mi, 1), "lead_hours": round(lead_hours, 1),
        "wind_kt_at_closest": best.get("wind_kt"),
    }


def _graphic_url(graphics_html: str, slug: str) -> str | None:
    """Full-size URL for one NHC product on a storm's graphics page. See the
    STORM_GRAPHICS comment for the "_sm+png -> +png" transform this reverses."""
    pat = re.compile(
        r"(/storm_graphics/\w+/refresh/\w+_" + re.escape(slug) + r")_sm\+png/(\d+)_"
        + re.escape(slug) + r"_sm\.png"
    )
    m = pat.search(graphics_html)
    if not m:
        return None
    path_prefix, timestamp = m.groups()
    return f"https://www.nhc.noaa.gov{path_prefix}+png/{timestamp}_{slug}.png"


def extract_storm_graphics(graphics_html: str) -> dict:
    """{key: {"url", "label"}} for every product found on the page, in
    STORM_GRAPHICS order. A product NHC didn't issue for this storm (no surge
    threat -> no surge graphic) is simply absent, never a broken image."""
    out: dict = {}
    for key, slug, label in STORM_GRAPHICS:
        url = _graphic_url(graphics_html, slug)
        if url:
            out[key] = {"url": url, "label": label}
    return out


def extract_cone_image_url(graphics_html: str) -> str | None:
    """Kept as a named helper (the cone is the one graphic other code and the
    StormSnapshot column single out); delegates to the general extractor."""
    return _graphic_url(graphics_html, "5day_cone")


def saffir_simpson(wind_kt: int | None) -> dict | None:
    """Plain-English intensity from max sustained wind. NHC's own thresholds,
    in knots; mph is what a human actually pictures, so return both."""
    if wind_kt is None:
        return None
    mph = round(wind_kt * 1.15078)
    if wind_kt < 34:
        cat, label = None, "Tropical Depression"
    elif wind_kt < 64:
        cat, label = None, "Tropical Storm"
    elif wind_kt < 83:
        cat, label = 1, "Category 1 hurricane"
    elif wind_kt < 96:
        cat, label = 2, "Category 2 hurricane"
    elif wind_kt < 113:
        cat, label = 3, "Category 3 hurricane"
    elif wind_kt < 137:
        cat, label = 4, "Category 4 hurricane"
    else:
        cat, label = 5, "Category 5 hurricane"
    return {"category": cat, "label": label, "mph": mph, "kt": wind_kt}


# NHC classification codes for a system that is not yet a tropical storm: a
# disturbance, a tropical/subtropical depression, a remnant low, or a potential
# tropical cyclone NHC has started advising on but not yet named. Matched on the
# code rather than on wind speed because a PTC often has no intensity published
# yet, and "unknown wind" must not read as "not a storm".
PRE_STORM_CLASSES = frozenset({"DB", "LO", "TD", "SD", "PTC", "STD", "EX", "WV"})


def is_development(storm: dict) -> bool:
    """Whether a system is still a 'development' rather than a named storm.

    Classification first, wind as the fallback: 34kt is the tropical-storm
    threshold, so anything below it is pre-storm regardless of how NHC labelled
    it, and anything at or above is a real storm even if the code is unfamiliar.
    """
    code = (storm.get("classification") or "").strip().upper()
    if code:
        return code in PRE_STORM_CLASSES
    wind = storm.get("intensity_kt")
    return wind is not None and wind < 34


def feels_like(temp_f: int | None, humidity: int | None) -> int | None:
    """Heat index for one hour, or None when there is nothing to say.

    The NWS narrative already carries "heat index values as high as 102", but
    only as prose, once, for a whole day. This is the same number per HOUR,
    which is the version worth planning around here -- 93 degrees at 40%
    humidity and 93 at 70% are different afternoons.

    None rather than a number in three cases, all of them "this would be noise":
    missing data, below 80F where the regression diverges from reality, and
    within a degree or two of the air temperature, where "feels like 88" next to
    an 87 tells you nothing you can't already see.
    """
    if temp_f is None or humidity is None or temp_f < 80:
        return None
    index = int(round(_heat_index_f(float(temp_f), float(humidity))))
    return index if index - temp_f >= 2 else None


def build_sparkline(values: list[float | None], width: int = 240, height: int = 44, pad: int = 4) -> dict | None:
    """Inline-SVG polyline of a distance-over-time series. Y is inverted so a
    smaller distance (storm getting closer -- the thing you care about) plots
    HIGHER, making an upward line read intuitively as 'trending toward home'.
    Returns None for fewer than 2 real points -- no trend to draw yet."""
    pts = [v for v in values if v is not None]
    if len(pts) < 2:
        return None
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    n = len(pts)
    coords = []
    for i, v in enumerate(pts):
        x = pad + (width - 2 * pad) * (i / (n - 1))
        y = pad + (height - 2 * pad) * ((v - lo) / span)  # v=lo -> y=pad (top)
        coords.append(f"{x:.1f},{y:.1f}")
    return {
        "points": " ".join(coords), "width": width, "height": height,
        "first": round(pts[0], 1), "last": round(pts[-1], 1),
        "min": round(lo, 1), "max": round(hi, 1),
        "direction": "closer" if pts[-1] < pts[0] else ("farther" if pts[-1] > pts[0] else "flat"),
    }


def storm_trend(session: Session, storm_id: str, limit: int = 24) -> list[dict]:
    """Recent closest-approach snapshots for one storm, oldest-first, so the UI
    can show whether successive advisories are pulling the track toward home or
    away -- more decision-useful than any single current number."""
    rows = session.scalars(
        select(StormSnapshot)
        .where(StormSnapshot.storm_id == storm_id)
        .order_by(StormSnapshot.captured_at.desc())
        .limit(limit)
    ).all()
    return [
        {
            "captured_at": ensure_utc(r.captured_at).isoformat() if r.captured_at else None,
            "closest_mi": r.closest_mi, "effective_mi": r.effective_mi,
            "threat_level": r.threat_level,
        }
        for r in reversed(rows)
    ]


def _parse_mph(text: str | None) -> int | None:
    """NWS wind fields are strings like "10 mph" or "15 to 25 mph". Take the
    highest number present -- the gustier end of a range is what crosses a
    tropical-storm/hurricane-force threshold first."""
    if not text:
        return None
    nums = [int(n) for n in re.findall(r"\d+", text)]
    return max(nums) if nums else None


TS_FORCE_MPH = 39
HURRICANE_FORCE_MPH = 74


def build_wind_timeline(periods: list[dict]) -> dict:
    """Home's own next-48h wind/gust outlook from the NWS hourly gridpoint, plus
    when (if ever) it first crosses tropical-storm- and hurricane-force. Answers
    'when does it actually hit MY house', which the storm-centric cone can't."""
    points = []
    peak_gust = None
    ts_onset = None
    hurricane_onset = None
    for p in periods[:48]:
        mph = _parse_mph(p.get("windSpeed"))
        gust = _parse_mph(p.get("windGust"))
        t = p.get("startTime")
        if gust is not None:
            peak_gust = gust if peak_gust is None else max(peak_gust, gust)
        highest = max([x for x in (mph, gust) if x is not None], default=None)
        if highest is not None:
            if highest >= TS_FORCE_MPH and ts_onset is None:
                ts_onset = t
            if highest >= HURRICANE_FORCE_MPH and hurricane_onset is None:
                hurricane_onset = t
        points.append({"time": t, "mph": mph, "gust": gust, "short": p.get("shortForecast")})
    # Sample every 3rd hour to keep the strip readable across ~48h.
    return {
        "points": points[::3], "peak_gust": peak_gust,
        "ts_onset": ts_onset, "hurricane_onset": hurricane_onset,
    }


# Worst-first. An alert with no severity at all (NWS omits it on a handful of
# message types) sorts last, not first -- a blank field is not license to lead
# the page with it ahead of an actual Extreme.
_ALERT_SEVERITY_RANK = {"extreme": 0, "severe": 1, "moderate": 2, "minor": 3}


def _alert_sort_key(alert: dict) -> tuple:
    rank = _ALERT_SEVERITY_RANK.get((alert.get("severity") or "").lower(), 4)
    # Onset sorts ascending WITHIN a severity band -- of two Warnings, the one
    # about to start is the one worth reading first. Alerts miss an onset
    # (some NWS product types don't set one) fall back to effective, and a
    # blank string sorts before any real timestamp, which just means "unknown
    # start" doesn't jump the queue ahead of a dated one -- it stays where an
    # empty string always sorts, first, which is an acceptable default for a
    # field NWS didn't give us.
    return (rank, alert.get("onset") or alert.get("effective") or "")


def parse_nws_alerts(data: dict | None) -> dict:
    features = (data or {}).get("features") or []
    alerts = []
    for f in features:
        props = f.get("properties", {}) or {}
        alerts.append({
            "event": props.get("event", ""),
            "headline": props.get("headline", ""),
            "severity": props.get("severity", ""),
            "urgency": props.get("urgency", ""),
            "certainty": props.get("certainty", ""),
            "area": props.get("areaDesc", ""),
            "effective": props.get("effective"),
            # "onset" is when the hazard actually starts -- "effective" is
            # only when NWS issued the product, which can be hours earlier
            # for a Watch. Fall back to effective for the few alert types
            # that omit onset, rather than showing a blank start time.
            "onset": props.get("onset") or props.get("effective"),
            "expires": props.get("expires"),
            # Same idea for the end: "ends" is the hazard's own end time;
            # "expires" is when the PRODUCT expires, which some alert types
            # set well past the actual event to cover a possible update.
            "ends": props.get("ends") or props.get("expires"),
            "senderName": props.get("senderName", ""),
            "description": props.get("description", ""),
            "instruction": props.get("instruction"),
        })
    # Worst-first, soonest-first within a severity -- see _alert_sort_key.
    alerts.sort(key=_alert_sort_key)
    events = [a["event"] for a in alerts]
    headlines = [a["headline"] for a in alerts if a["headline"]]
    return {
        "warning": any("WARNING" in e.upper() for e in events),
        "watch": any("WATCH" in e.upper() for e in events),
        "events": events,
        "headlines": headlines,
        "alerts": alerts,
    }


# ------------------------------------------------------- presentation shaping
#
# The numbers NWS returns are correct but shapeless. Everything below turns them
# into the handful of values a polished forecast actually draws: an angle for a
# wind arrow, a position on a track for a temperature, a path for a curve. It
# lives here rather than in the template because it is arithmetic, and because
# arithmetic in a Jinja expression is where subtle wrongness hides.

# Compass point -> degrees the arrow is ROTATED. The glyph points up (north) at
# 0, and wind is reported by where it comes FROM, so blowing-to is +180.
WIND_DEGREES = {
    "N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5,
    "SE": 135, "SSE": 157.5, "S": 180, "SSW": 202.5, "SW": 225, "WSW": 247.5,
    "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5,
}


def wind_rotation(direction: str | None) -> int | None:
    """Degrees to rotate an upward-pointing arrow so it shows where the wind is
    GOING. Returns None for an unknown direction so the template can omit the
    arrow rather than draw a confidently wrong one pointing north."""
    if not direction:
        return None
    deg = WIND_DEGREES.get(direction.strip().upper())
    return None if deg is None else int((deg + 180) % 360)


def _position(value: float, low: float, high: float) -> float:
    """Where `value` sits between low and high, as a 0-100 percentage."""
    span = (high - low) or 1.0
    return max(0.0, min(100.0, ((value - low) / span) * 100.0))


def add_day_ranges(days: list[dict]) -> list[dict]:
    """Give each day the geometry for a temperature range bar: where its low
    starts and how wide its span is, as percentages of the WHOLE WEEK's range.

    This is what makes a seven-day forecast readable at a glance -- a warm day
    is a bar sitting to the right, a cold snap is one sitting left -- and it only
    works if every bar shares one scale, which is why it's computed across the
    whole list rather than per row.
    """
    temps = [t for d in days for t in (d.get("high"), d.get("low")) if t is not None]
    if not temps:
        return days

    week_low, week_high = min(temps), max(temps)
    for day in days:
        low, high = day.get("low"), day.get("high")
        if low is None and high is None:
            day["bar"] = None
            continue
        # A day with only one of the two (today, after its high has passed)
        # still gets a mark rather than being dropped from the scale.
        lo = low if low is not None else high
        hi = high if high is not None else low
        start = _position(lo, week_low, week_high)
        end = _position(hi, week_low, week_high)
        day["bar"] = {
            "left": round(start, 1),
            "width": round(max(end - start, 1.5), 1),
            # Today after its high has passed knows only one temperature. Drawn
            # as a dot rather than a one-pixel bar, which reads as a truncated
            # range instead of "this is the single figure there is".
            "point": low is None or high is None,
            "week_low": week_low, "week_high": week_high,
        }
    return days


def build_temp_curve(hourly: list[dict], width: int = 640, height: int = 64) -> dict | None:
    """An SVG path of the next 24 hours' temperature, plus the points to label.

    Drawn as an area under a line: a curve says "warming through the afternoon"
    in one glance, which twenty-four numbers in a column never will, however
    neatly they are typeset.
    """
    points = [(i, h["temp"]) for i, h in enumerate(hourly) if h.get("temp") is not None]
    if len(points) < 2:
        return None

    temps = [t for _, t in points]
    lo, hi = min(temps), max(temps)
    pad = 10
    n = len(hourly) - 1 or 1

    coords = []
    for i, temp in points:
        x = (i / n) * width
        # Inverted: hotter is higher on screen.
        y = pad + (height - 2 * pad) * (1 - (temp - lo) / ((hi - lo) or 1))
        coords.append((round(x, 1), round(y, 1)))

    line = " ".join(f"{x},{y}" for x, y in coords)
    area = f"{coords[0][0]},{height} " + line + f" {coords[-1][0]},{height}"
    return {
        "line": line, "area": area, "width": width, "height": height,
        "low": lo, "high": hi,
        "low_at": min(points, key=lambda p: p[1])[0],
        "high_at": max(points, key=lambda p: p[1])[0],
    }


def _clock(iso_local: str | None) -> str | None:
    """"2026-07-28T06:50" -> "6:50 AM". No timezone conversion: the value is
    already local to the place being asked about."""
    if not iso_local:
        return None
    try:
        return strftime(datetime.fromisoformat(iso_local), "%-I:%M %p")
    except (ValueError, TypeError):
        return None


def fetch_sun(session: Session, lat: float, lon: float) -> dict:
    """Sunrise, sunset and peak UV for today. Open-Meteo again -- keyless, and
    already the source for air quality, so no new dependency."""
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={round(lat, 4)}"
        f"&longitude={round(lon, 4)}&daily=sunrise,sunset,uv_index_max"
        "&timezone=auto&forecast_days=1"
    )
    raw, _, _ = fetch_with_cache(session, f"sun:{nws_point(lat, lon)}", url, SUN_TTL)
    if not raw:
        return {}
    try:
        daily = json.loads(raw)["daily"]
        return {
            # Formatted HERE, not by the local_time filter. We asked for
            # timezone=auto, so these come back already in the location's own
            # clock with no offset attached -- and local_time assumes UTC, so
            # running them through it shifted sunrise to 2:50 AM.
            "sunrise": _clock(daily["sunrise"][0]),
            "sunset": _clock(daily["sunset"][0]),
            "uv_max": daily.get("uv_index_max", [None])[0],
        }
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return {}


# --------------------------------------------------------------- month ahead
#
# NOT to be confused with `outlook` elsewhere in this module, which is the NHC
# Tropical Weather Outlook -- a different thing entirely.
#
# The month ahead, in two halves. See MONTH_FORECAST_DAYS for why it cannot
# be one: past about two weeks there is no forecast to show, only what the
# date is usually like. Both halves carry the same three numbers -- high, low,
# chance of rain -- and every row says which half it came from, because a
# normal drawn like a forecast is a lie told in a chart.


def _local_today() -> date:
    return utcnow().date()


def fetch_long_forecast(session: Session, lat: float, lon: float) -> list[dict]:
    """Open-Meteo's daily forecast, as far ahead as it will go.

    Open-Meteo rather than NWS because NWS's gridpoint product stops at seven
    days; this is the same keyless API already behind sunrise and air quality.
    """
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={round(lat, 4)}"
        f"&longitude={round(lon, 4)}"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
        "&timezone=auto&temperature_unit=fahrenheit"
        f"&forecast_days={MONTH_FORECAST_DAYS}"
    )
    raw, _, _ = fetch_with_cache(session, f"month_ahead:{nws_point(lat, lon)}", url, MONTH_AHEAD_TTL)
    if not raw:
        return []
    try:
        daily = json.loads(raw)["daily"]
        rows = []
        for date, high, low, pop in zip(
            daily["time"], daily["temperature_2m_max"],
            daily["temperature_2m_min"], daily["precipitation_probability_max"],
        ):
            rows.append({
                "date": date,
                "high": round(high) if high is not None else None,
                "low": round(low) if low is not None else None,
                "pop": round(pop) if pop is not None else None,
                "kind": "forecast",
            })
        return rows
    except (json.JSONDecodeError, KeyError, TypeError):
        return []


def _normals_range(today: date) -> tuple[str, str]:
    """The ten full calendar years before this one."""
    last = today.year - 1
    return f"{last - NORMALS_YEARS + 1}-01-01", f"{last}-12-31"


def normals_by_day(raw: str | None) -> dict[tuple[int, int], dict]:
    """Observed history -> what each calendar date is normally like here.

    Keyed by (month, day). Each date pools every observation within
    NORMALS_WINDOW_DAYS of it in every year available, which is what makes the
    numbers steady: one year's cold snap on the 14th should not make the 14th
    colder than the 13th and the 15th for ever after.
    """
    if not raw:
        return {}
    try:
        daily = json.loads(raw)["daily"]
        dates = daily["time"]
        highs, lows = daily["temperature_2m_max"], daily["temperature_2m_min"]
        rain = daily["precipitation_sum"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return {}

    buckets: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    for iso, high, low, precip in zip(dates, highs, lows, rain):
        if high is None or low is None:
            continue
        try:
            day = date.fromisoformat(iso)
        except (TypeError, ValueError):
            continue
        # Every observation counts towards the days around it as well as its
        # own, so a date's normal is a week of weather rather than one reading.
        for offset in range(-NORMALS_WINDOW_DAYS, NORMALS_WINDOW_DAYS + 1):
            near = day + timedelta(days=offset)
            buckets.setdefault((near.month, near.day), []).append(
                (high, low, precip or 0.0)
            )

    out: dict[tuple[int, int], dict] = {}
    for key, seen in buckets.items():
        if not seen:
            continue
        wet = sum(1 for _, _, precip in seen if precip >= NORMALS_WET_INCHES)
        highs = sorted(h for h, _, _ in seen)
        lows = sorted(low for _, low, _ in seen)
        out[key] = {
            "high": round(sum(highs) / len(highs)),
            "low": round(sum(lows) / len(lows)),
            "pop": round(100 * wet / len(seen)),
            # How much the date actually VARIES, which is the thing an average
            # hides and the thing worth knowing: a 72-degree average day that
            # has run 61 to 80 is a different proposition from an 86 that has
            # run 83 to 90. Trimmed to the middle 80% so one freak year does
            # not set the width.
            "usual_low": round(lows[int(0.1 * len(lows))]),
            "usual_high": round(highs[int(0.9 * len(highs)) - 1]),
            "samples": len(seen),
        }
    return out


def fetch_normals(session: Session, lat: float, lon: float) -> dict[tuple[int, int], dict]:
    """Ten years of daily observations for this spot, averaged per date.

    One request for the whole decade rather than one per date: it is ~100KB
    answered in about a second, cached for a month, and the alternative is ten
    round trips for the same numbers.
    """
    start, end = _normals_range(_local_today())
    url = (
        f"https://archive-api.open-meteo.com/v1/archive?latitude={round(lat, 4)}"
        f"&longitude={round(lon, 4)}&start_date={start}&end_date={end}"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum"
        "&timezone=auto&temperature_unit=fahrenheit&precipitation_unit=inch"
    )
    raw, _, _ = fetch_with_cache(
        session, f"normals:{nws_point(lat, lon)}:{start}", url, NORMALS_TTL
    )
    return normals_by_day(raw)


def build_month_ahead(session: Session, lat: float, lon: float) -> dict:
    """The 30-day strip: forecast for as long as there is one, then normals.

    Never raises and never half-renders: if the forecast half is missing there
    is nothing worth showing at all, and if only the normals are missing the
    strip is simply shorter and says so.
    """
    days = fetch_long_forecast(session, lat, lon)
    if not days:
        return {"available": False, "days": [], "forecast_days": 0, "normal_days": 0}

    normals = fetch_normals(session, lat, lon)
    last = date.fromisoformat(days[-1]["date"])
    for step in range(1, MONTH_TOTAL_DAYS - len(days) + 1):
        day = last + timedelta(days=step)
        # Feb 29 has no normal of its own in most decades; the 28th's stands in
        # rather than leaving a hole in the middle of the strip.
        normal = normals.get((day.month, day.day)) or normals.get((2, 28) if (day.month, day.day) == (2, 29) else None)
        if not normal:
            continue
        days.append({
            "date": day.isoformat(),
            "high": normal["high"], "low": normal["low"], "pop": normal["pop"],
            "usual_low": normal["usual_low"], "usual_high": normal["usual_high"],
            "kind": "normal",
        })

    days = add_day_ranges(days)
    # The band behind a normal's bar: where that date's middle 80% of observed
    # highs and lows sits, on the same scale the bars already use. Drawn behind
    # the average rather than instead of it, so the row says "usually this,
    # anywhere in here" in one glance.
    for day in days:
        band = None
        if day["kind"] == "normal" and day.get("bar"):
            scale_low, scale_high = day["bar"]["week_low"], day["bar"]["week_high"]
            start = _position(day["usual_low"], scale_low, scale_high)
            end = _position(day["usual_high"], scale_low, scale_high)
            band = {"left": round(start, 1), "width": round(max(end - start, 1.5), 1)}
        day["band"] = band

    forecast_days = sum(1 for d in days if d["kind"] == "forecast")
    return {
        "available": True,
        "days": days,
        "forecast_days": forecast_days,
        "normal_days": len(days) - forecast_days,
        "normals_years": NORMALS_YEARS,
    }


# ------------------------------------------------------------------ allergens
#
# Two sources because neither alone answers the question:
#
#   pollen.com   real US pollen index (0-12) with the actual triggers named --
#                which is what "allergens" means to a person -- but it is an
#                UNOFFICIAL endpoint keyed by ZIP, so it can vanish without
#                notice and doesn't exist for a location with no ZIP.
#   Open-Meteo   official, keyless, worldwide AQI + particulates. Its pollen
#                fields are CAMS-Europe only and come back null in the US
#                (verified for the seeded home location), so it can't replace
#                the above -- but it
#                is the dependable half and the fallback when pollen.com is out.
#
# Both degrade to None. An allergy number nobody can act on is not worth a 500.

AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
POLLEN_URL = "https://www.pollen.com/api/forecast/current/pollen"

# pollen.com's own 0-12 scale, and the words it uses for each band.
POLLEN_BANDS = [
    (2.4, "Low"), (4.8, "Low-Medium"), (7.2, "Medium"), (9.6, "Medium-High"),
    (12.0, "High"),
]

# EPA breakpoints. Same idea: the number means nothing without the word.
AQI_BANDS = [
    (50, "Good"), (100, "Moderate"), (150, "Unhealthy for sensitive groups"),
    (200, "Unhealthy"), (300, "Very unhealthy"), (10_000, "Hazardous"),
]


def _band(value: float | None, bands: list[tuple[float, str]]) -> str | None:
    if value is None:
        return None
    for ceiling, label in bands:
        if value <= ceiling:
            return label
    return bands[-1][1]


def pollen_level(index: float | None) -> str | None:
    return _band(index, POLLEN_BANDS)


def aqi_level(aqi: int | None) -> str | None:
    return _band(aqi, AQI_BANDS)


def parse_pollen(payload: str | None) -> dict | None:
    """pollen.com returns yesterday/today/tomorrow periods with an index and the
    plants driving it. Today's is what the page shows; tomorrow's is what makes
    it actionable ("worse tomorrow" is the useful part)."""
    if not payload:
        return None
    try:
        location = json.loads(payload).get("Location") or {}
        periods = {p.get("Type"): p for p in location.get("periods") or []}
    except (json.JSONDecodeError, AttributeError, TypeError):
        return None

    today = periods.get("Today") or {}
    tomorrow = periods.get("Tomorrow") or {}
    index = today.get("Index")
    if index is None:
        return None

    return {
        "index": index,
        "level": pollen_level(index),
        "triggers": [t.get("Name") for t in (today.get("Triggers") or []) if t.get("Name")],
        "tomorrow_index": tomorrow.get("Index"),
        "tomorrow_level": pollen_level(tomorrow.get("Index")),
        "place": location.get("DisplayLocation"),
    }


def fetch_allergens(session: Session, lat: float, lon: float, zip_code: str | None) -> dict:
    """{"available": bool, "pollen": {...}|None, "air": {...}|None}."""
    out: dict = {"available": False, "pollen": None, "air": None, "stale": False}

    point = nws_point(lat, lon)
    aq_url = (
        f"{AIR_QUALITY_URL}?latitude={round(lat, 4)}&longitude={round(lon, 4)}"
        "&current=us_aqi,pm2_5,pm10&timezone=auto"
    )
    raw_aq, aq_stale, _ = fetch_with_cache(session, f"air_quality:{point}", aq_url, AIR_QUALITY_TTL)
    if raw_aq:
        try:
            current = json.loads(raw_aq).get("current") or {}
            aqi = current.get("us_aqi")
            if aqi is not None:
                out["air"] = {
                    "aqi": round(aqi), "level": aqi_level(aqi),
                    "pm2_5": current.get("pm2_5"), "pm10": current.get("pm10"),
                }
                out["available"] = True
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass
    out["stale"] = aq_stale

    if zip_code:
        # pollen.com 403s without a browser-ish Referer -- it is a site endpoint,
        # not a documented API, and this is the one header it insists on.
        raw_pollen, pollen_stale, _ = fetch_with_cache(
            session, f"pollen:{zip_code}", f"{POLLEN_URL}/{zip_code}", POLLEN_TTL,
            headers={"Referer": f"https://www.pollen.com/forecast/current/pollen/{zip_code}"},
        )
        parsed = parse_pollen(raw_pollen)
        if parsed:
            out["pollen"] = parsed
            out["available"] = True
            out["stale"] = out["stale"] or pollen_stale

    return out


# ------------------------------------------------------------------- basins
#
# Since v1.23 the hurricane outlook follows home longitude to exactly one of
# NHC's three basins (nhc_two.basin_for_home). Settings can ADD to that: two
# checkboxes, "East coast hurricanes (Atlantic)" and "West coast hurricanes
# (Pacific)", stored as one kv_setting so there's one row to read fresh per
# call rather than two (the same reasoning as home_coords() itself). The
# internal storage keeps three basin keys (atl/epac/cpac) even though the UI
# only ever shows two checkboxes: Central Pacific (Hawaii) storms matter to
# the same person who checked "West coast" for California/Baja systems, and
# NHC's own EPac/CPac split at -140 longitude is a distinction nobody outside
# NHC forecasters is asking this dashboard to expose. Checking "West coast"
# turns on both epac and cpac; there is no way to get one without the other.
WEATHER_BASINS_KEY = "weather_basins"


def basin_checkbox_state(session: Session) -> dict[str, bool]:
    """{"atl": bool, "epac": bool} exactly as Settings' two checkboxes need
    it -- "epac" here doubles as "West coast" (it always drags cpac with it;
    see the module note above), so this is the one place besides
    selected_extra_basins() that needs to know that mapping."""
    row = session.get(KVSetting, WEATHER_BASINS_KEY)
    cfg = row.value if row and isinstance(row.value, dict) else {}
    return {"atl": bool(cfg.get("atl")), "epac": bool(cfg.get("epac"))}


def save_basin_checkboxes(session: Session, atl: bool, west_coast: bool) -> None:
    """Persists the two Settings checkboxes. `west_coast` is stored under the
    "epac" key -- see basin_checkbox_state's docstring for why one checkbox
    maps to one stored flag that later expands to two basins."""
    row = session.get(KVSetting, WEATHER_BASINS_KEY)
    value = {"atl": bool(atl), "epac": bool(west_coast)}
    if row is None:
        session.add(KVSetting(key=WEATHER_BASINS_KEY, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()


def selected_extra_basins(session: Session) -> frozenset[str]:
    """The basin keys Settings asks to show IN ADDITION to home's own --
    never a replacement for it (see the "additive, never subtractive" rule in
    _assess_one_storm and get_weather_assessment). Default (both unchecked)
    is the empty set, i.e. today's pre-v1.25 behaviour exactly."""
    cfg = basin_checkbox_state(session)
    extra: set[str] = set()
    if cfg["atl"]:
        extra.add("atl")
    if cfg["epac"]:
        extra.add("epac")
        extra.add("cpac")
    return frozenset(extra)


# --------------------------------------------------------------- orchestration


def _safe_int(value) -> int | None:
    """NHC's JSON gives intensity/pressure as strings ("50", "995"). Coercing
    at the boundary means every downstream consumer (interpolation, Cat3+
    threshold checks, the StormSnapshot.intensity_kt Integer column) gets a
    real int instead of relying on SQLite's lenient type affinity to paper
    over a string that happens to look numeric."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _current_position_point(storm: dict) -> dict | None:
    lat, lon = storm.get("latitudeNumeric"), storm.get("longitudeNumeric")
    if lat is None or lon is None:
        return None
    fetched = storm.get("lastUpdate")
    try:
        valid_at = datetime.fromisoformat(fetched.replace("Z", "+00:00")) if fetched else utcnow()
    except ValueError:
        valid_at = utcnow()
    return {"valid_at": valid_at, "lat": lat, "lon": lon, "wind_kt": _safe_int(storm.get("intensity")), "kind": "current"}


def fetch_model_tracks(session: Session, storm_id) -> dict | None:
    """The reduced model-guidance payload for one storm (see nhc_models), or
    None: invalid id, no deck yet, download/parse failure with nothing cached.
    The cache holds the REDUCED json only; `reducer` runs on the cold path and
    the background refresh alike, and a failure leaves the previous payload."""
    url = nhc_models.adeck_url(storm_id)
    if url is None:
        return None
    text, _, _ = fetch_with_cache(
        session, nhc_models.cache_key(storm_id), url, nhc_models.MODELS_TTL,
        reducer=nhc_models.reduce_gz, cold_nonblocking=True,
    )
    payload = nhc_models.load_payload(text)
    if payload is not None:
        payload["source_url"] = url
    return payload


# CurrentStorms.json product key -> reduced layer name (see nhc_gis).
STORM_LAYER_SOURCES = (
    ("cone", "trackCone"), ("track", "forecastTrack"),
    ("ww", "windWatchesWarnings"), ("wind", "initialWindExtent"),
    ("best", "bestTrackGIS"),
)


def fetch_storm_layers(session: Session, storm: dict) -> dict | None:
    """Reduced NHC GIS layers (cone, forecast track, watches/warnings, wind
    field, best track) for one CurrentStorms.json storm, or None when none is
    available. EVERY layer is independent: a missing product (no warnings in
    effect), a bad URL, a failed or still-downloading fetch drops only that
    layer. The fetches are `cold_nonblocking` -- with nothing cached they start
    behind the response and the layer appears on the next load -- and the cache
    holds only the reduced JSON under `gis:v1:{layer}:{storm}:{advisory}`.
    Advisory-specific KMZ URLs never change, hence the long TTL; the
    best-track URL is constant, hence the short one."""
    sid = storm.get("id")
    sid = sid.strip().lower() if isinstance(sid, str) else ""
    if not nhc_gis.STORM_ID_RE.match(sid):
        return None
    out: dict = {}
    advisory = None
    for layer, product in STORM_LAYER_SOURCES:
        try:
            info = storm.get(product)
            if not isinstance(info, dict):
                continue
            url = nhc_gis.valid_url(info.get("kmzFile"))
            if url is None:
                continue
            adv = nhc_gis.advisory_id(info.get("advNum") if layer != "best" else "best", url)
            ttl = nhc_gis.BEST_TRACK_TTL if layer == "best" else nhc_gis.ADVISORY_TTL
            text, _, _ = fetch_with_cache(
                session, nhc_gis.cache_key(layer, sid, adv), url, ttl,
                reducer=nhc_gis.reducer_for(layer), cold_nonblocking=True,
            )
            data = nhc_gis.load_layer(layer, text)
            if data is not None:
                out[layer] = data
                if layer in ("track", "cone") and info.get("advNum") and advisory is None:
                    advisory = str(info.get("advNum"))
        except Exception as exc:  # noqa: BLE001 -- one layer must never take the others down
            log.warning("storm layer %s unavailable for %s: %s", layer, sid, exc)
    if not out:
        return None
    if advisory:
        out["advisory"] = advisory
    return out


def _assess_one_storm(
    session: Session, storm: dict, home_lat: float, home_lon: float,
    checked_basins: frozenset[str] | None = None,
) -> dict | None:
    current = _current_position_point(storm)
    if current is None:
        return None

    dist_now = geo.haversine_mi(home_lat, home_lon, current["lat"], current["lon"])
    storm_basin = nhc_two.basin_for_home(current["lon"])
    home_basin = nhc_two.basin_for_home(home_lon)
    # A basin someone CHECKED in Settings shows ALL of its storms, distance
    # be damned -- and that includes home's own basin. The first cut of this
    # exempted the home basin from the bypass ("only the EXTRA basins"),
    # which made "East coast hurricanes" a no-op for a Florida home: Dolly,
    # a named Atlantic storm 2,900mi out, sat demoted to the distant-storms
    # one-liner while an equally far Pacific storm showed fully tracked --
    # exactly backwards from what checking the box means. The UNCHECKED home
    # basin keeps the distance cutoff (the pre-checkbox default, a storm off
    # West Africa is not Florida's business until it is), so nothing changes
    # for anyone who never opens Settings.
    in_checked_basin = bool(checked_basins) and storm_basin in checked_basins
    if dist_now > MAX_STORM_DISTANCE_MI and not in_checked_basin:
        return None  # not worth parsing a storm nowhere near Florida

    track = [current]
    raw_advisory = None
    display_advisory = None
    advisory_url = (storm.get("forecastAdvisory") or {}).get("url")
    if advisory_url:
        raw_advisory, _, _ = fetch_with_cache(session, f"advisory:{advisory_url}", advisory_url, ADVISORY_TTL)
        if raw_advisory:
            try:
                # The stripped bulletin text, not the raw HTML page -- what's
                # useful to store/display is the human-readable product (for
                # sanity-checking the parser against real input), not several
                # KB of NHC site nav/header markup wrapped around it.
                display_advisory = strip_html(raw_advisory)
                parsed = parse_advisory(raw_advisory)
            except Exception as exc:  # noqa: BLE001 -- a parser regression must degrade, not 500
                log.warning("advisory parse failed for %s: %s", advisory_url, exc)
                parsed = []
            if parsed:
                # Prefer the JSON current position (more precise / more current
                # than the text product's) over the parsed one for "now".
                track = [current] + [p for p in parsed if p["kind"] != "current"]

    graphics: dict = {}
    graphics_url = (storm.get("forecastGraphics") or {}).get("url")
    if graphics_url:
        raw_graphics, _, _ = fetch_with_cache(session, f"graphics:{graphics_url}", graphics_url, GRAPHICS_TTL)
        if raw_graphics:
            try:
                graphics = extract_storm_graphics(raw_graphics)
            except Exception as exc:  # noqa: BLE001 -- a page-format change must degrade, not 500
                log.warning("graphics extraction failed for %s: %s", graphics_url, exc)
    cone_image_url = (graphics.get("cone") or {}).get("url")

    # Model guidance for the spaghetti map. Strictly optional: any failure
    # here omits the map, never the storm card. Deliberately NOT part of the
    # StormSnapshot (that records the official track only).
    model_tracks = None
    try:
        model_tracks = fetch_model_tracks(session, storm.get("id"))
    except Exception as exc:  # noqa: BLE001 -- a model-feed problem must degrade, not 500
        log.warning("model tracks unavailable for %s: %s", storm.get("id"), exc)

    # NHC GIS layers (cone, track, warnings, wind field, past track) for the
    # same map. Equally optional, equally NOT in the StormSnapshot.
    storm_layers = None
    try:
        storm_layers = fetch_storm_layers(session, storm)
    except Exception as exc:  # noqa: BLE001 -- a GIS problem must degrade, not 500
        log.warning("storm layers unavailable for %s: %s", storm.get("id"), exc)

    assessment = assess_track(track, home_lat, home_lon, utcnow())
    threat = classify_threat(
        assessment["effective_mi"] or 9999, assessment["lead_hours"] or 0,
        assessment["wind_kt_at_closest"],
    )

    return {
        "storm_id": storm.get("id"), "name": storm.get("name"),
        "classification": storm.get("classification"),
        "intensity_kt": _safe_int(storm.get("intensity")), "pressure_mb": _safe_int(storm.get("pressure")),
        "lat": current["lat"], "lon": current["lon"],
        "movement_dir": storm.get("movementDir"), "movement_speed": storm.get("movementSpeed"),
        "advisory_url": advisory_url, "cone_image_url": cone_image_url,
        "graphics": graphics, "track": [
            {**p, "valid_at": p["valid_at"].isoformat()} for p in track
        ],
        "raw_advisory": display_advisory,
        "model_tracks": model_tracks,
        "storm_layers": storm_layers,
        **assessment,
        "closest_at": assessment["closest_at"].isoformat() if assessment["closest_at"] else None,
        "threat_level": threat,
        # Which NHC basin this storm actually sits in, by its OWN longitude --
        # not home's. Distance above is still measured from home (an "in
        # scope because I checked this basin" storm gets an honest, possibly
        # enormous, mileage rather than a fudged one), and the template only
        # bothers labeling this when more than one basin is active at once.
        "basin": storm_basin,
        "basin_label": nhc_two.BASINS[storm_basin]["label"],
    }


def _heat_index_f(temp_f: float, relative_humidity: float) -> float:
    """NWS Rothfusz regression. Only meaningful (and only applied) at temp>=80F
    -- below that, "feels like" is just the actual temperature, no adjustment."""
    t, rh = temp_f, relative_humidity
    hi = (
        -42.379 + 2.04901523 * t + 10.14333127 * rh - 0.22475541 * t * rh
        - 0.00683783 * t * t - 0.05481717 * rh * rh + 0.00122874 * t * t * rh
        + 0.00085282 * t * rh * rh - 0.00000199 * t * t * rh * rh
    )
    # The regression overshoots in dry heat and undershoots in very humid cool
    # air. These are the NWS's own published corrections for those two corners;
    # without them a dry 100F reads several degrees hotter than the NWS's own
    # chart says, which is the chart people compare it against.
    if rh < 13 and 80 <= t <= 112:
        hi -= ((13 - rh) / 4) * math.sqrt((17 - abs(t - 95)) / 17)
    elif rh > 85 and 80 <= t <= 87:
        hi += ((rh - 85) / 10) * ((87 - t) / 5)
    return hi


# NWS RIDGE II serves a per-station animated loop and a latest-frame still at
# fixed paths -- no key, no API call, same public host family as the rest of the
# weather data here. The loop is ~0.5MB, so the page lazy-loads it.
RADAR_BASE = "https://radar.weather.gov"


def nws_point(lat: float, lon: float) -> str:
    """"lat,lon" rounded to 4 decimal places for api.weather.gov.

    NWS caps /points precision and answers a 301 "Adjusting Precision Of Point
    Coordinate" to anything finer. httpx does not follow redirects by default
    and raise_for_status() does not treat a 3xx as an error, so the redirect's
    JSON problem document was being cached AS the forecast payload -- silently
    yielding "no forecast available" rather than any visible failure. Home's
    seeded coordinates have 4 decimals, so this only ever bit geocoded ZIPs,
    which is exactly what the peek feature made reachable.
    """
    return f"{round(lat, 4)},{round(lon, 4)}"


def _radar_urls(station: str | None) -> dict:
    """Radar image URLs for an NWS station id (e.g. "KTBW"). Everything is None
    when the gridpoint has no radar station -- a few coastal/offshore points
    genuinely don't, and a guessed station is worse than no radar at all."""
    if not station:
        return {"radar_station": None, "radar_loop_url": None,
                "radar_still_url": None, "radar_page_url": None}
    return {
        "radar_station": station,
        "radar_loop_url": f"{RADAR_BASE}/ridge/standard/{station}_loop.gif",
        "radar_still_url": f"{RADAR_BASE}/ridge/standard/{station}_0.gif",
        "radar_page_url": f"{RADAR_BASE}/station/{station.lower()}/standard",
    }


def _group_periods_by_day(periods: list[dict]) -> list[dict]:
    """NWS gives 14 alternating day/night periods; the UI wants one row per
    calendar day (high from the daytime period, low from the night period).
    A leading "Tonight" period (when it's already evening) belongs to TODAY's
    date as the low, with no high -- today's daytime high already happened
    and isn't in the forecast anymore, which is correct, not a bug to paper over."""
    days: OrderedDict = OrderedDict()
    for p in periods:
        try:
            date = datetime.fromisoformat(p["startTime"]).date()
        except (KeyError, ValueError):
            continue
        entry = days.setdefault(
            date,
            {
                "date": date.isoformat(), "high": None, "low": None, "pop": 0,
                "short": None, "wind_mph": None, "wind_dir": None,
                "wind_deg": None, "detailed": None,
            },
        )
        temp = p.get("temperature")
        pop = ((p.get("probabilityOfPrecipitation") or {}).get("value")) or 0
        entry["pop"] = max(entry["pop"], pop)
        # Wind from the daytime period when there is one (that's the half of the
        # day a person is actually outside in it); the night period only fills in
        # for a day that has no daytime half left, e.g. a leading "Tonight".
        if p.get("isDaytime") or entry["wind_mph"] is None:
            entry["wind_mph"] = _parse_mph(p.get("windSpeed"))
            entry["wind_dir"] = p.get("windDirection")
            entry["wind_deg"] = wind_rotation(p.get("windDirection"))
        if p.get("isDaytime"):
            entry["high"] = temp
            entry["short"] = p.get("shortForecast")
            entry["detailed"] = p.get("detailedForecast")
        else:
            entry["low"] = temp
            if entry["short"] is None:
                entry["short"] = p.get("shortForecast")
            if entry["detailed"] is None:
                entry["detailed"] = p.get("detailedForecast")
    return list(days.values())[:7]


def _remember_todays_high(session: Session, days: list[dict]) -> None:
    """NWS drops today's daytime period once it's over, so `high` goes from a
    real number to None on the same calendar day it was reported -- the box
    that shows it would flip from "82°" to a dash a few hours after the actual
    high already happened, which reads as broken data rather than as what it
    is (a temperature that's already known, just no longer in the live feed).

    Persisting the last real value seen for TODAY's date in kv_setting, keyed
    to that date, lets the box keep showing the real number for the rest of
    the day. Keyed by date rather than a single fixed key so a value never
    survives into the wrong day: once the date rolls over, today's key is new
    and starts empty until a fresh daytime period reports its own high.
    """
    if not days:
        return
    today = days[0]
    key = f"weather_last_high:{today['date']}"
    if today["high"] is not None:
        row = session.get(KVSetting, key)
        if row is None:
            session.add(KVSetting(key=key, value=today["high"], updated_at=utcnow()))
        else:
            row.value = today["high"]
            row.updated_at = utcnow()
    else:
        row = session.get(KVSetting, key)
        if row is not None and isinstance(row.value, (int, float)):
            today["high"] = row.value

    # Sweep out any earlier date's carried-high now that today has its own key
    # -- this app runs no cron, so cleanup happens opportunistically here.
    stale = session.scalars(
        select(KVSetting).where(
            KVSetting.key.like("weather_last_high:%"), KVSetting.key != key
        )
    ).all()
    for row in stale:
        session.delete(row)


def build_hourly_forecast(periods: list[dict], hours: int = 24) -> list[dict]:
    """The next `hours` hourly gridpoint periods, flattened to exactly what the
    hourly strip shows: temp, what it feels like, humidity, chance of rain, and
    wind speed WITH direction.

    Separate from build_wind_timeline (48h, every 3rd hour, tropical-threshold
    colouring) on purpose: that one answers "when does hurricane-force wind
    reach my house", this one answers "what's this afternoon like". Same source
    payload, different question, so neither has to compromise for the other.
    """
    out = []
    for p in periods[:hours]:
        temp = p.get("temperature")
        humidity = (p.get("relativeHumidity") or {}).get("value")
        out.append({
            "time": p.get("startTime"),
            "temp": temp,
            "pop": ((p.get("probabilityOfPrecipitation") or {}).get("value")) or 0,
            "humidity": humidity,
            # Only set when it is meaningfully hotter than the air temperature
            # -- see feels_like() for what "meaningfully" is doing there.
            "feels_like": feels_like(temp, humidity),
            "wind_mph": _parse_mph(p.get("windSpeed")),
            "wind_dir": p.get("windDirection"),
            "wind_deg": wind_rotation(p.get("windDirection")),
            "short": p.get("shortForecast"),
        })
    return out


def fetch_daily_forecast(session: Session, home_lat: float, home_lon: float) -> dict:
    """Current conditions + a 7-day strip, from NWS's free gridpoint forecast
    -- the same api.weather.gov domain already used for hurricane alerts, no
    new dependency. Degrades to {"available": False} on any failure; this is
    the "everyday" strip, not hurricane-critical, but the same never-500 rule
    applies."""
    point = nws_point(home_lat, home_lon)
    points_url = f"https://api.weather.gov/points/{point}"
    raw_points, points_stale, _ = fetch_with_cache(
        session, f"nws_points:{point}", points_url, NWS_POINTS_TTL
    )
    if not raw_points:
        return {"available": False}

    try:
        props = json.loads(raw_points)["properties"]
        grid_id, grid_x, grid_y = props["gridId"], props["gridX"], props["gridY"]
        forecast_url = props["forecast"]
        hourly_url = props["forecastHourly"]
    except (json.JSONDecodeError, KeyError):
        return {"available": False}

    # The nearest NWS radar for these coordinates, straight out of the same
    # points payload -- so the radar follows the location instead of being a
    # hardcoded "KTBW" that would quietly show Tampa weather to someone
    # viewing a ZIP in another state.
    radar = _radar_urls(props.get("radarStation"))
    # Not the radar image's own age (it's hotlinked, never fetched by this
    # app) -- how long ago THIS gridpoint lookup was made, which is the
    # honest thing the page actually knows and the same lookup the station
    # id itself came from.
    radar["radar_updated_min"] = _cache_age_minutes(session, f"nws_points:{point}")

    raw_forecast, f_stale, _ = fetch_with_cache(session, f"nws_forecast:{grid_id}/{grid_x},{grid_y}", forecast_url, NWS_FORECAST_TTL)
    raw_hourly, h_stale, _ = fetch_with_cache(session, f"nws_hourly:{grid_id}/{grid_x},{grid_y}", hourly_url, NWS_FORECAST_TTL)

    days: list[dict] = []
    if raw_forecast:
        try:
            periods = json.loads(raw_forecast)["properties"]["periods"]
            days = _group_periods_by_day(periods)
            _remember_todays_high(session, days)
            session.commit()
        except (json.JSONDecodeError, KeyError):
            days = []

    current = None
    wind_timeline = None
    hourly: list[dict] = []
    if raw_hourly:
        try:
            hourly_periods = json.loads(raw_hourly)["properties"]["periods"]
            now_period = hourly_periods[0]
            temp = now_period.get("temperature")
            rh = (now_period.get("relativeHumidity") or {}).get("value")
            feels_like = temp
            if temp is not None and rh is not None and temp >= 80:
                feels_like = round(_heat_index_f(temp, rh))
            current = {
                "temp": temp, "feels_like": feels_like, "humidity": round(rh) if rh is not None else None,
                "short": now_period.get("shortForecast"),
                "pop": (now_period.get("probabilityOfPrecipitation") or {}).get("value"),
                "wind_speed": now_period.get("windSpeed"),
                "wind_direction": now_period.get("windDirection"),
                "wind_mph": _parse_mph(now_period.get("windSpeed")),
                "wind_deg": wind_rotation(now_period.get("windDirection")),
                "is_daytime": now_period.get("isDaytime"),
            }
            wind_timeline = build_wind_timeline(hourly_periods)
            # 48h, not 24: the strip shows 12 at a glance and a "Show 48
            # hours" toggle for the rest, so the data has to reach as far as
            # the toggle promises. The temperature curve stays pinned to the
            # first 24 of these (see below) -- it's still labelled "next 24
            # hours" and a 48h curve squeezed into that axis would be lying
            # about its own scale.
            hourly = build_hourly_forecast(hourly_periods, hours=48)
        except (json.JSONDecodeError, KeyError, IndexError):
            current = None

    return {
        "available": current is not None or bool(days),
        "stale": points_stale or f_stale or h_stale,
        "current": current,
        "days": add_day_ranges(days),
        "hourly": hourly,
        "temp_curve": build_temp_curve(hourly[:24]),
        "sun": fetch_sun(session, home_lat, home_lon),
        # The month ahead, below everything else on the page: a forecast for as
        # long as one exists and then what the date is normally like. Its own
        # source (Open-Meteo) because NWS stops at seven days.
        "month_ahead": build_month_ahead(session, home_lat, home_lon),
        "wind_timeline": wind_timeline,
        **radar,
    }


def _snapshot_changed(session: Session, result: dict) -> bool:
    """Content gate for StormSnapshot writes. It used to be `storms_fresh`
    (only write on a genuine new fetch), but the stale-while-revalidate change
    to fetch_with_cache made `fresh` almost never True on a request thread,
    which would have silently stopped the closest-approach trend from
    growing at all. What actually matters is whether the advisory changed --
    and that gate is strictly better anyway: NHC issues a new advisory every
    ~6 hours, but the old code's fetch cycle (a 15-minute cache TTL, hit by
    whichever request happened to land after it expired) wrote a new row on
    each of those cycles regardless, so the trend table was accumulating
    roughly 24 near-duplicate rows per real advisory update."""
    prev = session.scalars(
        select(StormSnapshot)
        .where(StormSnapshot.storm_id == result["storm_id"])
        .order_by(StormSnapshot.id.desc())
        .limit(1)
    ).first()
    if prev is None:
        return True
    return (
        prev.advisory_url != result["advisory_url"]
        or prev.intensity_kt != result["intensity_kt"]
        or prev.classification != result["classification"]
        or prev.lat != result["lat"]
        or prev.lon != result["lon"]
    )


def get_weather_assessment(
    session: Session, coords: tuple[float, float] | None = None,
    zip_for_pollen: str | None = None,
) -> dict:
    """Top-level entry point. Never raises -- on total network failure with no
    cache at all, returns an explicit unavailable/stale payload instead.

    ``coords`` assesses somewhere that is NOT home (the "peek at another ZIP"
    view). That case deliberately does not persist StormSnapshot rows: those
    rows carry closest-approach distances measured from home, and writing one
    computed from a ZIP you were merely curious about would corrupt the trend
    sparkline for the storm you actually care about. Read-only view, read-only
    side effects.
    """
    if coords is None:
        home_lat, home_lon = geo.home_coords(session)
        persist = True
    else:
        home_lat, home_lon = coords
        persist = False

    # Home's own basin always shows; Settings' two checkboxes only ever ADD to
    # it, uniformly whether this call is the real home or a peeked-at ZIP --
    # "show me the West coast too" is a standing preference about the person,
    # not about whichever location happens to be on screen at the moment.
    home_basin = nhc_two.basin_for_home(home_lon)
    extra_basins = selected_extra_basins(session)
    active_basins = frozenset({home_basin}) | extra_basins
    # Home basin first (preserves the pre-v1.25 "outlook" single-dict shape
    # exactly), then whichever of the other two are active, in a fixed order
    # so the page doesn't reshuffle basin cards between requests.
    basin_order = [home_basin] + [b for b in ("atl", "epac", "cpac") if b in active_basins and b != home_basin]

    raw_storms, storms_stale, storms_fresh = fetch_with_cache(
        session, "current_storms", CURRENT_STORMS_URL, CURRENT_STORMS_TTL
    )
    storms_json = []
    if raw_storms:
        try:
            storms_json = json.loads(raw_storms).get("activeStorms", [])
        except (json.JSONDecodeError, AttributeError):
            storms_json = []

    assessed = []
    # Named systems too far away to be worth a full assessment, kept as a
    # one-line acknowledgement. Dropping them entirely made the page claim
    # there were no tropical storms while the outlook map right beside it was
    # drawing CRISTOBAL by name -- the filter was right, the silence was not.
    #
    # Gated on active_basins (home basin, plus whatever Settings has checked),
    # not shown for every named storm on Earth: this list renders inside the
    # "Watching" panel (weather_body.html), right below the developments/
    # invests that already respect the basin checkboxes, so a storm from a
    # basin nobody asked to see must not leak in here either. Before this
    # gate, a Florida home with "West coast" UNCHECKED still saw Pacific
    # storms (Karina, Lowell, ...) listed under Watching as "too far to
    # affect here -- not tracked" one-liners -- true, but not what unchecking
    # the box was supposed to mean. The home basin itself always stays
    # eligible (active_basins always contains it), so a merely-far storm in
    # home's own basin (the original CRISTOBAL case above) is unaffected.
    distant = []
    for storm in storms_json:
        try:
            result = _assess_one_storm(session, storm, home_lat, home_lon, extra_basins)
        except Exception as exc:  # noqa: BLE001
            log.warning("storm assessment failed for %s: %s", storm.get("id"), exc)
            result = None
        if result is None:
            # Why it was skipped: too far to assess, rather than broken. No
            # advisory fetch and no track parsing -- the whole point of the
            # distance cutoff is not doing that work for a storm near the
            # Azores -- so this costs one haversine.
            point = _current_position_point(storm)
            if point and storm.get("name"):
                miles = geo.haversine_mi(home_lat, home_lon, point["lat"], point["lon"])
                storm_basin = nhc_two.basin_for_home(point["lon"])
                if miles > MAX_STORM_DISTANCE_MI and storm_basin in active_basins:
                    distant.append({
                        "name": storm.get("name"),
                        "storm_id": storm.get("id"),
                        "classification": storm.get("classification"),
                        "miles": int(round(miles)),
                        "advisory_url": (storm.get("forecastAdvisory") or {}).get("url"),
                        "basin": storm_basin,
                        "basin_label": nhc_two.BASINS[storm_basin]["label"],
                    })
            continue

        if result is not None:
            assessed.append(result)
            # Gated on content, not on storms_fresh -- see _snapshot_changed.
            # Otherwise every page view while the cache is warm (which is
            # nearly always, now that a stale hit answers instantly and
            # refreshes off-thread) would write an identical duplicate row,
            # defeating the point of a closest-approach trend.
            if persist and _snapshot_changed(session, result):
                session.add(
                    StormSnapshot(
                        storm_id=result["storm_id"], name=result["name"],
                        classification=result["classification"], intensity_kt=result["intensity_kt"],
                        pressure_mb=result["pressure_mb"], lat=result["lat"], lon=result["lon"],
                        movement_dir=result["movement_dir"], movement_speed=result["movement_speed"],
                        advisory_url=result["advisory_url"], cone_image_url=result["cone_image_url"],
                        track=result["track"],
                        closest_mi=result["closest_mi"], effective_mi=result["effective_mi"],
                        closest_at=datetime.fromisoformat(result["closest_at"]) if result["closest_at"] else None,
                        closest_point=result["closest_point"], threat_level=result["threat_level"],
                        raw_advisory=result["raw_advisory"],
                    )
                )

    alert_point = nws_point(home_lat, home_lon)
    nws_url = f"https://api.weather.gov/alerts/active?point={alert_point}"
    raw_nws, nws_stale, _ = fetch_with_cache(
        session, f"nws_alerts:{alert_point}", nws_url, NWS_ALERTS_TTL
    )
    nws_data = None
    if raw_nws:
        try:
            nws_data = json.loads(raw_nws)
        except json.JSONDecodeError:
            nws_data = None
    nws = parse_nws_alerts(nws_data)

    # Re-classify each storm's threat with the NWS flags folded in, and take
    # the worst across all active storms as the overall picture.
    overall = "none"
    for result in assessed:
        result["threat_level"] = classify_threat(
            result["effective_mi"] or 9999, result["lead_hours"] or 0,
            result["wind_kt_at_closest"], nws["warning"], nws["watch"],
        )
        if THREAT_LEVELS.index(result["threat_level"]) > THREAT_LEVELS.index(overall):
            overall = result["threat_level"]

    # Enrich each storm with the plain-English category and the closest-approach
    # trend. The trend query runs after the fresh snapshot above was added to the
    # session, so autoflush includes this cycle's point -- the sparkline is never
    # a step behind the numbers shown right beside it.
    for result in assessed:
        result["saffir"] = saffir_simpson(result.get("intensity_kt"))
        trend = storm_trend(session, result["storm_id"]) if result.get("storm_id") else []
        result["trend"] = trend
        result["sparkline"] = build_sparkline([t["effective_mi"] for t in trend])

    # Partitioned AFTER enrichment so a development carries the same closest
    # approach, trend and sparkline a named storm does -- the compact panel
    # shows less of it, but the data behind it is identical, and one of these
    # becoming a named storm must not change what is known about it.
    developments = [s for s in assessed if is_development(s)]
    named = [s for s in assessed if not is_development(s)]

    # The invests: areas NHC is watching but not yet advising on. These never
    # appear in the storms feed at all, which is the whole reason for reading
    # the outlook -- it is where a storm shows up days before it has an id.
    #
    # home_lat/home_lon here is whichever location is being viewed (home, or
    # a peeked-at ZIP -- see the coords-is-None branch above), same as the
    # radar station and the developments list: "peeking at another ZIP moves
    # the radar too" (weather_body.html) applies equally to which basin's
    # outlook is worth showing next to it.
    try:
        outlooks_by_basin = nhc_two.fetch_invests_multi(session, fetch_with_cache, basin_order)
    except Exception as exc:  # noqa: BLE001 -- never worth a 500
        log.warning("outlook unavailable: %s", exc)
        outlooks_by_basin = {}
        for basin_key in basin_order:
            info = nhc_two.BASINS[basin_key]
            outlooks_by_basin[basin_key] = {
                "available": False, "stale": True, "invests": [],
                "graphic": info["graphic"], "page": info["page"],
                "basin_label": info["label"], "basin": basin_key,
            }

    # An invest that has since been given an id and a track is in BOTH feeds
    # for a while -- the outlook keeps describing AL92 after advisories start.
    # The tracked version knows more, so it wins.
    # An NHC id is basin + number + YEAR ("al922026"), so the part that matches
    # an outlook's "(AL92)" is the FIRST four characters, not the last four --
    # which would compare every storm on earth against the string "2026".
    tracked_ids = {(s.get("storm_id") or "").upper()[:4] for s in assessed}
    invests = [
        {**inv, "basin": basin_key, "basin_label": outlooks_by_basin[basin_key]["basin_label"]}
        for basin_key in basin_order
        for inv in outlooks_by_basin[basin_key]["invests"]
        if not (inv.get("id") and inv["id"].upper() in tracked_ids)
    ]
    # Each basin card only draws its OWN outlook map, and only when there's
    # something on it -- a basin with zero invests gets no map, same rule as
    # the single-basin page always had, just applied per basin now instead of
    # once globally. Overwriting "invests" here (rather than reading the raw
    # per-basin list from outlooks_by_basin) keeps the tracked-storm dedupe
    # above the one source of truth for what counts as "still worth showing".
    outlooks = []
    for basin_key in basin_order:
        entry = dict(outlooks_by_basin[basin_key])
        entry["invests"] = [inv for inv in invests if inv["basin"] == basin_key]
        outlooks.append(entry)
    # Backward-compatible single dict -- home's own basin, same shape this key
    # has always had. Everything that only ever cared about ONE basin (every
    # template and test written before v1.25) keeps working unchanged.
    two = outlooks_by_basin[home_basin]

    # One thing on its own is still worth a full card: it is all that's
    # happening and the page has room. Two or more is when a stack of
    # near-identical cards stops being informative and becomes a wall.
    if len(developments) + len(invests) < 2:
        named, developments = assessed, []

    promote_at = session.get(KVSetting, "hurricane_promote_at")
    promote_threshold = promote_at.value if promote_at else settings.hurricane_promote_at
    promote = THREAT_LEVELS.index(overall) >= THREAT_LEVELS.index(promote_threshold)

    try:
        daily = fetch_daily_forecast(session, home_lat, home_lon)
    except Exception as exc:  # noqa: BLE001 -- the daily strip is a nice-to-have, never worth a 500
        log.warning("daily forecast fetch failed: %s", exc)
        daily = {"available": False}

    # ZIP drives pollen, so a peeked location uses ITS zip, not home's -- showing
    # A local pollen count next to a distant forecast would be worse than
    # showing none at all.
    zip_row = session.get(KVSetting, "home_zip") if coords is None else None
    zip_code = zip_for_pollen or (zip_row.value if zip_row else None)
    try:
        allergens = fetch_allergens(session, home_lat, home_lon, zip_code)
    except Exception as exc:  # noqa: BLE001 -- same rule as everything else here
        log.warning("allergen fetch failed: %s", exc)
        allergens = {"available": False, "pollen": None, "air": None, "stale": True}

    return {
        "available": raw_storms is not None,
        "stale": storms_stale or nws_stale,
        # The cache badge's own facts (16D) -- fetched_at/expired for the
        # `current_storms` row, the same key force_refresh_current_storms
        # re-fetches. Read fresh here rather than threaded up from the
        # fetch_with_cache call above: that call only ever returns
        # (over-)expired booleans, not the fetched_at a badge can print.
        "cache": cache_badge_info(session, "current_storms"),
        "server_time": utcnow().isoformat(),
        "coords": {"lat": home_lat, "lon": home_lon},
        "is_home": persist,
        "storms": named,
        # Systems that have not become a tropical storm yet, split out so the
        # page can give several of them one compact panel instead of several
        # full-height storm cards. A single one still gets the full treatment --
        # the clutter only starts at two, and until then the detail is the point.
        "developments": developments,
        # Areas being watched that have no track at all, so they can only ever
        # live in the compact panel -- there is no cone to draw for them.
        "invests": invests,
        # Named storms the distance cutoff skipped. Sorted nearest-first: if
        # one of them is going to matter, it is the closest one.
        "distant_storms": sorted(distant, key=lambda d: d["miles"]),
        "outlook": {k: two[k] for k in ("available", "stale", "graphic", "page", "basin_label", "basin")},
        # One entry per active basin (home's always first), each carrying its
        # own filtered invests -- what the "also show me..." Settings
        # checkboxes actually add to the page. Length 1 (just "outlook" above,
        # duplicated) in the default, nothing-checked case.
        "outlooks": [
            {k: ol[k] for k in ("available", "stale", "graphic", "page", "basin_label", "basin", "invests")}
            for ol in outlooks
        ],
        "active_basins": sorted(active_basins),
        "nws_alerts": nws,
        "overall_threat": overall,
        "promote": promote,
        "daily_forecast": daily,
        "allergens": allergens,
    }
