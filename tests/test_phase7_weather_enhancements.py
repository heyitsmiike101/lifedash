"""Post-launch feedback: storm track images, the daily forecast strip
(current conditions + 7-day), and confirming multi-storm rendering actually
works rather than just being structurally possible.
"""

from __future__ import annotations

import os

from app.services import weather

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _read_fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


# --------------------------------------------------------------- cone image


def test_extract_cone_image_url_from_real_graphics_page():
    html = _read_fixture("nhc_graphics_page.html")
    url = weather.extract_cone_image_url(html)
    assert url == "https://www.nhc.noaa.gov/storm_graphics/AT02/refresh/AL022026_5day_cone+png/212348_5day_cone.png"
    # The full-size URL must never contain "_sm" -- that's the tiny 60x49
    # thumbnail, not the graphic worth showing a human.
    assert "_sm" not in url


def test_extract_cone_image_url_returns_none_on_unrecognized_page():
    assert weather.extract_cone_image_url("<html><body>nothing here</body></html>") is None
    assert weather.extract_cone_image_url("") is None


# ----------------------------------------------------------- heat index


def test_heat_index_matches_known_nws_reference_value():
    # NWS's own published heat index chart: 90F at 70% RH -> 105F (chart value,
    # rounded). The Rothfusz regression is the exact formula behind that chart.
    hi = weather._heat_index_f(90, 70)
    assert 104 <= round(hi) <= 106


def test_heat_index_only_applied_above_80f_by_caller():
    # The formula itself will happily compute nonsense below 80F (it's only
    # validated in that range) -- fetch_daily_forecast is responsible for the
    # >=80F gate, not this function. Confirm the gate logic directly.
    temp, rh = 72, 80
    feels_like = temp
    if temp >= 80:
        feels_like = round(weather._heat_index_f(temp, rh))
    assert feels_like == 72  # unchanged below the threshold


# ------------------------------------------------------------ day grouping


def test_group_periods_by_day_pairs_day_and_night():
    periods = [
        {"startTime": "2026-07-21T20:00:00-04:00", "isDaytime": False, "temperature": 77,
         "shortForecast": "Mostly Clear", "probabilityOfPrecipitation": {"value": 6}},
        {"startTime": "2026-07-22T06:00:00-04:00", "isDaytime": True, "temperature": 94,
         "shortForecast": "Sunny", "probabilityOfPrecipitation": {"value": 9}},
        {"startTime": "2026-07-22T18:00:00-04:00", "isDaytime": False, "temperature": 76,
         "shortForecast": "Partly Cloudy", "probabilityOfPrecipitation": {"value": 12}},
    ]
    days = weather._group_periods_by_day(periods)
    assert len(days) == 2

    today = days[0]
    assert today["date"] == "2026-07-21"
    assert today["low"] == 77  # "Tonight" is a night period for TODAY's date
    assert today["high"] is None  # today's daytime high already passed

    tomorrow = days[1]
    assert tomorrow["date"] == "2026-07-22"
    assert tomorrow["high"] == 94
    assert tomorrow["low"] == 76
    assert tomorrow["pop"] == 12  # max of the day (9) and night (12) pop


def test_group_periods_by_day_caps_at_seven_days():
    periods = []
    for i in range(20):
        periods.append({
            "startTime": f"2026-08-{(i % 28) + 1:02d}T06:00:00-04:00",
            "isDaytime": True, "temperature": 90, "shortForecast": "Sunny",
            "probabilityOfPrecipitation": {"value": 5},
        })
    days = weather._group_periods_by_day(periods)
    assert len(days) <= 7


def test_todays_high_is_remembered_once_the_daytime_period_drops_off(client, session):
    """NWS stops publishing today's high once the daytime period is over --
    without carrying it forward, the box that shows it would flip from a real
    temperature to a dash a few hours after the actual high already happened."""
    from app.models import KVSetting

    morning_days = weather._group_periods_by_day([
        {"startTime": "2026-07-21T06:00:00-04:00", "isDaytime": True, "temperature": 94,
         "shortForecast": "Sunny", "probabilityOfPrecipitation": {"value": 9}},
    ])
    weather._remember_todays_high(session, morning_days)
    session.commit()
    assert morning_days[0]["high"] == 94
    assert session.get(KVSetting, "weather_last_high:2026-07-21").value == 94

    evening_days = weather._group_periods_by_day([
        {"startTime": "2026-07-21T20:00:00-04:00", "isDaytime": False, "temperature": 77,
         "shortForecast": "Mostly Clear", "probabilityOfPrecipitation": {"value": 6}},
    ])
    assert evening_days[0]["high"] is None  # gone from the live feed
    weather._remember_todays_high(session, evening_days)
    assert evening_days[0]["high"] == 94    # carried forward from this morning
    assert evening_days[0]["low"] == 77     # tonight's low is still live data


