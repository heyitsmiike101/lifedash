"""Phase 8: turning the weather page into a one-stop-shop for an oncoming
hurricane -- extra NHC product graphics, Saffir-Simpson category, the
closest-approach trend sparkline, a home wind-arrival timeline, and full
NWS alert text (not just headlines).
"""

from __future__ import annotations

import os

from app.models import StormSnapshot, utcnow
from app.services import weather

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _read_fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


# ------------------------------------------------------------- NHC graphics


def test_extract_all_storm_graphics_from_real_page():
    html = _read_fixture("nhc_graphics_page.html")
    graphics = weather.extract_storm_graphics(html)
    # All five products we surface are present on this real advisory page.
    for key in ("cone", "key_messages", "arrival_of_winds", "wind_probabilities", "peak_surge"):
        assert key in graphics, f"missing {key}"
        assert graphics[key]["url"].startswith("https://www.nhc.noaa.gov/")
        assert "_sm" not in graphics[key]["url"]  # full-size, never the thumbnail
        assert graphics[key]["label"]


def test_graphic_slugs_map_to_distinct_urls():
    html = _read_fixture("nhc_graphics_page.html")
    graphics = weather.extract_storm_graphics(html)
    urls = [g["url"] for g in graphics.values()]
    assert len(urls) == len(set(urls))  # no two products collapse to the same image


def test_cone_extractor_still_works_via_general_helper():
    html = _read_fixture("nhc_graphics_page.html")
    assert weather.extract_cone_image_url(html) == (
        "https://www.nhc.noaa.gov/storm_graphics/AT02/refresh/"
        "AL022026_5day_cone+png/212348_5day_cone.png"
    )


def test_extract_graphics_returns_empty_on_unrecognized_page():
    assert weather.extract_storm_graphics("<html>nothing</html>") == {}


# ----------------------------------------------------------- Saffir-Simpson


def test_saffir_simpson_boundaries():
    assert weather.saffir_simpson(30)["label"] == "Tropical Depression"
    assert weather.saffir_simpson(30)["category"] is None
    assert weather.saffir_simpson(50)["label"] == "Tropical Storm"
    assert weather.saffir_simpson(64)["category"] == 1
    assert weather.saffir_simpson(83)["category"] == 2
    assert weather.saffir_simpson(96)["category"] == 3
    assert weather.saffir_simpson(113)["category"] == 4
    assert weather.saffir_simpson(137)["category"] == 5


def test_saffir_simpson_converts_kt_to_mph():
    # 65 kt -> ~75 mph, i.e. just into Category 1.
    result = weather.saffir_simpson(65)
    assert result["category"] == 1
    assert 74 <= result["mph"] <= 76


def test_saffir_simpson_none_for_missing_wind():
    assert weather.saffir_simpson(None) is None


# --------------------------------------------------------------- sparkline


def test_build_sparkline_none_for_under_two_points():
    assert weather.build_sparkline([]) is None
    assert weather.build_sparkline([300.0]) is None
    assert weather.build_sparkline([None, None]) is None


def test_build_sparkline_direction_closer_when_distance_shrinks():
    sl = weather.build_sparkline([400.0, 350.0, 280.0])
    assert sl is not None
    assert sl["direction"] == "closer"
    assert sl["first"] == 400.0
    assert sl["last"] == 280.0
    assert len(sl["points"].split()) == 3


def test_build_sparkline_direction_farther_when_distance_grows():
    sl = weather.build_sparkline([200.0, 260.0, 340.0])
    assert sl["direction"] == "farther"


def test_build_sparkline_inverts_y_so_closer_plots_higher():
    # Smaller distance should map to a smaller y (higher on screen). The last
    # point (280, the closest) must sit above the first (400) => smaller y.
    sl = weather.build_sparkline([400.0, 280.0])
    ys = [float(p.split(",")[1]) for p in sl["points"].split()]
    assert ys[1] < ys[0]


# ----------------------------------------------------------- storm trend


