"""Phase 200: Lists gets a Trash, same shape Notes already has.

the owner's own ask (2026-09-27): the settings popover's "Delete" no longer fires
a `window.confirm` -- it moves the board to a Trash (`ListBoard.trashed_at`,
migration v35), recoverable until purged after the same Settings -> Trash
retention notes' own attachments and NAS deletes use
(`notes_svc.retention_days`). `DELETE /api/v1/lists/{id}` stays a real, hard
delete -- the same precedent `DELETE /api/v1/notes/{id}` already sets (see
`notes_svc.delete_note`'s own docstring) -- so this module never touches
that route's behaviour, only proves it still IS the permanent one.

Covers: the service round trip (trash -> hidden everywhere live/archived
already were -> restore -> back), purge after retention, the API/MCP
`trashed` field, the UI's Delete no longer using `window.confirm`, the Trash
view rendering with Restore/Delete-forever, and the migration applying to an
existing (pre-v35) database.
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, inspect, text

from app.models import ListBoard, utcnow
from app.services import lists as lists_svc
from app.services import notes as notes_svc


@pytest.fixture(autouse=True)
def _clean_lists(client, session):
    # `client` first: its lifespan is what migrates the test DB, so a module
    # run on its own has no list tables until something opens it.
    def _wipe():
        session.execute(text("DELETE FROM list_item"))
        session.execute(text("DELETE FROM list_section"))
        session.execute(text("DELETE FROM list_board"))
        session.commit()

    _wipe()
    yield
    _wipe()


# --------------------------------------------------------------- service layer


def test_trash_board_clears_archived_and_is_never_both(session):
    board = lists_svc.create_board(session, name="phase200 both")
    lists_svc.archive_board(session, board)
    assert board.archived_at is not None

    lists_svc.trash_board(session, board)
    assert board.trashed_at is not None
    assert board.archived_at is None, "a board is never both archived and trashed"


def test_trash_board_hides_it_from_live_and_archived_views(session):
    board = lists_svc.create_board(session, name="phase200 hide")
    lists_svc.trash_board(session, board)

    live = lists_svc.list_boards(session)
    archived = lists_svc.list_boards(session, archived=True)
    assert board.id not in {b.id for b in live}
    assert board.id not in {b.id for b in archived}

    trashed = lists_svc.list_boards(session, trashed=True)
    assert board.id in {b.id for b in trashed}
    assert lists_svc.count_trashed(session) >= 1


def test_restore_from_trash_round_trips_back_to_live(session):
    board = lists_svc.create_board(session, name="phase200 round trip")
    lists_svc.trash_board(session, board)
    lists_svc.restore_from_trash(session, board)

    assert board.trashed_at is None
    live = lists_svc.list_boards(session)
    assert board.id in {b.id for b in live}


def test_delete_board_is_still_the_real_hard_delete(session):
    """trash_board() is the new soft path; delete_board() -- used by purge and
    by Trash's own "Delete forever" -- is untouched: still a real DELETE."""
    board = lists_svc.create_board(session, name="phase200 hard delete")
    board_id = board.id
    lists_svc.delete_board(session, board)
    assert session.get(ListBoard, board_id) is None


def test_purge_expired_trashed_boards_respects_retention(session):
    keep = lists_svc.create_board(session, name="phase200 keep")
    gone = lists_svc.create_board(session, name="phase200 gone")
    lists_svc.trash_board(session, keep)
    lists_svc.trash_board(session, gone)
    # Backdate one as if it were trashed well past the default retention.
    gone.trashed_at = utcnow() - timedelta(days=notes_svc.retention_days(session) + 1)
    session.flush()

    removed = lists_svc.purge_expired_trashed_boards(session)
    assert removed == 1
    assert session.get(ListBoard, gone.id) is None
    assert session.get(ListBoard, keep.id) is not None


def test_purge_expired_trashed_boards_uses_the_settings_retention(session):
    """`days=None` reads Settings -> Trash's own live value
    (notes_svc.retention_days), not a second, disconnected constant -- the
    same knob that already governs notes' attachments and the NAS trash."""
    from app.models import KVSetting

    session.merge(KVSetting(key="archive_days", value=1))
    session.commit()
    try:
        board = lists_svc.create_board(session, name="phase200 short retention")
        lists_svc.trash_board(session, board)
        board.trashed_at = utcnow() - timedelta(days=2)
        session.flush()

        assert lists_svc.purge_expired_trashed_boards(session) == 1
        assert session.get(ListBoard, board.id) is None
    finally:
        # Same "put the shared setting back" rule test_phase26's own
        # retention test follows -- this is a global kv_setting, not scoped
        # to this module.
        session.merge(KVSetting(key="archive_days", value=90))
        session.commit()


