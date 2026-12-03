"""Drag-and-drop reordering of the notes wall, and the "Date" / "My order"
sort toggle next to it.

The owner's own request, verbatim:

    "Add drag and drop to reorder the notes (pinned ignored except against
    other pinned). add the option to sort by date or preference."

Three pieces, each covered below:

* migration v23 -- Note.sort_position, additive and nullable, backfilled in
  the same migration so "My order" opens as a copy of the wall a person was
  already looking at, not a shuffle (services/notes.py::_v23-adjacent code is
  actually in app/migrations/versions.py; see that module for the exact
  backfill query).
* services/notes.py -- list_notes()'s new `order` parameter, create_note()
  always landing a fresh note on top of its own pinned/unpinned block, and
  reorder_note()'s pinned-block clamp and gap-based integer positioning
  scheme (REORDER_GAP).
* the route layer (routers/ui.py) -- NOTE_ORDER_COOKIE / _resolve_note_order
  (explicit ?order= beats the cookie beats "date"), and POST
  /ui/notes/reorder.

What only a real browser can prove -- a genuine mouse-driven HTML5 drag
actually moving a tile, the new order surviving a reload, and a pinned tile
genuinely refusing to cross the boundary via the browser's own no-drop UI --
lives in tools/webkit/check_reorder.mjs, modeled on check_files_ui.mjs's own
mouseDrag helper.
"""

from __future__ import annotations

import shutil
import subprocess
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.migrations.versions import SCHEMA_VERSION, run_migrations
from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_reorder.mjs"
_NOTES_BODY_HTML = (
    _ROOT / "app" / "templates" / "partials" / "notes_body.html"
).read_text(encoding="utf-8")
_NOTE_TILE_HTML = (
    _ROOT / "app" / "templates" / "partials" / "note_tile.html"
).read_text(encoding="utf-8")


# =============================================================== migration


V22_NOTE_SCHEMA = """
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE note (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    pinned BOOLEAN, color VARCHAR(16), archived BOOLEAN, archived_at DATETIME,
    source VARCHAR(32), is_template BOOLEAN, remind_at DATETIME, remind_sent_at DATETIME,
    created_at DATETIME, updated_at DATETIME
);
"""


@pytest.fixture
def v22_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v22.db'}")
    with engine.begin() as conn:
        for statement in V22_NOTE_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        # Three plain notes, oldest first, plus one pinned one -- enough to
        # tell "pinned first" and "created_at DESC" apart in the backfill.
        rows = [
            ("Oldest", 0, "2026-01-01 00:00:00"),
            ("Middle", 0, "2026-01-02 00:00:00"),
            ("Newest unpinned", 0, "2026-01-03 00:00:00"),
            ("Pinned but older", 1, "2026-01-01 12:00:00"),
        ]
        for title, pinned, created in rows:
            conn.execute(
                text(
                    "INSERT INTO note (title, body, tags, pinned, archived, source, "
                    "is_template, created_at, updated_at) VALUES "
                    "(:title, 'x', '[]', :pinned, 0, 'ui', 0, :created, :created)"
                ),
                {"title": title, "pinned": pinned, "created": created},
            )
        # An archived note and a template: both excluded from the backfill.
        conn.execute(text(
            "INSERT INTO note (title, body, tags, pinned, archived, source, is_template, "
            "created_at, updated_at) VALUES "
            "('Archived', 'x', '[]', 0, 1, 'ui', 0, '2026-01-04 00:00:00', '2026-01-04 00:00:00')"
        ))
        conn.execute(text(
            "INSERT INTO note (title, body, tags, pinned, archived, source, is_template, "
            "created_at, updated_at) VALUES "
            "('A template', 'x', '[]', 0, 0, 'ui', 1, '2026-01-05 00:00:00', '2026-01-05 00:00:00')"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            "VALUES ('schema_version', '22', CURRENT_TIMESTAMP)"
        ))
    return engine


def _note_columns(engine):
    with engine.begin() as conn:
        return {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}


