"""Settings' "also show me the East/West coast" hurricane basin checkboxes.

Since v1.23 the tropical weather outlook follows home longitude to exactly
ONE of NHC's three basins (nhc_two.basin_for_home). This is the v1.25 addition
that lets Settings ADD to that: two checkboxes, "East coast hurricanes
(Atlantic)" and "West coast hurricanes (Pacific)". Home's own basin always
shows -- these are additive, never a replacement -- and "West coast" always
drags Central Pacific along with Eastern Pacific (see weather.py's module note
on WEATHER_BASINS_KEY for why: a Californian who checks it almost certainly
also cares about a system approaching Hawaii, and NHC's own EPac/CPac split at
-140 longitude is not a distinction this dashboard's UI has any business
surfacing as a third checkbox).
"""

from __future__ import annotations

import json
import re

import pytest

from app.config import settings
from app.services import location as location_svc
from app.services import weather

ATL_QUIET = """<rss><channel><item><description><![CDATA[
For the North Atlantic:<br /><br />
Tropical cyclone formation is not expected during the next 7 days.<br /><br />&&
]]></description></item></channel></rss>"""

EPAC_INVEST = """<rss><channel><item><description><![CDATA[
For the Eastern North Pacific:<br /><br />Eastern Pacific Disturbance:<br />
An area of disturbed weather.<br />
* Formation chance through 48 hours...medium...50 percent.<br />
* Formation chance through 7 days...high...70 percent.<br /><br />&&
]]></description></item></channel></rss>"""

CPAC_QUIET = """<rss><channel><item><description><![CDATA[
For the Central Pacific:<br /><br />
Tropical cyclone formation is not expected during the next 7 days.<br /><br />&&
]]></description></item></channel></rss>"""


def _storm(sid, name, classification, wind, lat, lon):
    return {
        "id": sid, "name": name, "classification": classification,
        "intensity": str(wind), "pressure": "1005",
        "latitudeNumeric": lat, "longitudeNumeric": lon,
        "movementDir": 300, "movementSpeed": 10,
        "lastUpdate": "2026-08-12T00:00:00.000Z", "forecastAdvisory": {},
    }


def _mock_weather(monkeypatch, storms, calls=None):
    """Same shape as phase28's _weather() helper: fakes the network, not the
    caching layer, so per-key cache behaviour (distinct keys per basin) is
    exercised for real. `calls`, if given, records every cache key asked
    for."""

    def fake_fetch(session, key, url, *args, **kwargs):
        if calls is not None:
            calls.append(key)
        if "CurrentStorms" in url:
            return json.dumps({"activeStorms": storms}), False, True
        if "TWOAT" in url:
            return ATL_QUIET, False, True
        if "TWOEP" in url:
            return EPAC_INVEST, False, True
        if "TWOCP" in url:
            return CPAC_QUIET, False, True
        return "{}", False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(
        weather, "fetch_allergens",
        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True},
    )
    return weather


@pytest.fixture
def florida_home(session):
    """Atlantic basin by longitude -- see basin_for_home's -100 boundary."""
    location_svc.update_home_location(
        session, lat=27.9506, lon=-82.4572, label="Florida", zip_code="33602",
    )
    session.commit()
    yield
    location_svc.update_home_location(
        session, lat=settings.home_lat, lon=settings.home_lon,
        label=settings.home_label, zip_code=settings.home_zip,
    )
    session.commit()


@pytest.fixture
def california_home(session):
    """Eastern Pacific basin by longitude."""
    location_svc.update_home_location(
        session, lat=34.0522, lon=-118.2437, label="California", zip_code="90001",
    )
    session.commit()
    yield
    location_svc.update_home_location(
        session, lat=settings.home_lat, lon=settings.home_lon,
        label=settings.home_label, zip_code=settings.home_zip,
    )
    session.commit()


@pytest.fixture(autouse=True)
def _reset_basin_setting(session):
    """The suite shares one DB -- a test that leaves the checkboxes on is a
    test that breaks whatever runs after it."""
    yield
    location_svc._set(session, "weather_basins", {"atl": False, "epac": False})
    session.commit()


# --------------------------------------------------------------- the setting


def test_default_is_both_unchecked(client, session):
    assert weather.basin_checkbox_state(session) == {"atl": False, "epac": False}
    assert weather.selected_extra_basins(session) == frozenset()


def test_checking_west_coast_selects_both_pacific_basins(client, session):
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()
    assert weather.basin_checkbox_state(session) == {"atl": False, "epac": True}
    assert weather.selected_extra_basins(session) == frozenset({"epac", "cpac"})


def test_checking_east_coast_selects_atlantic_only(client, session):
    weather.save_basin_checkboxes(session, atl=True, west_coast=False)
    session.commit()
    assert weather.selected_extra_basins(session) == frozenset({"atl"})


