"""Several systems that aren't storms yet get one compact panel, next to the
radar, instead of several full-height storm cards.

The threshold is the whole design: one development still deserves a real card
(it is the only thing happening and the page has room), and the clutter only
starts at two.
"""

from __future__ import annotations

import pytest

from app.services.weather import is_development


@pytest.fixture(autouse=True)
def gulf_coast_home(client, session):
    """These tests are about how close a system is, so they need a home the
    Atlantic can reach.

    They used to ride on the shipped first-boot location happening to be on the
    Gulf coast -- which made them depend on a default that had no business
    being a real address in the first place. Restored afterwards: the suite
    shares one database, and a test that leaves the home location somewhere
    else breaks whatever runs next.
    """
    from app.config import settings
    from app.services import location as location_svc

    location_svc.update_home_location(
        session, lat=34.2257, lon=-77.9447, label="Gulf coast", zip_code="28401",
    )
    session.commit()
    yield
    location_svc.update_home_location(
        session, lat=settings.home_lat, lon=settings.home_lon,
        label=settings.home_label, zip_code=settings.home_zip,
    )
    session.commit()



# --------------------------------------------------------------- classifying


@pytest.mark.parametrize("code", ["DB", "LO", "TD", "SD", "PTC", "STD"])
def test_pre_storm_classifications_are_developments(code):
    assert is_development({"classification": code, "intensity_kt": 25}) is True


@pytest.mark.parametrize("code", ["TS", "HU", "MH"])
def test_a_named_storm_is_not_a_development(code):
    assert is_development({"classification": code, "intensity_kt": 50}) is False


def test_classification_wins_over_wind():
    """A potential tropical cyclone often has no intensity published yet, and
    an unfamiliar code with real hurricane winds is still a hurricane."""
    assert is_development({"classification": "PTC", "intensity_kt": None}) is True
    assert is_development({"classification": "ZZ", "intensity_kt": 90}) is False


def test_wind_is_the_fallback_when_there_is_no_code():
    """34kt is the tropical-storm threshold. Below it is pre-storm whatever it
    was labelled; at or above it is a storm."""
    assert is_development({"classification": None, "intensity_kt": 30}) is True
    assert is_development({"classification": "", "intensity_kt": 40}) is False


def test_an_unknown_system_with_no_wind_is_not_assumed_to_be_a_development():
    """Nothing known about it is not evidence that it is harmless -- it keeps
    the full card, where the missing data is at least visible."""
    assert is_development({"classification": "", "intensity_kt": None}) is False


# --------------------------------------------------------------- partitioning


def _assessment(client, monkeypatch, storms):
    """Drive get_weather_assessment with a synthetic CurrentStorms feed."""
    import json

    from app.services import weather

    def _fake_fetch(session, key, url, *args, **kwargs):
        body = json.dumps({"activeStorms": storms}) if "CurrentStorms" in url else "{}"
        return body, False, True

    monkeypatch.setattr(weather, "fetch_with_cache", _fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(
        weather, "fetch_allergens",
        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True},
    )
    return weather


def _storm(sid, name, classification, wind):
    return {
        "id": sid, "name": name, "classification": classification,
        "intensity": str(wind), "pressure": "1005",
        "latitudeNumeric": 24.0, "longitudeNumeric": -80.0,
        "movementDir": 300, "movementSpeed": 10,
        "lastUpdate": "2026-08-12T00:00:00.000Z", "forecastAdvisory": {},
    }


def test_two_developments_are_split_out_of_the_storm_list(client, session, monkeypatch):
    weather = _assessment(client, monkeypatch, [
        _storm("al912026", "Invest 91L", "DB", 25),
        _storm("al922026", "Invest 92L", "LO", 20),
    ])
    result = weather.get_weather_assessment(session)
    assert len(result["developments"]) == 2
    assert result["storms"] == []


def test_one_development_keeps_its_full_card(client, session, monkeypatch):
    """Below the threshold nothing moves -- the compact panel exists to stop a
    feed of near-identical cards, and one card is not a feed."""
    weather = _assessment(client, monkeypatch, [_storm("al912026", "Invest 91L", "DB", 25)])
    result = weather.get_weather_assessment(session)
    assert result["developments"] == []
    assert len(result["storms"]) == 1


def test_named_storms_are_never_moved_into_the_panel(client, session, monkeypatch):
    weather = _assessment(client, monkeypatch, [
        _storm("al012026", "Bertha", "TS", 50),
        _storm("al912026", "Invest 91L", "DB", 25),
        _storm("al922026", "Invest 92L", "LO", 20),
    ])
    result = weather.get_weather_assessment(session)
    assert [s["name"] for s in result["storms"]] == ["Bertha"]
    assert len(result["developments"]) == 2


def test_a_development_carries_the_same_assessment_a_storm_does(client, session, monkeypatch):
    """Partitioned after enrichment on purpose: one of these becoming a named
    storm must not change what is already known about it."""
    weather = _assessment(client, monkeypatch, [
        _storm("al912026", "Invest 91L", "DB", 25),
        _storm("al922026", "Invest 92L", "LO", 20),
    ])
    dev = weather.get_weather_assessment(session)["developments"][0]
    for key in ("closest_mi", "threat_level", "saffir", "trend", "sparkline"):
        assert key in dev, f"{key} missing -- the panel shows less, it does not know less"


# ------------------------------------------------------------------ rendering


def test_the_panel_renders_beside_the_radar(client, session, monkeypatch):
    weather = _assessment(client, monkeypatch, [
        _storm("al912026", "Invest 91L", "DB", 25),
        _storm("al922026", "Invest 92L", "LO", 20),
    ])
    weather.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "radar-row" in html
    assert "developments-panel" in html
    assert "Invest 91L" in html
    assert "Watching" in html


def test_a_named_storm_too_far_away_is_acknowledged_not_hidden(
    client, session, monkeypatch
):
    """Cristobal was 2,474 miles away, past the 1,500 mile cutoff, so it was
    dropped silently -- and the page said there were no tropical storms while
    the NHC outlook map beside it drew CRISTOBAL by name. The cutoff is right;
    the silence was not."""
    import json

    from app.services import weather

    far = _storm("al032026", "Cristobal", "TS", 40)
    far["latitudeNumeric"], far["longitudeNumeric"] = 37.2, -41.0

    def fake_fetch(session, key, url, *args, **kwargs):
        if "CurrentStorms" in url:
            return json.dumps({"activeStorms": [far]}), False, True
        return "{}", False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(
        weather, "fetch_allergens",
        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True},
    )

    result = weather.get_weather_assessment(session)
    assert result["storms"] == [], "still too far to track"
    assert [d["name"] for d in result["distant_storms"]] == ["Cristobal"]
    assert result["distant_storms"][0]["miles"] > 1500
