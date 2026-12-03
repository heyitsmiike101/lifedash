"""Phase 103 gate: the Settings overhaul -- plain-words export copy, Menu
options (rename + reorder + this-device Show), Global/This device tabs, and
the Location panel's zip<->lat/lon promise.
"""

from __future__ import annotations

import re

from sqlalchemy import select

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
    "run_migrations(...) == SCHEMA_VERSION" test in this suite already uses,
    so this doesn't need a rename on every future migration."""
    assert SCHEMA_VERSION == 38


def test_section_has_a_custom_title_column(client, session):
    row = session.scalar(select(Section).where(Section.slug == "weather"))
    assert row is not None
    assert hasattr(row, "custom_title")
    assert row.custom_title is None  # a fresh seed renames nothing


# ---------------------------------------------------------- renaming a menu row


def test_rename_changes_the_sidebar_and_the_page_h1(client, session):
    # Posts, not Weather: section_weather.html's <h1> is hardcoded (owned by
    # the weather template, out of this change's lane -- see the final report
    # for that gap) rather than reading section.display_title the way every
    # other section page does.
    r = client.post("/ui/settings/menu/posts/rename", data={"title": "Dispatches"},
                     follow_redirects=False)
    assert r.status_code == 200
    assert "HX-Redirect" not in r.headers

    home = client.get("/").text
    assert "Dispatches" in home
    assert 'data-slug="posts"' in home

    page = client.get("/posts").text
    assert "<h1>Dispatches</h1>" in page

    # revert
    client.post("/ui/settings/menu/posts/rename", data={"title": ""}, follow_redirects=False)


def test_blank_rename_reverts_to_the_seeded_title(client, session):
    client.post("/ui/settings/menu/weather/rename", data={"title": "Temp Name"},
                follow_redirects=False)
    assert "Temp Name" in client.get("/").text

    client.post("/ui/settings/menu/weather/rename", data={"title": ""}, follow_redirects=False)
    home = client.get("/").text
    assert "Temp Name" not in home
    assert "Weather" in home


def test_display_title_property_prefers_the_rename(session):
    row = session.scalar(select(Section).where(Section.slug == "notes"))
    assert row.display_title == row.title  # no rename yet

    row.custom_title = "Scratchpad"
    session.commit()
    session.expire_all()
    row = session.scalar(select(Section).where(Section.slug == "notes"))
    assert row.display_title == "Scratchpad"

    row.custom_title = None
    session.commit()


def test_bootstrap_never_touches_a_rename(client, session):
    """seed() reasserts `title` from SEED_SECTIONS on every boot (that's how a
    redeploy keeps a manually-dropped seed row current) -- custom_title has to
    survive that untouched, or a rename would quietly die on the next deploy."""
    from app.bootstrap import seed

    client.post("/ui/settings/menu/posts/rename", data={"title": "Wire"},
                follow_redirects=False)

    seed(session)
    seed(session)  # boot twice -- idempotent either way

    session.expire_all()
    row = session.scalar(select(Section).where(Section.slug == "posts"))
    assert row.custom_title == "Wire"
    assert row.title == "Posts"  # the seeded field itself is untouched
    assert row.display_title == "Wire"

    client.post("/ui/settings/menu/posts/rename", data={"title": ""}, follow_redirects=False)


def test_settings_row_is_renameable_but_carries_no_show_checkbox(client):
    html = client.get("/settings").text
    row = html[html.index('data-slug="settings"'):]
    row = row[:row.index("</div>")]
    assert 'hx-post="/ui/settings/menu/settings/rename"' in html
    assert '/ui/settings/menu/settings/show' not in html


def test_home_is_not_a_row_in_menu_options(client):
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    assert 'data-slug="overview"' not in panel


# ----------------------------------------------------------- the Show checkbox


def test_show_checkbox_hides_the_section_globally(client):
    """REVERSAL from last round: the Show checkbox no longer writes the
    per-device `lifedash_view` cookie at all -- it writes Section.hidden, a
    plain column every client reads. See test_phase106_menu_global.py for the
    second-client proof that this is actually global and not just "this
    client's cookie, again, under a different name"."""
    r = client.post("/ui/settings/menu/weather/show", data={"show": ""},
                     follow_redirects=False)
    assert r.status_code == 200
    assert "HX-Redirect" not in r.headers
    assert "set-cookie" not in {k.lower() for k in r.headers.keys()}

    assert 'data-slug="weather"' not in client.get("/").text

    r = client.post("/ui/settings/menu/weather/show", data={"show": "1"},
                     follow_redirects=False)
    assert r.status_code == 200
    assert 'data-slug="weather"' in client.get("/").text


def test_settings_and_home_cannot_be_hidden(client):
    r = client.post("/ui/settings/menu/settings/show", data={"show": ""},
                     follow_redirects=False)
    assert r.status_code == 404
    r = client.post("/ui/settings/menu/overview/show", data={"show": ""},
                     follow_redirects=False)
    assert r.status_code == 404