def test_housekeeping_tick_purges_trashed_boards(session):
    board = lists_svc.create_board(session, name="phase200 housekeeping")
    lists_svc.trash_board(session, board)
    board.trashed_at = utcnow() - timedelta(days=notes_svc.retention_days(session) + 1)
    session.flush()
    session.commit()

    notes_svc.housekeeping_tick(session)
    assert session.get(ListBoard, board.id) is None


# --------------------------------------------------------------------------- API


def test_api_patch_trashed_true_then_false_round_trips(client, session):
    from app.services import actors as actors_svc
    from app.services import api_keys as api_keys_svc

    actor = actors_svc.get_or_create(session, "phase200-agent", display_name="Phase200")
    _, key = api_keys_svc.create_key(session, name="phase200-key", actor=actor, scopes={"lists": "rw"})
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    h = {"Authorization": f"Bearer {key}"}

    r = client.post("/api/v1/lists", json={"name": "phase200 api board"}, headers=h)
    assert r.status_code == 201
    board_id = r.json()["id"]

    r = client.patch(f"/api/v1/lists/{board_id}", json={"trashed": True}, headers=h)
    assert r.status_code == 200
    assert r.json()["trashed_at"] is not None

    r = client.get("/api/v1/lists", headers=h)
    assert board_id not in {b["id"] for b in r.json()}

    r = client.get("/api/v1/lists?trashed=true", headers=h)
    assert board_id in {b["id"] for b in r.json()}

    r = client.patch(f"/api/v1/lists/{board_id}", json={"trashed": False}, headers=h)
    assert r.status_code == 200
    assert r.json()["trashed_at"] is None
    r = client.get("/api/v1/lists", headers=h)
    assert board_id in {b["id"] for b in r.json()}

    session.execute(text("DELETE FROM api_key WHERE name = 'phase200-key'"))
    session.execute(text("DELETE FROM actor WHERE handle = 'phase200-agent'"))
    session.commit()


def test_api_delete_is_still_permanent(client, session):
    """The precedent this feature follows: `DELETE /api/v1/notes/{id}` is a
    real hard delete (see notes_svc.delete_note), so `DELETE
    /api/v1/lists/{id}` stays one too -- trashing is a PATCH, not a DELETE."""
    from app.services import actors as actors_svc
    from app.services import api_keys as api_keys_svc

    actor = actors_svc.get_or_create(session, "phase200-agent2", display_name="Phase200-2")
    _, key = api_keys_svc.create_key(session, name="phase200-key2", actor=actor, scopes={"lists": "rw"})
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    h = {"Authorization": f"Bearer {key}"}

    r = client.post("/api/v1/lists", json={"name": "phase200 delete forever"}, headers=h)
    board_id = r.json()["id"]
    r = client.delete(f"/api/v1/lists/{board_id}", headers=h)
    assert r.status_code == 204
    assert session.get(ListBoard, board_id) is None

    session.execute(text("DELETE FROM api_key WHERE name = 'phase200-key2'"))
    session.execute(text("DELETE FROM actor WHERE handle = 'phase200-agent2'"))
    session.commit()


# ----------------------------------------------------------------------------- UI


def _create_board_ui(client, name, kind="todo"):
    r = client.post("/ui/lists", data={"name": name, "kind": kind}, follow_redirects=False)
    assert r.status_code in (303, 200)
    location = r.headers.get("location", "")
    m = re.search(r"board=(\d+)", location)
    assert m, f"no board id in redirect: {location!r}"
    return int(m.group(1))


def test_ui_delete_no_longer_uses_window_confirm():
    """lists.js's own Delete button used to be JS-mediated window.confirm;
    the popover's markup now posts declaratively, same as Archive beside
    it -- assert the source no longer wires a confirm() around a delete."""
    src = open("app/static/lists.js", encoding="utf-8", errors="replace").read()
    # A comment is allowed to mention window.confirm (explaining why it's
    # gone); an actual call to it is not.
    assert "window.confirm(" not in src
    import re
    assert not re.search(r"(?<![\w.])confirm\(", src)

    popover = open(
        "app/templates/partials/list_settings_popover.html", encoding="utf-8",
    ).read()
    assert "data-list-delete-name" not in popover
    assert 'hx-post="/ui/lists/{{ board.id }}/delete"' in popover


