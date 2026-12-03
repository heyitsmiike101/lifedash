"""Slice 10F: Home + Weather card nits from review pass 5 (release v1.37.0).

Five small, unrelated-looking reports that turned out to share one root or
one fix each:

1. The Weather card (and Today's delegated row) read alert chip, then a
   location hint, then the actual temperature -- the scariest line and a
   settings nag both outranked the one number the card exists to show.
   Reordered to place -> temperature/condition/feels-like -> alert chip
   (now full width, below the numbers) -> storms.
2. "Location not set -- set it in Settings ->" showed even once a real,
   deliberately-chosen location's forecast was on screen, because the
   check only ever looked at whether the LABEL was still the seeded
   placeholder -- never at whether home_lat/home_lon had ever moved off
   their own seeded default. home_coords_set() (app/services/geo.py) and
   home_location_state (app/routers/ui.py::_sidebar_context) tell "nobody
   has ever set a location" apart from "a location is set but nobody named
   it", and partials/location_hint.html is the one macro all three
   renderers (overview.html, weather_hero.html, daily_forecast_strip.html)
   share, so the wording can't drift between them again.
3. Today's delegated weather row was a bare "Weather ↓" text link; it now
   wears the same icon/title/right-aligned-trailer shape every other Today
   row does.
4. `.home-squares` used a flat 104px `grid-auto-rows`, so a card with a
   single short tile carried ~50px of dead air below it. Rows now size to
   content (`min-content`), with `.home-square` itself keeping a small
   min-height (64px) and the old 104px as a max-height cap instead.
5. An authorless post's avatar was always a bare "&middot;" ring; it now
   shows `source`'s own first letter (the chip beside it already names the
   run/task) when there is one, "?" only when there is truly nothing to
   initial from.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from app.config import HOME_LABEL_PLACEHOLDER, settings
from app.models import KVSetting, Post
from app.services import projects as projects_svc
from app.templating import templates
from app.util import local_today

_ROOT = Path(__file__).resolve().parent.parent
CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


# --------------------------------------------------------------- fixtures


def _forecast(**kw):
    """Minimal always-available daily_forecast, same shape test_phase129's
    own _available_forecast() builds: the weather card renders nothing at
    all when available/current are falsy, which is exactly what happens
    against the real NWS client with no network reachable from a test run."""
    fake = {
        "available": True, "stale": False, "storms": [], "developments": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [],
                       "headlines": [], "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 75, "feels_like": 78, "humidity": 60,
                        "short": "Partly Cloudy", "pop": 4,
                        "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-09-05", "high": 95, "low": 70, "pop": 4,
                      "short": "Partly Cloudy", "wind_mph": 5, "wind_dir": "N"}],
            "hourly": [],
        },
    }
    fake.update(kw)
    return fake


def _with_alert(forecast):
    forecast = dict(forecast)
    forecast["nws_alerts"] = {
        "warning": True, "watch": False,
        "alerts": [{"severity": "Severe", "event": "Heat Advisory",
                    "headline": "Heat Advisory issued for the area"}],
        "events": ["Heat Advisory"], "headlines": ["Heat Advisory issued for the area"],
    }
    return forecast


@pytest.fixture
def _weather_with_alert(monkeypatch):
    """Weather always available, worst-alert list non-empty -- exercises the
    reordered alert chip (fix 1)."""
    forecast = _with_alert(_forecast())
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: forecast,
    )
    return forecast


@pytest.fixture
def _weather_calm(monkeypatch):
    forecast = _forecast()
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: forecast,
    )
    return forecast


@pytest.fixture
def _placeholder_home_label(session):
    row = session.get(KVSetting, "home_label")
    original = row.value if row else None
    row = row or KVSetting(key="home_label", value="")
    row.value = HOME_LABEL_PLACEHOLDER
    session.merge(row)
    session.commit()
    yield
    row = session.get(KVSetting, "home_label")
    row.value = original if original is not None else HOME_LABEL_PLACEHOLDER
    session.merge(row)
    session.commit()


@pytest.fixture
def _default_home_coords(session):
    """Force home_lat/home_lon back to the config default -- "nobody has
    ever touched Settings -> Location" -- restoring whatever was there
    after, the same courtesy every location fixture in this suite pays."""
    lat_row = session.get(KVSetting, "home_lat")
    lon_row = session.get(KVSetting, "home_lon")
    original = (lat_row.value if lat_row else None, lon_row.value if lon_row else None)
    lat_row = lat_row or KVSetting(key="home_lat", value=0)
    lon_row = lon_row or KVSetting(key="home_lon", value=0)
    lat_row.value = settings.home_lat
    lon_row.value = settings.home_lon
    session.merge(lat_row)
    session.merge(lon_row)
    session.commit()
    yield
    lat_row = session.get(KVSetting, "home_lat")
    lon_row = session.get(KVSetting, "home_lon")
    lat_row.value = original[0] if original[0] is not None else settings.home_lat
    lon_row.value = original[1] if original[1] is not None else settings.home_lon
    session.merge(lat_row)
    session.merge(lon_row)
    session.commit()


@pytest.fixture
def _custom_home_coords(session):
    """A real, deliberately-chosen location -- coordinates that differ from
    the shipped default -- with the label left untouched. This is exactly
    the "unnamed" state fix 2 adds: a real forecast on screen, no custom
    name typed in yet."""
    lat_row = session.get(KVSetting, "home_lat")
    lon_row = session.get(KVSetting, "home_lon")
    original = (lat_row.value if lat_row else None, lon_row.value if lon_row else None)
    lat_row = lat_row or KVSetting(key="home_lat", value=0)
    lon_row = lon_row or KVSetting(key="home_lon", value=0)
    lat_row.value = 27.9506
    lon_row.value = -82.4572
    session.merge(lat_row)
    session.merge(lon_row)
    session.commit()
    yield
    lat_row = session.get(KVSetting, "home_lat")
    lon_row = session.get(KVSetting, "home_lon")
    lat_row.value = original[0] if original[0] is not None else settings.home_lat
    lon_row.value = original[1] if original[1] is not None else settings.home_lon
    session.merge(lat_row)
    session.merge(lon_row)
    session.commit()


# ------------------------------------------------------- fix 1: card order


class _ClassOrder(HTMLParser):
    """Records the order distinct wanted CSS classes are first opened in,
    matched on whole class tokens (split on whitespace) so "home-wx-place"
    doesn't also match "home-wx-place-unset"."""

    def __init__(self, wanted):
        super().__init__()
        self.wanted = wanted
        self.order: list[str] = []

    def handle_starttag(self, tag, attrs):
        classes = set(dict(attrs).get("class", "").split())
        for w in self.wanted:
            if w in classes and w not in self.order:
                self.order.append(w)