def test_storm_trend_orders_oldest_first(session):
    base = utcnow()
    for i, dist in enumerate([400.0, 360.0, 300.0]):
        session.add(StormSnapshot(
            storm_id="al99test", name="Teststorm", classification="HU",
            captured_at=base.replace(microsecond=i),  # strictly increasing
            closest_mi=dist + 10, effective_mi=dist, threat_level="elevated",
        ))
    session.commit()
    trend = weather.storm_trend(session, "al99test")
    assert [t["effective_mi"] for t in trend] == [400.0, 360.0, 300.0]


# ------------------------------------------------------------ wind timeline


def test_build_wind_timeline_detects_ts_and_hurricane_onset():
    periods = [
        {"startTime": "2026-07-21T08:00:00-04:00", "windSpeed": "15 mph", "windGust": "20 mph"},
        {"startTime": "2026-07-21T09:00:00-04:00", "windSpeed": "30 mph", "windGust": "45 mph"},
        {"startTime": "2026-07-21T10:00:00-04:00", "windSpeed": "60 mph", "windGust": "80 mph"},
    ]
    wt = weather.build_wind_timeline(periods)
    assert wt["ts_onset"] == "2026-07-21T09:00:00-04:00"  # first gust >= 39
    assert wt["hurricane_onset"] == "2026-07-21T10:00:00-04:00"  # first gust >= 74
    assert wt["peak_gust"] == 80


def test_build_wind_timeline_no_onset_in_calm():
    periods = [{"startTime": "2026-07-21T08:00:00-04:00", "windSpeed": "5 mph", "windGust": "10 mph"}]
    wt = weather.build_wind_timeline(periods)
    assert wt["ts_onset"] is None
    assert wt["hurricane_onset"] is None


def test_parse_mph_takes_highest_in_range():
    assert weather._parse_mph("15 to 25 mph") == 25
    assert weather._parse_mph("10 mph") == 10
    assert weather._parse_mph(None) is None
    assert weather._parse_mph("calm") is None


# ----------------------------------------------------------- full NWS alerts


def test_parse_nws_alerts_includes_full_detail():
    data = {"features": [{"properties": {
        "event": "Hurricane Warning", "headline": "Hurricane Warning issued",
        "severity": "Extreme", "urgency": "Immediate", "areaDesc": "Pasco, FL",
        "effective": "2026-07-21T12:00:00-04:00", "expires": "2026-07-22T12:00:00-04:00",
        "description": "A hurricane warning means...", "instruction": "Evacuate if told to.",
    }}]}
    parsed = weather.parse_nws_alerts(data)
    assert parsed["warning"] is True
    assert len(parsed["alerts"]) == 1
    a = parsed["alerts"][0]
    assert a["event"] == "Hurricane Warning"
    assert a["severity"] == "Extreme"
    assert a["instruction"] == "Evacuate if told to."
    assert a["description"].startswith("A hurricane warning")
    # Backward-compat keys the banner and older tests rely on still present.
    assert parsed["headlines"] == ["Hurricane Warning issued"]


def test_parse_nws_alerts_empty_when_no_features():
    parsed = weather.parse_nws_alerts({"features": []})
    assert parsed["alerts"] == []
    assert parsed["warning"] is False


# --------------------------------------------------------------- rendering


def _storm(**over):
    base = {
        "storm_id": "al02test", "name": "Testly", "classification": "HU",
        "intensity_kt": 100, "pressure_mb": 960, "movement_dir": 300, "movement_speed": 12,
        "closest_mi": 180.0, "effective_mi": 150.0, "lead_hours": 36.0,
        "closest_at": "2026-07-23T09:00:00+00:00", "threat_level": "high",
        "cone_image_url": "https://www.nhc.noaa.gov/x_5day_cone.png",
        "graphics": {
            "cone": {"url": "https://www.nhc.noaa.gov/x_5day_cone.png", "label": "5-day track & cone"},
            "peak_surge": {"url": "https://www.nhc.noaa.gov/x_peak_surge.png", "label": "Peak storm surge"},
            "arrival_of_winds": {"url": "https://www.nhc.noaa.gov/x_toa.png", "label": "Earliest arrival of tropical-storm-force winds"},
        },
        "saffir": {"category": 3, "label": "Category 3 hurricane", "mph": 115, "kt": 100},
        "trend": [{"effective_mi": 220.0}, {"effective_mi": 150.0}],
        "sparkline": {"points": "4.0,40.0 236.0,4.0", "width": 240, "height": 44,
                      "first": 220.0, "last": 150.0, "min": 150.0, "max": 220.0, "direction": "closer"},
        "raw_advisory": "TEST ADVISORY",
    }
    base.update(over)
    return base


