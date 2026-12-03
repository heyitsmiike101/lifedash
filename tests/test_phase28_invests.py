"""The Tropical Weather Outlook -- the invests.

The parser reads a WRITTEN FORECAST. NHC rewords it constantly and the only
parts that hold still are the section headers and the formation-chance lines,
so these tests pin exactly those and nothing about the prose.

The fixture is a real product captured from the live feed, with two areas at
different confidence levels, which is the case that matters.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import nhc_two

FIXTURE = Path(__file__).parent / "fixtures" / "two_atlantic.xml"


@pytest.fixture
def outlook_xml():
    return FIXTURE.read_text()


@pytest.fixture(autouse=True)
def gulf_coast_home(client, session):
    """These tests are about how close a storm is, so they need a home the
    Atlantic can reach.

    They used to ride on the shipped first-boot location happening to be on the
    Gulf coast -- which made them depend on a default that had no business
    being a real address in the first place, and they broke the moment it
    became a placeholder in the middle of a field in Kansas.

    Restored afterwards, because the whole suite shares one database and a test
    that leaves the home location somewhere else is a test that breaks whatever
    runs next.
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



# ------------------------------------------------------------------- parsing


def test_both_invests_are_found(outlook_xml):
    invests = nhc_two.parse_outlook(outlook_xml)
    assert len(invests) == 2
    assert [i["title"] for i in invests] == [
        "Central Tropical Atlantic", "Eastern Tropical Atlantic",
    ]


def test_an_invest_id_is_picked_up_when_there_is_one(outlook_xml):
    """Only some areas have been given an ALxx yet, and the one that has is how
    a tracked storm is matched back to the invest it used to be."""
    invests = nhc_two.parse_outlook(outlook_xml)
    assert invests[0]["id"] == "AL92"
    assert invests[1]["id"] is None


def test_formation_chances_are_read_for_both_windows(outlook_xml):
    invests = nhc_two.parse_outlook(outlook_xml)
    assert invests[0]["chance_48h"] == {"percent": 80, "level": "high"}
    assert invests[0]["chance_7d"] == {"percent": 80, "level": "high"}
    assert invests[1]["chance_48h"] == {"percent": 20, "level": "low"}
    assert invests[1]["chance_7d"] == {"percent": 40, "level": "medium"}


def test_the_prose_is_kept_as_one_paragraph(outlook_xml):
    """The product hard-wraps at ~70 columns. Keeping the line breaks would
    render as a ragged column a third of the width of the panel."""
    text = nhc_two.parse_outlook(outlook_xml)[0]["text"]
    assert "\n" not in text
    assert text.startswith("An area of showers and thunderstorms")
    assert "Formation chance" not in text, "the bullet lines are data, not prose"


def test_the_active_systems_paragraph_is_not_an_invest(outlook_xml):
    """It is prose about a NAMED storm and has no formation chance -- reading
    it as something being watched would put a storm in the watch list twice."""
    titles = [i["title"] for i in nhc_two.parse_outlook(outlook_xml)]
    assert "Active Systems" not in titles


def test_a_quiet_outlook_yields_nothing():
    """The normal state for most of the year. Not an error."""
    quiet = """<rss><channel><item><description><![CDATA[
Tropical Weather Outlook<br />NWS National Hurricane Center Miami FL<br /><br />
For the North Atlantic...Caribbean Sea and the Gulf of America:<br /><br />
Tropical cyclone formation is not expected during the next 7 days.<br /><br />
&&<br />$$<br />Forecaster Adams
]]></description></item></channel></rss>"""
    assert nhc_two.parse_outlook(quiet) == []


def test_garbage_does_not_raise():
    """A reworded product must degrade to an empty watch list, never to a 500
    on the weather page."""
    for junk in ("", "<rss></rss>", "not xml at all", "<![CDATA[]]>"):
        assert nhc_two.parse_outlook(junk) == []


# --------------------------------------------------------------- integration


def _weather(monkeypatch, storms, outlook_xml):
    import json

    from app.services import weather

    def fake_fetch(session, key, url, *args, **kwargs):
        if "CurrentStorms" in url:
            return json.dumps({"activeStorms": storms}), False, True
        if "TWOAT" in url:
            return outlook_xml, False, True
        return "{}", False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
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