def test_v23_adds_sort_position(v22_db):
    assert run_migrations(v22_db) == SCHEMA_VERSION
    assert "sort_position" in _note_columns(v22_db)


def test_v23_is_idempotent(v22_db):
    run_migrations(v22_db)
    run_migrations(v22_db)  # must not raise (duplicate ALTER TABLE ADD COLUMN)
    assert "sort_position" in _note_columns(v22_db)


def test_v23_backfill_mirrors_todays_wall_order(v22_db):
    """Pinned first, then created_at DESC, id DESC -- list_notes()'s own
    default ORDER BY -- with ascending positions, so ORDER BY sort_position
    reproduces exactly the sequence the wall was already showing."""
    run_migrations(v22_db)
    with v22_db.begin() as conn:
        rows = conn.execute(text(
            "SELECT title, pinned, sort_position FROM note "
            "WHERE archived = 0 AND is_template = 0 "
            "ORDER BY sort_position ASC"
        )).all()
    titles = [r[0] for r in rows]
    assert titles == ["Pinned but older", "Newest unpinned", "Middle", "Oldest"]
    # Ascending, evenly spaced -- REORDER_GAP apart.
    positions = [r[2] for r in rows]
    assert positions == sorted(positions)
    gaps = {positions[i + 1] - positions[i] for i in range(len(positions) - 1)}
    assert gaps == {notes_svc.REORDER_GAP}


def test_v23_leaves_archived_and_templates_unpositioned(v22_db):
    run_migrations(v22_db)
    with v22_db.begin() as conn:
        archived = conn.execute(
            text("SELECT sort_position FROM note WHERE title = 'Archived'")
        ).scalar_one()
        template = conn.execute(
            text("SELECT sort_position FROM note WHERE title = 'A template'")
        ).scalar_one()
    assert archived is None
    assert template is None


# =============================================================== list_notes


def _tagged(session, body, tag, **kw):
    return notes_svc.create_note(session, body=body, tags=[tag], **kw)


@pytest.fixture(autouse=True, scope="module")
def _sweep_reorder_fixtures():
    """The service tests above write real notes -- several of them PINNED --
    into the shared test DB and never deleted them, which polluted every file
    that ran after this one in the same process: the homepage's recent-notes
    card shows pinned-first, so four leftover pinned fixtures pushed any
    later test's freshly created note clean out of the top four
    (test_phase63's homepage check was the one that caught it, 2026-08-24).
    Every note this module makes carries a tag starting "reorder88", so the
    sweep is exact: hard-delete them all once the module is done."""
    yield
    from app.db import SessionLocal
    from app.models import Note
    s = SessionLocal()
    try:
        for n in s.query(Note).all():
            if any(str(t).startswith("reorder88") for t in (n.tags or [])):
                s.delete(n)
        s.commit()
    finally:
        s.close()


def test_custom_order_puts_pinned_block_first(client, session):
    tag = "reorder88a"
    n1 = _tagged(session, "one", tag)
    n2 = _tagged(session, "two", tag, pinned=True)
    n3 = _tagged(session, "three", tag)
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows][0] == n2.id
    assert {n.id for n in rows} == {n1.id, n2.id, n3.id}


def test_custom_order_is_ascending_sort_position_within_a_block(client, session):
    tag = "reorder88b"
    n1 = _tagged(session, "one", tag)
    n2 = _tagged(session, "two", tag)
    n3 = _tagged(session, "three", tag)
    session.commit()
    # Force a known, non-creation-order arrangement.
    n1.sort_position, n2.sort_position, n3.sort_position = 300, 100, 200
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [n2.id, n3.id, n1.id]


def test_custom_order_null_position_sinks_to_the_end_by_created_at_desc(client, session, monkeypatch):
    tag = "reorder88c"
    from datetime import UTC, datetime

    times = iter([
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 2, tzinfo=UTC),
        datetime(2026, 1, 3, tzinfo=UTC),
    ])
    monkeypatch.setattr(notes_svc, "utcnow", lambda: next(times))
    positioned = _tagged(session, "positioned", tag)
    null_old = _tagged(session, "null old", tag)
    null_new = _tagged(session, "null new", tag)
    session.commit()

    positioned.sort_position = 50
    null_old.sort_position = None
    null_new.sort_position = None
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [positioned.id, null_new.id, null_old.id]


