"""Slice 10D: the notes wall's drag-to-reorder moves onto SortableJS, the
Linked panel grows a third "Mentioned, not linked" group, and a handful of
wall polish items from the review pass (release v1.37.0).

Three pieces:

* The wall's own drag ("My order") now runs on SortableJS -- the same
  library, and the same `delay: 120, delayOnTouchOnly: true` shape, the
  Kanban board's own cards use (projects.js) -- replacing a hand-rolled
  native-HTML5 drag that never fired a `dragstart` from a synthetic
  mouse-driven gesture under Windows WebKit at all. The masonry layout
  (shortest-column placement, notes.js) is untouched: it only ever
  positions tiles absolutely and never reorders `.note-grid`'s own DOM
  children, so Sortable (which only ever cares about DOM order) and masonry
  (which only ever cares about visual position) don't fight. What only a
  real browser can prove -- an actual mouse-driven drag moving a tile, the
  order surviving a reload -- lives in tools/webkit/check_reorder.mjs;
  test_phase88_reorder.py's own real-browser test now runs unconditionally
  on Windows too (no more win32 skip).
* app/services/links.py::unlinked_mentions() -- notes, items and posts whose
  body mentions a note's own title (whole word, case-insensitive) but carry
  no link to it yet -- surfaced in partials/linked_panel.html as a third
  group, "Mentioned, not linked", each row with its own "Link" button
  (POST /ui/links, explicit).
* A few wall polish items: the tile's hover lift (matching .project-card),
  the #id chip and the three corner actions revealing only on hover/focus
  (always visible on a phone, where hover doesn't exist), the wall's
  ~14-line clamp with a fade once a tile is actually clipped
  (matching the post feed's own "Show more" treatment), and the column/order
  pickers reading as one segmented control rather than two loose chip rows.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import Link, Note
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc

_ROOT = Path(__file__).resolve().parent.parent

# notes.js is treated as binary by grep (house rules) -- read as text here
# the same way, decoding by hand rather than Path.read_text's own encoding
# guess.
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_bytes().decode("utf-8", "replace")
_NOTE_TILE_HTML = (_ROOT / "app" / "templates" / "partials" / "note_tile.html").read_text(encoding="utf-8")
_LINKED_PANEL_HTML = (_ROOT / "app" / "templates" / "partials" / "linked_panel.html").read_text(encoding="utf-8")
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_SECTION_NOTES_HTML = (_ROOT / "app" / "templates" / "section_notes.html").read_text(encoding="utf-8")


# =========================================================== Sortable wiring


def test_notes_js_wires_a_sortable_instance_on_the_note_grid():
    assert "new window.Sortable(grid" in _NOTES_JS


def test_notes_js_scopes_sortables_draggable_option_to_custom_order_tiles():
    """Sortable's own `draggable` option, not a separate "is this custom
    order" check duplicated in JS -- the exact selector note_tile.html
    already gates the HTML attribute on."""
    assert 'draggable: \'.note-tile[draggable="true"]\'' in _NOTES_JS


def test_notes_js_refuses_to_construct_sortable_with_no_draggable_tiles():
    assert 'grid.querySelector(\'.note-tile[draggable="true"]\')' in _NOTES_JS


def test_notes_js_no_longer_carries_the_native_dnd_machinery():
    assert "noteJustDragged" not in _NOTES_JS
    assert "lifedash-note-reorder" not in _NOTES_JS
    assert "MOVE_TYPE" not in _NOTES_JS


def test_notes_js_disables_sortables_own_live_reorder():
    """Masonry positions tiles absolutely, so Sortable's normal DOM-sibling
    proximity heuristic has nothing sensible to compare -- confirmed live,
    this is what made a real drop land the wrong side of the target tile
    (aNowBeforeCAfterDrag). The instance exists only to turn a real drag
    gesture into a pointer position at drop; see dropTarget()."""
    idx = _NOTES_JS.index("new window.Sortable(grid")
    snippet = _NOTES_JS[idx: idx + 200]
    assert "sort: false" in snippet


def test_notes_js_computes_the_drop_target_from_the_pointer_not_dom_siblings():
    assert "function dropTarget(" in _NOTES_JS
    assert "elementFromPoint" in _NOTES_JS


def test_notes_js_enforces_the_pinned_boundary_on_drop():
    idx = _NOTES_JS.index("onEnd: function")
    snippet = _NOTES_JS[idx: idx + 900]
    assert "is-pinned" in snippet


def test_section_notes_loads_sortable_before_notes_js():
    idx_sortable = _SECTION_NOTES_HTML.index("vendor/sortable.min.js")
    idx_notes = _SECTION_NOTES_HTML.index('src="/static/notes.js')
    assert idx_sortable < idx_notes


def test_notes_page_loads_the_sortable_vendor_script(client):
    html = client.get("/notes").text
    assert "/static/vendor/sortable.min.js" in html


def test_reorder_route_and_pinned_clamp_still_work_under_the_new_drag(client, session):
    """The route layer (POST /ui/notes/reorder) and the pinned-block clamp in
    reorder_note() are untouched by this slice -- only the client-side drag
    library changed. A quick end-to-end smoke test here, on top of
    test_phase88_reorder.py's own full coverage."""
    tag = "wall141reorder"
    a = notes_svc.create_note(session, body="a", tags=[tag])
    b = notes_svc.create_note(session, body="b", tags=[tag])
    session.commit()
    assert notes_svc.reorder_note(session, a.id, b.id) is True
    session.commit()
    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [a.id, b.id]
    for n in (a, b):
        session.delete(n)
    session.commit()


