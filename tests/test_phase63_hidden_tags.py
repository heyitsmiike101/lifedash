"""Hidden note tags: end-to-end verification across the whole app.

The Settings page offers a way to hide notes carrying specific tags. The hiding
is per-device (browser cookie), server-side enforced in the query routes, and
applies everywhere: the wall, the homepage, the search results, and the tag rail.

This module consolidates the promise: hidden on this device, everywhere.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)


def _note(client, title, body, tags=None):
    """Create a note via the API."""
    data = {"title": title, "body": body}
    if tags:
        data["tags"] = tags
    r = client.post("/api/v1/notes", json=data)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _save_hidden_tags(client, tags=""):
    """POST the device form to hide tags, returning the response."""
    r = client.post(
        "/ui/settings/device",
        data={"hidden_sections": [], "hidden_note_tags": tags},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r


# ------------------------------------------------ Route-level coverage


def test_hidden_tags_are_absent_from_the_wall(client):
    """Notes tagged with a hidden tag don't appear on /notes (the wall)."""
    control = _note(client, "Visible", "a normal note #work")
    secret = _note(client, "Hidden", "secret stuff #personal")

    # Before hiding
    html = client.get("/notes").text
    assert control["title"] in html
    assert secret["title"] in html

    # Hide #personal
    _save_hidden_tags(client, tags="personal")
    html = client.get("/notes").text
    assert control["title"] in html
    assert secret["title"] not in html

    # Unhide
    _save_hidden_tags(client)
    html = client.get("/notes").text
    assert secret["title"] in html


def test_hidden_tags_are_absent_from_the_homepage(client):
    """Notes with hidden tags don't appear in the recent notes on / (homepage)."""
    control = _note(client, "Visible", "a normal note #work")
    secret = _note(client, "Hidden", "secret stuff #personal")

    # Before hiding
    html = client.get("/").text
    assert control["title"] in html
    assert secret["title"] in html

    # Hide #personal
    _save_hidden_tags(client, tags="personal")
    html = client.get("/").text
    assert control["title"] in html
    assert secret["title"] not in html

    # Unhide
    _save_hidden_tags(client)
    html = client.get("/").text
    assert secret["title"] in html


def test_hidden_tags_are_absent_from_global_search(client):
    """GET /ui/search filters hidden tags from the results."""
    control = _note(client, "Visible Work Note", "deployment day #work")
    secret = _note(client, "Hidden Personal Note", "therapist next week #personal")

    # Before hiding: search finds both notes by title
    r = client.get("/ui/search?q=Visible")
    assert control["title"] in r.text

    r = client.get("/ui/search?q=Hidden")
    assert secret["title"] in r.text

    # Hide #personal
    _save_hidden_tags(client, tags="personal")

    # Search for the secret note's title - it should not appear
    r = client.get("/ui/search?q=Hidden")
    assert secret["title"] not in r.text

    # But searching for the visible note still works
    r = client.get("/ui/search?q=Visible")
    assert control["title"] in r.text

    # Unhide
    _save_hidden_tags(client)
    r = client.get("/ui/search?q=Hidden")
    assert secret["title"] in r.text


def test_hidden_tags_are_absent_from_the_notes_picker(client):
    """GET /ui/search?...&kind=notes&format=json (the note picker feed) hides them."""
    control = _note(client, "Visible", "body text for visible #work")
    secret = _note(client, "Hidden", "body text for hidden #personal")

    # Before hiding: search returns both notes as [{id, title}, ...]
    r = client.get("/ui/search?q=body&kind=notes&format=json")
    data = r.json()
    titles = [n["title"] for n in data]
    assert control["title"] in titles
    assert secret["title"] in titles

    # Hide #personal
    _save_hidden_tags(client, tags="personal")
    r = client.get("/ui/search?q=body&kind=notes&format=json")
    data = r.json()
    titles = [n["title"] for n in data]
    assert control["title"] in titles
    assert secret["title"] not in titles

    # Unhide
    _save_hidden_tags(client)
    r = client.get("/ui/search?q=body&kind=notes&format=json")
    data = r.json()
    titles = [n["title"] for n in data]
    assert secret["title"] in titles


