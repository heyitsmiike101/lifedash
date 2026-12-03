"""A note can carry a reminder: Note.remind_at / Note.remind_sent_at (migration
v20), a background tick (services/notes.py::due_reminders_tick, driven by a
daemon loop the tests keep off -- see REMINDER_LOOP_ENABLED and
tests/conftest.py's _reminder_loop_disabled) that pushes ntfy once each
reminder comes due, the /ui/notes/{id}/edit route learning an optional
remind_at form field, and a badge on the tile plus a control in the note
modal's foot to see and set one.

click_url is deliberately left unset on the notify() call -- see the comment
in due_reminders_tick(). There were no other notify() callers anywhere in the
codebase to mirror a convention from (grep confirms it), and the app has no
runtime notion of its own externally-reachable address to build an absolute
URL from; a relative one would resolve against ntfy's own origin, not this
app's, and open a dead link on tap.
"""

from __future__ import annotations

import re
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

from app.migrations.versions import SCHEMA_VERSION, run_migrations
from app.models import Note
from app.services import notes as notes_svc

# =============================================================== migration

# The note table as it existed at v19, before this feature -- only the
# columns the migration touches (or that make a row worth keeping across it)
# have to be right, same convention as test_phase29_migration.py's V10_SCHEMA.
V19_NOTE_SCHEMA = """
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE note (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    pinned BOOLEAN, color VARCHAR(16), archived BOOLEAN, archived_at DATETIME,
    source VARCHAR(32), created_at DATETIME, updated_at DATETIME
);
"""


@pytest.fixture
def v19_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v19.db'}")
    with engine.begin() as conn:
        for statement in V19_NOTE_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.execute(text(
            "INSERT INTO note (title, body, tags, pinned, archived, source, "
            "created_at, updated_at) VALUES "
            "('Keep me', 'a note worth keeping', '[]', 0, 0, 'ui', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            "VALUES ('schema_version', '19', CURRENT_TIMESTAMP)"
        ))
    return engine


def _note_columns(engine):
    with engine.begin() as conn:
        return {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}


def test_v20_adds_the_reminder_columns(v19_db):
    assert run_migrations(v19_db) == SCHEMA_VERSION
    assert {"remind_at", "remind_sent_at"} <= _note_columns(v19_db)


def test_v20_is_additive_and_nullable_existing_notes_survive(v19_db):
    run_migrations(v19_db)
    with v19_db.begin() as conn:
        row = conn.execute(
            text("SELECT title, body, remind_at, remind_sent_at FROM note")
        ).one()
    assert row.title == "Keep me"
    assert row.body == "a note worth keeping"
    assert row.remind_at is None
    assert row.remind_sent_at is None


def test_v20_is_idempotent(v19_db):
    """Boot happens on every container restart, same as every other migration
    in this file's family."""
    run_migrations(v19_db)
    before = sorted(_note_columns(v19_db))
    assert run_migrations(v19_db) == SCHEMA_VERSION
    assert sorted(_note_columns(v19_db)) == before


# ============================================================= update_note


def test_setting_remind_at_on_an_unset_note(client, session):
    note = notes_svc.create_note(session, body="x")
    session.commit()
    when = datetime.now(UTC) + timedelta(hours=1)

    notes_svc.update_note(session, note, remind_at=when)
    session.commit()

    assert note.remind_at is not None
    assert note.remind_sent_at is None


def test_rescheduling_a_fired_reminder_clears_sent(client, session):
    """A rescheduled reminder must fire again -- the whole point of moving it."""
    note = notes_svc.create_note(session, body="x")
    session.commit()
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) + timedelta(hours=1))
    session.commit()
    # Simulate the tick having already fired this one.
    note.remind_sent_at = datetime.now(UTC)
    session.commit()
    assert note.remind_sent_at is not None

    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) + timedelta(hours=2))
    session.commit()

    assert note.remind_at is not None
    assert note.remind_sent_at is None


def test_clearing_with_none_clears_both(client, session):
    note = notes_svc.create_note(session, body="x")
    session.commit()
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) + timedelta(hours=1))
    session.commit()
    note.remind_sent_at = datetime.now(UTC)
    session.commit()

    notes_svc.update_note(session, note, remind_at=None)
    session.commit()

    assert note.remind_at is None
    assert note.remind_sent_at is None


def test_an_edit_that_never_mentions_remind_at_leaves_it_alone(client, session):
    note = notes_svc.create_note(session, body="x")
    session.commit()
    when = datetime.now(UTC) + timedelta(hours=1)
    notes_svc.update_note(session, note, remind_at=when)
    session.commit()
    note.remind_sent_at = datetime.now(UTC)
    session.commit()

    notes_svc.update_note(session, note, title="renamed", body="still x")
    session.commit()

    assert note.title == "renamed"
    assert note.remind_at is not None
    assert note.remind_sent_at is not None


# ========================================================== due_reminders_tick


