"""Two small owner requests, filed together because they touched the same
sweep (grep -rn humidity / read notes_body.html and section_notes.html).

1. "Search on the notes page should instantly show results as you type rather
   than after you press enter." The search box now fires the same
   `/ui/notes/wall` request the tag rail and every write already re-render
   through, on a debounced `input` (plus the native `search` event a
   type=search box's own clear-x fires, plus `submit` so Enter and the
   button still work) instead of waiting for a real GET navigation.

   The one non-obvious wrinkle, worth naming here because it cost a working
   htmx.trigger(form, 'submit') and a silently-dead htmx.trigger(form,
   'input') to find: htmx's "changed" filter tracks `lastValue` on whichever
   element it attaches the listener to. With no `from:`, that element is the
   FORM itself (see htmx's own trigger code -- no `from:` means the listener
   list is just `[eltHostingHxTrigger]`), and a form has no `.value` at all,
   so `undefined === undefined` reads as "no change" forever and the request
   never fires. Naming the input with `from:find input[name='q']` makes the
   INPUT the listening element instead, so `.value` is what actually gets
   compared. A source assertion below pins that phrase down.

2. "Humidity and wind overlap a bit in weather. Please move humidity to the
   right of conditions." Humidity now sits inline after the condition text
   in the weather hero (`Partly Cloudy · 71% humidity`) instead of its own
   pill between Rain and Wind.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SECTION_NOTES = (_ROOT / "app" / "templates" / "section_notes.html").read_text(encoding="utf-8")
_WEATHER_HERO = (_ROOT / "app" / "templates" / "partials" / "weather_hero.html").read_text(encoding="utf-8")

_POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)


# ------------------------------------------------------- the template source


def test_the_search_box_lives_in_a_form_with_no_post_method():
    """Phase 18's rule: a form is fine as long as it cannot navigate as a
    real POST. This one carries no `method` at all any more -- htmx owns
    every event that used to submit it, GET or otherwise."""
    forms = re.findall(r"<form[^>]*>", _SECTION_NOTES)
    assert any('class="section-search"' in f for f in forms)
    assert not _POST_FORM.search(_SECTION_NOTES)


def test_the_search_form_targets_the_wall_with_a_debounce():
    m = re.search(r'<form class="section-search"[^>]*>', _SECTION_NOTES, re.S)
    assert m, "search form not found"
    # The attributes span more than one line in the template, so widen the
    # match to the form's opening tag as Jinja source, not just one line.
    tag = _SECTION_NOTES[m.start():_SECTION_NOTES.index(">", m.start()) + 1]
    assert 'hx-get="/ui/notes/wall"' in tag
    assert 'hx-target="#notes-wall"' in tag
    assert "delay:250ms" in tag
    assert "search" in tag  # the type=search box's own clear-x event
    assert "submit" in tag  # Enter and the Search button


def test_the_trigger_names_the_input_so_changed_tracks_its_value():
    """The bug this phase actually found: "changed" compares `.value` on
    whichever element hosts the listener, and a bare `input changed` with no
    `from:` hosts it on the FORM, which has no `.value` -- so it would never
    fire, silently, forever. `from:find input[name='q']` is what makes the
    box itself the listening element."""
    assert "from:find input[name='q']" in _SECTION_NOTES


def test_the_search_box_sits_outside_the_swapped_wall():
    """Focus and caret survive a swap only if the box is not part of what
    gets replaced -- #notes-wall has to open strictly after the search form
    in source order, and the form itself has to be the thing that includes
    notes_body.html (where #notes-wall actually lives), not something nested
    inside it."""
    form_at = _SECTION_NOTES.index('class="section-search"')
    include_at = _SECTION_NOTES.index('include "partials/notes_body.html"')
    assert form_at < include_at

    notes_body = (_ROOT / "app" / "templates" / "partials" / "notes_body.html").read_text(encoding="utf-8")
    assert 'id="notes-wall"' in notes_body


# ---------------------------------------------------------------- the route


def _note(client, title, body, tags=None):
    data = {"title": title, "body": body}
    if tags:
        data["tags"] = tags
    r = client.post("/api/v1/notes", json=data)
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_wall_partial_filters_by_q(client):
    keep = _note(client, "Findable widget", "a very particular gizmo-marker-83")
    other = _note(client, "Unrelated", "nothing to do with it")

    r = client.get("/ui/notes/wall?q=gizmo-marker-83", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert keep["title"] in r.text
    assert other["title"] not in r.text

    client.delete(f"/api/v1/notes/{keep['id']}")
    client.delete(f"/api/v1/notes/{other['id']}")


def test_wall_partial_pushes_the_canonical_url(client):
    """The response carries HX-Push-Url pointing at the shareable /notes?q=...
    address, not the lightweight partial route the request itself hit --
    that's what keeps a reload of the address bar and a live-typed swap
    showing the same thing."""
    note = _note(client, "Pushable", "push-url-marker-1")
    r = client.get("/ui/notes/wall?q=push-url-marker-1", headers={"HX-Request": "true"})
    assert r.headers.get("HX-Push-Url") == "/notes?q=push-url-marker-1"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_wall_partial_composes_tag_and_query(client):
    tagged_match = _note(client, "Tagged match", "compose-marker-9", tags=["composetag"])
    tagged_other = _note(client, "Tagged other", "nothing here", tags=["composetag"])
    untagged_match = _note(client, "Untagged match", "compose-marker-9")

    r = client.get("/ui/notes/wall?tag=composetag&q=compose-marker-9",
                    headers={"HX-Request": "true"})
    assert tagged_match["title"] in r.text
    assert tagged_other["title"] not in r.text
    assert untagged_match["title"] not in r.text

    for n in (tagged_match, tagged_other, untagged_match):
        client.delete(f"/api/v1/notes/{n['id']}")


def test_wall_partial_query_excludes_hidden_tagged_notes(client):
    """Same pattern as test_phase63_hidden_tags.py's wall-partial coverage,
    but with a query in play -- the hidden-tag filter and the live search
    have to compose, not just each work alone."""
    visible = _note(client, "Visible match", "hideq-marker-5")
    hidden = _note(client, "Hidden match", "hideq-marker-5", tags=["hideqtag"])

    r = client.post(
        "/ui/settings/device",
        data={"hidden_sections": [], "hidden_note_tags": "hideqtag"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text

    try:
        r = client.get("/ui/notes/wall?q=hideq-marker-5", headers={"HX-Request": "true"})
        assert visible["title"] in r.text
        assert hidden["title"] not in r.text
    finally:
        client.post(
            "/ui/settings/device",
            data={"hidden_sections": [], "hidden_note_tags": ""},
            follow_redirects=False,
        )
        client.delete(f"/api/v1/notes/{visible['id']}")
        client.delete(f"/api/v1/notes/{hidden['id']}")


# -------------------------------------------------------------- the weather


def test_weather_hero_orders_humidity_after_conditions():
    """Humidity now rides inside .wx-hero-cond, right after the condition
    text -- not its own pill sitting between Rain and Wind, where it used to
    crowd Wind's arrow-plus-number on a narrow width."""
    cond_at = _WEATHER_HERO.index('class="wx-hero-cond"')
    humidity_at = _WEATHER_HERO.index("wx-hero-humidity")
    assert cond_at < humidity_at

    # And it is gone from the pill row entirely -- moved, not duplicated.
    pills_at = _WEATHER_HERO.index('class="wx-pills"')
    pills_block = _WEATHER_HERO[pills_at:]
    assert "Humidity</span>" not in pills_block
    assert "wx-pill-k\">Humidity" not in pills_block


def test_weather_hero_still_shows_wind_and_rain_pills():
    """The reorder should not have taken anything else down with it."""
    pills_at = _WEATHER_HERO.index('class="wx-pills"')
    pills_block = _WEATHER_HERO[pills_at:]
    assert "Rain</span>" in pills_block
    assert "Wind</span>" in pills_block
