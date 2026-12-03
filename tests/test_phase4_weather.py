"""Phase 4 gate: NHC advisory parsing against real + synthetic month-rollover
fixtures, closest-approach geometry against hand-computed great-circle values,
threat-level boundaries, stale-while-error degradation, and a live check
against whatever storm is actually active right now.
"""

from __future__ import annotations

import math
import os
import re
from datetime import UTC, datetime, timedelta

import httpx

from app.services import geo, nhc_parser, weather

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _read_fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


# ------------------------------------------------------------- issuance / rollover


def test_reconstruct_datetime_same_month():
    anchor = datetime(2026, 7, 21, 21, 0, tzinfo=UTC)
    result = nhc_parser.reconstruct_datetime(anchor, 22, "0600")
    assert result == datetime(2026, 7, 22, 6, 0, tzinfo=UTC)


def test_reconstruct_datetime_month_rollover():
    """The core bug this parser exists to avoid: a forecast day earlier in the
    calendar than the issuance day means next month, not last month."""
    anchor = datetime(2027, 1, 30, 21, 0, tzinfo=UTC)
    result = nhc_parser.reconstruct_datetime(anchor, 1, "0900")
    assert result == datetime(2027, 2, 1, 9, 0, tzinfo=UTC)


def test_reconstruct_datetime_year_rollover():
    anchor = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    result = nhc_parser.reconstruct_datetime(anchor, 2, "0000")
    assert result == datetime(2027, 1, 2, 0, 0, tzinfo=UTC)


# ------------------------------------------------------------------ real fixture


def test_parses_real_bertha_advisory():
    raw = _read_fixture("advisory_bertha.html")
    points = nhc_parser.parse_advisory(raw)
    assert len(points) >= 6  # current + 6 forecast/outlook points in the real bulletin

    current = next(p for p in points if p["kind"] == "current")
    assert current["valid_at"] == datetime(2026, 7, 21, 21, 0, tzinfo=UTC)
    assert abs(current["lat"] - 29.4) < 1e-6
    assert abs(current["lon"] - (-87.2)) < 1e-6  # W -> negative

    # Forecast points must be strictly increasing in time (sorted output).
    times = [p["valid_at"] for p in points]
    assert times == sorted(times)

    # The dissipation outlook line has no coordinates and must be skipped,
    # not crash the parser or inject a garbage point.
    assert all(isinstance(p["lat"], float) and isinstance(p["lon"], float) for p in points)


def test_real_advisory_forecast_wind_attached_correctly():
    raw = _read_fixture("advisory_bertha.html")
    points = nhc_parser.parse_advisory(raw)
    first_forecast = next(p for p in points if p["kind"] == "forecast")
    # "FORECAST VALID 22/0600Z 29.6N  87.9W" / "MAX WIND  45 KT...GUSTS  55 KT."
    assert first_forecast["wind_kt"] == 45
    assert abs(first_forecast["lat"] - 29.6) < 1e-6
    assert abs(first_forecast["lon"] - (-87.9)) < 1e-6


# --------------------------------------------------------- synthetic month-rollover


def test_parses_synthetic_month_rollover_fixture():
    raw = _read_fixture("advisory_month_rollover.html")
    points = nhc_parser.parse_advisory(raw)
    assert points, "synthetic fixture failed to parse at all"

    current = next(p for p in points if p["kind"] == "current")
    assert current["valid_at"] == datetime(2027, 1, 30, 21, 0, tzinfo=UTC)

    # "FORECAST VALID 01/0900Z" issued relative to a Jan 30 anchor -- must
    # land on February 1st, not January 1st.
    feb_points = [p for p in points if p["valid_at"].month == 2]
    assert feb_points, "no points rolled over into February"
    assert all(p["valid_at"].year == 2027 for p in feb_points)

    jan_points = [p for p in points if p["valid_at"].month == 1]
    assert all(p["valid_at"] < f["valid_at"] for p in jan_points for f in feb_points)

    # The final "OUTLOOK VALID 03/0900Z...DISSIPATED" line has no coordinates
    # and must be skipped rather than crashing the parser.
    assert all(p["valid_at"].day != 3 for p in points)


def test_unparseable_text_returns_empty_not_raises():
    assert nhc_parser.parse_advisory("<html><body>nothing useful here</body></html>") == []
    assert nhc_parser.parse_advisory("") == []


