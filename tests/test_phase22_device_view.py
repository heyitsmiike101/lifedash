"""Per-device view: what this browser shows of the app.

The scope is the whole point. A preference stored in the database would apply
to every device that opens the dashboard, which is the opposite of "hide the job
hunt on the work laptop" -- so it lives in a cookie, and these tests are mostly
about proving one client's choice never leaks into another's.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.services import device as device_svc


def _save(client, sections=(), tags=""):
    r = client.post(
        "/ui/settings/device",
        data={"hidden_sections": list(sections), "hidden_note_tags": tags},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r


def _note(client, title, body):
    r = client.post("/api/v1/notes", json={"title": title, "body": body})
    assert r.status_code in (200, 201), r.text
    return r.json()


# ------------------------------------------------------------------ parsing


def test_an_absent_or_broken_cookie_hides_nothing():
    """It is client-owned and trivially editable, so nothing from it is trusted
    for shape -- and every failure degrades to showing the whole app."""
    for raw in (None, "", "not json", "[]", '{"hidden_sections": "weather"}', "null"):
        view = device_svc.read(raw)
        assert view == {
            "hidden_sections": [], "hidden_note_tags": [], "name": "", "project_view": "board",
            "gantt_mode": "Day", "posts_sort": "new",
            "board_filters": {}, "board_group": "none", "board_density": "comfortable",
            "home_order": [], "home_collapsed": [],
        }, raw


def test_values_are_cleaned_and_deduplicated():
    view = device_svc.read(
        '{"hidden_sections": ["Weather", "weather", " NOTES ", 5], "hidden_note_tags": ["Personal"]}'
    )
    assert view["hidden_sections"] == ["weather", "notes"]
    assert view["hidden_note_tags"] == ["personal"]


def test_the_payload_round_trips():
    raw = device_svc.serialize(["weather"], ["personal", "medical"])
    assert device_svc.read(raw) == {
        "hidden_sections": ["weather"], "hidden_note_tags": ["personal", "medical"], "name": "",
        "project_view": "board", "gantt_mode": "Day", "posts_sort": "new",
        "board_filters": {}, "board_group": "none", "board_density": "comfortable",
        "home_order": [], "home_collapsed": [],
    }


# ------------------------------------------------------------- hiding a section


def test_hiding_a_section_removes_it_from_the_menu(client):
    assert 'data-slug="weather"' in client.get("/").text

    _save(client, sections=["weather"])
    assert 'data-slug="weather"' not in client.get("/").text
    # Everything else is untouched.
    assert 'data-slug="notes"' in client.get("/").text

    _save(client)
    assert 'data-slug="weather"' in client.get("/").text


def test_a_hidden_section_is_also_absent_from_the_dashboard(client):
    """The Dashboard composes its panels from the same nav list, so hiding a
    section hides its panel without a second rule to keep in sync."""
    _save(client, sections=["weather"])
    assert 'id="dash-weather"' not in client.get("/").text
    _save(client)


def test_a_hidden_section_is_still_reachable_by_url(client):
    """This is a view preference, not access control, and it says so. A 404
    here would make a hidden section look deleted."""
    _save(client, sections=["weather"])
    assert client.get("/weather").status_code == 200
    _save(client)


def test_settings_still_shows_the_work_view_badge_while_a_section_is_hidden(client):
    """Slice 1A removed the "This device -> hidden sections" checkbox field
    (it had no writer left since v1.28 -- Menu options' Show checkbox writes
    Section.hidden, a global column, not this per-device cookie) -- so a hide
    already sitting in a cookie is no longer un-hideable from this panel.
    What still has to hold: the badge that tells you a work view is on at
    all, so a hide made some other way isn't invisible from here."""
    _save(client, sections=["weather"])
    html = client.get("/settings").text
    assert "work view on" in html
    _save(client)