def test_invests_reach_the_assessment(client, session, monkeypatch, outlook_xml):
    weather = _weather(monkeypatch, [], outlook_xml)
    result = weather.get_weather_assessment(session)
    assert len(result["invests"]) == 2
    assert result["outlook"]["available"] is True


def test_an_invest_that_became_a_tracked_storm_is_not_listed_twice(
    client, session, monkeypatch, outlook_xml
):
    """The outlook keeps describing AL92 for a while after advisories start.
    The tracked version knows more, so it wins."""
    weather = _weather(monkeypatch, [_storm("al922026", "Ninety-Two", "DB", 25)], outlook_xml)
    result = weather.get_weather_assessment(session)
    assert [i["id"] for i in result["invests"]] == [None]
    assert len(result["developments"]) + len(result["invests"]) == 2


def test_invests_count_toward_the_panel_threshold(client, session, monkeypatch, outlook_xml):
    """One tracked development plus one invest is two things being watched, so
    the compact panel is right -- a full card plus a panel would be worse."""
    single = """<rss><channel><item><description><![CDATA[
For the North Atlantic:<br /><br />Somewhere Tropical:<br />
Some weather.<br />* Formation chance through 48 hours...low...10 percent.<br />
* Formation chance through 7 days...low...20 percent.<br /><br />&&
]]></description></item></channel></rss>"""
    weather = _weather(monkeypatch, [_storm("al912026", "Invest", "DB", 25)], single)
    result = weather.get_weather_assessment(session)
    assert len(result["developments"]) == 1
    assert len(result["invests"]) == 1
    assert result["storms"] == []


def test_a_lone_invest_still_renders_the_panel(client, session, monkeypatch, outlook_xml):
    """An invest has no track, so it can only ever live in the panel -- there
    is no cone to draw it a card with."""
    weather = _weather(monkeypatch, [], outlook_xml)
    weather.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "developments-panel" in html
    assert "Central Tropical Atlantic" in html
    assert "80% in 7 days" in html
    assert "40% in 7 days" in html


def test_the_weather_page_survives_a_dead_outlook_feed(client, session, monkeypatch):
    """Same contract as everything else here: the outlook is a nice-to-have and
    must never take the forecast down with it."""
    from app.services import weather

    def fake_fetch(session, key, url, *args, **kwargs):
        if "TWOAT" in url:
            raise RuntimeError("NHC is down")
        return '{"activeStorms": []}', False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(
        weather, "fetch_allergens",
        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True},
    )
    result = weather.get_weather_assessment(session)
    assert result["invests"] == []
    assert result["outlook"]["available"] is False
    assert client.get("/weather").status_code == 200


def test_the_outlook_map_renders_when_there_are_invests(client, session, monkeypatch, outlook_xml):
    weather = _weather(monkeypatch, [], outlook_xml)
    weather.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "two_atl_7d0.png" in html
    assert 'class="two-map"' in html


def test_the_map_is_absent_when_nothing_is_being_watched(client, session, monkeypatch):
    """A basin map with nothing hatched on it is a picture of nothing."""
    quiet = """<rss><channel><item><description><![CDATA[
For the North Atlantic:<br /><br />
Tropical cyclone formation is not expected during the next 7 days.<br /><br />&&
]]></description></item></channel></rss>"""
    weather = _weather(monkeypatch, [], quiet)
    weather.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "two_atl_7d0.png" not in html


def test_a_tracked_development_alone_does_not_pull_in_the_map(
    client, session, monkeypatch
):
    """The panel can be showing systems the outlook map doesn't draw. The map
    illustrates the invests, so it follows the invests."""
    quiet = """<rss><channel><item><description><![CDATA[
For the North Atlantic:<br /><br />
Tropical cyclone formation is not expected during the next 7 days.<br /><br />&&
]]></description></item></channel></rss>"""
    weather = _weather(
        monkeypatch,
        [_storm("al912026", "One", "DB", 25), _storm("al932026", "Two", "LO", 20)],
        quiet,
    )
    weather.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "developments-panel" in html
    assert "two_atl_7d0.png" not in html