def _class_order(html, wanted):
    parser = _ClassOrder(wanted)
    parser.feed(html)
    return parser.order


def test_weather_card_orders_place_then_temperature_then_alert_chip(
    client, _weather_with_alert, _custom_home_coords, _placeholder_home_label,
):
    # Slice 18B: an UNSET home (still the seeded placeholder coords) now
    # renders a short empty state instead of a place/temperature at all --
    # see test_phase183_audit_projects_api_weather.py -- so this ordering
    # check needs a real, if unnamed, location to have a place/temperature
    # to order in the first place. `_custom_home_coords` is exactly that.
    html = client.get("/").text
    order = _class_order(
        html, ["home-wx-place", "home-wx-temp", "home-alert-chip-full", "home-storms"],
    )
    assert order == ["home-wx-place", "home-wx-temp", "home-alert-chip-full"], order


def test_the_alert_chip_is_full_width_below_the_numbers(client, _weather_with_alert):
    html = client.get("/").text
    assert "home-alert-chip-full" in html
    assert re.search(
        r"\.home-alert-chip-full\s*\{[^}]*width:\s*100%", CSS,
    ), "the full-width chip needs its own modifier rule"


# --------------------------------------------------- fix 2: location hint


def test_no_coordinates_at_all_still_says_location_not_set(
    client, _default_home_coords, _placeholder_home_label, _weather_calm,
):
    # Slice 18B: the home card's own hint line for this exact "never
    # touched Settings -> Location" state was replaced by a short empty
    # state ("No location yet") that drops the numbers entirely rather than
    # showing a real forecast for the placeholder spot with just a hint as
    # the tell -- see test_phase183_audit_projects_api_weather.py.
    html = client.get("/").text
    assert "No location yet" in html
    assert "Unnamed location" not in html
    assert 'href="/settings#location"' in html


