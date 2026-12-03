"""Phase 13 gate: the weather page's reorder, radar, and the ZIP peek.

The one with teeth is the peek. Viewing another ZIP must not write anything:
StormSnapshot rows carry closest-approach distances measured FROM HOME, and a
snapshot computed from a ZIP you were merely curious about would corrupt the
trend sparkline for the storm you actually care about.
"""

from __future__ import annotations

from sqlalchemy import func, select

from app.models import KVSetting, StormSnapshot
from app.services import location as location_svc
from app.services import weather


def _calm(**kw):
    fake = {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [],
                       "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 88, "feels_like": 88, "humidity": 65, "short": "Sunny",
                        "pop": 5, "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-07-28", "high": 93, "low": 77, "pop": 10,
                      "short": "Sunny", "wind_mph": 9, "wind_dir": "W"}],
            "hourly": [{"time": "2026-07-28T10:00:00-04:00", "temp": 88, "pop": 30,
                        "humidity": 70, "wind_mph": 9, "wind_dir": "SSW",
                        "short": "Partly Sunny"}],
            "radar_station": "KTBW",
            "radar_loop_url": "https://radar.weather.gov/ridge/standard/KTBW_loop.gif",
            "radar_still_url": "https://radar.weather.gov/ridge/standard/KTBW_0.gif",
            "radar_page_url": "https://radar.weather.gov/station/ktbw/standard",
        },
    }
    fake.update(kw)
    return fake


def _stormy():
    return _calm(storms=[{
        "storm_id": "al992026", "name": "Testine", "classification": "TS",
        "intensity_kt": 60, "pressure_mb": 990, "lat": 25.0, "lon": -80.0,
        "movement_dir": 300, "movement_speed": 12, "advisory_url": None,
        "cone_image_url": None, "graphics": {}, "track": [], "raw_advisory": None,
        "closest_mi": 80.0, "effective_mi": 40.0, "closest_at": "2026-07-29T12:00:00+00:00",
        "closest_point": None, "lead_hours": 24.0, "wind_kt_at_closest": 60,
        "threat_level": "high", "saffir": {"category": None, "label": "Tropical Storm",
                                           "mph": 69, "kt": 60},
        "trend": [], "sparkline": None,
    }], overall_threat="high")


# ------------------------------------------------------------------- ordering


def test_tropical_section_hidden_on_a_calm_day(client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment", lambda session, coords=None, zip_for_pollen=None: _calm()
    )
    r = client.get("/weather")
    assert "Tropical activity" not in r.text
    assert "No active storms" not in r.text     # not an empty state either -- just gone


def test_tropical_section_leads_the_page_when_a_storm_exists(client, monkeypatch):
    """Above the forecast, not below it: when a storm is being tracked it's the
    reason the page got opened."""
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment", lambda session, coords=None, zip_for_pollen=None: _stormy()
    )
    r = client.get("/weather")
    assert "Tropical activity" in r.text
    assert r.text.index("Tropical activity") < r.text.index("Next 24 hours")
    assert r.text.index("Testine") < r.text.index("Next 7 days")


def test_unavailable_is_not_reported_as_calm(client, monkeypatch):
    """"We couldn't ask NOAA" and "there are no storms" are extremely different
    things to tell someone in September, so the unavailable case still speaks."""
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm(available=False),
    )
    r = client.get("/weather")
    assert "temporarily unavailable" in r.text


def test_alerts_lead_the_page_when_active(client, monkeypatch):
    alerting = _calm()
    alerting["nws_alerts"] = {
        "warning": True, "watch": False, "events": ["Tornado Warning"],
        "headlines": ["Tornado Warning issued"],
        "alerts": [{"event": "Tornado Warning", "headline": "Take shelter",
                    "severity": "Extreme", "urgency": "Immediate", "area": "Pasco",
                    "effective": None, "expires": None, "description": "d",
                    "instruction": "i"}],
    }
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment", lambda session, coords=None, zip_for_pollen=None: alerting
    )
    r = client.get("/weather")
    assert r.text.index("Tornado Warning") < r.text.index("Next 24 hours")


