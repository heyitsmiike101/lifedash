"""Phase 10 gate: the weather page carries a real hourly + daily forecast
(rain, temp, wind speed AND direction).

The Overview half of this file -- "a dozen configured-but-quiet searches must
not render a dozen empty headers" -- went with the scouting sections in v11.
"""

from __future__ import annotations

from app.services import weather


# ------------------------------------------------------------------- weather


def test_build_hourly_forecast_carries_temp_rain_and_wind():
    periods = [
        {"startTime": "2026-07-28T10:00:00-04:00", "temperature": 88,
         "probabilityOfPrecipitation": {"value": 30}, "relativeHumidity": {"value": 71},
         "windSpeed": "10 mph", "windDirection": "SSW", "shortForecast": "Partly Sunny"},
        {"startTime": "2026-07-28T11:00:00-04:00", "temperature": 90,
         "probabilityOfPrecipitation": {"value": None},
         "windSpeed": "5 to 15 mph", "windDirection": "W", "shortForecast": "Sunny"},
    ]
    out = weather.build_hourly_forecast(periods)
    assert len(out) == 2
    assert out[0] == {
        "time": "2026-07-28T10:00:00-04:00", "temp": 88, "pop": 30, "humidity": 71,
        # 88F at 71% humidity feels like 101, which matches the NWS's own
        # published chart. See weather.feels_like, which returns None when
        # there is nothing worth saying.
        "feels_like": 101,
        "wind_mph": 10, "wind_dir": "SSW", "wind_deg": 22, "short": "Partly Sunny",
    }
    # A null probabilityOfPrecipitation is 0% rain, not a missing value the
    # template then has to guard against.
    assert out[1]["pop"] == 0
    # A range takes its top end -- 15, not 5.
    assert out[1]["wind_mph"] == 15
    # No humidity reported, so there is no heat index to compute and the
    # template gets None rather than a number invented from one variable.
    assert out[1]["feels_like"] is None


def test_build_hourly_forecast_caps_at_requested_hours():
    periods = [{"startTime": f"2026-07-28T{h:02d}:00:00-04:00", "temperature": 80}
               for h in range(0, 24)]
    assert len(weather.build_hourly_forecast(periods, hours=6)) == 6


def test_group_periods_by_day_carries_wind():
    periods = [
        {"startTime": "2026-07-28T06:00:00-04:00", "isDaytime": True, "temperature": 93,
         "shortForecast": "Sunny", "probabilityOfPrecipitation": {"value": 20},
         "windSpeed": "10 to 15 mph", "windDirection": "E"},
        {"startTime": "2026-07-28T18:00:00-04:00", "isDaytime": False, "temperature": 77,
         "shortForecast": "Clear", "probabilityOfPrecipitation": {"value": 5},
         "windSpeed": "5 mph", "windDirection": "NE"},
    ]
    days = weather._group_periods_by_day(periods)
    assert len(days) == 1
    # Daytime wind wins: that's the half of the day you're out in it.
    assert days[0]["wind_mph"] == 15
    assert days[0]["wind_dir"] == "E"


def test_weather_page_renders_hourly_and_daily_forecast(client, monkeypatch):
    fake = {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [],
                       "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 88, "feels_like": 95, "humidity": 65, "short": "Sunny",
                        "pop": 5, "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-07-28", "high": 93, "low": 77, "pop": 40,
                      "short": "Showers", "wind_mph": 12, "wind_dir": "SSW"}],
            "hourly": [{"time": "2026-07-28T10:00:00-04:00", "temp": 88, "pop": 30,
                        "humidity": 70, "wind_mph": 9, "wind_dir": "SSW",
                        "short": "Partly Sunny"}],
        },
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    # Slice 18B: the hero/hourly/7-day content this test checks is now gated
    # on home_location_state != "unset" (see test_phase183_audit_
    # projects_api_weather.py) -- this test fakes the forecast payload but
    # never touches home_lat/home_lon, so without this the page would render
    # the new empty state instead of the content being asserted on below.
    monkeypatch.setattr("app.routers.ui.home_coords_set", lambda session: True)
    r = client.get("/weather")
    assert r.status_code == 200
    assert "Next 24 hours" in r.text
    assert "Next 7 days" in r.text
    assert "30%" in r.text          # hourly chance of rain
    assert "9" in r.text            # hourly wind mph
    assert "SSW" in r.text          # wind direction, not just speed
    assert "wx-day" in r.text       # day cards, not table rows
    assert "12<small>" in r.text    # daily wind speed
    assert "built-in method" not in r.text   # dict.pop shadowing guard


def test_weather_page_survives_missing_hourly_key(client, monkeypatch):
    """Older cached payloads (and the degraded path) have no `hourly` key at
    all -- the page must render without it rather than 500."""
    fake = {
        "available": True, "stale": True, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [],
                       "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {"available": True, "stale": True, "current": None, "days": []},
    }
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200
    assert "Next 24 hours" not in r.text


def test_wind_arrow_points_where_wind_is_blowing_to():
    from app.templating import wind_arrow

    # NWS reports the direction wind comes FROM: a north wind blows southward,
    # so its arrow points down.
    assert wind_arrow("N") == "↓"
    assert wind_arrow("S") == "↑"
    assert wind_arrow("") == ""
    assert wind_arrow(None) == ""
    assert wind_arrow("bogus") == ""


# ------------------------------------------------------------- what it feels like


def test_feels_like_only_speaks_up_when_it_has_something_to_say():
    """Three cases where a number would be noise rather than information."""
    assert weather.feels_like(None, 70) is None          # no temperature
    assert weather.feels_like(88, None) is None          # no humidity
    assert weather.feels_like(74, 95) is None            # below 80F the formula diverges
    assert weather.feels_like(88, 30) is None            # within a couple of degrees


def test_feels_like_reports_a_humid_afternoon():
    """Both values agree with the NWS heat-index chart to within a degree,
    which is the thing anyone would check this against."""
    assert weather.feels_like(88, 71) == 101
    assert weather.feels_like(93, 69) == 115


def test_the_dry_air_correction_does_not_crash():
    """Reached only below 13% humidity, which is why a missing `import math`
    survived the first round of testing here entirely."""
    assert weather._heat_index_f(100.0, 8.0) < 100.0


def test_the_humid_cool_correction_raises_the_index():
    plain = weather.feels_like(84, 80)
    corrected = weather.feels_like(84, 92)
    assert corrected is not None and (plain is None or corrected > plain)