def _assessment(**over):
    base = {
        "available": True, "stale": False, "storms": [_storm()],
        "nws_alerts": {
            "warning": True, "watch": False, "events": ["Hurricane Warning"],
            "headlines": ["Hurricane Warning issued for the area"],
            "alerts": [{
                "event": "Hurricane Warning", "headline": "Hurricane Warning issued for the area",
                "severity": "Extreme", "urgency": "Immediate", "area": "Pasco, FL",
                "effective": "2026-07-21T12:00:00-04:00", "expires": "2026-07-22T12:00:00-04:00",
                "description": "A Hurricane Warning is in effect.", "instruction": "Follow evacuation orders.",
            }],
        },
        "overall_threat": "high", "promote": True,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 84, "feels_like": 90, "humidity": 75, "short": "Windy",
                        "pop": 80, "wind_speed": "25 mph", "wind_direction": "NE"},
            "days": [{"date": "2026-07-21", "high": 88, "low": 78, "pop": 80, "short": "Windy"}],
            "wind_timeline": {
                "points": [
                    {"time": "2026-07-21T08:00:00-04:00", "mph": 30, "gust": 45, "short": "Windy"},
                    {"time": "2026-07-21T11:00:00-04:00", "mph": 55, "gust": 80, "short": "Hurricane"},
                ],
                "peak_gust": 80, "ts_onset": "2026-07-21T08:00:00-04:00",
                "hurricane_onset": "2026-07-21T11:00:00-04:00",
            },
        },
    }
    base.update(over)
    return base


def test_weather_page_renders_saffir_and_extra_graphics(client, monkeypatch):
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: _assessment())
    r = client.get("/weather")
    assert r.status_code == 200
    assert "Category 3 hurricane" in r.text
    assert "115 mph" in r.text
    # Every product renders in one equal-size grid -- cone included now, not
    # shown large and separately (see app.css .storm-graphics).
    assert "Peak storm surge" in r.text
    assert "Earliest arrival of tropical-storm-force winds" in r.text
    assert r.text.count('class="storm-graphic"') == 3  # cone + surge + arrival
    # No silent Jinja method-repr leaking (the dict.items pitfall guard).
    assert "built-in method" not in r.text


def test_weather_page_renders_trend_sparkline(client, monkeypatch):
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: _assessment())
    r = client.get("/weather")
    assert "Closest-approach trend" in r.text
    assert "trending toward home" in r.text
    assert "<polyline" in r.text


def test_weather_page_renders_wind_timeline(client, monkeypatch):
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: _assessment())
    r = client.get("/weather")
    assert "Wind at home" in r.text
    assert "Hurricane-force wind" in r.text
    assert "Peak gust ~80 mph" in r.text


def test_weather_page_renders_full_alert_text(client, monkeypatch):
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: _assessment())
    r = client.get("/weather")
    assert "A Hurricane Warning is in effect." in r.text
    assert "Follow evacuation orders." in r.text
    assert "What to do:" in r.text


def test_weather_page_hides_wind_timeline_when_no_storms(client, monkeypatch):
    calm = _assessment(storms=[], overall_threat="none", promote=False)
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: calm)
    r = client.get("/weather")
    assert r.status_code == 200
    assert "Wind at home" not in r.text  # noise when nothing's coming
    # Calm day: the tropical section is absent entirely rather than
    # rendering a header over an "all clear" line.
    assert "Tropical activity" not in r.text