def test_ui_delete_moves_the_board_to_trash_not_a_hard_delete(client):
    board_id = _create_board_ui(client, "Phase200 UI Delete Board")
    r = client.post(f"/ui/lists/{board_id}/delete", follow_redirects=False)
    assert r.status_code in (303, 200)
    location = r.headers.get("location", "")
    assert f"undo_trash={board_id}" in location

    grid = client.get("/lists").text
    assert "Phase200 UI Delete Board" not in grid
    trashed = client.get("/lists?trashed=1").text
    assert "Phase200 UI Delete Board" in trashed

    # Board still exists, just trashed -- a hard delete would 404 this. Opening
    # it by ?board= now bounces to the Trash view instead of an editable board.
    r = client.get(f"/lists?board={board_id}", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/lists?trashed=1"


def test_trash_view_renders_with_restore_and_delete_forever(client):
    board_id = _create_board_ui(client, "Phase200 Trash View Board")
    client.post(f"/ui/lists/{board_id}/delete", follow_redirects=False)

    r = client.get("/lists?trashed=1")
    assert r.status_code == 200
    assert "Phase200 Trash View Board" in r.text
    assert "Restore" in r.text
    assert "Delete forever" in r.text
    assert f"/ui/lists/{board_id}/untrash" in r.text
    assert f"/ui/lists/{board_id}/forget" in r.text


def test_untrash_route_restores_the_board(client):
    board_id = _create_board_ui(client, "Phase200 Untrash Board")
    client.post(f"/ui/lists/{board_id}/delete", follow_redirects=False)
    r = client.post(f"/ui/lists/{board_id}/untrash", follow_redirects=False)
    assert r.status_code in (303, 200)

    grid = client.get("/lists").text
    assert "Phase200 Untrash Board" in grid
    trashed = client.get("/lists?trashed=1").text
    assert "Phase200 Untrash Board" not in trashed


def test_forget_route_hard_deletes_and_refuses_a_live_board(client, session):
    board_id = _create_board_ui(client, "Phase200 Forget Board")

    # Refused while still live -- "Delete forever" is Trash's own last word.
    r = client.post(f"/ui/lists/{board_id}/forget")
    assert r.status_code == 422

    client.post(f"/ui/lists/{board_id}/delete", follow_redirects=False)
    r = client.post(f"/ui/lists/{board_id}/forget", follow_redirects=False)
    assert r.status_code in (303, 200)
    assert session.get(ListBoard, board_id) is None


def test_a_zero_flag_means_the_live_grid_not_archived_or_trash(client, session):
    """`?archived=0` used to be read with bool(), and bool("0") is True -- so
    the Archived view's own "Back to lists" link never left the Archived
    view. Both flags are parsed by value now."""
    live = lists_svc.create_board(session, name="Phase200 Zero Live")
    shelved = lists_svc.create_board(session, name="Phase200 Zero Archived")
    lists_svc.archive_board(session, shelved)
    session.commit()

    for query in ("archived=0", "trashed=0", "archived=0&trashed=0"):
        page = client.get(f"/lists?{query}").text
        assert "Phase200 Zero Live" in page, query
        assert "Phase200 Zero Archived" not in page, query

    page = client.get("/lists?archived=1").text
    assert "Phase200 Zero Archived" in page
    assert "Phase200 Zero Live" not in page
    assert 'href="/lists?archived=0"' not in page


@pytest.mark.parametrize("query", ["trashed"])
def test_lists_page_trashed_query_flag_tolerates_empty(client, query):
    r = client.get(f"/lists?{query}=")
    assert r.status_code != 422


# ------------------------------------------------------------------- migration


def test_migration_v35_adds_trashed_at_to_an_existing_db(tmp_path):
    """A pre-v35 install has `list_board` with no `trashed_at` column --
    build one by hand and run the real migration chain over it, the same
    "against a database that looks like the deployed one" shape
    test_phase29_migration.py uses."""
    from app.migrations.versions import SCHEMA_VERSION, run_migrations

    engine = create_engine(f"sqlite:///{tmp_path / 'v34.db'}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE list_board (id INTEGER PRIMARY KEY, name VARCHAR(120), "
            "kind VARCHAR(16), completed_action VARCHAR(16), color VARCHAR(16), "
            "position INTEGER, archived_at DATETIME, created_at DATETIME, "
            "updated_at DATETIME)"
        ))
        conn.execute(text(
            "INSERT INTO list_board (name, kind, position) VALUES ('Keep me', 'todo', 0)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            "VALUES ('schema_version', '34', CURRENT_TIMESTAMP)"
        ))

    assert run_migrations(engine) == SCHEMA_VERSION
    cols = {c["name"] for c in inspect(engine).get_columns("list_board")}
    assert "trashed_at" in cols
    with engine.begin() as conn:
        row = conn.execute(text("SELECT name, trashed_at FROM list_board")).one()
        assert row.name == "Keep me"
        assert row.trashed_at is None

    # Idempotent against a second run, same convention every migration here follows.
    assert run_migrations(engine) == SCHEMA_VERSION