def test_another_client_is_unaffected(client):
    """The reason this is a cookie at all: one browser's choice must not reach
    another's, which a row in the shared database could not have managed."""
    from fastapi.testclient import TestClient

    from app.main import app

    _save(client, sections=["weather"])
    assert 'data-slug="weather"' not in client.get("/").text

    with TestClient(app) as other_device:
        assert 'data-slug="weather"' in other_device.get("/").text

    _save(client)


# --------------------------------------------------------------- hiding notes


def test_notes_with_a_hidden_tag_leave_the_wall(client):
    _note(client, "Work thing", "shipping #warehouse")
    _note(client, "Private thing", "dentist #personal")

    assert "Private thing" in client.get("/notes").text

    _save(client, tags="personal")
    html = client.get("/notes").text
    assert "Private thing" not in html
    assert "Work thing" in html

    _save(client)


def test_the_wall_says_how_many_it_hid(client):
    """Silently dropping notes makes a wall look like it lost them."""
    _note(client, "Another private", "#personal again")
    _save(client, tags="personal")
    html = client.get("/notes").text
    assert "hidden on this device" in html
    assert "#personal" in html
    _save(client)


def test_opening_the_tag_directly_still_shows_them(client):
    """Out of sight, not out of reach -- and the setting says exactly that."""
    _save(client, tags="personal")
    html = client.get("/notes?tag=personal").text
    assert "Private thing" in html
    _save(client)


def test_a_hidden_tag_drops_out_of_the_tag_rail(client):
    _save(client, tags="personal")
    html = client.get("/notes").text
    assert 'href="/notes?tag=personal"' not in html
    _save(client)


def test_tags_can_be_given_with_or_without_separators(client):
    _save(client, tags="personal, medical  #jobhunt")
    html = client.get("/settings").text
    for tag in ("personal", "medical", "jobhunt"):
        assert tag in html
    _save(client)


def test_hidden_notes_stay_hidden_after_saving_a_note(client):
    """The bug this test exists for: the wall is re-rendered over htmx after
    every save, edit, delete and pin -- and that path was building its own
    context without the cookie, so hidden notes reappeared until a reload."""
    _note(client, "Secret thing", "dentist #personal")
    _save(client, tags="personal")

    assert "Secret thing" not in client.get("/notes").text

    # Save a new note through /ui/notes: htmx, wall comes back inline.
    r = client.post(
        "/ui/notes",
        data={"body": "an ordinary thought", "title": "", "tags": "", "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "Secret thing" not in r.text, "a hidden note came back in the htmx re-render"
    assert "an ordinary thought" in r.text

    _save(client)


def test_the_hidden_count_is_right_in_the_htmx_re_render(client):
    _save(client, tags="personal")
    r = client.post(
        "/ui/notes",
        data={"body": "another thought", "title": "", "tags": "", "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert "hidden on this device" in r.text
    _save(client)


def test_no_route_rebuilds_the_device_cookie_by_hand():
    """Every device-cookie write goes through device_svc.serialize_view().

    CLAUDE.md has carried this rule since two slices each dropped a field
    from a hand-built positional serialize() call and wiped somebody's mute
    list and card order on an unrelated save. The rule was still broken in
    seven places afterwards -- the routers kept listing all eleven fields
    positionally, correct on the day they were written and one new field
    away from being wrong -- so state it as a test rather than as prose
    nobody greps.

    serialize() itself stays public: serialize_view() calls it, and the
    device service's own tests exercise it directly. What must not happen is
    a ROUTER calling it, because a router is where the "all eleven fields,
    every time" burden actually lands.
    """
    routers = Path(__file__).resolve().parent.parent / "app" / "routers"
    offenders = []
    for path in sorted(routers.rglob("*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            # Comments are allowed to name it -- the surviving prose in ui.py
            # explaining WHY the rule exists is the point, not a violation.
            if stripped.startswith("#") or "serialize_view" in stripped:
                continue
            if re.search(r"\bserialize\s*\(", stripped):
                offenders.append(f"{path.name}:{lineno}: {stripped}")
    assert not offenders, (
        "device cookie rebuilt by hand -- use device_svc.serialize_view(view, **overrides):\n"
        + "\n".join(offenders)
    )