# ----------------------------------------------------------------- geo / geometry


def test_haversine_meridian_exact():
    """A pure latitude difference at the same longitude is an exact great-circle
    arc (a meridian): distance = radius * angle_in_radians, no approximation."""
    expected = geo.EARTH_RADIUS_MI * math.radians(1.0)
    assert abs(geo.haversine_mi(0, 0, 1, 0) - expected) < 1e-9


def test_closest_approach_and_track_error_hand_computed():
    """Synthetic track along a single meridian (same longitude as home) so
    every distance is an exact great-circle arc, independently computable.
    Path: 3 deg away (now) -> 1 deg away (+24h) -> 5 deg away (+48h). The
    latitude decreases monotonically into the +24h waypoint and increases
    monotonically out of it, so the true minimum over every interpolated
    15-min sample is exactly that waypoint -- not an approximation."""
    home_lat, home_lon = 25.0, -80.0
    now = datetime(2026, 8, 1, 0, 0, tzinfo=UTC)
    track = [
        {"valid_at": now, "lat": 28.0, "lon": -80.0, "wind_kt": 50},
        {"valid_at": now + timedelta(hours=24), "lat": 26.0, "lon": -80.0, "wind_kt": 60},
        {"valid_at": now + timedelta(hours=48), "lat": 30.0, "lon": -80.0, "wind_kt": 40},
    ]

    result = weather.assess_track(track, home_lat, home_lon, now)

    expected_closest_mi = geo.EARTH_RADIUS_MI * math.radians(1.0)
    assert abs(result["closest_mi"] - expected_closest_mi) < 0.5
    assert abs(result["lead_hours"] - 24.0) < 0.05

    expected_error = weather.track_error_for_lead_hours(24.0)
    assert expected_error == 45.0  # exact table breakpoint, no interpolation needed
    expected_effective = expected_closest_mi - expected_error
    assert abs(result["effective_mi"] - expected_effective) < 0.5


def test_assess_track_empty_input():
    result = weather.assess_track([], 25.0, -80.0, datetime.now(UTC))
    assert result["closest_mi"] is None
    assert result["effective_mi"] is None


