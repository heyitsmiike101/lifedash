"""Phase 106 gate: Menu options' three owner-reported fixes.

1. The Show checkbox is GLOBAL now (Section.hidden), a reversal of the round
   before this one, which made it a per-device cookie flag. "If someone never
   uses Weather, they should be able to turn it off" doesn't hold if the next
   device that opens the dashboard sees it anyway.
2. Each row shows the built-in name as a fixed label, with the custom-name
   input beside it -- a blank input is no longer the only place the seeded
   name appeared.
3. Renaming, showing/hiding and reordering all swap in place (two
   out-of-band updates: the menu list and the sidebar nav) instead of
   reloading the page and throwing the scroll position back to the top.
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import Section
from app.migrations.versions import SCHEMA_VERSION


def _save_device(client, sections=(), tags=""):
    r = client.post(
        "/ui/settings/device",
        data={"hidden_sections": list(sections), "hidden_note_tags": tags},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r


# --------------------------------------------------------------- migration


def test_schema_is_at_v25():
    """Named for the version at the time this test was written; the
    assertion tracks the CURRENT version, same convention every other
    "run_migrations(...) == SCHEMA_VERSION" test in this suite already uses."""
    assert SCHEMA_VERSION == 38


def test_section_has_a_hidden_column(client, session):
    row = session.scalar(select(Section).where(Section.slug == "weather"))
    assert row is not None
    assert hasattr(row, "hidden")
    assert row.hidden is False  # nothing is hidden out of the box


# -------------------------------------------------------------- global hide


def test_hiding_a_section_is_global_not_per_device(client):
    """The proof that matters: a SECOND client, with no cookies of its own,
    also stops seeing the section. A per-device cookie could never produce
    this -- see test_phase22_device_view.py's own
    test_another_client_is_unaffected, which proves the opposite for the
    per-device mechanism that stayed behind."""
    r = client.post("/ui/settings/menu/weather/show", data={"show": ""},
                     follow_redirects=False)
    assert r.status_code == 200
    assert 'data-slug="weather"' not in client.get("/").text

    with TestClient(app) as other_device:
        assert 'data-slug="weather"' not in other_device.get("/").text

    client.post("/ui/settings/menu/weather/show", data={"show": "1"},
                follow_redirects=False)
    with TestClient(app) as other_device:
        assert 'data-slug="weather"' in other_device.get("/").text


def test_hiding_a_section_also_drops_its_homepage_card(client, session):
    client.post("/ui/settings/menu/weather/show", data={"show": ""},
                follow_redirects=False)
    try:
        assert 'id="dash-weather"' not in client.get("/").text
    finally:
        client.post("/ui/settings/menu/weather/show", data={"show": "1"},
                    follow_redirects=False)


def test_a_globally_hidden_sections_page_is_still_200(client):
    """View preference, not access control -- consistent with hidden-Files
    and the per-device hide's own precedent (test_a_hidden_section_is_still_
    reachable_by_url in test_phase22_device_view.py)."""
    client.post("/ui/settings/menu/weather/show", data={"show": ""},
                follow_redirects=False)
    try:
        assert client.get("/weather").status_code == 200
    finally:
        client.post("/ui/settings/menu/weather/show", data={"show": "1"},
                    follow_redirects=False)


def test_settings_and_overview_are_unhidable_server_side(client, session):
    """Not just UI-absent -- a hand-crafted request must be refused too."""
    r = client.post("/ui/settings/menu/settings/show", data={"show": ""},
                     follow_redirects=False)
    assert r.status_code == 404
    r = client.post("/ui/settings/menu/overview/show", data={"show": ""},
                     follow_redirects=False)
    assert r.status_code == 404

    row = session.scalar(select(Section).where(Section.slug == "settings"))
    assert row.hidden is False
    row = session.scalar(select(Section).where(Section.slug == "overview"))
    assert row.hidden is False


def test_the_per_device_cookie_hide_still_works_and_stacks(client):
    """The per-device `hidden_sections` machinery stays for whatever else
    reads it (see settings.html's "This device" panel) -- it just lost its
    only writer in the UI. Setting it directly (as if by an older build or a
    hand-crafted request) must still hide on this device, on top of whatever
    is globally hidden."""
    _save_device(client, sections=["notes"])
    try:
        assert 'data-slug="notes"' not in client.get("/").text
        with TestClient(app) as other_device:
            assert 'data-slug="notes"' in other_device.get("/").text
    finally:
        _save_device(client)


# ------------------------------------------------------------ default name


def test_menu_row_shows_the_default_name_as_a_fixed_label(client):
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    row = panel[panel.index('data-slug="weather"'):]
    row = row[:row.index("</div>")]
    assert '<span class="menu-order-default-name">Weather</span>' in row
    assert '<input type="text" class="menu-order-name"' in row


def test_the_custom_name_input_no_longer_carries_the_default_as_placeholder(client):
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    row = panel[panel.index('data-slug="weather"'):]
    row = row[:row.index("</div>")]
    assert 'placeholder="Weather"' not in row


def test_a_rename_still_shows_both_default_and_custom(client):
    client.post("/ui/settings/menu/posts/rename", data={"title": "Dispatches"},
                follow_redirects=False)
    try:
        html = client.get("/settings").text
        panel = html[html.index('id="menu-order"'):]
        row = panel[panel.index('data-slug="posts"'):]
        row = row[:row.index("</div>")]
        assert '<span class="menu-order-default-name">Posts</span>' in row
        assert 'value="Dispatches"' in row
    finally:
        client.post("/ui/settings/menu/posts/rename", data={"title": ""},
                    follow_redirects=False)


# ------------------------------------------------------------ in-place swap


def test_rename_responds_without_a_redirect(client):
    r = client.post("/ui/settings/menu/posts/rename", data={"title": "Wire"},
                     follow_redirects=False)
    try:
        assert r.status_code == 200
        assert "HX-Redirect" not in r.headers
        assert 'id="menu-order"' in r.text
        assert 'hx-swap-oob="true"' in r.text
        assert 'id="nav-list"' in r.text
    finally:
        client.post("/ui/settings/menu/posts/rename", data={"title": ""},
                    follow_redirects=False)


def test_show_toggle_responds_without_a_redirect(client):
    r = client.post("/ui/settings/menu/weather/show", data={"show": ""},
                     follow_redirects=False)
    try:
        assert r.status_code == 200
        assert "HX-Redirect" not in r.headers
        assert 'id="menu-order"' in r.text
        assert 'id="nav-list"' in r.text
        # The now-hidden section shouldn't appear in the swapped-in nav.
        nav = r.text[r.text.index('id="nav-list"'):]
        assert 'data-slug="weather"' not in nav
    finally:
        client.post("/ui/settings/menu/weather/show", data={"show": "1"},
                    follow_redirects=False)


def test_move_responds_without_a_redirect(client):
    r = client.post("/ui/settings/menu/weather/move", data={"direction": "down"},
                     follow_redirects=False)
    try:
        assert r.status_code == 200
        assert "HX-Redirect" not in r.headers
        assert 'id="menu-order"' in r.text
        assert 'id="nav-list"' in r.text
    finally:
        client.post("/ui/settings/menu/weather/move", data={"direction": "up"},
                    follow_redirects=False)


def test_rename_reply_carries_the_renamed_title_in_the_oob_nav(client):
    r = client.post("/ui/settings/menu/posts/rename", data={"title": "Dispatches"},
                     follow_redirects=False)
    try:
        nav = r.text[r.text.index('id="nav-list"'):]
        assert "Dispatches" in nav
    finally:
        client.post("/ui/settings/menu/posts/rename", data={"title": ""},
                    follow_redirects=False)


def test_menu_controls_post_with_hx_swap_none(client):
    """Every control that answers with the OOB reply above has to say
    hx-swap="none" -- otherwise htmx would also try to swap the (empty)
    leftover content into the control itself."""
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    row = panel[panel.index('data-slug="weather"'):]
    row = row[:row.index("</div>")]
    assert re.search(r'hx-post="/ui/settings/menu/weather/rename"[^>]*hx-swap="none"', row) \
        or re.search(r'hx-swap="none"[^>]*hx-post="/ui/settings/menu/weather/rename"', row)
    assert 'hx-post="/ui/settings/menu/weather/show"' in row
    assert row.count('hx-swap="none"') >= 3  # rename, show, and at least one move arrow
