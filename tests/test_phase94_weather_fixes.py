"""Three owner-filed weather fixes.

1. "Humidity and wind overlap a bit in weather" (third filing). Two earlier
   rounds tested only WebKit and could not reproduce; a real-Chromium repro
   (tools/webkit/check_weather_overlap.mjs, run read-only against the live
   box) found the actual collision was NOT the hero (humidity already sits
   next to the condition text, confirmed clean across 320-1400px and three
   font scales) but the hourly/daily forecast strips: the Humidity and Wind
   columns are fixed-pixel grid tracks with no overflow clipping, so a
   large-enough text size lets their content visually bleed into the column
   next to it (Rain, then Conditions). Screenshots proving both the bug and
   the fix are under the scratchpad dir. This file pins the CSS fix
   structurally, since real subpixel overlap needs a real layout engine
   (see tools/webkit/check_weather_overlap.mjs for that check).

2. "Watching still shows the old hurricanes after I change the ZIP." Root
   cause: app/services/nhc_two.py hardcoded the Atlantic Tropical Weather
   Outlook feed (TWOAT.xml) regardless of home location, while every other
   part of the storm assessment (CurrentStorms.json, filtered by distance at
   READ time) already re-resolves home fresh per call, per CLAUDE.md. Moving
   home to the Pacific coast left the "Watching" panel and its outlook map
   stuck showing Atlantic disturbances. Fixed by picking one of NHC's three
   real outlook feeds (Atlantic / Eastern Pacific / Central Pacific) from
   home's longitude on every call, the same way home_coords() is read fresh
   on every call rather than cached.

3. "Tracked storm graphics should all be the same size, plus any others like
   storm surge." Peak storm surge and wind-speed probability were already
   being extracted (STORM_GRAPHICS in weather.py already listed them); the
   two_atlantic/nhc_graphics_page fixture confirms two more real NHC products
   this storm's gallery page carries that weren't shown: current_wind and
   wind_history. The actual bug was sizing: the cone rendered up to 320px in
   its own slot while the rest lived in a smaller grid below it. Now all of a
   storm's graphics (cone included) render in one grid of equal-size boxes.
"""

from __future__ import annotations

import os

import pytest

from app.services import nhc_two, weather

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _read_fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name)) as f:
        return f.read()


def _css() -> str:
    path = os.path.join(os.path.dirname(__file__), "..", "app", "static", "app.css")
    with open(path) as f:
        return f.read()


# ============================================================== item 1: css


def test_hourly_wind_column_clips_instead_of_bleeding():
    """The reproduced bug: at a large enough text size, "199 WNW" (a real,
    unexaggerated wind reading) is wider than the column's fixed 92px grid
    track and, with no overflow handling, visually spills into the Conditions
    text next to it. Screenshots proving this pixel-for-pixel (before and
    after) are saved under the scratchpad dir's item1_evidence/ folder."""
    css = _css()
    assert ".wx-hour-wind {" in css
    block = css.split(".wx-hour-wind {", 1)[1].split("}", 1)[0]
    assert "overflow: hidden" in block


def test_hourly_humidity_column_clips_instead_of_bleeding():
    """Same failure mode, mirrored: text-align:right means an overflowing
    humidity value bleeds LEFT into the Rain column rather than right into
    Wind, but it is the same missing-overflow-handling bug."""
    css = _css()
    assert ".wx-hour-hum {" in css
    block = css.split(".wx-hour-hum {", 1)[1].split("}", 1)[0]
    assert "overflow: hidden" in block


def test_daily_wind_column_gets_the_same_treatment():
    """The 7-day strip has the identical column shape (Wind directly before
    Conditions, both fixed px) -- same fix, same reasoning."""
    css = _css()
    assert ".wx-day-wind {" in css
    block = css.split(".wx-day-wind {", 1)[1].split("}", 1)[0]
    assert "overflow: hidden" in block


def test_hero_humidity_placement_is_unchanged():
    """The hero's own "humidity to the right of conditions" is what the
    original report asked for, and it was already correct -- Chromium found
    no collision there in an extensive sweep (57 width/font-scale
    combinations, some with deliberately long injected place names, condition
    text and humidity). This is not the fix; it is confirmation nothing here
    needed one, so a future change doesn't "fix" something that was never
    broken."""
    css = _css()
    assert ".wx-hero-humidity { white-space: nowrap; }" in css


# ==================================================== item 2: basin-by-home