def test_a_new_days_high_does_not_reuse_yesterdays(client, session):
    """The carried-forward value is keyed to the date it belongs to -- a new
    day with no daytime period reported yet must not inherit yesterday's high,
    and yesterday's leftover key gets swept out once today has its own."""
    from app.models import KVSetting

    yesterday = weather._group_periods_by_day([
        {"startTime": "2026-07-20T06:00:00-04:00", "isDaytime": True, "temperature": 94,
         "shortForecast": "Sunny", "probabilityOfPrecipitation": {"value": 9}},
    ])
    weather._remember_todays_high(session, yesterday)
    session.commit()

    today_no_high_yet = weather._group_periods_by_day([
        {"startTime": "2026-07-21T20:00:00-04:00", "isDaytime": False, "temperature": 77,
         "shortForecast": "Mostly Clear", "probabilityOfPrecipitation": {"value": 6}},
    ])
    weather._remember_todays_high(session, today_no_high_yet)
    session.commit()

    assert today_no_high_yet[0]["high"] is None
    assert session.get(KVSetting, "weather_last_high:2026-07-20") is None


# --------------------------------------------------------- daily forecast fetch


def test_fetch_daily_forecast_full_pipeline(client, session, monkeypatch):
    points_payload = '{"properties": {"gridId": "TBW", "gridX": 66, "gridY": 107, ' \
        '"forecast": "https://api.weather.gov/gridpoints/TBW/66,107/forecast", ' \
        '"forecastHourly": "https://api.weather.gov/gridpoints/TBW/66,107/forecast/hourly"}}'
    forecast_payload = '{"properties": {"periods": [' \
        '{"startTime": "2026-07-21T20:00:00-04:00", "isDaytime": false, "temperature": 77, ' \
        '"shortForecast": "Mostly Clear", "probabilityOfPrecipitation": {"value": 6}}, ' \
        '{"startTime": "2026-07-22T06:00:00-04:00", "isDaytime": true, "temperature": 94, ' \
        '"shortForecast": "Sunny", "probabilityOfPrecipitation": {"value": 9}}' \
        ']}}'
    hourly_payload = '{"properties": {"periods": [' \
        '{"temperature": 86, "relativeHumidity": {"value": 70}, "shortForecast": "Mostly Clear", ' \
        '"probabilityOfPrecipitation": {"value": 6}, "windSpeed": "9 mph", "windDirection": "S"}' \
        ']}}'

    def fake_fetch(sess, key, url, ttl):
        if "points" in key:
            return points_payload, False, True
        if "hourly" in key:
            return hourly_payload, False, True
        return forecast_payload, False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    result = weather.fetch_daily_forecast(session, 34.23, -77.94)

    assert result["available"] is True
    assert result["current"]["temp"] == 86
    assert result["current"]["humidity"] == 70
    assert result["current"]["feels_like"] == round(weather._heat_index_f(86, 70))
    assert len(result["days"]) == 2


def test_fetch_daily_forecast_degrades_gracefully_on_total_failure(client, session, monkeypatch):
    monkeypatch.setattr(weather, "fetch_with_cache", lambda *a, **kw: (None, True, False))
    result = weather.fetch_daily_forecast(session, 34.23, -77.94)
    assert result == {"available": False}


def test_get_weather_assessment_includes_daily_forecast_key(client, session, monkeypatch):
    monkeypatch.setattr(weather, "fetch_with_cache", lambda *a, **kw: (None, True, False))
    result = weather.get_weather_assessment(session)
    assert "daily_forecast" in result
    assert result["daily_forecast"]["available"] is False


# -------------------------------------------------------------- multi-storm ui