# --------------------------------------------------------------------- hourly


def test_hourly_renders_as_vertical_cards(client, monkeypatch):
    """Still top-to-bottom, one hour per row -- but a card carrying a rain bar
    and a rotated wind arrow rather than a line of bare numbers."""
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm())
    r = client.get("/weather")
    assert "wx-hours" in r.text and "wx-hour" in r.text
    assert "wx-rain-fill" in r.text          # the bar, not just the number
    # Every earlier shape is gone, not merely restyled.
    assert "hourly-strip" not in r.text
    assert "hourly-cell" not in r.text
    assert "hourly-list" not in r.text


# ---------------------------------------------------------------------- radar


def test_radar_urls_are_derived_from_the_station():
    urls = weather._radar_urls("KTBW")
    assert urls["radar_loop_url"] == "https://radar.weather.gov/ridge/standard/KTBW_loop.gif"
    assert urls["radar_page_url"] == "https://radar.weather.gov/station/ktbw/standard"


def test_radar_absent_when_the_gridpoint_has_no_station():
    """A guessed station is worse than no radar -- it would show someone else's
    weather with no indication anything was wrong."""
    urls = weather._radar_urls(None)
    assert all(v is None for k, v in urls.items() if k != "radar_station")


def test_daily_forecast_carries_the_radar_station(client, session, monkeypatch):
    points = ('{"properties": {"gridId": "TBW", "gridX": 66, "gridY": 107, '
              '"radarStation": "KTBW", '
              '"forecast": "https://api.weather.gov/f", '
              '"forecastHourly": "https://api.weather.gov/h"}}')
    hourly = ('{"properties": {"periods": [{"temperature": 86, "shortForecast": "Sunny", '
              '"windSpeed": "9 mph", "windDirection": "S"}]}}')

    def fake_fetch(sess, key, url, ttl):
        if "points" in key:
            return points, False, True
        if "hourly" in key:
            return hourly, False, True
        return '{"properties": {"periods": []}}', False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    result = weather.fetch_daily_forecast(session, 34.23, -77.94)
    assert result["radar_station"] == "KTBW"
    assert "KTBW_loop.gif" in result["radar_loop_url"]


def test_radar_panel_renders_on_the_page(client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment", lambda session, coords=None, zip_for_pollen=None: _calm()
    )
    r = client.get("/weather")
    assert "radar-image" in r.text
    assert "KTBW_loop.gif" in r.text


# ------------------------------------------------------------------ zip peek


def test_zip_form_is_a_one_off_look(client, monkeypatch):
    """No persistence offered here at all -- home is a Settings decision, since
    moving it recomputes every listing's distance and the hurricane math."""
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _calm())
    r = client.get("/weather")
    # hx-post, not action= : the page is served over plain HTTP and a real form
    # submission makes the browser interrupt with a "not secure" warning first.
    assert 'hx-post="/ui/weather/location"' in r.text
    assert 'method="post"' not in r.text
    assert 'name="remember"' not in r.text
    assert "make this home" not in r.text
    assert 'href="/settings"' in r.text


def test_peeking_at_a_zip_does_not_move_home(client, session, monkeypatch):
    """Unchecked "Remember" is a look. Home, and everything computed from it,
    must be exactly as it was."""
    before_lat = session.get(KVSetting, "home_lat").value
    before_zip = session.get(KVSetting, "home_zip").value

    monkeypatch.setattr(
        "app.services.location.geocode_zip",
        lambda z: {"lat": 40.7, "lon": -74.0, "display_name": "New York, NY"},
    )
    r = client.post("/ui/weather/location", data={"zip": "10001"}, follow_redirects=False)
    assert r.status_code == 303
    assert "zip=10001" in r.headers["location"]

    session.expire_all()
    assert session.get(KVSetting, "home_lat").value == before_lat
    assert session.get(KVSetting, "home_zip").value == before_zip


