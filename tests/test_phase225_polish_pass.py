"""Regression tests for a small polish pass over five review findings
(worktree ui-polish, 2026-09-28):

1. The Projects grid's "New project" composer had an emoji <input> right
   next to the "+ New project" button with no visible label and no tooltip
   -- an `aria-label` existed, but nothing a sighted mouse user hovers over
   explains a small, usually-empty box sitting there. It now carries a
   `title` that matches its `aria-label` (partials/projects_body.html).
2. Root cause left for the report, not fixed here: `.board-view`'s own
   `flex: 1` (app.css, the desktop `min-width: 701px` block) makes an empty
   or short board stretch to fill the whole remaining viewport height, which
   pushes the Linked panel foot down to right above the fold with a big
   blank gap above it. app.css is owned by another agent this slice.
3. overview.html's home Weather card read a storm/development dict's
   `.miles` field, which does not exist on those dicts (they carry
   `closest_mi` -- see services/weather.py's own `_assess_one_storm`; only
   the unrelated `distant_storms` list uses `miles`). Jinja's Undefined is
   not None, so `{% if s.miles is not none %}` was always true and printed
   a bare " mi" with nothing before it. Fixed to read `closest_mi`, and a
   genuinely trackless development (closest_mi is really None) now reads
   "no track toward here" -- the exact wording the Weather page's own
   Watching panel already uses for the same case (wx_watching.html).
4. `/guide` and `/api-docs` built their own sidebar context and rendered
   straight through `templates.TemplateResponse` instead of `ui.py`'s own
   `_render` helper, which is what fills in `device_name` (and, /api-docs
   only, was calling `_sidebar_context` with no `request` at all, so it
   never even read the device cookie). Both left the sidebar footer's
   device badge (`_sidebar.html`'s `.app-device-name`) blank. Every other
   page in the app goes through `_render`; these two now do too.
5. "unknown source" on an author-less, source-less post (post_card.html,
   home_posts_card.html) was investigated and left alone -- it is the
   deliberate fallback for a genuinely pre-Actor-model post with neither an
   author nor a `source` string (see models.py's own comment on `Post.source`
   being nullable for exactly this "legacy post" case), and no more specific,
   truthful label exists in the codebase's vocabulary for that state.
"""

from __future__ import annotations

import re

import pytest

from app.config import settings
from app.models import KVSetting


# --------------------------------------------------------- 1: projects icon


def test_projects_compose_icon_field_has_a_tooltip_and_matching_label(client):
    html = client.get("/projects").text
    m = re.search(r'<input[^>]*class="project-compose-icon"[^>]*>', html)
    assert m, "the project emoji field moved or lost its class"
    tag = m.group(0)
    title = re.search(r'title="([^"]*)"', tag)
    aria = re.search(r'aria-label="([^"]*)"', tag)
    assert title, "the field needs a title tooltip, same as every other icon control on the page"
    assert aria, "the field needs an accessible name"
    assert title.group(1) == aria.group(1), "title and aria-label should say the same thing"


# --------------------------------------------------------- 3: storm "mi"


def _forecast(**storms_kw):
    forecast = {
        "available": True, "stale": False,
        "nws_alerts": {"warning": False, "watch": False, "events": [],
                       "headlines": [], "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 80, "feels_like": 84, "humidity": 55,
                        "short": "Sunny", "pop": 0,
                        "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-09-05", "high": 90, "low": 75, "pop": 0,
                      "short": "Sunny", "wind_mph": 5, "wind_dir": "N"}],
            "hourly": [],
        },
    }
    forecast.update(storms_kw)
    return forecast


@pytest.fixture
def _custom_home_coords(session):
    """A real location, matching the pattern test_phase142's own fixture of
    the same name uses -- the home Weather card renders nothing (an empty
    state, slice 18B) for the still-seeded placeholder coordinates."""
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


def test_home_storm_row_prints_the_real_distance_not_a_bare_unit(
    client, monkeypatch, _custom_home_coords,
):
    forecast = _forecast(
        storms=[{
            "name": "Fay", "classification": "TD", "closest_mi": 42.4,
        }],
        developments=[],
    )
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: forecast,
    )
    html = client.get("/").text
    assert "home-storms" in html
    # The old bug: an Undefined "miles" attribute still passed `is not none`,
    # so this exact bare-unit shape used to appear regardless of a real
    # number being available.
    assert re.search(r"home-storm-miles[^>]*>\s*mi\s*<", html) is None, (
        "a storm row with a real closest_mi still prints the unit with no number"
    )
    assert re.search(r"home-storm-miles[^>]*>\s*42\s*mi\s*<", html), html


def test_home_storm_row_with_no_track_says_so_instead_of_a_bare_unit(
    client, monkeypatch, _custom_home_coords,
):
    forecast = _forecast(
        storms=[],
        developments=[{
            "name": "Fay", "classification": "TD", "closest_mi": None,
        }],
    )
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: forecast,
    )
    html = client.get("/").text
    assert re.search(r"home-storm-miles[^>]*>\s*mi\s*<", html) is None
    # Same wording the Weather page's own Watching panel uses for an
    # untracked development (wx_watching.html) -- not invented copy.
    assert re.search(r"home-storm-miles[^>]*>\s*no track toward here\s*<", html), html


# ------------------------------------------------- 4: guide/api-docs device


def test_guide_page_shows_the_device_name(client):
    # A plain GET to any page mints and cookies a random device name on
    # first sight (_render's own branch) -- prime it the same way
    # test_phase135's own _prime_device_name does, then confirm /guide
    # (which used to bypass _render entirely) shows that same name rather
    # than an empty badge.
    home_html = client.get("/").text
    m = re.search(r'class="app-device-name"[^>]*>([^<]*)<', home_html)
    assert m and m.group(1).strip(), "the home page itself should already show a device name"
    name = m.group(1).strip()

    guide_html = client.get("/guide").text
    m2 = re.search(r'class="app-device-name"[^>]*>([^<]*)<', guide_html)
    assert m2, "the guide page's sidebar lost its device badge entirely"
    assert m2.group(1).strip() == name, (
        "/guide used to build its own sidebar context and skip _render, "
        "so the device badge rendered with no name at all"
    )


def test_api_docs_page_shows_the_device_name(client):
    home_html = client.get("/").text
    m = re.search(r'class="app-device-name"[^>]*>([^<]*)<', home_html)
    assert m and m.group(1).strip()
    name = m.group(1).strip()

    docs_html = client.get("/api-docs").text
    m2 = re.search(r'class="app-device-name"[^>]*>([^<]*)<', docs_html)
    assert m2, "/api-docs' sidebar lost its device badge entirely"
    assert m2.group(1).strip() == name, (
        "/api-docs called _sidebar_context with no `request` and rendered "
        "straight through TemplateResponse, so it never read the device "
        "cookie or filled in device_name"
    )
