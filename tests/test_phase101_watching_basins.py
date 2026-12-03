"""The "Watching doesn't follow the hurricane settings" bug (2026-08-28).

Reported live: a Florida home with "East coast" checked and "West coast"
UNCHECKED still showed two Pacific storms (Karina, Lowell) under the weather
page's "Watching" panel, while Dolly -- home's own basin's storm -- did not
read as followed either. Confirmed against the running box: `distant_storms`
was computed with no basin gate at all, so ANY named storm on Earth more than
MAX_STORM_DISTANCE_MI away earned a one-liner in `distant_storms`, and that
list renders inside the exact same "Watching" `<section>` as `developments`
and `invests` (weather_body.html, the `developments-panel` block) -- the two
lists that DO already respect the checkboxes. Checking/unchecking "West
coast" never touched `distant_storms` at all, so a Pacific storm stayed
listed under Watching regardless of the checkbox once it was more than
1500mi out.

`developments`/`invests`/`storms` were already correct (see test_phase99_
basins.py and the v1.26.2 "Dolly shows up" fix, `_assess_one_storm`'s
`checked_basins` bypass) -- nothing here revisits those. Nothing is read from
a persisted cache or a stale StormSnapshot row either: `get_weather_assessment`
recomputes `storms_json` -> `distant` fresh every call from the live
CurrentStorms.json feed (or, in tests, the mocked one below), so the fix is a
basin gate on that live computation, not a read-time filter over old rows.
StormSnapshot rows are never deleted by it -- purge_weather_history's
365-day age-out is the only thing that ever removes one, untouched here.
"""

from __future__ import annotations

import json

import pytest

from app.config import settings
from app.services import location as location_svc
from app.services import weather


def _storm(sid, name, classification, wind, lat, lon):
    return {
        "id": sid, "name": name, "classification": classification,
        "intensity": str(wind), "pressure": "1005",
        "latitudeNumeric": lat, "longitudeNumeric": lon,
        "movementDir": 300, "movementSpeed": 10,
        "lastUpdate": "2026-08-12T00:00:00.000Z", "forecastAdvisory": {},
    }


def _mock_weather(monkeypatch, storms):
    def fake_fetch(session, key, url, *args, **kwargs):
        if "CurrentStorms" in url:
            return json.dumps({"activeStorms": storms}), False, True
        # Quiet outlook for every basin -- these tests are about the storms
        # feed's distant-storm list, not the invests panel phase99 covers.
        return (
            "<rss><channel><item><description><![CDATA[Tropical cyclone "
            "formation is not expected during the next 7 days.<br /><br />&&"
            "]]></description></item></channel></rss>"
        ), False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(
        weather, "fetch_allergens",
        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True},
    )
    return weather


@pytest.fixture
def florida_home(session):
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


@pytest.fixture(autouse=True)
def _reset_basin_setting(session):
    yield
    location_svc._set(session, "weather_basins", {"atl": False, "epac": False})
    session.commit()


# Karina/Lowell-shaped: real Pacific storms, thousands of miles from Florida.
KARINA = _storm("ep112026", "Karina", "TS", 45, 15.0, -140.0)
LOWELL = _storm("ep122026", "Lowell", "TS", 40, 12.0, -150.0)


def test_west_coast_storms_do_not_leak_into_watching_with_west_unchecked(
    client, session, florida_home, monkeypatch
):
    """The reported bug, pinned directly: East coast checked (irrelevant --
    home is already Atlantic), West coast left UNCHECKED, two Pacific storms
    in the feed. Neither may appear anywhere -- not tracked, not a
    development, and not the one-line distant_storms acknowledgement that
    was leaking them into the Watching panel."""
    weather.save_basin_checkboxes(session, atl=True, west_coast=False)
    session.commit()

    w = _mock_weather(monkeypatch, [KARINA, LOWELL])
    result = w.get_weather_assessment(session)

    assert result["storms"] == []
    assert result["developments"] == []
    assert result["distant_storms"] == []
    # The "Watching" panel's own count (weather_body.html's watch_count) is
    # developments + invests -- confirm there's nothing to inflate it either.
    assert len(result["developments"]) + len(result["invests"]) == 0