# ================================================================ wall polish


def test_note_tile_hover_lifts_and_tints_like_a_project_card():
    idx = _APP_CSS.index(".note-tile:hover {")
    snippet = _APP_CSS[idx: idx + 200]
    assert "translateY(-1px)" in snippet
    assert "accent" in snippet


def test_note_id_hidden_on_the_wall_until_hover_or_focus():
    assert "opacity: var(--note-id-opacity, 0); transition: opacity 0.12s ease" in _APP_CSS
    assert ".note-tile:hover .note-tile-foot .note-id" in _APP_CSS


def test_note_tile_actions_and_id_stay_visible_on_a_phone():
    """The same narrow-viewport rule that already forces the corner actions
    visible (opacity: 1, no hover on a touchscreen) sets the custom property
    the #id chip's own opacity reads, so it comes up fully visible there too
    without a second rule naming ".note-id" for a test elsewhere to collide
    with (see the CSS comment right above --note-id-opacity)."""
    idx = _APP_CSS.index(".note-tile-actions { opacity: 1; }\n  ")
    snippet = _APP_CSS[idx: idx + 500]
    assert "--note-id-opacity: 0.65;" in snippet
    assert idx != -1


def test_note_tile_body_clamps_to_about_fourteen_lines():
    assert "max-height: 281px" in _APP_CSS


def test_note_tile_has_no_open_link_the_tile_itself_is_the_click_target():
    """The owner, 2026-09-07: a clipped note grew an "Open" link under its fade and
    a short one did not, which read as inconsistent -- and the whole tile
    already opens on click. The fade is the only "there is more" cue."""
    assert "data-note-tile-more" not in _NOTE_TILE_HTML
    assert "note-tile-more" not in _NOTE_TILE_HTML
    assert "note-tile-more" not in _NOTES_JS
    assert ".note-tile-more" not in _APP_CSS


def test_column_and_order_pickers_share_the_segmented_control_gap():
    """Both read as one segmented control -- same 4px gap the board's own
    .project-tabs uses -- rather than two differently-spaced chip rows."""
    idx_col = _APP_CSS.index(".note-colpicker {")
    idx_order = _APP_CSS.index(".note-orderpicker {")
    assert "gap: 4px;" in _APP_CSS[idx_col: idx_col + 100]
    assert "gap: 4px;" in _APP_CSS[idx_order: idx_order + 100]


# =============================================================== link tests
#
# Session-scoped `client` boots the app (and its tables) once, then the real
# work happens through `session` directly -- same shape test_phase119_links.py
# already uses for this same service module.


@pytest.fixture(autouse=True)
def _tables_exist(client):
    return client


@pytest.fixture(autouse=True)
def _clean_links_and_notes(session):
    def _reset():
        session.execute(delete(Link))
        session.commit()
        for n in session.query(Note).all():
            if any(str(t).startswith("wall141") for t in (n.tags or [])):
                session.delete(n)
        session.commit()
    _reset()
    yield
    _reset()


def test_unlinked_mentions_finds_a_note_mentioning_this_title(session):
    tag = "wall141a"
    target = notes_svc.create_note(session, body="anchor", title="Budget Plan", tags=[tag])
    mentioner = notes_svc.create_note(session, body="See the Budget Plan for details", tags=[tag])
    session.commit()

    rows = links_svc.unlinked_mentions(session, "note", target.id)
    assert {r["id"] for r in rows} == {mentioner.id}
    assert rows[0]["kind"] == "note"


def test_unlinked_mentions_is_case_insensitive(session):
    tag = "wall141b"
    target = notes_svc.create_note(session, body="anchor", title="Budget Plan", tags=[tag])
    mentioner = notes_svc.create_note(session, body="the budget plan is due friday", tags=[tag])
    session.commit()

    rows = links_svc.unlinked_mentions(session, "note", target.id)
    assert {r["id"] for r in rows} == {mentioner.id}