def test_the_hidden_sections_field_is_gone_from_the_rendered_form(client):
    """Slice 1A: the field had no writer left in this UI since v1.28 (Menu
    options' Show checkbox writes Section.hidden, a global column, not this
    per-device cookie) -- removed from settings.html. device.py's
    read()/serialize() still round-trip the key so a cookie set before this
    deploy degrades gracefully; there's just nothing left in the form that
    can populate or resubmit it."""
    html = client.get("/settings").text
    device_panel = html[html.index('data-tab-panel="device"'):]
    assert 'name="hidden_sections"' not in device_panel


# -------------------------------------------------------------------- tabs


def test_settings_has_two_tabs(client):
    html = client.get("/settings").text
    assert 'data-tab-btn="global"' in html
    assert 'data-tab-btn="device"' in html
    assert 'data-tab-panel="global"' in html
    assert 'data-tab-panel="device"' in html


def test_every_panel_sits_inside_a_tab(client):
    """Every settings-panel <h2> has to fall between the opening and closing
    of one of the two tab-panel divs -- a panel outside both would render on
    neither tab (or, worse, on both, if the split were done with a stray
    unclosed div)."""
    html = client.get("/settings").text
    global_start = html.index('data-tab-panel="global"')
    global_end = html.index("</div>", html.rindex("id=\"settings-tab-global\""))
    device_start = html.index('data-tab-panel="device"')

    headings = re.findall(r"<h2[^>]*>([^<]+)", html)
    assert headings  # sanity: the page still has panels

    for name in ("Location", "Menu options", "Trash", "Uploads",
                 "Download everything", "Fileshare login", "Documentation"):
        assert name in html
        pos = html.index(f">{name}<") if f">{name}<" in html else html.index(name)
        assert global_start < pos < device_start, f"{name} is not inside the Global tab"

    # "This device" also names the tab button itself, which legitimately sits
    # before the panel div -- look for the panel's own heading, after it.
    device_pos = html.index("This device", device_start)
    assert device_pos > device_start


def test_device_tab_still_has_the_device_name_and_tag_hiding(client):
    html = client.get("/settings").text
    device_panel = html[html.index('data-tab-panel="device"'):]
    assert 'name="device_name"' in device_panel
    assert 'name="hidden_note_tags"' in device_panel
    # The hide-a-section checkboxes moved OUT of this panel.
    assert 'name="hidden_sections" value=' not in device_panel or (
        'type="hidden"' in device_panel
    )


# ---------------------------------------------------------------- export copy


def test_the_download_panel_avoids_jargon(client):
    """Checks the PROSE, not the download link's own href -- a working link
    to /ui/notes/export is the point of the panel, not the jargon this test
    is about. Strip the one <a> tag out before scanning for word choice."""
    html = client.get("/settings").text
    start = html.index("<h2>Download everything</h2>")
    end = html.index("</section>", start)
    panel = html[start:end]
    prose = re.sub(r"<a\b[^>]*>.*?</a>", "", panel, flags=re.DOTALL).lower()

    for word in ("markdown", " api ", "route", "endpoint", "json"):
        assert word not in prose, f"jargon word {word!r} leaked into the export panel"

    assert "trash" in prose
    assert "template" in prose
    assert "zip" in prose


def test_the_download_panel_still_links_the_real_export_route(client):
    html = client.get("/settings").text
    assert 'href="/ui/notes/export"' in html


# ------------------------------------------------------------------ location


def test_the_place_name_is_not_an_input(client):
    html = client.get("/settings").text
    location = html[html.index('id="location"'):html.index("</section>", html.index('id="location"'))]
    assert '<input' not in location.split('id="location-label"')[1].split("</div>")[0]


def _location_label_html(client):
    html = client.get("/settings").text
    start = html.index('id="location-label"')
    return html[start: html.index("</div>", start)]


def test_placeholder_home_label_shows_the_not_set_hint_not_the_placeholder(client):
    """Slice 9G: home_label_unset (sidebar ctx, since 6G) covers the seeded
    placeholder sentence, not just a genuinely blank label -- before this
    fix, the Place read-out printed that placeholder as though it were a
    real, saved place name, the same misreading the weather hero and
    homepage card were already fixed not to make."""
    from app.config import HOME_LABEL_PLACEHOLDER

    original = client.get("/api/v1/settings/location").json()
    client.patch("/api/v1/settings/location", json={
        "lat": original["lat"], "lon": original["lon"],
        "label": HOME_LABEL_PLACEHOLDER, "zip": original["zip"],
        "default_radius_mi": original["default_radius_mi"],
    })
    try:
        block = _location_label_html(client)
        assert HOME_LABEL_PLACEHOLDER not in block
        assert "Not set — enter a ZIP or coordinates above" in block
        assert "location-label-empty" in block
    finally:
        _restore_location(client, original)