def test_west_coast_storms_appear_once_west_coast_is_checked(
    client, session, florida_home, monkeypatch
):
    """The other direction: checking the box makes the same two storms fully
    tracked (per the v1.26.2 bypass), not merely un-hidden as distant
    one-liners -- a checked basin means ALL of that basin's storms."""
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()

    w = _mock_weather(monkeypatch, [KARINA, LOWELL])
    result = w.get_weather_assessment(session)

    tracked_names = {s["name"] for s in result["storms"] + result["developments"]}
    assert tracked_names == {"Karina", "Lowell"}
    assert result["distant_storms"] == []
    for s in result["storms"] + result["developments"]:
        # Karina (-140) sits right on the EPac/CPac boundary; Lowell (-150) is
        # west of it -- both are "West coast", the checkbox's whole point.
        assert s["basin"] in ("epac", "cpac")


def test_toggling_west_coast_off_drops_previously_tracked_storms_entirely(
    client, session, florida_home, monkeypatch
):
    """Regression for the cache-slot half of the bug: check West coast, let
    Karina become fully tracked (and, incidentally, its StormSnapshot rows
    get written), then uncheck it. Karina must vanish completely on the very
    next call -- not demoted to distant_storms (the leak this phase closes)
    and not still sitting in developments/storms from some assessment cache
    keyed without the basin selection. get_weather_assessment takes no such
    cache -- it re-reads `selected_extra_basins(session)` fresh every call --
    so this is really pinning that no future caching layer reintroduces the
    leak silently."""
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()
    w = _mock_weather(monkeypatch, [KARINA, LOWELL])
    on = w.get_weather_assessment(session)
    session.commit()
    assert {s["name"] for s in on["storms"] + on["developments"]} == {"Karina", "Lowell"}

    weather.save_basin_checkboxes(session, atl=False, west_coast=False)
    session.commit()
    off = w.get_weather_assessment(session)

    assert off["storms"] == []
    assert off["developments"] == []
    assert off["distant_storms"] == []


def test_a_far_home_basin_storm_still_gets_the_distant_line(
    client, session, florida_home, monkeypatch
):
    """The fix is a basin gate, not a blanket removal of distant_storms:
    home's OWN basin still earns the one-line acknowledgement when it's
    simply far away and unchecked -- this is the original CRISTOBAL case the
    list exists for at all, and it must survive the West-coast-leak fix."""
    weather.save_basin_checkboxes(session, atl=False, west_coast=True)
    session.commit()

    far_atlantic = _storm("al012026", "FarOne", "HU", 90, 15.0, -30.0)
    w = _mock_weather(monkeypatch, [far_atlantic])
    result = w.get_weather_assessment(session)

    assert len(result["distant_storms"]) == 1
    assert result["distant_storms"][0]["name"] == "FarOne"
    assert result["distant_storms"][0]["basin"] == "atl"
    assert result["distant_storms"][0]["basin_label"] == "Atlantic"


def test_watching_panel_html_omits_unchecked_basin_storms(
    client, session, florida_home, monkeypatch
):
    """End-to-end through the template: the actual bug was visible in the
    rendered /weather page, inside the "Watching" h2's own <section>, not
    just in the service-layer dict -- so pin the HTML too."""
    weather.save_basin_checkboxes(session, atl=True, west_coast=False)
    session.commit()
    w = _mock_weather(monkeypatch, [KARINA, LOWELL])
    w.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "Karina" not in html
    assert "Lowell" not in html


def test_watching_panel_html_shows_distant_home_basin_storm(
    client, session, florida_home, monkeypatch
):
    """The panel isn't emptied outright by the fix -- home's own far storm
    still shows, inside the same "Watching" section, as it always has."""
    far_atlantic = _storm("al012026", "FarOne", "HU", 90, 15.0, -30.0)
    w = _mock_weather(monkeypatch, [far_atlantic])
    w.get_weather_assessment(session)
    session.commit()

    html = client.get("/weather").text
    assert "Watching" in html
    assert "FarOne" in html
    assert "not tracked" in html
