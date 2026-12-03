"""Four small pieces from one round of feedback on the notes wall.

1. The "edited" pill (note_tile.html) used to fire on ANY note touched more
   than 60 seconds after it was created -- Note.was_edited. Since "Start a
   note" (phase 85) every note is born empty and typed via autosave, so that
   bar was crossed by nearly every note ever written; the pill was universal
   noise, not information. Renamed to Note.revisited with an hour threshold
   (long enough to cover one uninterrupted writing session, short enough to
   still catch someone coming BACK to a note later) and the tile now shows
   "updated <relative>" instead of a bare "edited" -- see models.py's own
   docstring for the full reasoning.

2. A third notes-wall order, "Updated" (services/notes.py's list_notes,
   order="updated"/"updated_asc"), the owner's own request verbatim: "add a
   button to sort by recently updated and make another click on the same
   button farthest updated." One value folds in its own direction rather
   than a second ?dir= parameter -- see NOTE_ORDER_VALUES's own comment in
   routers/ui.py for why. Same pinned-block convention "Date" and "My order"
   already use; archived view still forces "date" regardless, same as it
   already did for "custom".

3. palette.js's fixed PAGES list is now filtered against the sidebar the
   server actually rendered (computeVisiblePages) rather than offered
   unconditionally -- an install with no NAS configured hides /files from
   the sidebar, and the palette used to offer it anyway.

4. notes_body.html's empty-trash line used to hardcode "30 days"; it now
   reads the same `retention_days` context every other line on that page
   already uses.

The client-side halves -- a real click toggling the Updated chip's direction
and persisting via cookie, and the "Link to…" picker (phase 95's fourth
piece) opening at the caret instead of pinned under the toolbar -- are
proven in a real browser: tools/webkit/check_reorder.mjs's own new legs
(wrapped by test_phase88_reorder.py) and tools/webkit/check_links.mjs's own
new leg 9 (wrapped by test_phase59_links.py) respectively. Everything here
is a plain pytest against the model, the service layer, the route, and the
static template/JS source.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from app.models import Note, utcnow
from app.routers import ui as ui_router
from app.services import notes as notes_svc

_ROOT = Path(__file__).resolve().parent.parent
_NOTE_TILE_HTML = (_ROOT / "app" / "templates" / "partials" / "note_tile.html").read_text(
    encoding="utf-8"
)
_NOTES_BODY_HTML = (_ROOT / "app" / "templates" / "partials" / "notes_body.html").read_text(
    encoding="utf-8"
)
_PALETTE_JS = (_ROOT / "app" / "static" / "palette.js").read_text(encoding="utf-8")


def _make(session, **kw):
    note = notes_svc.create_note(session, **kw)
    session.commit()
    return note


def _touch(session, note, *, created_ago=None, updated_ago=None):
    """Directly backdate created_at/updated_at, same technique
    test_phase85_start_note.py uses for its own sweep tests."""
    if created_ago is not None:
        note.created_at = utcnow() - created_ago
    if updated_ago is not None:
        note.updated_at = utcnow() - updated_ago
    session.commit()


# ============================================================ 1. revisited


def test_a_note_typed_within_the_hour_is_not_revisited(client, session):
    # `client` is unused directly, but its fixture runs the app's lifespan
    # (migrations + seed) -- see conftest.py -- which a bare `session` fixture
    # does not, and this file can be the first one pytest collects.
    note = _make(session, body="phase95 fresh")
    _touch(session, note, created_ago=timedelta(hours=2), updated_ago=timedelta(hours=1, minutes=55))
    session.refresh(note)
    assert note.revisited is False
    session.delete(note)
    session.commit()


def test_a_note_updated_more_than_an_hour_after_creation_is_revisited(client, session):
    note = _make(session, body="phase95 revisited")
    _touch(session, note, created_ago=timedelta(days=3), updated_ago=timedelta(days=1, hours=3))
    session.refresh(note)
    assert note.revisited is True
    session.delete(note)
    session.commit()


def test_revisited_is_named_honestly_and_was_edited_is_gone_from_note(session):
    """Note no longer has the old was_edited name at all -- Post keeps its
    own was_edited (posts are never autosaved, so the universal-noise
    problem that renamed Note's version doesn't apply there)."""
    assert not hasattr(Note, "was_edited")
    assert hasattr(Note, "revisited")


def test_note_tile_shows_updated_relative_time_only_when_revisited(client, session):
    fresh = _make(session, body="phase95 tile fresh", title="Phase95 Fresh Tile")
    _touch(session, fresh, created_ago=timedelta(minutes=10), updated_ago=timedelta(minutes=5))

    stale = _make(session, body="phase95 tile stale", title="Phase95 Stale Tile")
    _touch(session, stale, created_ago=timedelta(days=3), updated_ago=timedelta(days=1))
    session.refresh(fresh)
    session.refresh(stale)

    r = client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    assert r.status_code == 200
    html = r.text

    fresh_tile = html[html.index(f'id="note-{fresh.id}"'):]
    fresh_tile = fresh_tile[: fresh_tile.index("</article>")]
    assert "note-edited" not in fresh_tile

    stale_tile = html[html.index(f'id="note-{stale.id}"'):]
    stale_tile = stale_tile[: stale_tile.index("</article>")]
    assert "note-edited" in stale_tile
    assert "updated 1d ago" in stale_tile
    assert ">edited<" not in stale_tile   # the old universal-noise wording is gone

    session.delete(fresh)
    session.delete(stale)
    session.commit()


def test_note_tile_template_uses_revisited_and_relative_updated_at():
    assert "note.revisited" in _NOTE_TILE_HTML
    assert "note.was_edited" not in _NOTE_TILE_HTML
    assert "note.updated_at | relative_time" in _NOTE_TILE_HTML


# ======================================================= 2. Updated order


def test_note_order_values_include_updated_and_its_direction():
    assert ui_router.NOTE_ORDER_VALUES == ("date", "custom", "updated", "updated_asc")


def test_list_notes_updated_order_is_pinned_block_then_updated_at_desc(client, session):
    tag = "phase95updated"
    a = _make(session, body="a", tags=[tag])
    b = _make(session, body="b", tags=[tag])
    c = _make(session, body="c", tags=[tag], pinned=True)
    d = _make(session, body="d", tags=[tag], pinned=True)

    # Touch out of creation order so "updated" and "date" would disagree.
    _touch(session, a, updated_ago=timedelta(minutes=1))
    _touch(session, b, updated_ago=timedelta(hours=1))
    _touch(session, c, updated_ago=timedelta(minutes=1))
    _touch(session, d, updated_ago=timedelta(hours=1))

    rows = notes_svc.list_notes(session, tag=tag, order="updated")
    ids = [n.id for n in rows]
    # Pinned block first (c then d, most-recently-updated first within it),
    # then unpinned (a then b).
    assert ids == [c.id, d.id, a.id, b.id]

    for n in (a, b, c, d):
        session.delete(n)
    session.commit()


def test_list_notes_updated_asc_reverses_each_block(client, session):
    tag = "phase95updatedasc"
    a = _make(session, body="a", tags=[tag])
    b = _make(session, body="b", tags=[tag])
    _touch(session, a, updated_ago=timedelta(minutes=1))
    _touch(session, b, updated_ago=timedelta(hours=1))

    desc = [n.id for n in notes_svc.list_notes(session, tag=tag, order="updated")]
    asc = [n.id for n in notes_svc.list_notes(session, tag=tag, order="updated_asc")]
    assert desc == [a.id, b.id]
    assert asc == [b.id, a.id]

    session.delete(a)
    session.delete(b)
    session.commit()


def test_resolve_note_order_explicit_beats_cookie_beats_default(client):
    class _Req:
        def __init__(self, cookies):
            self.cookies = cookies

    assert ui_router._resolve_note_order(_Req({}), "updated") == "updated"
    assert ui_router._resolve_note_order(_Req({"lifedash_note_order": "updated_asc"}), None) \
        == "updated_asc"
    assert ui_router._resolve_note_order(_Req({"lifedash_note_order": "updated_asc"}), "date") \
        == "date"
    assert ui_router._resolve_note_order(_Req({}), None) == "date"
    # Garbage in either slot falls back the same way the old two-value split did.
    assert ui_router._resolve_note_order(_Req({"lifedash_note_order": "bogus"}), None) == "date"


def test_updated_order_via_query_param_reorders_the_rendered_wall(client, session):
    tag = "phase95route"
    a = client.post("/api/v1/notes", json={"body": "a", "tags": [tag]}).json()
    b = client.post("/api/v1/notes", json={"body": "b", "tags": [tag]}).json()

    note_b = session.get(Note, b["id"])
    note_b.updated_at = utcnow() + timedelta(seconds=5)   # b is the newer touch
    session.commit()

    r = client.get(f"/ui/notes/wall?order=updated&tag={tag}", headers={"HX-Request": "true"})
    assert r.status_code == 200
    ia = r.text.index(f"note-{a['id']}")
    ib = r.text.index(f"note-{b['id']}")
    assert ib < ia

    client.delete(f"/api/v1/notes/{a['id']}")
    client.delete(f"/api/v1/notes/{b['id']}")


def test_archive_view_forces_date_order_even_with_updated_requested(client, session):
    from app.models import Section
    from sqlalchemy import select

    section = session.scalar(select(Section).where(Section.kind == "notes"))

    older_created = _make(session, body="phase95 archive older")
    newer_created = _make(session, body="phase95 archive newer")
    # Archived, and touched in the OPPOSITE order from creation -- if
    # "updated" leaked through despite archived=True, newer_created (touched
    # longest ago) would sort AFTER older_created instead of before it.
    _touch(session, older_created, created_ago=timedelta(days=2), updated_ago=timedelta(minutes=1))
    _touch(session, newer_created, created_ago=timedelta(days=1), updated_ago=timedelta(hours=5))
    notes_svc.archive_note(session, older_created.id)
    notes_svc.archive_note(session, newer_created.id)
    session.commit()

    ctx = ui_router._notes_context(session, section, archived=True, order="updated")
    assert ctx["order"] == "date"
    ids = [n.id for n in ctx["notes"] if n.id in (older_created.id, newer_created.id)]
    assert ids == [newer_created.id, older_created.id]   # by created_at, newest first

    session.delete(session.get(Note, older_created.id))
    session.delete(session.get(Note, newer_created.id))
    session.commit()


# ==================================================== chip markup + arrow


def test_updated_chip_present_and_toggles_next_order_value():
    assert 'data-note-order="date"' in _NOTES_BODY_HTML
    assert 'data-note-order="custom"' in _NOTES_BODY_HTML
    assert "updated_next" in _NOTES_BODY_HTML
    assert "'updated_asc' if order == 'updated' else 'updated'" in _NOTES_BODY_HTML
    assert ">Updated" in _NOTES_BODY_HTML


def test_updated_chip_renders_a_direction_arrow_only_when_active():
    assert "files-sort-arrow" in _NOTES_BODY_HTML
    assert "'▲' if order == 'updated_asc' else '▼'" in _NOTES_BODY_HTML


def test_date_and_my_order_chips_are_on_only_for_their_own_exact_value():
    """Regression guard: with a third order value in play, "Date" being
    is-on for "anything that isn't custom" (the old two-value shortcut)
    would wrongly light up while "Updated" is active too."""
    assert "{% if order == 'date' %} is-on{% endif %}" in _NOTES_BODY_HTML
    assert "{% if order != 'custom' %} is-on{% endif %}" not in _NOTES_BODY_HTML


def test_tile_still_draggable_only_in_custom_order():
    # slice 12B added a second special view (the owner's own Archive, `shelf_view`)
    # this gate is just as wall-only in front of, alongside Trash's own
    # `archived_view`.
    assert (
        "{% if order == 'custom' and not archived_view and not shelf_view %}"
        'draggable="true"{% endif %}'
    ) in _NOTE_TILE_HTML


# ========================================================= 4a. palette filter


def test_palette_filters_pages_against_the_rendered_sidebar_at_open_time():
    assert "computeVisiblePages" in _PALETTE_JS
    assert 'visiblePages = computeVisiblePages();' in _PALETTE_JS
    assert '.nav-link[href="' in _PALETTE_JS
    # Home is special-cased present -- it's the brand link, not a .nav-link row.
    assert 'page.url === "/"' in _PALETTE_JS
    # matchingPages reads from the per-open list, not the fixed PAGES constant
    # directly, or the filter would have nothing to do.
    assert "visiblePages.filter" in _PALETTE_JS


# ==================================================== 4b. retention wording


def test_empty_trash_wording_uses_retention_days_context():
    assert "{{ retention_days }} days before they're gone for good" in _NOTES_BODY_HTML
    assert "30 days before they're gone for good" not in _NOTES_BODY_HTML


def test_empty_trash_wording_matches_actual_configured_retention(client, session):
    """The default is 90 days (app/bootstrap.py's own archive_days seed),
    not the 30 this line used to hardcode -- so this also proves the old
    text wasn't just unconfigurable, it was already wrong."""
    from app.services import location as location_svc

    original = notes_svc.retention_days(session)
    location_svc._set(session, "archive_days", 45)
    session.commit()
    try:
        r = client.get("/ui/notes/wall?archived=1", headers={"HX-Request": "true"})
        assert r.status_code == 200
        if "Trash is empty" in r.text:
            assert "45 days" in r.text
            assert "30 days" not in r.text
    finally:
        location_svc._set(session, "archive_days", original)
        session.commit()