@pytest.mark.parametrize("lon,expected", [
    (-77.9447, "atl"),   # Atlantic coast (Wilmington area) -- the old hardcoded default
    (-80.1918, "atl"),   # Miami
    (-95.3698, "atl"),   # Houston -- Gulf coast, east of the -100 split
    (-118.2479, "epac"), # Los Angeles / zip 90001
    (-122.4194, "epac"), # San Francisco
    (-106.4850, "epac"), # El Paso -- west of the split, edge case, no basin owns it well
    (-157.8583, "cpac"), # Honolulu
    (-140.0, "cpac"),    # exactly on NHC's own EP/CP boundary
])
def test_basin_for_home_follows_longitude(lon, expected):
    assert nhc_two.basin_for_home(lon) == expected


def test_the_three_basins_are_actually_different_feeds():
    """Regression guard for the hardcode this replaces: the three entries
    must not all secretly point at the same URL."""
    urls = {info["url"] for info in nhc_two.BASINS.values()}
    graphics = {info["graphic"] for info in nhc_two.BASINS.values()}
    assert len(urls) == 3
    assert len(graphics) == 3


def _weather_with_basins(monkeypatch, atl_xml, epac_xml, storms=None):
    import json

    def fake_fetch(session, key, url, *args, **kwargs):
        if "CurrentStorms" in url:
            return json.dumps({"activeStorms": storms or []}), False, True
        if "TWOAT" in url:
            return atl_xml, False, True
        if "TWOEP" in url:
            return epac_xml, False, True
        if "TWOCP" in url:
            return "<rss><channel><item><description><![CDATA[&&]]></description></item></channel></rss>", False, True
        return "{}", False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(
        weather, "fetch_allergens",
        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True},
    )
    return weather


_ATL_OUTLOOK = """<rss><channel><item><description><![CDATA[
For the North Atlantic:<br /><br />Atlantic Wave:<br />
Some weather in the Atlantic.<br />
* Formation chance through 48 hours...low...10 percent.<br />
* Formation chance through 7 days...medium...30 percent.<br /><br />&&
]]></description></item></channel></rss>"""

_EPAC_OUTLOOK = """<rss><channel><item><description><![CDATA[
For the eastern North Pacific:<br /><br />Pacific Disturbance:<br />
Some weather off the Mexican coast.<br />
* Formation chance through 48 hours...high...70 percent.<br />
* Formation chance through 7 days...high...90 percent.<br /><br />&&
]]></description></item></channel></rss>"""


def test_location_change_swaps_the_watched_basin(client, session, monkeypatch):
    """The bug as filed: change home to California (zip 90001's area) and the
    outlook -- the thing driving the "Watching" panel and its map -- must
    follow, exactly like the storms list already does.

    home_coords() is resolved fresh on every call (CLAUDE.md), so this needs
    no cache invalidation of its own -- just reading the right feed for
    wherever home currently is, each time.
    """
    from app.services import location as location_svc

    w = _weather_with_basins(monkeypatch, _ATL_OUTLOOK, _EPAC_OUTLOOK)

    location_svc.update_home_location(
        session, lat=34.2257, lon=-77.9447, label="Gulf coast", zip_code="28401",
    )
    session.commit()
    gulf_result = w.get_weather_assessment(session)
    assert gulf_result["invests"][0]["title"] == "Atlantic Wave"
    assert "two_atl_7d0.png" in gulf_result["outlook"]["graphic"]

    location_svc.update_home_location(
        session, lat=33.9731, lon=-118.2479, label="Los Angeles", zip_code="90001",
    )
    session.commit()
    la_result = w.get_weather_assessment(session)
    assert la_result["invests"][0]["title"] == "Pacific Disturbance"
    assert "two_pac_7d0.png" in la_result["outlook"]["graphic"]

    # And back again -- this must not be a one-way, first-boot-only read.
    location_svc.update_home_location(
        session, lat=34.2257, lon=-77.9447, label="Gulf coast", zip_code="28401",
    )
    session.commit()
    back_result = w.get_weather_assessment(session)
    assert back_result["invests"][0]["title"] == "Atlantic Wave"