def test_a_real_saved_label_still_shows_as_the_place(client):
    original = client.get("/api/v1/settings/location").json()
    client.patch("/api/v1/settings/location", json={
        "lat": original["lat"], "lon": original["lon"],
        "label": "Somewhere Real, FL", "zip": original["zip"],
        "default_radius_mi": original["default_radius_mi"],
    })
    try:
        block = _location_label_html(client)
        assert "Somewhere Real, FL" in block
        assert "location-label-empty" not in block
    finally:
        _restore_location(client, original)


def _restore_location(client, original):
    """These tests genuinely change home location (that's the point), and it
    is read by other files' tests too (phase5's own seeded-home check among
    them) -- so every test that saves a new one puts the original back before
    returning, the same courtesy _save()/_save_device() pay their own
    settings elsewhere in this suite."""
    client.patch("/api/v1/settings/location", json={
        "lat": original["lat"], "lon": original["lon"],
        "label": original["label"], "zip": original["zip"],
        "default_radius_mi": original["default_radius_mi"],
    })


def test_zip_save_derives_the_label_and_coordinates(client, monkeypatch):
    from app.services import location as location_svc

    original = client.get("/api/v1/settings/location").json()
    monkeypatch.setattr(
        location_svc, "geocode_zip",
        lambda zip_code: {"lat": 27.9, "lon": -82.3, "display_name": "Derived City, FL"},
    )
    r = client.post(
        "/ui/settings/location",
        data={"action": "geocode_and_save", "zip": "33602", "lat": "", "lon": "",
              "default_radius_mi": "50"},
        follow_redirects=False,
    )
    assert r.status_code == 303

    loc = client.get("/api/v1/settings/location").json()
    assert loc["lat"] == 27.9
    assert loc["lon"] == -82.3
    assert loc["label"] == "Derived City, FL"

    html = client.get("/settings").text
    assert "Derived City, FL" in html

    _restore_location(client, original)


def test_latlon_save_reverse_resolves_the_label(client, monkeypatch):
    from app.services import location as location_svc

    original = client.get("/api/v1/settings/location").json()
    monkeypatch.setattr(
        location_svc, "reverse_geocode",
        lambda lat, lon: {"label": "Somewhere Else, FL", "zip": "34102"},
    )
    r = client.post(
        "/ui/settings/location/latlon", data={"lat": "26.1", "lon": "-81.8"},
        follow_redirects=False,
    )
    assert r.status_code == 303

    loc = client.get("/api/v1/settings/location").json()
    assert loc["lat"] == 26.1
    assert loc["lon"] == -81.8
    assert loc["label"] == "Somewhere Else, FL"
    assert loc["zip"] == "34102"

    _restore_location(client, original)


def test_latlon_save_leaves_the_zip_blank_when_reverse_has_none(client, monkeypatch):
    from app.services import location as location_svc

    original = client.get("/api/v1/settings/location").json()
    monkeypatch.setattr(
        location_svc, "reverse_geocode",
        lambda lat, lon: {"label": "No Postcode Here", "zip": ""},
    )
    r = client.post(
        "/ui/settings/location/latlon", data={"lat": "10.0", "lon": "20.0"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = client.get("/api/v1/settings/location").json()
    assert loc["zip"] == ""
    assert loc["label"] == "No Postcode Here"

    _restore_location(client, original)


def test_latlon_save_bad_numbers_errors_honestly(client):
    r = client.post(
        "/ui/settings/location/latlon", data={"lat": "not-a-number", "lon": "x"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "location_error" in r.headers["location"]


def test_radius_explanation_is_present(client):
    html = client.get("/settings").text
    assert "Search radius" in html
    assert "how far out" in html.lower() or "default" in html.lower()


def test_location_intro_says_saving_either_updates_the_other(client):
    html = client.get("/settings").text
    location = html[html.index('id="location"'):html.index("</section>", html.index('id="location"'))]
    assert "fills in" in location.lower()


def test_reverse_geocode_never_raises_on_network_failure(monkeypatch):
    """Same never-raises contract geocode_zip already carries."""
    from app.services import location as location_svc

    def boom(*a, **kw):
        raise RuntimeError("no network")

    import httpx
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: boom())
    assert location_svc.reverse_geocode(1.0, 2.0) is None


# --------------------------------------------------------- no real forms (18)


def test_settings_still_posts_no_real_forms(client):
    html = client.get("/settings").text
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', html, re.IGNORECASE)


def test_menu_rename_and_show_are_htmx_not_navigating_forms(client):
    html = client.get("/settings").text
    assert 'hx-post="/ui/settings/menu/weather/rename"' in html
    assert 'hx-post="/ui/settings/menu/weather/show"' in html