def test_interpolate_track_wind_at_segment_start_uses_own_point_not_next():
    """Regression: an earlier version took the LATER endpoint's wind for every
    sample in a segment, including at frac=0 -- so the sample sitting exactly
    ON the current position showed the NEXT forecast step's wind instead of
    its own. Caught live: real Bertha data showed closest_point wind_kt=45
    (the next forecast step) when the actual current intensity was 50kt."""
    now = datetime(2026, 7, 21, 21, 0, tzinfo=UTC)
    track = [
        {"valid_at": now, "lat": 29.4, "lon": -87.2, "wind_kt": 50, "kind": "current"},
        {"valid_at": now + timedelta(hours=9), "lat": 29.6, "lon": -87.9, "wind_kt": 45, "kind": "forecast"},
    ]
    samples = geo.interpolate_track(track, step_minutes=15)
    first = samples[0]
    assert first["valid_at"] == now
    assert first["wind_kt"] == 50, "the sample AT the current position must show the current wind"

    last = samples[-1]
    assert last["wind_kt"] == 45

    # Somewhere in between, wind should have moved monotonically from 50 to 45.
    mid = samples[len(samples) // 2]
    assert 45 <= mid["wind_kt"] <= 50


def test_safe_int_coerces_nhc_json_strings():
    """NHC's JSON gives intensity/pressure as strings ("50", "995"), not ints."""
    assert weather._safe_int("50") == 50
    assert weather._safe_int(50) == 50
    assert weather._safe_int(None) is None
    assert weather._safe_int("not a number") is None


# ---------------------------------------------------------------- track error


def test_track_error_table_breakpoints_exact():
    for hours, expected in weather.TRACK_ERROR_MI.items():
        assert weather.track_error_for_lead_hours(hours) == expected


def test_track_error_interpolates_midpoint():
    # Exactly halfway between the 12h (25mi) and 24h (45mi) breakpoints.
    mid = weather.track_error_for_lead_hours(18.0)
    assert abs(mid - 35.0) < 1e-9


def test_track_error_zero_at_zero_lead():
    assert weather.track_error_for_lead_hours(0) == 0.0


def test_track_error_flat_beyond_max_breakpoint():
    assert weather.track_error_for_lead_hours(200) == 135.0


# -------------------------------------------------------------- threat levels


def test_threat_none_when_far_away():
    assert weather.classify_threat(500, 24, 50) == "none"


def test_threat_watch_boundary():
    assert weather.classify_threat(400, 24, 50) == "watch"
    assert weather.classify_threat(401, 24, 50) == "none"


def test_threat_elevated_boundary():
    assert weather.classify_threat(200, 96, 50) == "elevated"
    assert weather.classify_threat(200, 97, 50) == "watch"  # lead too far out


def test_threat_high_boundary():
    assert weather.classify_threat(100, 72, 50) == "high"
    assert weather.classify_threat(100, 73, 50) == "elevated"  # lead too far for 'high'


def test_threat_severe_boundary():
    assert weather.classify_threat(50, 24, 50) == "severe"
    assert weather.classify_threat(51, 24, 50) == "high"


def test_threat_nws_watch_forces_at_least_high():
    assert weather.classify_threat(500, 24, 50, nws_watch=True) == "high"


def test_threat_nws_warning_forces_severe():
    assert weather.classify_threat(500, 24, 50, nws_warning=True) == "severe"


def test_threat_cat3_bumps_one_level():
    """96kt = Cat 3. At a distance that would otherwise be 'elevated', a major
    hurricane bumps the assessment one level to 'high'."""
    normal = weather.classify_threat(150, 48, 50)
    assert normal == "elevated"
    bumped = weather.classify_threat(150, 48, 96)
    assert bumped == "high"


def test_threat_cat3_bump_caps_at_severe():
    assert weather.classify_threat(30, 12, 130) == "severe"  # already severe, can't go higher


def test_parse_nws_alerts_detects_warning_and_watch():
    data = {"features": [
        {"properties": {"event": "Hurricane Warning", "headline": "Hurricane Warning issued"}},
    ]}
    result = weather.parse_nws_alerts(data)
    assert result["warning"] is True
    assert result["watch"] is False
    assert "Hurricane Warning issued" in result["headlines"]

    data2 = {"features": [{"properties": {"event": "Tropical Storm Watch"}}]}
    result2 = weather.parse_nws_alerts(data2)
    assert result2["watch"] is True and result2["warning"] is False

    assert weather.parse_nws_alerts(None) == {
        "warning": False, "watch": False, "events": [], "headlines": [], "alerts": [],
    }


# --------------------------------------------------------- stale-while-error


def test_stale_while_error_serves_cache_on_network_failure(client, session, monkeypatch):
    """The dashboard must never break because NOAA hiccuped -- confirm a fetch
    failure serves the last good cached payload with stale=True instead of
    propagating an exception up to a 500."""
    weather._cache_set(session, "current_storms", '{"activeStorms": []}', 900)
    # Flush so the row is persistent rather than pending: session.get() cannot
    # see a pending object, so without this the lookup below returns None and
    # this test only passed when some EARLIER test happened to have persisted
    # the same key -- a hidden order dependency that made it fail whenever it
    # was run on its own.
    session.flush()
    # Force the cache to look expired so a live fetch is attempted.
    from app.models import WeatherCache
    row = session.get(WeatherCache, "current_storms")
    row.fetched_at = datetime.now(UTC) - timedelta(seconds=9999)
    session.commit()

    class _BoomClient:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url): raise httpx.ConnectError("simulated network failure")

    monkeypatch.setattr(weather.httpx, "Client", _BoomClient)

    text, stale, fresh = weather.fetch_with_cache(session, "current_storms", "https://example.invalid", 900)
    assert text == '{"activeStorms": []}'
    assert stale is True
    assert fresh is False


def test_get_weather_assessment_never_raises_on_total_outage(client, session, monkeypatch):
    monkeypatch.setattr(weather, "fetch_with_cache", lambda *a, **kw: (None, True, False))
    result = weather.get_weather_assessment(session)
    assert result["available"] is False
    assert result["storms"] == []
    assert result["overall_threat"] == "none"


# --------------------------------------------------------------- auto-promote


