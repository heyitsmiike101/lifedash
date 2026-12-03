"""Phase 131 gate: slice 9B -- alert detail, a radar that fits, the
12-hour-at-a-glance strip, and the homepage's own alert chip.

Alerts are the one with teeth: parse_nws_alerts now SORTS (worst severity
first, then soonest onset within a severity), because a page that shows a
Minor advisory above an active Warning just because that's the order NWS
happened to return them in is showing the wrong thing first during an
emergency.
"""

from __future__ import annotations

from app.services import weather


def _alert_feature(event, severity, onset, **over):
    props = {
        "event": event, "headline": f"{event} issued", "severity": severity,
        "urgency": "Expected", "certainty": "Likely", "areaDesc": "Pasco, FL",
        "effective": onset, "onset": onset, "expires": None, "ends": None,
        "senderName": "NWS Tampa Bay Ruskin FL", "description": "Line one.\n\nLine two.",
        "instruction": "Stay informed.",
    }
    props.update(over)
    return {"properties": props}


TWO_ALERTS = {"features": [
    _alert_feature("Flood Advisory", "Minor", "2026-09-04T06:00:00-04:00"),
    _alert_feature("Hurricane Warning", "Extreme", "2026-09-04T18:00:00-04:00"),
]}


# ------------------------------------------------------------- parse + sort


def test_alerts_sort_worst_severity_first_regardless_of_feed_order():
    """The fixture lists the Minor advisory before the Extreme warning --
    exactly backwards from what a person should read first."""
    parsed = weather.parse_nws_alerts(TWO_ALERTS)
    assert [a["event"] for a in parsed["alerts"]] == ["Hurricane Warning", "Flood Advisory"]


def test_alerts_sort_by_onset_within_the_same_severity():
    same_severity = {"features": [
        _alert_feature("Tornado Warning", "Severe", "2026-09-04T20:00:00-04:00"),
        _alert_feature("Severe Thunderstorm Warning", "Severe", "2026-09-04T14:00:00-04:00"),
    ]}
    parsed = weather.parse_nws_alerts(same_severity)
    assert [a["event"] for a in parsed["alerts"]] == [
        "Severe Thunderstorm Warning", "Tornado Warning",
    ]


def test_parsed_alert_carries_the_new_detail_fields():
    parsed = weather.parse_nws_alerts(TWO_ALERTS)
    a = parsed["alerts"][0]
    assert a["certainty"] == "Likely"
    assert a["senderName"] == "NWS Tampa Bay Ruskin FL"
    assert a["onset"] == "2026-09-04T18:00:00-04:00"


def test_parse_nws_alerts_none_shape_is_unchanged():
    """The existing phase4 equality assertion on None input must keep
    passing -- the new fields live inside each alert, never as a new
    top-level key that would break that check."""
    assert weather.parse_nws_alerts(None) == {
        "warning": False, "watch": False, "events": [], "headlines": [], "alerts": [],
    }


# --------------------------------------------------------------- the page


def _calm_with_alerts(alerts_dict):
    return {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": alerts_dict,
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 88, "feels_like": 88, "humidity": 65, "short": "Sunny",
                        "pop": 5, "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-09-04", "high": 93, "low": 77, "pop": 10,
                      "short": "Sunny", "wind_mph": 9, "wind_dir": "W"}],
            "hourly": [
                {"time": f"2026-09-04T{h:02d}:00:00-04:00", "temp": 80 + h, "pop": h * 2,
                 "humidity": 70, "wind_mph": 9, "wind_dir": "SSW", "short": "Partly Sunny"}
                for h in range(20)
            ],
            "radar_station": "KTBW",
            "radar_loop_url": "https://radar.weather.gov/ridge/standard/KTBW_loop.gif",
            "radar_still_url": "https://radar.weather.gov/ridge/standard/KTBW_0.gif",
            "radar_page_url": "https://radar.weather.gov/station/ktbw/standard",
            "radar_updated_min": 4,
        },
    }


def test_alert_detail_expands_with_chips_and_window(client, monkeypatch):
    parsed = weather.parse_nws_alerts(TWO_ALERTS)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm_with_alerts(parsed),
    )
    r = client.get("/weather")
    assert r.status_code == 200
    # Worst-first: the Extreme warning's own markup appears before the Minor
    # advisory's.
    assert r.text.index("Hurricane Warning") < r.text.index("Flood Advisory")
    assert "nws-chip-severity-extreme" in r.text
    assert "NWS Tampa Bay Ruskin FL" in r.text
    assert "Line one." in r.text and "Line two." in r.text
    assert 'id="alerts"' in r.text


def test_homepage_shows_top_alert_chip_linking_to_weather_alerts(client, monkeypatch):
    parsed = weather.parse_nws_alerts(TWO_ALERTS)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm_with_alerts(parsed),
    )
    r = client.get("/")
    assert r.status_code == 200
    assert "home-alert-chip" in r.text
    assert 'href="/weather#alerts"' in r.text
    # The chip is the WORST alert's headline, not merely the first one NWS sent.
    assert "Hurricane Warning issued" in r.text