def test_setting_round_trips_through_the_route(client, session):
    r = client.post(
        "/ui/settings/weather-basins", data={"atl": "1", "west_coast": "1"},
        headers={"HX-Request": "true"}, follow_redirects=False,
    )
    assert r.status_code == 204
    assert r.headers["HX-Redirect"] == "/settings"
    assert weather.basin_checkbox_state(session) == {"atl": True, "epac": True}

    html = client.get("/settings").text
    assert re.search(r'name="atl"[^>]*checked', html)
    assert re.search(r'name="west_coast"[^>]*checked', html)

    # Unchecking sends neither field at all -- an HTML checkbox omits itself
    # from the form body rather than posting false.
    r2 = client.post(
        "/ui/settings/weather-basins", data={},
        headers={"HX-Request": "true"}, follow_redirects=False,
    )
    assert r2.status_code == 204
    assert weather.basin_checkbox_state(session) == {"atl": False, "epac": False}
    html2 = client.get("/settings").text
    assert not re.search(r'name="atl"[^>]*checked', html2)
    assert not re.search(r'name="west_coast"[^>]*checked', html2)


# ------------------------------------------------------------ additive scope


def test_home_alone_with_nothing_checked_is_unchanged(client, session, california_home, monkeypatch):
    """The default case (California home, nothing checked) must still be
    exactly the pre-v1.25 single-basin shape: one outlook, EPac only."""
    calls: list[str] = []
    w = _mock_weather(monkeypatch, [], calls)
    result = w.get_weather_assessment(session)

    assert result["active_basins"] == ["epac"]
    assert len(result["outlooks"]) == 1
    assert result["outlooks"][0]["basin"] == "epac"
    assert result["outlook"]["basin_label"] == "Eastern Pacific"
    assert "nhc_two_atl" not in calls
    assert "nhc_two_cpac" not in calls
    assert "nhc_two_epac" in calls


def test_florida_home_plus_west_coast_checked_fetches_all_three(
    client, session, florida_home, monkeypatch
):
    """East coast home (Atlantic) + "West coast" checked pulls in EPac AND
    CPac additively -- home's own basin is never dropped."""
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()

    calls: list[str] = []
    w = _mock_weather(monkeypatch, [], calls)
    result = w.get_weather_assessment(session)

    assert result["active_basins"] == ["atl", "cpac", "epac"]
    assert {ol["basin"] for ol in result["outlooks"]} == {"atl", "epac", "cpac"}
    # Home's own basin (Atlantic) is listed first -- backward-compat "outlook"
    # singular is exactly that first entry.
    assert result["outlooks"][0]["basin"] == "atl"
    assert result["outlook"]["basin"] == "atl"

    # Per-basin cache keys are genuinely distinct -- no shared slot.
    assert "nhc_two_atl" in calls
    assert "nhc_two_epac" in calls
    assert "nhc_two_cpac" in calls


def test_epac_invest_surfaces_only_once_west_coast_is_checked(
    client, session, florida_home, monkeypatch
):
    w = _mock_weather(monkeypatch, [])
    off = w.get_weather_assessment(session)
    assert not any(inv.get("basin") == "epac" for inv in off["invests"])

    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()
    on = w.get_weather_assessment(session)
    epac_invests = [inv for inv in on["invests"] if inv.get("basin") == "epac"]
    assert len(epac_invests) == 1
    assert epac_invests[0]["basin_label"] == "Eastern Pacific"

    # The map for that basin only shows up once there's actually something to
    # draw on it -- same rule the single-basin page always had, per basin now.
    epac_outlook = next(ol for ol in on["outlooks"] if ol["basin"] == "epac")
    assert epac_outlook["invests"]
    assert epac_outlook["graphic"]


# ---------------------------------------------------- storms, honestly, from home


def test_a_pacific_storm_is_included_and_distance_is_honest_from_florida(
    client, session, florida_home, monkeypatch
):
    """A storm 2000+ miles away, in a basin the person explicitly checked,
    still shows -- but its distance is measured from home, not fudged."""
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()

    pacific_storm = _storm("ep012026", "TestStorm", "HU", 90, 20.0, -115.0)
    w = _mock_weather(monkeypatch, [pacific_storm])
    result = w.get_weather_assessment(session)

    all_storms = result["storms"] + result["developments"]
    assert len(all_storms) == 1
    storm = all_storms[0]
    assert storm["basin"] == "epac"
    assert storm["basin_label"] == "Eastern Pacific"
    # Florida (27.95, -82.46) to (20.0, -115.0) is roughly 2000+ statute miles.
    assert storm["closest_mi"] > 1500
    # Distance this large must never read as a threat worth paging over.
    assert storm["threat_level"] == "none"
    assert result["overall_threat"] == "none"
    assert result["promote"] is False


