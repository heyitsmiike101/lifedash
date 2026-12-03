"""Slice 6G: global visual polish.

Five unrelated-looking fixes that all turned out to be the same complaint --
"this reads like five different apps stapled together" -- so they land as one
slice rather than five: form controls in the wrong font, a Settings page that
was one long scroll with no way to jump, a weather hero that printed the
seeded placeholder sentence as though it were a real town, five different
shapes of "there's nothing here yet", and a focus ring that some clickable
rows had and others didn't. None of these change what a page DOES -- every
existing hx-post keeps working, which the settings tests below exist to
re-confirm rather than assume.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.config import HOME_LABEL_PLACEHOLDER
from app.models import KVSetting
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


# ------------------------------------------------------------- typography


def test_form_controls_inherit_the_page_font():
    """The one-line fix: every control that used to fall back to the
    browser's own UA font (a serif on most platforms) now explicitly takes
    the page's own family and colour instead."""
    assert re.search(
        r"button\s*,\s*input\s*,\s*select\s*,\s*textarea\s*\{[^}]*font:\s*inherit",
        CSS,
    )


# --------------------------------------------------------------- settings


# "api-keys-panel" was its own rail stop and its own section until slice
# 14D folded it into "agents-panel" -- a key is bound to exactly one Actor,
# so a standalone table listing the same relationship from the other end was
# the redundancy, not a feature. `#api-keys-panel` still exists on the page
# as a bare anchor (settings.html) so an old `/settings#api-keys-panel` link
# still lands somewhere useful; it just isn't a panel of its own any more,
# so it no longer belongs in this list.
GLOBAL_PANEL_IDS = [
    "location", "menu", "trash", "uploads", "export", "fileshare",
    "agents-panel", "docs",
]


def test_every_global_panel_has_its_own_id(client):
    html = client.get("/settings").text
    for panel_id in GLOBAL_PANEL_IDS:
        assert f'id="{panel_id}"' in html, f"missing id={panel_id!r}"


def test_the_rail_links_every_panel_in_order(client):
    html = client.get("/settings").text
    rail_start = html.index('data-settings-rail')
    rail = html[rail_start:html.index("</nav>", rail_start)]
    positions = [rail.index(f'data-rail-for="{p}"') for p in GLOBAL_PANEL_IDS]
    assert positions == sorted(positions), "rail order doesn't match reading order"
    for panel_id in GLOBAL_PANEL_IDS:
        assert f'href="#{panel_id}"' in rail


def test_global_panels_still_carry_data_collapsible_for_the_phone_accordion(client):
    html = client.get("/settings").text
    for panel_id in GLOBAL_PANEL_IDS:
        start = html.index(f'id="{panel_id}"')
        # The attribute sits on the very same <section ...> opening tag as the id.
        tag_end = html.index(">", start)
        assert "data-collapsible" in html[max(0, start - 60):tag_end]


def test_settings_writes_are_still_htmx_after_the_layout_change(client):
    """The rail and the accordion wrap the existing panels; they don't touch
    a single hx-post. Spot-check a handful the earlier phases already proved
    work, so a markup slip here would show up as a regression right away."""
    html = client.get("/settings").text
    for needle in (
        'hx-post="/ui/settings/location"',
        'hx-post="/ui/settings/archive"',
        'hx-post="/ui/settings/api-keys/require-reads"',
        'hx-get="/ui/settings/actors/form"',
    ):
        assert needle in html


# ----------------------------------------------------------- weather hint


@pytest.fixture
def _real_home_label(session):
    """Most test runs share one seeded DB, so home_label may already be a
    real place by the time this file runs (other tests set one and restore
    it). Force it to a known real value for the duration of a test, then put
    back whatever was there -- same courtesy _restore_location already pays
    elsewhere in the suite."""
    row = session.get(KVSetting, "home_label")
    original = row.value if row else None
    row = row or KVSetting(key="home_label", value="")
    row.value = "Somewhere, FL"
    session.merge(row)
    session.commit()
    yield "Somewhere, FL"
    row = session.get(KVSetting, "home_label")
    row.value = original if original is not None else HOME_LABEL_PLACEHOLDER
    session.merge(row)
    session.commit()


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


def _available_forecast(**kw):
    """A minimal always-available daily_forecast, same shape test_phase13's
    own _calm() builds -- the weather hero (and the homepage card) render
    nothing at all when `available`/`current` are falsy, which is exactly
    what happens against the real NWS client with no network reachable from
    a test run, so the hint would never get a chance to appear without this."""
    fake = {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [],
                       "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 70, "feels_like": 70, "humidity": 50, "short": "Clear",
                        "pop": 0, "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-01-01", "high": 72, "low": 55, "pop": 0,
                      "short": "Clear", "wind_mph": 5, "wind_dir": "N"}],
            "hourly": [],
        },
    }
    fake.update(kw)
    return fake


@pytest.fixture(autouse=True)
def _weather_always_available(monkeypatch):
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _available_forecast(),
    )