def test_tick_notifies_and_stamps_a_due_unsent_note(client, session, monkeypatch):
    calls = []

    def fake_notify(sess, *, title, body="", click_url=None, quiet_hours=None):
        calls.append({"title": title, "body": body, "click_url": click_url})

    monkeypatch.setattr(notes_svc, "notify", fake_notify)

    note = notes_svc.create_note(session, body="pick up milk", title="Errand")
    session.commit()
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) - timedelta(minutes=5))
    session.commit()

    processed = notes_svc.due_reminders_tick(session)
    session.commit()

    assert processed == 1
    assert len(calls) == 1
    assert calls[0]["title"] == "Reminder: Errand"
    assert "pick up milk" in calls[0]["body"]
    # See the module docstring / due_reminders_tick's own comment for why.
    assert calls[0]["click_url"] is None
    assert note.remind_sent_at is not None


def test_tick_titles_an_untitled_note_generically(client, session, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notes_svc, "notify",
        lambda sess, *, title, body="", click_url=None, quiet_hours=None: calls.append(title),
    )
    note = notes_svc.create_note(session, body="no title on this one")
    session.commit()
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) - timedelta(minutes=1))
    session.commit()

    notes_svc.due_reminders_tick(session)
    session.commit()

    assert calls == ["Reminder: untitled note"]


def test_tick_ignores_archived_future_and_already_sent_notes(client, session, monkeypatch):
    calls = []
    monkeypatch.setattr(
        notes_svc, "notify",
        lambda sess, *, title, body="", click_url=None, quiet_hours=None: calls.append(title),
    )
    now = datetime.now(UTC)

    archived = notes_svc.create_note(session, body="archived but due")
    session.commit()
    notes_svc.update_note(session, archived, remind_at=now - timedelta(minutes=5), archived=True)
    session.commit()

    future = notes_svc.create_note(session, body="not due yet")
    session.commit()
    notes_svc.update_note(session, future, remind_at=now + timedelta(hours=1))
    session.commit()

    already_sent = notes_svc.create_note(session, body="already handled")
    session.commit()
    notes_svc.update_note(session, already_sent, remind_at=now - timedelta(minutes=5))
    already_sent.remind_sent_at = now - timedelta(minutes=1)
    session.commit()

    processed = notes_svc.due_reminders_tick(session)
    session.commit()

    assert processed == 0
    assert calls == []


def test_a_notify_that_raises_does_not_stop_the_batch(client, session, monkeypatch):
    """notify() is contracted to never raise, but due_reminders_tick wraps the
    call anyway, per-note -- see its docstring. This is what that buys: one
    note breaking the contract must not take the note after it down too, and
    every due note still gets stamped so none of them retries forever."""
    def boom(sess, *, title, body="", click_url=None, quiet_hours=None):
        raise RuntimeError("ntfy exploded")

    monkeypatch.setattr(notes_svc, "notify", boom)

    now = datetime.now(UTC)
    a = notes_svc.create_note(session, body="first")
    session.commit()
    notes_svc.update_note(session, a, remind_at=now - timedelta(minutes=5))
    session.commit()
    b = notes_svc.create_note(session, body="second")
    session.commit()
    notes_svc.update_note(session, b, remind_at=now - timedelta(minutes=3))
    session.commit()

    processed = notes_svc.due_reminders_tick(session)  # must not raise
    session.commit()

    assert processed == 2
    assert a.remind_sent_at is not None
    assert b.remind_sent_at is not None


# ==================================================================== loop


def test_the_loop_is_off_for_the_test_suite():
    """tests/conftest.py's _reminder_loop_disabled flips this before the
    TestClient's lifespan ever starts -- proof the seam exists and is used,
    not a real assertion about production behaviour (which defaults True)."""
    assert notes_svc.REMINDER_LOOP_ENABLED is False


def test_start_reminder_loop_spawns_nothing_when_disabled(monkeypatch):
    monkeypatch.setattr(notes_svc, "REMINDER_LOOP_ENABLED", False)
    before = threading.active_count()
    stop = notes_svc.start_reminder_loop()
    try:
        assert threading.active_count() == before
    finally:
        stop.set()


def test_start_reminder_loop_spawns_a_daemon_thread_when_enabled(monkeypatch):
    monkeypatch.setattr(notes_svc, "REMINDER_LOOP_ENABLED", True)
    before = threading.active_count()
    stop = notes_svc.start_reminder_loop()
    try:
        assert threading.active_count() == before + 1
    finally:
        stop.set()  # lets the thread exit its wait() promptly


# ================================================================= /edit route


def _new_note(client, **fields) -> int:
    form = {"body": "starting body", "title": "", "tags": ""}
    form.update(fields)
    client.post("/ui/notes", data=form, headers={"HX-Request": "true"})
    return max(n["id"] for n in client.get("/api/v1/notes").json())