def test_coordinates_set_but_unnamed_reads_differently_on_home(
    client, _custom_home_coords, _placeholder_home_label, _weather_calm,
):
    html = client.get("/").text
    assert "Unnamed location" in html
    assert "Location not set" not in html


def test_coordinates_set_but_unnamed_reads_differently_on_weather_page(
    client, _custom_home_coords, _placeholder_home_label, _weather_calm,
):
    html = client.get("/weather").text
    assert "Unnamed location" in html
    assert "Location not set" not in html


def test_the_daily_forecast_strip_shares_the_same_two_wordings(_custom_home_coords):
    """daily_forecast_strip.html is not included from any page (see
    test_phase87_visual_fixes.py's own note) but slice 10F's fix still
    applies to it for consistency -- rendered directly here, the way
    test_phase80_files_fixes.py already renders other unused-by-a-route
    partials in isolation."""
    forecast = _forecast()
    html = templates.get_template("partials/daily_forecast_strip.html").render(
        weather_assessment=forecast, home_label=HOME_LABEL_PLACEHOLDER,
        home_location_state="unnamed",
    )
    assert "Unnamed location" in html
    assert "Location not set" not in html

    html = templates.get_template("partials/daily_forecast_strip.html").render(
        weather_assessment=forecast, home_label=HOME_LABEL_PLACEHOLDER,
        home_location_state="unset",
    )
    assert "Location not set" in html
    assert "Unnamed location" not in html


def test_a_named_location_shows_neither_hint(
    client, _custom_home_coords, _weather_calm, session,
):
    row = session.get(KVSetting, "home_label")
    original = row.value if row else None
    row = row or KVSetting(key="home_label", value="")
    row.value = "Tampa, FL"
    session.merge(row)
    session.commit()
    try:
        html = client.get("/").text
        assert "Tampa, FL" not in html  # the home card never printed the label at all
        assert "Location not set" not in html
        assert "Unnamed location" not in html

        html = client.get("/weather").text
        assert "Tampa, FL" in html
        assert "Location not set" not in html
        assert "Unnamed location" not in html
    finally:
        row = session.get(KVSetting, "home_label")
        row.value = original if original is not None else HOME_LABEL_PLACEHOLDER
        session.merge(row)
        session.commit()


def test_location_hint_wording_lives_in_exactly_one_macro():
    """No copy duplicated three times -- see BRIEF_10F's own fix 2. All
    three renderers import the shared macro rather than spelling the
    sentence out themselves."""
    for path in (
        "app/templates/partials/home_weather_card.html",
        "app/templates/partials/weather_hero.html",
        "app/templates/partials/daily_forecast_strip.html",
    ):
        src = Path(path).read_text(encoding="utf-8")
        assert 'import "partials/location_hint.html"' in src
        assert "Location not set" not in src
        assert "Unnamed location" not in src


# Fixes 3-5 (Today's weather row, the homepage squares' content-sized rows, the
# Posts card's unknown-author monogram) described cards the homepage no longer
# has -- it is a last-opened feed now (tests/test_phase256_home_feed.py).