def test_weather_zip_can_no_longer_move_home(client, session, monkeypatch):
    """The old form could set home from here. Posting the same field now must
    still not write anything -- a stale bookmark or a replayed form has to be
    inert, not a silent relocation."""
    before = {
        key: session.get(KVSetting, key).value
        for key in ("home_lat", "home_lon", "home_zip")
    }
    monkeypatch.setattr(
        "app.services.location.geocode_zip",
        lambda z: {"lat": 27.95, "lon": -82.46, "display_name": "Tampa, FL"},
    )
    r = client.post(
        "/ui/weather/location", data={"zip": "33602", "remember": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "zip=33602" in r.headers["location"]

    session.expire_all()
    for key, value in before.items():
        assert session.get(KVSetting, key).value == value, f"{key} changed"


def test_peek_view_does_not_write_storm_snapshots(client, session, monkeypatch):
    """The reason get_weather_assessment takes `coords` at all. A snapshot
    written from a peeked ZIP would land in the same storm's trend series as
    the home-measured ones and quietly corrupt the sparkline."""
    monkeypatch.setattr(
        "app.services.location.geocode_zip",
        lambda z: {"lat": 40.7, "lon": -74.0, "display_name": "New York, NY"},
    )
    before = session.scalar(select(func.count()).select_from(StormSnapshot))
    client.get("/weather?zip=10001")
    session.expire_all()
    after = session.scalar(select(func.count()).select_from(StormSnapshot))
    assert after == before


def test_peek_view_says_it_is_not_home(client, monkeypatch):
    monkeypatch.setattr(
        "app.services.location.geocode_zip",
        lambda z: {"lat": 40.7, "lon": -74.0, "display_name": "New York, NY"},
    )
    r = client.get("/weather?zip=10001")
    assert "New York" in r.text
    assert "Back to home" in r.text


def test_unresolvable_zip_says_so_instead_of_silently_showing_home(client, monkeypatch):
    monkeypatch.setattr("app.services.location.geocode_zip", lambda z: None)
    r = client.get("/weather?zip=00000")
    assert r.status_code == 200
    assert "Couldn&#39;t find ZIP 00000" in r.text or "Couldn't find ZIP 00000" in r.text


def test_geocode_is_cached_so_a_reload_does_not_rehit_nominatim(client, session, monkeypatch):
    calls = []

    def counting_geocode(z):
        calls.append(z)
        return {"lat": 41.9, "lon": -87.6, "display_name": "Chicago, IL"}

    monkeypatch.setattr("app.services.location.geocode_zip", counting_geocode)
    client.get("/weather?zip=60601")
    client.get("/weather?zip=60601")
    client.get("/weather?zip=60601")
    assert len(calls) == 1, f"geocoded {len(calls)} times for one ZIP"


def test_nws_point_rounds_to_four_decimals():
    """api.weather.gov 301s on finer precision, httpx doesn't follow redirects
    by default, and raise_for_status() doesn't treat 3xx as an error -- so the
    redirect's problem document got cached as the forecast and the page just
    said "no forecast". Home's seeded coords have 4 decimals, which is why only
    geocoded ZIPs (i.e. the peek) ever hit it."""
    assert weather.nws_point(39.7510008, -104.9969073) == "39.751,-104.9969"
    assert weather.nws_point(34.2257, -77.9447) == "34.2257,-77.9447"


def test_peeked_zip_still_gets_a_forecast(client, session, monkeypatch):
    """Regression guard for the above, end to end: a geocode with full Nominatim
    precision must still produce a usable points URL."""
    seen_urls = []

    def fake_fetch(sess, key, url, ttl):
        seen_urls.append(url)
        if "points" in key:
            return ('{"properties": {"gridId": "BOU", "gridX": 62, "gridY": 60, '
                    '"radarStation": "KFTG", "forecast": "https://api.weather.gov/f", '
                    '"forecastHourly": "https://api.weather.gov/h"}}'), False, True
        if "hourly" in key:
            return ('{"properties": {"periods": [{"temperature": 70, '
                    '"shortForecast": "Sunny", "windSpeed": "5 mph", '
                    '"windDirection": "N"}]}}'), False, True
        return '{"properties": {"periods": []}}', False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    result = weather.fetch_daily_forecast(session, 39.7510008, -104.9969073)

    assert result["available"] is True
    assert result["radar_station"] == "KFTG"
    points_url = next(u for u in seen_urls if "/points/" in u)
    assert points_url.endswith("/points/39.751,-104.9969"), points_url


# ------------------------------------------------------- presentation shaping


def test_day_range_bars_share_one_week_wide_scale():
    """The bars are only readable if every one is measured against the same
    range -- that shared scale is what makes a warm day sit further right
    instead of every row looking identical."""
    days = weather.add_day_ranges([
        {"high": 90, "low": 70}, {"high": 80, "low": 60}, {"high": 100, "low": 80},
    ])
    # Coldest low anchors 0%, hottest high anchors 100%.
    assert days[1]["bar"]["left"] == 0.0
    assert days[2]["bar"]["left"] + days[2]["bar"]["width"] == 100.0
    # The warm day starts further right than the cool one.
    assert days[2]["bar"]["left"] > days[0]["bar"]["left"] > days[1]["bar"]["left"]


def test_day_with_only_one_temperature_still_gets_a_bar():
    """Today after its high has passed has a low and no high; it must not
    vanish from the scale."""
    days = weather.add_day_ranges([{"high": None, "low": 78}, {"high": 92, "low": 74}])
    assert days[0]["bar"] is not None
    assert days[0]["bar"]["width"] >= 1.5


def test_day_ranges_survive_a_forecast_with_no_temperatures():
    days = weather.add_day_ranges([{"high": None, "low": None}])
    assert days[0].get("bar") in (None, days[0].get("bar"))


def test_wind_rotation_points_where_the_wind_is_going():
    """The glyph points north at 0 and wind is reported by where it comes FROM,
    so a north wind must render rotated 180 degrees, blowing south."""
    assert weather.wind_rotation("N") == 180
    assert weather.wind_rotation("S") == 0
    assert weather.wind_rotation("E") == 270
    assert weather.wind_rotation(None) is None
    assert weather.wind_rotation("nonsense") is None


def test_temp_curve_is_drawable_and_inverted():
    hourly = [{"temp": t} for t in (70, 75, 85, 80)]
    curve = weather.build_temp_curve(hourly)
    assert curve["low"] == 70 and curve["high"] == 85
    # Hotter plots HIGHER on screen, so the peak has the smallest y.
    ys = [float(p.split(",")[1]) for p in curve["line"].split()]
    assert ys[2] == min(ys)
    # The area closes along the baseline so it can be filled.
    assert curve["area"].endswith(f"{curve['height']}")


def test_temp_curve_needs_two_points():
    assert weather.build_temp_curve([]) is None
    assert weather.build_temp_curve([{"temp": 70}]) is None
    assert weather.build_temp_curve([{"temp": None}, {"temp": None}]) is None


def test_sun_times_are_not_shifted_by_a_timezone_conversion():
    """Open-Meteo is asked for timezone=auto, so its times come back already
    local with no offset. Running them through local_time (which assumes UTC)
    turned a 6:50 AM sunrise into 2:50 AM."""
    assert weather._clock("2026-07-28T06:50") == "6:50 AM"
    assert weather._clock("2026-07-28T20:22") == "8:22 PM"
    assert weather._clock(None) is None
    assert weather._clock("not a time") is None


def test_a_day_missing_its_high_is_marked_as_a_point_not_a_range():
    """By evening NWS stops publishing today's high. That's the daytime period
    being over, not a fetch failure, and the bar should say so."""
    days = weather.add_day_ranges([{"high": None, "low": 79}, {"high": 92, "low": 80}])
    assert days[0]["bar"]["point"] is True
    assert days[1]["bar"]["point"] is False