def test_the_same_pacific_storm_is_invisible_with_nothing_checked(
    client, session, florida_home, monkeypatch
):
    """Baseline: without the checkbox, the existing 1500mi cutoff still
    applies exactly as it always has -- this is the "additive, never
    subtractive" guarantee's other half.

    Genuinely invisible now (phase101, the "Watching shows west-coast storms
    with only East coast checked" bug): a storm in a basin nobody asked to
    see doesn't even earn the one-line "too far to affect here" acknowledgement
    in the distant_storms list -- that list renders inside the very same
    "Watching" panel as developments/invests, and those two already respect
    the checkboxes. See test_a_far_atlantic_storm_still_only_gets_the_distant_line
    just below for the case that DOES still get the one-liner: a far storm in
    HOME's OWN basin, which stays in active_basins whether or not it's checked."""
    pacific_storm = _storm("ep012026", "TestStorm", "HU", 90, 20.0, -115.0)
    w = _mock_weather(monkeypatch, [pacific_storm])
    result = w.get_weather_assessment(session)

    assert result["storms"] == []
    assert result["developments"] == []
    assert result["distant_storms"] == []


def test_a_far_atlantic_storm_still_only_gets_the_distant_line(
    client, session, florida_home, monkeypatch
):
    """A storm in HOME's OWN basin that's simply far away keeps the
    pre-checkbox behaviour -- as long as that basin is UNCHECKED. (The first
    cut exempted the home basin from the bypass even when checked, which is
    the Dolly bug the test after this one pins.) West-coast being checked
    here must not leak a bypass into the Atlantic."""
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()

    far_atlantic_storm = _storm("al012026", "FarOne", "HU", 90, 15.0, -30.0)
    w = _mock_weather(monkeypatch, [far_atlantic_storm])
    result = w.get_weather_assessment(session)

    assert result["storms"] == []
    assert result["developments"] == []
    assert len(result["distant_storms"]) == 1
    assert result["distant_storms"][0]["name"] == "FarOne"


def test_checking_the_home_basin_tracks_its_far_storms_fully(
    client, session, florida_home, monkeypatch
):
    """The Dolly bug (2026-08-27): with "East coast hurricanes" checked from a
    Florida home, TS Dolly -- a named Atlantic storm 2,900mi out -- stayed
    demoted to the distant-storms one-liner while an equally far PACIFIC
    storm showed fully tracked, because the distance bypass excluded the
    home basin by design. Checking a basin means ALL of that basin's storms,
    home basin included; only the UNCHECKED home basin keeps the cutoff."""
    weather.save_basin_checkboxes(session, atl=True, west_coast=False)
    session.commit()

    dolly = _storm("al042026", "Dolly", "TS", 40, 15.0, -30.0)
    w = _mock_weather(monkeypatch, [dolly])
    result = w.get_weather_assessment(session)

    assert [s["name"] for s in result["storms"]] == ["Dolly"]
    assert result["distant_storms"] == []
    # Distance stays honest, and a storm that far never reads as a threat
    # worth paging over (promotion is derived from threat_level downstream --
    # the sibling Pacific test above pins the same rule the same way).
    assert result["storms"][0]["threat_level"] == "none"
    assert result["storms"][0]["closest_mi"] > 1500


# ------------------------------------------------------------------ rendering


def test_outlook_maps_render_per_active_basin(client, session, florida_home, monkeypatch):
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()
    w = _mock_weather(monkeypatch, [])
    w.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    # EPac has an invest (EPAC_INVEST) so its map renders; CPac is quiet so it
    # doesn't; ATL (home) is quiet here too so it doesn't either.
    assert "two_pac_7d0.png" in html
    assert "two_cpac_7d0.png" not in html
    assert "Eastern Pacific" in html


def test_basin_label_only_appears_once_more_than_one_basin_is_active(
    client, session, florida_home, monkeypatch
):
    pacific_storm = _storm("ep012026", "TestStorm", "HU", 90, 20.0, -115.0)

    w = _mock_weather(monkeypatch, [pacific_storm])
    w.get_weather_assessment(session)
    session.commit()
    html_off = client.get("/weather").text
    assert "storm-basin" not in html_off  # storm isn't even shown, single basin active

    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()
    w.get_weather_assessment(session)
    session.commit()
    html_on = client.get("/weather").text
    assert "storm-basin" in html_on
    assert "Eastern Pacific" in html_on


# --------------------------------------------------------------------- phase18


def test_the_new_checkboxes_do_not_add_a_real_form(client):
    html = client.get("/settings").text
    assert 'hx-post="/ui/settings/weather-basins"' in html
    assert 'method="post"' not in html