def test_date_order_is_unchanged_by_the_new_parameter(client, session):
    """order defaults to "date", and behaves exactly as list_notes() always
    has -- no caller that never mentions `order` should see any difference."""
    tag = "reorder88d"
    n1 = _tagged(session, "one", tag)
    n2 = _tagged(session, "two", tag)
    session.commit()
    n1.sort_position, n2.sort_position = 1, 999999  # would flip custom order
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag)
    assert [n.id for n in rows] == [n2.id, n1.id]  # newest (n2) first, as ever


# ================================================================ create_note


def test_new_note_lands_on_top_of_its_own_unpinned_block(client, session):
    tag = "reorder88e"
    first = _tagged(session, "first", tag)
    session.commit()
    second = _tagged(session, "second", tag)
    session.commit()

    assert second.sort_position < first.sort_position
    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert rows[0].id == second.id


def test_new_pinned_note_lands_on_top_of_the_pinned_block_not_the_unpinned_one(client, session):
    tag = "reorder88f"
    unpinned = _tagged(session, "unpinned", tag)
    pinned_old = _tagged(session, "pinned old", tag, pinned=True)
    session.commit()
    pinned_new = _tagged(session, "pinned new", tag, pinned=True)
    session.commit()

    assert pinned_new.sort_position < pinned_old.sort_position
    # Landing on top of the PINNED block must not depend on the unpinned
    # note's own position at all.
    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [pinned_new.id, pinned_old.id, unpinned.id]


# ================================================================ reorder_note


def test_reorder_moves_a_note_before_another_in_the_same_block(client, session):
    tag = "reorder88g"
    a = _tagged(session, "a", tag)
    b = _tagged(session, "b", tag)
    c = _tagged(session, "c", tag)
    session.commit()
    # Creation order landed c, b, a (each new note on top). Move `a` before `c`.
    assert notes_svc.reorder_note(session, a.id, c.id) is True
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [a.id, c.id, b.id]


def test_reorder_to_end_when_before_id_is_none(client, session):
    tag = "reorder88h"
    a = _tagged(session, "a", tag)
    b = _tagged(session, "b", tag)
    session.commit()
    # Order is b, a. Send b to the end.
    assert notes_svc.reorder_note(session, b.id, None) is True
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [a.id, b.id]


def test_reorder_before_id_that_no_longer_exists_appends_instead_of_erroring(client, session):
    tag = "reorder88i"
    a = _tagged(session, "a", tag)
    b = _tagged(session, "b", tag)
    session.commit()
    ghost_id = b.id + 100000
    assert notes_svc.reorder_note(session, a.id, ghost_id) is True
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    # `a` fell back to "end of block" rather than raising.
    assert [n.id for n in rows] == [b.id, a.id]


def test_reorder_a_missing_note_is_a_no_op(client, session):
    assert notes_svc.reorder_note(session, 99999999, None) is False


def test_reorder_an_archived_note_is_a_no_op(client, session):
    tag = "reorder88j"
    a = _tagged(session, "a", tag)
    session.commit()
    notes_svc.archive_note(session, a.id)
    session.commit()
    assert notes_svc.reorder_note(session, a.id, None) is False


def test_reorder_a_template_is_a_no_op(client, session):
    tag = "reorder88k"
    a = _tagged(session, "a", tag)
    session.commit()
    notes_svc.set_template(session, a, True)
    session.commit()
    assert notes_svc.reorder_note(session, a.id, None) is False