def test_overview_promotes_weather_when_threat_is_severe(client, session, monkeypatch):
    fake = {
        "available": True, "stale": False, "server_time": datetime.now(UTC).isoformat(),
        "storms": [{
            "name": "Testicane", "classification": "HU", "intensity_kt": 110,
            "closest_mi": 20.0, "effective_mi": 15.0, "lead_hours": 6.0,
            "threat_level": "severe",
        }],
        "nws_alerts": {"warning": True, "watch": False, "events": ["Hurricane Warning"], "headlines": ["Hurricane Warning in effect"]},
        "overall_threat": "severe", "promote": True,
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)

    # The storm banner's CONTENT is htmx-deferred (hx-trigger="load" fires a
    # separate XHR the browser issues after the page loads) -- TestClient
    # doesn't execute JS/htmx, so the initial "/" response never contains it.
    # What IS synchronous on "/" is the sidebar pin decision (_sidebar_context
    # calls get_weather_assessment directly), so that's what this checks;
    # the banner's own content is checked against its real endpoint below.
    r = client.get("/")
    assert r.status_code == 200
    assert 'id="storm-banner-slot"' in r.text  # the polling container is present

    # Weather's own sort_order (20) already puts it near the top, so the real
    # regression check is that promotion moves it ahead of everything -- it has
    # to be the FIRST entry in the rail, not merely an early one. (Overview
    # used to be the thing it had to beat; it left the rail when the Dashboard
    # became the homepage.)
    rail = r.text[r.text.index('class="sidebar"'):r.text.index("</nav>")]
    slugs = re.findall(r'data-slug="([^"]+)"', rail)
    assert slugs and slugs[0] == "weather", f"promoted weather should lead: {slugs}"

    banner = client.get("/ui/weather/banner")
    assert banner.status_code == 200
    assert "Testicane" in banner.text
    assert "SEVERE" in banner.text.upper()


def test_weather_section_page_renders(client, session, monkeypatch):
    fake = {
        "available": True, "stale": False, "storms": [], "overall_threat": "none",
        "promote": False, "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200
    # Calm day: the tropical section is absent entirely rather than
    # rendering a header over an "all clear" line.
    assert "Tropical activity" not in r.text


def test_weather_api_endpoint_shape(client, session, monkeypatch):
    fake = {
        "available": True, "stale": False, "storms": [], "overall_threat": "none",
        "promote": False, "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
    }
    monkeypatch.setattr("app.routers.agent.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/api/v1/weather/current")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert "storms" in body


# ---------------------------------------------------------------------- live


def test_live_nhc_current_storms_reachable():
    """Gate requirement: a live check against whatever storm is actually active
    right now. Soft-skips (does not fail the suite) only on a genuine network
    outage in the test environment -- NOAA being down is not this app's bug,
    but silently skipping on every run would defeat the point of a live check."""
    try:
        with httpx.Client(timeout=15.0, headers={"User-Agent": "LifeDash-test/1.0"}) as c:
            resp = c.get("https://www.nhc.noaa.gov/CurrentStorms.json")
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # pragma: no cover -- environment-dependent
        import pytest
        pytest.skip(f"NHC unreachable from test environment: {exc}")
        return

    assert "activeStorms" in data
    for storm in data["activeStorms"]:
        assert -90 <= storm["latitudeNumeric"] <= 90
        assert -180 <= storm["longitudeNumeric"] <= 180
        # Sanity-check our own distance math against this real position.
        dist = geo.haversine_mi(34.2257, -77.9447, storm["latitudeNumeric"], storm["longitudeNumeric"])
        assert 0 <= dist <= 12500  # can't exceed roughly half Earth's circumference


def test_writing_one_cache_key_twice_in_a_request_does_not_crash(client, session):
    """The ZIP-peek 500. Peeking at another ZIP runs a whole second weather
    assessment in the same request, and several cache keys are location-
    INDEPENDENT (the storm feed, the tropical outlook), so both passes write
    them. session.get() cannot see a row added but not yet flushed, so the
    second write INSERTed a duplicate primary key and the request died on
    commit with "UNIQUE constraint failed: weather_cache.key".

    It only surfaced when those keys were cold, which is why it looked like
    some ZIPs crashed and others didn't."""
    from app.models import WeatherCache
    from app.services.weather import _cache_set

    _cache_set(session, "collide_test", "first", 900)
    _cache_set(session, "collide_test", "second", 900)
    session.commit()

    rows = session.query(WeatherCache).filter_by(key="collide_test").all()
    assert len(rows) == 1
    assert rows[0].payload == "second", "last write should win"