def test_a_peeked_zip_also_gets_its_own_basin(client, session, monkeypatch):
    """Peeking at a ZIP already moves the radar and the developments list
    (weather_body.html's own comment says so); the outlook now follows the
    same rule, rather than being the one thing still pinned to home."""
    from app.config import settings
    from app.services import location as location_svc

    w = _weather_with_basins(monkeypatch, _ATL_OUTLOOK, _EPAC_OUTLOOK)
    location_svc.update_home_location(
        session, lat=34.2257, lon=-77.9447, label="Gulf coast", zip_code="28401",
    )
    session.commit()
    try:
        peeked = w.get_weather_assessment(session, coords=(33.9731, -118.2479))
        assert peeked["invests"][0]["title"] == "Pacific Disturbance"
    finally:
        location_svc.update_home_location(
            session, lat=settings.home_lat, lon=settings.home_lon,
            label=settings.home_label, zip_code=settings.home_zip,
        )
        session.commit()


# ================================================== item 3: storm graphics


def test_current_wind_and_wind_history_are_now_extracted():
    """Confirmed against the real saved graphics page (the same fixture
    STORM_GRAPHICS's own module comment says it was validated against):
    NHC also publishes a current-wind-extent graphic and a past-track/
    intensity ("wind history") graphic for every storm, alongside the ones
    already shown."""
    html = _read_fixture("nhc_graphics_page.html")
    graphics = weather.extract_storm_graphics(html)
    assert "current_wind" in graphics
    assert "wind_history" in graphics
    assert graphics["current_wind"]["url"].startswith("https://www.nhc.noaa.gov/")
    assert "_sm" not in graphics["current_wind"]["url"]


def test_spanish_key_messages_is_deliberately_not_added():
    """A translation of a graphic already shown is not a different graphic
    about the storm -- adding it would just duplicate key_messages in the
    grid."""
    slugs = {slug for _key, slug, _label in weather.STORM_GRAPHICS}
    assert "spanish_key_messages" not in slugs


def test_all_graphics_share_one_css_box_size():
    """The ask: three (now more) graphics the same size, not the cone big and
    everything else small. Pinned structurally -- every image in the grid
    gets the same aspect-ratio box with object-fit:contain, so a tall cone
    and a wide probability map occupy the same footprint."""
    css = _css()
    assert ".storm-graphic img {" in css
    block = css.split(".storm-graphic img {", 1)[1].split("}", 1)[0]
    assert "aspect-ratio" in block
    assert "object-fit: contain" in block
    # The old special-cased large cone slot must be gone, not just unused --
    # a leftover rule is how a future edit "helpfully" wires it back up.
    assert ".storm-cone-image" not in css
    assert ".storm-cone-link" not in css


def _storm(**over):
    base = {
        "storm_id": "al02test", "name": "Testly", "classification": "HU",
        "intensity_kt": 100, "pressure_mb": 960, "movement_dir": 300, "movement_speed": 12,
        "closest_mi": 180.0, "effective_mi": 150.0, "lead_hours": 36.0,
        "closest_at": "2026-07-23T09:00:00+00:00", "threat_level": "high",
        "cone_image_url": "https://www.nhc.noaa.gov/x_5day_cone.png",
        "graphics": {
            "cone": {"url": "https://www.nhc.noaa.gov/x_5day_cone.png", "label": "5-day track & cone"},
            "current_wind": {"url": "https://www.nhc.noaa.gov/x_current_wind.png", "label": "Current wind extent"},
            "peak_surge": {"url": "https://www.nhc.noaa.gov/x_peak_surge.png", "label": "Peak storm surge"},
        },
        "saffir": {"category": 3, "label": "Category 3 hurricane", "mph": 115, "kt": 100},
        "trend": [], "sparkline": None,
        "raw_advisory": "TEST ADVISORY",
    }
    base.update(over)
    return base


def _assessment(**over):
    base = {
        "available": True, "stale": False, "storms": [_storm()],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "high", "promote": True,
        "daily_forecast": {"available": False},
    }
    base.update(over)
    return base


def test_cone_renders_in_the_same_grid_as_the_others(client, monkeypatch):
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: _assessment())
    r = client.get("/weather")
    assert r.status_code == 200
    # All three graphics -- cone, current wind, peak surge -- as equal boxes
    # in one grid, in STORM_GRAPHICS order (cone first).
    assert r.text.count('class="storm-graphic"') == 3
    first_grid = r.text.split('class="storm-graphics"', 1)[1]
    cone_pos = first_grid.find("5-day track")
    surge_pos = first_grid.find("Peak storm surge")
    assert 0 <= cone_pos < surge_pos


def test_storm_graphic_images_degrade_on_a_broken_url(client, monkeypatch):
    """Never let a 404 image break the row -- matches the client-side
    onerror style the rest of the app's hotlinked images use."""
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: _assessment())
    r = client.get("/weather")
    assert "onerror=" in r.text