def test_pinned_note_dropped_past_the_pinned_block_clamps_to_its_end(client, session):
    """`before_id` points at an UNPINNED note -- the pinned note being moved
    is clamped to the bottom of the pinned block instead of actually landing
    among the unpinned ones."""
    tag = "reorder88l"
    pinned_a = _tagged(session, "pinned a", tag, pinned=True)
    pinned_b = _tagged(session, "pinned b", tag, pinned=True)
    unpinned = _tagged(session, "unpinned", tag)
    session.commit()
    # Creation order: pinned block is [pinned_b, pinned_a] (each new on top).
    assert notes_svc.reorder_note(session, pinned_b.id, unpinned.id) is True
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    pinned_ids = [n.id for n in rows if n.pinned]
    assert pinned_ids == [pinned_a.id, pinned_b.id]  # b moved to the END of pinned
    assert rows[-1].id == unpinned.id  # unpinned block untouched and still last


def test_unpinned_note_dropped_above_the_pinned_block_clamps_to_its_start(client, session):
    """`before_id` points at a PINNED note -- the unpinned note being moved is
    clamped to the top of the unpinned block, not actually placed above any
    pinned note."""
    tag = "reorder88m"
    pinned = _tagged(session, "pinned", tag, pinned=True)
    unpinned_a = _tagged(session, "unpinned a", tag)
    unpinned_b = _tagged(session, "unpinned b", tag)
    session.commit()
    # Creation order for unpinned: [unpinned_b, unpinned_a].
    assert notes_svc.reorder_note(session, unpinned_a.id, pinned.id) is True
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert rows[0].id == pinned.id  # pinned block still, unconditionally, first
    unpinned_ids = [n.id for n in rows if not n.pinned]
    assert unpinned_ids == [unpinned_a.id, unpinned_b.id]  # a moved to the TOP of unpinned


def test_reorder_renumbers_the_block_when_the_gap_is_exhausted(client, session):
    """Drag a note into the same slot enough times and two neighbours end up
    1 apart with no integer between them; the next move into that same gap
    must still land in the right relative spot, via a renumber."""
    tag = "reorder88n"
    a = _tagged(session, "a", tag)
    b = _tagged(session, "b", tag)
    session.commit()
    a.sort_position, b.sort_position = 100, 101  # no room between them
    c = _tagged(session, "c", tag)
    session.commit()
    # Squeeze c between a and b -- must trigger a renumber, not collide.
    assert notes_svc.reorder_note(session, c.id, b.id) is True
    session.commit()

    rows = notes_svc.list_notes(session, tag=tag, order="custom")
    assert [n.id for n in rows] == [a.id, c.id, b.id]
    positions = [n.sort_position for n in rows]
    assert len(set(positions)) == 3  # every position now distinct


# ==================================================================== route


def test_order_cookie_resolution_explicit_beats_cookie_beats_default(client):
    # Default, no cookie: "Date" is active.
    default = client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    assert 'class="chip is-on" data-note-order="date"' in default.text
    assert 'class="chip" data-note-order="custom"' in default.text

    client.cookies.set("lifedash_note_order", "custom")
    try:
        # Cookie, no explicit param: "My order" is now active.
        via_cookie = client.get("/ui/notes/wall", headers={"HX-Request": "true"})
        assert 'class="chip is-on" data-note-order="custom"' in via_cookie.text

        # Explicit ?order=date wins over the "custom" cookie.
        explicit = client.get("/ui/notes/wall?order=date", headers={"HX-Request": "true"})
        assert 'class="chip is-on" data-note-order="date"' in explicit.text
    finally:
        client.cookies.delete("lifedash_note_order")