def test_unlinked_mentions_requires_a_whole_word_match(session):
    """"Plan" inside "Planning" is a different word -- LIKE alone would
    count it, the Python regex pass must not."""
    tag = "wall141c"
    target = notes_svc.create_note(session, body="anchor", title="Plan", tags=[tag])
    notes_svc.create_note(session, body="Planning ahead for the trip", tags=[tag])
    session.commit()

    assert links_svc.unlinked_mentions(session, "note", target.id) == []


def test_unlinked_mentions_excludes_a_title_under_the_minimum_length(session):
    tag = "wall141d"
    target = notes_svc.create_note(session, body="anchor", title="Go", tags=[tag])
    notes_svc.create_note(session, body="Let's Go right now", tags=[tag])
    session.commit()

    assert links_svc.unlinked_mentions(session, "note", target.id) == []


def test_unlinked_mentions_excludes_a_target_already_linked(session):
    tag = "wall141e"
    target = notes_svc.create_note(session, body="anchor", title="Budget Plan", tags=[tag])
    mentioner = notes_svc.create_note(session, body="Budget Plan is done", tags=[tag])
    session.commit()
    assert links_svc.link(session, ("note", mentioner.id), ("note", target.id), implicit=False) is not None
    session.commit()

    assert links_svc.unlinked_mentions(session, "note", target.id) == []


def test_unlinked_mentions_respects_hidden_tags(session):
    tag = "wall141f"
    target = notes_svc.create_note(session, body="anchor", title="Budget Plan", tags=[tag])
    notes_svc.create_note(session, body="Budget Plan is due", tags=[tag, "secret141"])
    session.commit()

    rows = links_svc.unlinked_mentions(session, "note", target.id, hidden_tags={"secret141"})
    assert rows == []


def test_unlinked_mentions_finds_a_mentioning_post(session):
    tag = "wall141g"
    target = notes_svc.create_note(session, body="anchor", title="Budget Plan Post", tags=[tag])
    post, _ = posts_svc.create_post(session, body="Budget Plan Post needs review", source="test")
    session.commit()

    rows = links_svc.unlinked_mentions(session, "note", target.id)
    assert any(r["kind"] == "post" and r["id"] == post.id for r in rows)

    session.delete(post)
    session.commit()


def test_unlinked_mentions_is_capped(session):
    tag = "wall141h"
    target = notes_svc.create_note(session, body="anchor", title="Budget Plan Cap", tags=[tag])
    made = []
    for i in range(links_svc.MENTION_CANDIDATE_CAP + 5):
        made.append(notes_svc.create_note(session, body=f"Budget Plan Cap mention {i}", tags=[tag]))
    session.commit()

    rows = links_svc.unlinked_mentions(session, "note", target.id)
    assert len(rows) <= links_svc.MENTION_CANDIDATE_CAP

    for n in made:
        session.delete(n)
    session.commit()


def test_unlinked_mentions_is_a_noop_for_a_kind_with_no_title(session):
    tag = "wall141i"
    post, _ = posts_svc.create_post(session, body="a post", source="test")
    session.commit()
    assert links_svc.unlinked_mentions(session, "post", post.id) == []
    session.delete(post)
    session.commit()


# ================================================================ panel markup


def test_linked_panel_has_the_mentioned_not_linked_group_markup():
    assert "Mentioned, not linked" in _LINKED_PANEL_HTML
    assert "linked-panel-mentions" in _LINKED_PANEL_HTML
    assert "linked-panel-link-btn" in _LINKED_PANEL_HTML
    assert 'hx-post="/ui/links"' in _LINKED_PANEL_HTML


def test_ui_link_panel_route_renders_the_mentions_group(client, session):
    tag = "wall141route"
    target = notes_svc.create_note(session, body="", title="Budget Plan Route", tags=[tag])
    mentioner = notes_svc.create_note(
        session, body="Budget Plan Route is due", title="Reminder note", tags=[tag],
    )
    session.commit()

    r = client.get(f"/ui/links/note/{target.id}")
    assert r.status_code == 200
    assert "Mentioned, not linked" in r.text
    assert "Reminder note" in r.text
    assert f'"dst_id": {mentioner.id}' in r.text

    session.delete(target)
    session.delete(mentioner)
    session.commit()


def test_ui_link_panel_route_omits_the_group_with_no_mentions(client, session):
    tag = "wall141route2"
    target = notes_svc.create_note(session, body="lonely note", title="Nothing Mentions Me", tags=[tag])
    session.commit()

    r = client.get(f"/ui/links/note/{target.id}")
    assert r.status_code == 200
    assert "Mentioned, not linked" not in r.text

    session.delete(target)
    session.commit()