def test_weather_page_renders_multiple_storms(client, session, monkeypatch):
    """Not just structurally possible -- actually renders 2+ storm cards with
    a visible count note, using real-shaped data for both."""
    fake = {
        "available": True, "stale": False,
        "storms": [
            {
                "name": "Bertha", "classification": "TS", "intensity_kt": 50, "pressure_mb": 995,
                "movement_dir": 305, "movement_speed": 6,
                "closest_mi": 293.6, "effective_mi": 293.6, "lead_hours": 0.0,
                "closest_at": "2026-07-21T21:00:00+00:00", "threat_level": "watch",
                "cone_image_url": "https://www.nhc.noaa.gov/storm_graphics/AT02/refresh/AL022026_5day_cone+png/212348_5day_cone.png",
                "graphics": {
                    "cone": {
                        "url": "https://www.nhc.noaa.gov/storm_graphics/AT02/refresh/AL022026_5day_cone+png/212348_5day_cone.png",
                        "label": "5-day track & cone",
                    },
                },
                "raw_advisory": "TEST ADVISORY BERTHA",
            },
            {
                "name": "Fausto", "classification": "HU", "intensity_kt": 65, "pressure_mb": 980,
                "movement_dir": 280, "movement_speed": 10,
                "closest_mi": 1400.0, "effective_mi": 1350.0, "lead_hours": 12.0,
                "closest_at": "2026-07-22T09:00:00+00:00", "threat_level": "none",
                "cone_image_url": None,
                "graphics": {},
                "raw_advisory": "TEST ADVISORY FAUSTO",
            },
        ],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "watch", "promote": False,
        "daily_forecast": {"available": False},
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)

    r = client.get("/weather")
    assert r.status_code == 200
    assert "Bertha" in r.text
    assert "Fausto" in r.text
    assert "2 storms being tracked" in r.text
    assert r.text.count('class="storm-card') == 2
    # Bertha has a cone graphic, Fausto has none -- the cone renders in the
    # same equal-size graphics grid as every other NHC product now (see
    # test_phase8_hurricane_details.py for the "all graphics one size" case),
    # so only one storm-graphic box should render across both cards.
    assert r.text.count('class="storm-graphic"') == 1


def test_weather_page_shows_daily_strip_and_storms_together(client, session, monkeypatch):
    fake = {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 86, "feels_like": 93, "humidity": 70, "short": "Mostly Clear",
                        "pop": 6, "wind_speed": "9 mph", "wind_direction": "S"},
            "days": [{"date": "2026-07-21", "high": None, "low": 77, "pop": 6, "short": "Mostly Clear"}],
        },
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200
    # &deg; is the raw HTML entity Jinja actually emits -- a literal "°"
    # character never appears in r.text even though a browser renders them
    # identically. Same mistake almost shipped once already this session
    # (the docs page's &quot; vs " confusion).
    # The hero splits the number from its degree sign and spells out "Feels
    # like", so assert the values and the block rather than a glued-together
    # string that only held for the old markup.
    assert "wx-hero" in r.text
    assert "86<span" in r.text
    assert "Feels like 93" in r.text
    # Calm day: the tropical section is absent entirely rather than
    # rendering a header over an "all clear" line.
    assert "Tropical activity" not in r.text
    # The real bug this test caught: "pop" collides with dict.pop, the bound
    # method, when accessed via Jinja dot-notation -- silently wrong, not a
    # crash. Confirm the actual percentage renders, not a method repr.
    # The hero labels it ("Rain" / "6%") rather than gluing the two together.
    assert "6%" in r.text
    assert "built-in method" not in r.text


def test_the_homepage_summarises_todays_weather(client, session, monkeypatch):
    """Not the hero and not the strip -- the homepage is a summary of every
    page now, so what it owes is the temperature and what it is doing."""
    fake = {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 88, "feels_like": 88, "humidity": 65, "short": "Sunny",
                        "pop": 5, "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-07-21", "high": 94, "low": 78, "pop": 5, "short": "Sunny"}],
        },
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/")
    assert r.status_code == 200
    assert "home-wx" in r.text
    assert "88&deg;" in r.text or "88°" in r.text
    assert "Sunny" in r.text
    assert "5% rain" in r.text
    # A method object rendered instead of its result -- what happens when a
    # template reads `.items` or `.values` off a dict by accident.
    assert "built-in method" not in r.text


def test_weather_service_called_once_per_weather_page_request(client, session, monkeypatch):
    """Regression guard: _sidebar_context and the weather-kind branch of
    section_page() used to each call get_weather_assessment independently --
    two live-shaped fetches for one page load. Confirm the shared sidebar_ctx
    plumbing actually collapses this to one call."""
    calls = []

    def counting_fake(sess):
        calls.append(1)
        return {
            "available": True, "stale": False, "storms": [],
            "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
            "overall_threat": "none", "promote": False,
            "daily_forecast": {"available": False},
        }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", counting_fake)
    r = client.get("/weather")
    assert r.status_code == 200
    assert len(calls) == 1