def test_reorder_route_persists_and_renders_in_custom_order(client):
    tag = "reorder88route"
    a = client.post("/api/v1/notes", json={"body": "a", "tags": [tag]}).json()
    b = client.post("/api/v1/notes", json={"body": "b", "tags": [tag]}).json()

    r = client.post(
        "/ui/notes/reorder",
        data={"note_id": a["id"], "before_id": b["id"], "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200

    check = client.get(
        f"/ui/notes/wall?order=custom&tag={tag}", headers={"HX-Request": "true"},
    )
    ia = check.text.index(f"note-{a['id']}")
    ib = check.text.index(f"note-{b['id']}")
    assert ia < ib

    client.delete(f"/api/v1/notes/{a['id']}")
    client.delete(f"/api/v1/notes/{b['id']}")


def test_reorder_route_with_garbage_before_id_does_not_4xx(client):
    a = client.post("/api/v1/notes", json={"body": "solo reorder"}).json()
    r = client.post(
        "/ui/notes/reorder",
        data={"note_id": a["id"], "before_id": "not-a-number", "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code < 400
    client.delete(f"/api/v1/notes/{a['id']}")


def test_reorder_route_with_missing_note_id_does_not_4xx(client):
    r = client.post(
        "/ui/notes/reorder",
        data={"note_id": 999999999, "before_id": "", "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code < 400


# =================================================================== markup


def test_wall_has_the_order_toggle_chips():
    assert 'data-note-order="date"' in _NOTES_BODY_HTML
    assert 'data-note-order="custom"' in _NOTES_BODY_HTML
    assert "note-orderpicker" in _NOTES_BODY_HTML


def test_order_toggle_hidden_in_the_archive_view():
    idx = _NOTES_BODY_HTML.index("note-orderpicker")
    # The order toggle now shares one row with the tag rail (.note-tagline,
    # owner request 2026-08-24), and the archived_view gate sits on that
    # whole row -- so the gate is further above the picker than the old
    # 400-char window reached, with the entire tag rail in between. Assert
    # the structural truth instead: the nearest tagline opening above the
    # picker is immediately preceded by the gate.
    row_open = _NOTES_BODY_HTML.rindex('<div class="note-tagline">', 0, idx)
    before_row = _NOTES_BODY_HTML[:row_open]
    # slice 12B added a second special view (the owner's own Archive, `shelf_view`
    # -- separate from Trash's `archived_view`) that this row is just as
    # wall-only in front of.
    assert before_row.rstrip().endswith("{% if not archived_view and not shelf_view %}")


def test_tile_is_draggable_only_in_custom_order_and_never_in_the_archive():
    assert (
        "{% if order == 'custom' and not archived_view and not shelf_view %}"
        'draggable="true"{% endif %}'
    ) in _NOTE_TILE_HTML


# --------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_reorder_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    """Slice 10D moved the wall's own "My order" drag onto SortableJS (same
    library, same `delay: 120, delayOnTouchOnly: true` shape as the Kanban
    board's cards, projects.js) specifically to close the gap this test used
    to carry a win32 skip for: the hand-rolled native-HTML5 drag it replaced
    never produced a `dragstart` from a synthetic mouse-driven gesture under
    Windows WebKit at all (a real engine limitation -- see
    tools/webkit/README.md's "Known platform skip" -- not a bug in this
    app's own JS), even though the identical gesture worked in the
    Linux/Docker image this suite otherwise runs in and gates on.
    check_board_drag.mjs already proved Sortable's own drag (which falls
    back to its own mouse-tracked emulation once `delay` is set, rather than
    depending on the browser's native dragstart) passes on this same host,
    and check_reorder.mjs now runs the identical `page.mouse` sequence --
    this assertion is the confirmation that holds for the wall too, with no
    platform skip left to carry.
    """
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["customOrderTilesAreDraggable"] is True
    assert report["dragChangedDomOrder"] is True
    assert report["aNowBeforeCAfterDrag"] is True
    assert report["orderSurvivedReload"] is True
    # Phase 95: the "Updated" chip, and its click-again-for-the-other-end
    # toggle (see check_reorder.mjs's own comment for why the same chip
    # element, not its data-note-order attribute, is what gets clicked twice).
    assert report["updatedSortPutsRecentlyTouchedFirst"] is True
    assert report["updatedSortTogglesDirection"] is True
    assert report["updatedSortPersistsViaCookie"] is True
    assert report["pinnedTileStayedInPinnedBlock"] is True
    assert report["dateOrderHasNoDraggableTiles"] is True