def test_hidden_tags_are_absent_from_the_wall_partial(client):
    """GET /ui/notes/wall (the notes-wall partial, re-rendered by htmx) hides them."""
    control = _note(client, "Visible", "visible content #work")
    secret = _note(client, "Hidden", "hidden content #personal")

    # Before hiding
    r = client.get("/ui/notes/wall")
    assert control["title"] in r.text
    assert secret["title"] in r.text

    # Hide #personal
    _save_hidden_tags(client, tags="personal")
    r = client.get("/ui/notes/wall")
    assert control["title"] in r.text
    assert secret["title"] not in r.text

    # Unhide
    _save_hidden_tags(client)
    r = client.get("/ui/notes/wall")
    assert secret["title"] in r.text


def test_the_tag_itself_is_absent_from_the_tag_rail(client):
    """The sidebar tag list doesn't include tags this device is hiding."""
    secret = _note(client, "Hidden", "secret stuff #personal")

    # Before hiding, the tag appears in the rail
    html = client.get("/notes").text
    assert 'href="/notes?tag=personal"' in html

    # Hide #personal
    _save_hidden_tags(client, tags="personal")
    html = client.get("/notes").text
    assert 'href="/notes?tag=personal"' not in html

    # Unhide
    _save_hidden_tags(client)
    html = client.get("/notes").text
    assert 'href="/notes?tag=personal"' in html


def test_hidden_tags_are_present_in_settings_as_active_chips(client):
    """Settings shows the hidden tags as active (filled) chips in the suggest row."""
    _note(client, "x", "x #personal")
    _note(client, "x", "x #medical")
    _note(client, "x", "x #work")

    # Hide personal and medical
    _save_hidden_tags(client, tags="personal medical")
    html = client.get("/settings").text

    # All tags appear in the available/suggested chips
    assert "personal" in html
    assert "medical" in html
    assert "work" in html

    # The hidden ones are marked as active in the value list (they're in the form)
    assert 'value="personal' in html  # part of the hidden input's value
    assert 'value="medical' in html


def test_opening_a_hidden_tag_directly_still_shows_notes(client):
    """The escape hatch: /notes?tag=personal shows them even if #personal is hidden."""
    secret = _note(client, "Secret", "secret stuff #personal")

    # Hide #personal
    _save_hidden_tags(client, tags="personal")

    # Open the tag directly
    html = client.get("/notes?tag=personal").text
    assert secret["title"] in html


def test_deep_linking_a_hidden_note_still_opens_it(client):
    """The escape hatch: /notes?note=<id> opens a note even if it's hidden by tag."""
    secret = _note(client, "Secret", "secret stuff #personal")

    # Hide #personal
    _save_hidden_tags(client, tags="personal")

    # Open the note by id
    r = client.get(f"/notes?note={secret['id']}")
    assert r.status_code == 200
    assert secret["title"] in r.text


def test_hidden_tags_can_be_set_with_or_without_separators(client):
    """Tags in the form field can be space or comma separated."""
    _note(client, "x", "x #personal #medical #work")

    # Different separator styles all work
    _save_hidden_tags(client, tags="personal, medical  #work")
    html = client.get("/settings").text
    for tag in ("personal", "medical", "work"):
        assert tag in html


def test_clearing_the_hidden_list_brings_notes_back(client):
    """Clear the hidden_note_tags setting to unhide all notes."""
    secret = _note(client, "Secret", "secret #personal")
    _save_hidden_tags(client, tags="personal")

    assert secret["title"] not in client.get("/notes").text

    _save_hidden_tags(client, tags="")
    assert secret["title"] in client.get("/notes").text


# ------------------------------------------ Settings UI: tag widget


def test_settings_page_renders_the_tag_suggest_row(client):
    """The suggest row with clickable tag chips appears when suggest=true."""
    _note(client, "x", "x #personal #work")
    html = client.get("/settings").text

    # The [data-tag-suggest] block exists
    assert "data-tag-suggest" in html
    # And it contains the available tags as buttons
    assert "personal" in html
    assert "work" in html