def test_edit_route_sets_a_reminder_without_touching_the_body(client, session):
    note_id = _new_note(client, body="do not touch me")
    when = (datetime.now(UTC) + timedelta(hours=2)).isoformat()

    r = client.post(
        f"/ui/notes/{note_id}/edit",
        data={"remind_at": when},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200

    note = session.get(Note, note_id)
    assert note.remind_at is not None
    assert note.body == "do not touch me"


def test_edit_route_clears_via_the_remind_clear_flag(client, session):
    """Not an empty remind_at -- FastAPI's Form() cannot tell an explicitly
    empty Optional[str] field apart from one that was never sent at all, so
    clearing needs a flag of its own. See the comment on remind_clear in
    ui.py's ui_edit_note and on write() in notes.js, which is what actually
    sends this."""
    note_id = _new_note(client, body="clear me")
    when = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    client.post(
        f"/ui/notes/{note_id}/edit", data={"remind_at": when},
        headers={"HX-Request": "true"},
    )

    client.post(
        f"/ui/notes/{note_id}/edit", data={"remind_clear": "1"},
        headers={"HX-Request": "true"},
    )

    note = session.get(Note, note_id)
    assert note.remind_at is None


def test_an_empty_remind_at_alone_is_not_a_clear_request(client, session):
    """The FastAPI quirk the test above works around, made explicit: posting
    remind_at="" with no remind_clear flag must be read the same as not
    mentioning the reminder at all, because that is genuinely all the server
    can tell the two apart by."""
    note_id = _new_note(client, body="stays scheduled")
    when = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    client.post(
        f"/ui/notes/{note_id}/edit", data={"remind_at": when},
        headers={"HX-Request": "true"},
    )

    client.post(
        f"/ui/notes/{note_id}/edit", data={"remind_at": ""},
        headers={"HX-Request": "true"},
    )

    note = session.get(Note, note_id)
    assert note.remind_at is not None


def test_a_plain_autosave_never_mentions_remind_at_and_leaves_it_alone(client, session):
    """The regression this route change exists to avoid: an ordinary autosave
    (body/title/tags, the shape notes.js has always sent) posts neither
    remind_at nor remind_clear, and that absence must read as "leave it"."""
    note_id = _new_note(client, body="original body")
    when = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    client.post(
        f"/ui/notes/{note_id}/edit", data={"remind_at": when},
        headers={"HX-Request": "true"},
    )
    note = session.get(Note, note_id)
    assert note.remind_at is not None

    client.post(
        f"/ui/notes/{note_id}/edit",
        data={"body": "edited body", "title": "", "tags": ""},
        headers={"HX-Request": "true"},
    )

    # A fresh read, not the cached `note` above -- that object was fetched by
    # THIS session before the client's write, which happened through a
    # different (request-scoped) session entirely, and expire_on_commit=False
    # means it would otherwise just keep echoing back what it read the first
    # time.
    session.expire(note)
    assert note.body == "edited body"
    assert note.remind_at is not None


# ====================================================================== tile


def test_tile_badge_present_for_a_due_note(client, session):
    note_id = _new_note(client, body="overdue reminder")
    note = session.get(Note, note_id)
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) - timedelta(minutes=5))
    session.commit()

    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note_id}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-reminder" in tile
    assert "is-due" in tile


def test_tile_badge_present_but_not_due_for_a_future_note(client, session):
    note_id = _new_note(client, body="future reminder")
    note = session.get(Note, note_id)
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) + timedelta(hours=3))
    session.commit()

    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note_id}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-reminder" in tile
    assert "is-due" not in tile


def test_tile_badge_absent_once_sent(client, session):
    note_id = _new_note(client, body="fires and disappears")
    note = session.get(Note, note_id)
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) - timedelta(minutes=5))
    session.commit()

    notes_svc.due_reminders_tick(session)  # real notify(): best-effort, not configured -> suppressed
    session.commit()

    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note_id}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-reminder" not in tile


def test_tile_badge_absent_for_a_note_with_no_reminder(client, session):
    note_id = _new_note(client, body="never scheduled")
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note_id}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-reminder" not in tile


# ===================================================================== modal


def test_modal_shows_remind_me_when_unset(client):
    note_id = _new_note(client, body="modal unset")
    modal = client.post(
        f"/ui/notes/{note_id}/editing", headers={"HX-Request": "true"}
    ).text
    assert "note-modal-remind" in modal
    assert "Remind me" in modal


def test_modal_shows_the_scheduled_time_when_set(client, session):
    note_id = _new_note(client, body="modal set")
    note = session.get(Note, note_id)
    notes_svc.update_note(session, note, remind_at=datetime.now(UTC) + timedelta(hours=2))
    session.commit()

    modal = client.post(
        f"/ui/notes/{note_id}/editing", headers={"HX-Request": "true"}
    ).text
    assert "note-modal-remind is-active" in modal
    assert "Remind me" not in modal


def test_modal_reminder_control_is_not_a_real_form(client):
    """phase18's rule, checked here too: the popover posts via fetch, not a
    navigating <form method="post">."""
    note_id = _new_note(client, body="no real form")
    modal = client.post(
        f"/ui/notes/{note_id}/editing", headers={"HX-Request": "true"}
    ).text
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', modal, re.IGNORECASE)