def test_weather_hero_hints_when_home_is_still_the_placeholder(client, _placeholder_home_label):
    # Slice 18B: the hero itself (plus hourly/7-day/pollen/AQI/radar) is now
    # replaced by a short empty state for this exact "still the placeholder"
    # case instead of rendering a real forecast for it with only a hint as
    # the tell -- see test_phase183_audit_projects_api_weather.py.
    html = client.get("/weather").text
    assert "No location yet" in html
    assert 'href="/settings#location"' in html


def test_weather_hero_shows_the_real_place_once_one_is_set(client, _real_home_label):
    html = client.get("/weather").text
    assert "Somewhere, FL" in html
    assert "Location not set" not in html


def test_homepage_weather_card_hints_too_when_unset(client, _placeholder_home_label):
    # Slice 18B: same empty-state swap as the hero above, on the Home card.
    html = client.get("/").text
    assert "No location yet" in html
    assert 'href="/settings#location"' in html


def test_homepage_weather_card_says_nothing_extra_once_a_place_is_set(client, _real_home_label):
    html = client.get("/").text
    assert "Location not set" not in html


# ------------------------------------------------------------ empty states


EMPTY_STATE_ICON_ACTION = {
    # (template, must contain icon, must contain action href/hx-post fragment)
    "app/templates/partials/bookmarks_body.html": ("bookmark", "data-bm-edit"),
    "app/templates/partials/files_pane.html": ("folder", "/settings#fileshare"),
    "app/templates/partials/files_recent.html": ("folder", "/settings#fileshare"),
    "app/templates/partials/notes_body.html": ("note", "/ui/notes/start"),
    # Posts is deliberately NOT here (slice 14B, note #47): its empty state
    # used to jump to the composer bar that sits right above the feed on
    # every render of this page, which asked for the one thing there was to
    # do twice. Every other section listed here has no always-visible
    # composer of its own, so its empty state's button is the only
    # invitation to the page's one action -- Posts' isn't.
    "app/templates/partials/projects_body.html": ("board", "#project-compose-name"),
}


@pytest.mark.parametrize("path", sorted(EMPTY_STATE_ICON_ACTION))
def test_empty_state_carries_an_icon_and_its_primary_action(path):
    icon, action = EMPTY_STATE_ICON_ACTION[path]
    src = Path(path).read_text(encoding="utf-8")
    assert 'class="nav-icon empty-state-icon"' in src
    assert f'data-icon="{icon}"' in src
    assert action in src
    assert "empty-state-action" in src


@pytest.mark.parametrize("path", [
    "app/templates/partials/bookmarks_body.html",
    "app/templates/partials/files_pane.html",
    "app/templates/partials/files_recent.html",
    "app/templates/partials/notes_body.html",
    "app/templates/partials/posts_body.html",
    "app/templates/partials/projects_body.html",
    "app/templates/partials/projects_table.html",
])
def test_every_empty_state_still_uses_the_shared_component(path):
    src = Path(path).read_text(encoding="utf-8")
    assert "empty-state empty-state-lg" in src
    assert "<strong>" in src


# ------------------------------------------------------- focus-visible list


FOCUS_VISIBLE_SELECTORS = [
    ".post-pill", ".board-card", ".home-feed-row",
    ".table-edit-chip", ".calendar-chip", ".file-entry",
]


@pytest.mark.parametrize("selector", FOCUS_VISIBLE_SELECTORS)
def test_focus_visible_ring_exists_for(selector):
    escaped = re.escape(selector)
    assert re.search(rf"{escaped}:focus-visible\s*\{{", CSS) or re.search(
        rf"{escaped}:hover,\s*{escaped}:focus-visible\s*\{{", CSS
    ), f"no :focus-visible rule found for {selector}"


def test_bg_app_token_is_no_longer_a_dead_variable():
    """var(--bg-app) was used all over app.css (Projects' own inputs, the
    switcher row's hover, .table-edit-chip's hover) but the token itself was
    never declared in :root -- every one of those was rendering fully
    transparent. Aliased to --bg-raised so every hover/surface that reads it
    now actually shows something, and lands on the one token the rest of
    this app's hover states already agree on."""
    assert re.search(r"--bg-app:\s*var\(--bg-raised\)", CSS)


# ----------------------------------------------------------- real WebKit


_CHECK = _ROOT / "tools" / "webkit" / "check_settings_nav.mjs"


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_settings_rail_and_accordion_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["railVisibleOnDesktop"] is True
    assert report["clickingARailLinkScrolled"] is True
    assert report["docsIsCurrentAfterScrollingToIt"] is True

    assert report["railHiddenOnPhone"] is True
    assert report["everyPanelClosedWithNoHash"] is True
    assert report["hashTargetIsOpenOnLoad"] is True
    assert report["onlyTheHashTargetIsOpen"] is True
    assert report["clickingAClosedHeadingOpensIt"] is True
