"""The 30-day strip at the bottom of the weather page.

The honesty problem is the whole feature. Nothing publishes skilful daily
highs, lows and rain chances a month out -- Open-Meteo, the longest-range
keyless source there is, refuses a request past 16 days ("Allowed range 0 to
16"), and beyond about two weeks the atmosphere simply stops being
predictable. So the strip is a forecast for as long as one exists and then
what these dates are normally like here, worked out from ten years of
observations, and the two are never allowed to look like the same thing.

These tests pin that separation: which rows are which, that the rain number
means something different either side of the line and says so, and that the
whole thing degrades to nothing rather than to something invented.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from app.services import weather


# ------------------------------------------------------------- the normals


def _archive(rows: list[tuple[str, float, float, float]]) -> str:
    return json.dumps({"daily": {
        "time": [r[0] for r in rows],
        "temperature_2m_max": [r[1] for r in rows],
        "temperature_2m_min": [r[2] for r in rows],
        "precipitation_sum": [r[3] for r in rows],
    }})


def test_a_date_is_averaged_across_every_year_it_appears_in() -> None:
    rows = [(f"{year}-06-15", 90.0, 70.0, 0.0) for year in range(2016, 2026)]
    rows.append(("2016-06-15", 90.0, 70.0, 0.0))
    normals = weather.normals_by_day(_archive(rows))
    assert normals[(6, 15)]["high"] == 90
    assert normals[(6, 15)]["low"] == 70


def test_a_date_pools_the_days_around_it_too() -> None:
    """One year's cold snap on the 14th must not make the 14th permanently
    colder than the 13th and the 15th."""
    rows = [("2020-06-14", 60.0, 40.0, 0.0), ("2020-06-15", 90.0, 70.0, 0.0)]
    normals = weather.normals_by_day(_archive(rows))
    # Both readings are within NORMALS_WINDOW_DAYS of both dates, so both dates
    # see both -- the average, not the outlier.
    assert normals[(6, 14)]["high"] == normals[(6, 15)]["high"] == 75


def test_rain_is_how_often_it_actually_rained() -> None:
    """Not a chance of rain -- history cannot answer that -- and not a trace of
    drizzle either, which every gridded dataset records on most days."""
    rows = [
        ("2020-06-15", 90.0, 70.0, 0.5),      # wet
        ("2021-06-15", 90.0, 70.0, 0.0),      # dry
        ("2022-06-15", 90.0, 70.0, 0.001),    # a trace: not a rainy day
        ("2023-06-15", 90.0, 70.0, 0.20),     # wet
    ]
    normals = weather.normals_by_day(_archive(rows))
    assert normals[(6, 15)]["pop"] == 50


def test_nothing_at_all_is_survivable() -> None:
    assert weather.normals_by_day(None) == {}
    assert weather.normals_by_day("not json") == {}
    assert weather.normals_by_day(json.dumps({"daily": {}})) == {}


# ------------------------------------------------------------- the two halves


def _forecast_payload(days: int, start: date) -> str:
    return json.dumps({"daily": {
        "time": [(start + timedelta(days=i)).isoformat() for i in range(days)],
        "temperature_2m_max": [90.0] * days,
        "temperature_2m_min": [70.0] * days,
        "precipitation_probability_max": [20] * days,
    }})


@pytest.fixture
def wired(monkeypatch):
    """Both sources answered from fixtures; no network in a test."""
    today = weather._local_today()
    archive_rows = []
    for year in range(2016, 2026):
        for offset in range(0, 366, 1):
            day = date(year, 1, 1) + timedelta(days=offset)
            if day.year != year:
                break
            archive_rows.append((day.isoformat(), 80.0, 60.0, 0.5))

    # The NWS half of the page too, so the strip is rendered through the real
    # template rather than into a page that bailed out above it.
    points = json.dumps({"properties": {
        "gridId": "TBW", "gridX": 66, "gridY": 107,
        "forecast": "https://api.weather.gov/gridpoints/TBW/66,107/forecast",
        "forecastHourly": "https://api.weather.gov/gridpoints/TBW/66,107/forecast/hourly",
    }})
    nws_days = json.dumps({"properties": {"periods": [
        {"startTime": f"{today}T06:00:00-04:00", "isDaytime": True, "temperature": 94,
         "shortForecast": "Sunny", "probabilityOfPrecipitation": {"value": 9}},
    ]}})
    nws_hourly = json.dumps({"properties": {"periods": [
        {"temperature": 86, "relativeHumidity": {"value": 70}, "shortForecast": "Clear",
         "probabilityOfPrecipitation": {"value": 6}, "windSpeed": "9 mph", "windDirection": "S"},
    ]}})

    def fake_fetch(session, key, url, ttl, headers=None):
        if key.startswith("month_ahead:"):
            return _forecast_payload(weather.MONTH_FORECAST_DAYS, today), False, True
        if key.startswith("normals:"):
            return _archive(archive_rows), False, True
        if key.startswith("nws_points:"):
            return points, False, True
        if key.startswith("nws_hourly:"):
            return nws_hourly, False, True
        if key.startswith("nws_forecast:"):
            return nws_days, False, True
        return None, True, False

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    # Slice 18B: the page-level tests below render /weather through the real
    # template, whose hero/hourly/7-day/30-day content is now gated on
    # home_location_state != "unset" (test_phase183_audit_projects_api_
    # weather.py) -- this fixture never touches home_lat/home_lon, so
    # without this the page would show the new empty state instead.
    monkeypatch.setattr("app.routers.ui.home_coords_set", lambda session: True)
    return today


def test_the_strip_is_thirty_days_of_two_different_things(session, wired) -> None:
    built = weather.build_month_ahead(session, 28.0, -82.0)
    assert built["available"] is True
    assert len(built["days"]) == weather.MONTH_TOTAL_DAYS == 30
    # 16 is the ceiling of the forecast source, not a number chosen here.
    assert built["forecast_days"] == weather.MONTH_FORECAST_DAYS == 16
    assert built["normal_days"] == 14

    kinds = [d["kind"] for d in built["days"]]
    assert set(kinds) == {"forecast", "normal"}
    # Forecast first, normals after, never interleaved.
    assert kinds == ["forecast"] * 16 + ["normal"] * 14


def test_every_row_carries_the_three_numbers_asked_for(session, wired) -> None:
    for day in weather.build_month_ahead(session, 28.0, -82.0)["days"]:
        assert day["high"] is not None
        assert day["low"] is not None
        assert day["pop"] is not None
        assert day["date"]


def test_the_days_run_forward_without_a_gap(session, wired) -> None:
    days = weather.build_month_ahead(session, 28.0, -82.0)["days"]
    dates = [date.fromisoformat(d["date"]) for d in days]
    assert dates[0] == wired
    for earlier, later in zip(dates, dates[1:]):
        assert later - earlier == timedelta(days=1)


def test_one_scale_across_the_whole_month(session, wired) -> None:
    """The bar geometry is what makes the strip readable, and it only means
    anything if all thirty rows share a scale."""
    days = weather.build_month_ahead(session, 28.0, -82.0)["days"]
    scales = {(d["bar"]["week_low"], d["bar"]["week_high"]) for d in days if d.get("bar")}
    assert len(scales) == 1


def test_without_a_forecast_there_is_no_strip(session, monkeypatch) -> None:
    """Normals alone are not a 30-day weather view, they are an almanac."""
    monkeypatch.setattr(weather, "fetch_with_cache", lambda *a, **kw: (None, True, False))
    built = weather.build_month_ahead(session, 28.0, -82.0)
    assert built["available"] is False
    assert built["days"] == []


def test_without_normals_the_strip_is_just_shorter(session, monkeypatch) -> None:
    today = weather._local_today()

    def only_forecast(session, key, url, ttl, headers=None):
        if key.startswith("month_ahead:"):
            return _forecast_payload(weather.MONTH_FORECAST_DAYS, today), False, True
        return None, True, False

    monkeypatch.setattr(weather, "fetch_with_cache", only_forecast)
    built = weather.build_month_ahead(session, 28.0, -82.0)
    assert built["available"] is True
    assert built["forecast_days"] == 16 and built["normal_days"] == 0
    assert all(d["kind"] == "forecast" for d in built["days"])


# ------------------------------------------------------------------ the page


def test_the_page_shows_the_strip_and_says_where_it_stops(client, session, wired) -> None:
    page = client.get("/weather")
    assert page.status_code == 200
    assert "The next 30 days" in page.text
    # The line between the halves is announced in the strip itself.
    assert "no forecast to give" in page.text
    assert "10-year averages" in page.text


def test_the_two_halves_are_drawn_differently(client, session, wired) -> None:
    text = client.get("/weather").text
    assert text.count("wx-month-day") == 30
    assert text.count("is-normal") == 14


def test_a_normal_is_never_dressed_up_as_a_wet_day(client, session, wired) -> None:
    """The fixture's normals are 100% rain days, which in the forecast half
    would light up as a wet day. Here it means "this is the rainy season",
    and colouring it as a warning would misread the number."""
    import re

    text = client.get("/weather").text
    for row in re.findall(r'<div class="wx-day wx-month-day[^"]*is-normal[^>]*>.*?</div>\s*</div>', text, re.S):
        assert "is-wet" not in row


def test_the_rain_column_says_which_question_it_answered(client, session, wired) -> None:
    text = client.get("/weather").text
    assert "chance of rain" in text          # the forecast half
    assert "of these dates" in text          # the normals half


# --------------------------------------------------- what an average hides


def test_a_normal_carries_the_range_the_average_came_from() -> None:
    """An average on its own is the least useful honest number there is. The
    same 72-degree average can come from ten placid Decembers or from a decade
    that ran 61 to 80, and only one of those is worth planning around."""
    rows = []
    for year, high in zip(range(2016, 2026), [60, 64, 68, 70, 72, 74, 76, 78, 80, 84]):
        rows.append((f"{year}-12-10", float(high), float(high - 15), 0.0))
    normals = weather.normals_by_day(_archive(rows))[(12, 10)]

    assert normals["high"] == 73                      # the average
    assert normals["usual_low"] < normals["low"]      # and the width around it
    assert normals["usual_high"] > normals["high"]
    # Trimmed rather than min-to-max: one freak year must not set the width.
    assert normals["usual_high"] <= 84


def test_a_steady_date_gets_a_narrow_band_and_a_wild_one_a_wide_band() -> None:
    steady = [(f"{y}-06-15", 90.0, 70.0, 0.0) for y in range(2016, 2026)]
    wild = [(f"{y}-06-15", 90.0 + swing, 70.0 - swing, 0.0)
            for y, swing in zip(range(2016, 2026), [-14, -9, -5, -2, 0, 2, 4, 7, 10, 15])]

    narrow = weather.normals_by_day(_archive(steady))[(6, 15)]
    broad = weather.normals_by_day(_archive(wild))[(6, 15)]
    assert narrow["usual_high"] - narrow["usual_low"] < broad["usual_high"] - broad["usual_low"]


def test_only_the_normals_carry_a_band(session, wired) -> None:
    """A forecast has a range of its own; a band behind it would be two
    different claims drawn on one bar."""
    days = weather.build_month_ahead(session, 28.0, -82.0)["days"]
    assert all(d["band"] is None for d in days if d["kind"] == "forecast")
    assert all(d["band"] is not None for d in days if d["kind"] == "normal")


def test_the_band_shares_the_bars_scale(session, wired) -> None:
    for day in weather.build_month_ahead(session, 28.0, -82.0)["days"]:
        if not day["band"]:
            continue
        # The band is what the date has run; the bar is what it averages, so
        # the average has to sit inside the range it was averaged from.
        assert day["band"]["left"] <= day["bar"]["left"] + 0.1
        assert (day["band"]["left"] + day["band"]["width"]
                >= day["bar"]["left"] + day["bar"]["width"] - 0.1)


def test_the_page_explains_the_band(client, session, wired) -> None:
    text = client.get("/weather").text
    assert "wx-day-band" in text
    assert "an average hides" in text
    assert "has run" in text          # the per-row tooltip