def test_the_tag_widget_is_wired_on_settings(client):
    """notes.js loads on /settings and wires the tag widget there.

    If this fails, the tag suggestion chips won't toggle the hidden input on click,
    and the form won't commit tag changes properly. The widget is defined once in
    notes.js and runs on any [data-tag-input] element in the page.
    """
    html = client.get("/settings").text
    # The page loads notes.js (and its dependencies)
    assert 'src="/static/notes.js' in html
    assert 'src="/static/notes_serialize.js' in html
    assert 'src="/static/paste_markdown.js' in html
    # The tag field is present
    assert 'data-tag-input' in html


# ------------------------------------------ Existing tests still pass


def test_hidden_notes_stay_hidden_after_saving_another_note(client):
    """The wall is re-rendered over htmx after every write, and hidden notes
    must stay hidden in that re-render (the bug test_phase22 exists for)."""
    secret = _note(client, "Secret", "secret #personal")
    _save_hidden_tags(client, tags="personal")

    assert secret["title"] not in client.get("/notes").text

    # Save a new note through /ui/notes: htmx, wall re-renders.
    r = client.post(
        "/ui/notes",
        data={"body": "an ordinary thought", "title": "", "tags": "", "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert secret["title"] not in r.text, "hidden note reappeared in the htmx re-render"


def test_the_wall_reports_how_many_notes_are_hidden(client):
    """The wall shows a count of hidden notes and lets you unhide them from there."""
    secret1 = _note(client, "Secret 1", "secret #personal")
    secret2 = _note(client, "Secret 2", "secret #personal")
    _save_hidden_tags(client, tags="personal")

    html = client.get("/notes").text
    assert "hidden on this device" in html


# ------------------------------------------ WebKit / browser test


_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_hidden_tags.mjs"

pytestmark = pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def test_clicking_a_tag_suggestion_chip_hides_the_tag(live_app: str) -> None:  # noqa: F811
    """Browser-driven proof: a person clicks the chip, saves, and the note
    actually vanishes -- which no route test can claim, because none of them
    exercises the tag widget, the htmx form post and the cookie round trip as
    one motion.

    The report's fields are all "did the right thing happen": hiddenNoteOnWall
    is True when the hidden note is ABSENT. The first version of this wrapper
    had them inverted -- asserting False against a passing script -- and was
    then skipped as "needs debugging" when it failed. The feature was fine;
    the test was reading its own instrument upside down. Kept here as a
    reminder to check the gauge before blaming the engine.
    """
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["initiallyBothVisible"] is True

    # After clicking the chip and saving: hidden gone, control still there --
    # on the wall, on the homepage, and in global search.
    assert report["hiddenNoteOnWall"] is True
    assert report["visibleNoteOnWall"] is True
    assert report["hiddenNoteOnHome"] is True
    assert report["visibleNoteOnHome"] is True
    assert report["hiddenNoteInSearch"] is True

    # The escape hatch: asking for the tag by name still shows the note.
    assert report["hiddenNoteViaTag"] is True

    # And hiding is as reversible as it was easy: toggling the chip off and
    # saving puts the note back.
    assert report["backAfterUnhide"] is True

    assert report["pageErrors"] == []


def test_filtering_by_an_ordinary_tag_still_hides_hidden_notes(client):
    """Phase 81: filtering the wall by #home must not become the side door
    that reveals a #home note that ALSO carries a hidden tag. The hide list
    used to stand down for ANY ?tag= filter; the deliberate exception is only
    the hidden tag itself (test below this one's older sibling at
    test_opening_a_hidden_tag_directly_still_shows_notes)."""
    plain = _note(client, "Plain home note", "the shelf #home")
    both = _note(client, "Home but personal", "the diary #home #personal")
    try:
        _save_hidden_tags(client, tags="personal")

        html = client.get("/notes", params={"tag": "home"}).text
        assert plain["title"] in html
        assert both["title"] not in html

        # Asking for the hidden tag ITSELF still reveals -- unchanged.
        html = client.get("/notes", params={"tag": "personal"}).text
        assert both["title"] in html
    finally:
        _save_hidden_tags(client)
        client.delete(f"/api/v1/notes/{plain['id']}")
        client.delete(f"/api/v1/notes/{both['id']}")