def test_stale_serve_renders_200_even_with_no_alerts_key_at_all(client, monkeypatch):
    """Older/degraded fixtures (and a total NOAA outage) may hand back an
    nws_alerts dict with no "alerts" key at all -- the page must still 200,
    not KeyError reaching for weather.nws_alerts.alerts."""
    bare = {
        "available": True, "stale": True, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {"available": False},
    }
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: bare,
    )
    r = client.get("/weather")
    assert r.status_code == 200
    r2 = client.get("/")
    assert r2.status_code == 200


# ---------------------------------------------------------------- radar


def test_radar_station_cached_with_the_gridpoint_no_extra_fetch(client, session, monkeypatch):
    """The station rides the same points payload the forecast already needs
    -- confirm no SECOND fetch happens just to learn it."""
    points = ('{"properties": {"gridId": "TBW", "gridX": 66, "gridY": 107, '
              '"radarStation": "KTBW", '
              '"forecast": "https://api.weather.gov/f", '
              '"forecastHourly": "https://api.weather.gov/h"}}')
    calls = []

    def fake_fetch(sess, key, url, ttl):
        calls.append(key)
        if "points" in key:
            return points, False, True
        if "hourly" in key:
            return '{"properties": {"periods": []}}', False, True
        return '{"properties": {"periods": []}}', False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    result = weather.fetch_daily_forecast(session, 34.23, -77.94)
    assert result["radar_station"] == "KTBW"
    assert result["radar_loop_url"] == "https://radar.weather.gov/ridge/standard/KTBW_loop.gif"
    # The station rode the points call that also gets the grid id -- no
    # separate "radar" fetch of its own shows up among the keys touched.
    assert not any("radar" in key for key in calls)
    assert calls.count("nws_points:34.23,-77.94") == 1


def test_radar_updated_caption_reads_the_points_cache_age(client, session, monkeypatch):
    points = ('{"properties": {"gridId": "TBW", "gridX": 66, "gridY": 107, '
              '"radarStation": "KTBW", '
              '"forecast": "https://api.weather.gov/f", '
              '"forecastHourly": "https://api.weather.gov/h"}}')

    def fake_fetch(sess, key, url, ttl):
        return points, False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    # No WeatherCache row written yet (fetch is faked, not cached) -- reading
    # the age of a key that was never actually stored must degrade to None,
    # never raise.
    result = weather.fetch_daily_forecast(session, 34.23, -77.94)
    assert result.get("radar_updated_min") is None


def test_no_radar_fetch_when_gridpoint_has_no_station(session, monkeypatch):
    """weather._radar_urls(None) already proved every URL comes back None
    (test_phase13_weather_page.py); this proves the page-level plumbing
    never tries to build a request out of that None."""
    points = ('{"properties": {"gridId": "TBW", "gridX": 66, "gridY": 107, '
              '"forecast": "https://api.weather.gov/f", '
              '"forecastHourly": "https://api.weather.gov/h"}}')

    def fake_fetch(sess, key, url, ttl):
        if "points" in key:
            return points, False, True
        return '{"properties": {"periods": []}}', False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    result = weather.fetch_daily_forecast(session, 34.23, -77.94)
    assert result["radar_station"] is None
    assert result["radar_loop_url"] is None


def test_radar_panel_shows_caption_and_open_full_radar_link(client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm_with_alerts(
            {"warning": False, "watch": False, "events": [], "headlines": [], "alerts": []}
        ),
    )
    r = client.get("/weather")
    assert r.status_code == 200
    assert "radar-image" in r.text and "radar-frame" in r.text
    assert "updated 4 min ago" in r.text
    assert "Open full radar" in r.text
    assert "https://radar.weather.gov/station/ktbw/standard" in r.text


# --------------------------------------------------------- hourly strip


def test_hourly_strip_has_twelve_entries_and_a_48h_toggle(client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm_with_alerts(
            {"warning": False, "watch": False, "events": [], "headlines": [], "alerts": []}
        ),
    )
    r = client.get("/weather")
    assert r.status_code == 200
    # 12 at a glance, not the full 20-hour fixture rendered flat into the strip.
    assert r.text.count("wx-hcell-time") == 12
    assert "Show 48 hours" in r.text
    assert "wx-hours-toggle" in r.text
    # The full detail table is still there underneath the toggle, unchanged
    # in shape from before this slice.
    assert "wx-hours" in r.text and "wx-hour" in r.text


def test_build_hourly_forecast_reaches_48_hours_when_the_feed_has_them():
    periods = [
        {"startTime": f"2026-09-04T{h:02d}:00:00-04:00", "temperature": 70, "shortForecast": "Clear"}
        for h in range(60)
    ]
    out = weather.build_hourly_forecast(periods, hours=48)
    assert len(out) == 48
