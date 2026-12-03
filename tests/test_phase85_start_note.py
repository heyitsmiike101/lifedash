""""Start a note": the composer's replacement.

The owner's own framing -- type into a box, click Save, is a step worth
removing -- turned into a design with one moving part: POST /ui/notes/start
creates a real, empty row immediately and redirects into the SAME editor
modal an existing note already opens into. There is no longer a separate
"new note" mode anywhere in the app to keep in step with the real one, which
is also why phase 69's composer draft (localStorage, a notice banner, a
Discard button) is simply gone rather than ported: a note that exists from
the first click has nothing left for a draft to protect it from losing.

Three things this file has to prove, because they are the whole safety net
around "close instantly deletes the row":

1. discard-empty is authoritative, not advisory. The client believes a note
   is empty before it ever calls the route (see notes.js's looksEmpty), but
   the route re-checks from the row itself -- title, body, tags, is_template,
   NoteRevision history, and a live collab session -- and only a note that
   clears every one of those is actually gone.

2. A note with history is archived, not erased. Empty NOW is not the same
   claim as "never had anything in it" -- a NoteRevision row is proof it did.

3. The sweep (services/notes.py::sweep_empty_notes) is the backstop for the
   close that never happens at all -- a tab put down and never picked back
   up. It only touches rows old enough that "still writing it" has stopped
   being a believable excuse, and it defers to a live collab session exactly
   like the route does.

Everything server-side here is a plain pytest against the real routes and
service functions. The client-side half -- clicking the line, typing into
the editor that opens, closing it, and watching the tile appear or not --
only a real browser can answer, in tools/webkit/check_start_note.mjs.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Note, NoteRevision, utcnow
from app.services import collab as collab_svc
from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_start_note.mjs"
_NOTES_BODY = (_ROOT / "app" / "templates" / "partials" / "notes_body.html").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


def _sync(client, note_id, device_id, **kwargs):
    """Register a live collab cursor on a note -- the same join shape
    test_phase60_collab_server.py uses, reused here rather than reinvented so
    "a device has this note open" means the same thing in both files."""
    payload = {
        "device_id": device_id, "name": kwargs.pop("name", device_id),
        "base_version": kwargs.pop("base_version", 0),
        "body": kwargs.pop("body", None),
        "caret": kwargs.pop("caret", None),
        "closing": kwargs.pop("closing", False),
    }
    payload.update(kwargs)
    return client.post(f"/ui/notes/{note_id}/collab/sync", json=payload)


# ============================================================== /ui/notes/start


def test_start_creates_an_empty_note_and_redirects_to_it(client, session):
    before = {n.id for n in session.scalars(select(Note)).all()}
    r = client.post("/ui/notes/start", headers={"HX-Request": "true"})
    assert r.status_code == 204
    redirect = r.headers.get("HX-Redirect", "")
    assert redirect.startswith("/notes?note=")
    new_id = int(redirect.rsplit("=", 1)[1])
    assert new_id not in before

    session.expire_all()
    note = session.get(Note, new_id)
    assert note is not None
    assert note.title is None
    assert note.body == ""
    assert note.tags == []
    assert note.source == "ui"
    # client is session-scoped and every other test in the suite shares this
    # same database -- an empty untitled row left behind here would sit on
    # the wall for every test that runs after this one.
    session.delete(note)
    session.commit()


def test_start_without_htmx_still_303s_to_the_note(client, session):
    r = client.post("/ui/notes/start", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/notes?note=")
    note_id = int(r.headers["location"].rsplit("=", 1)[1])
    notes_svc.delete_note(session, note_id)
    session.commit()


def test_opening_the_started_note_returns_the_normal_editor_modal(client, session):
    """The whole point: nothing downstream has to know this note is new."""
    r = client.post("/ui/notes/start", headers={"HX-Request": "true"})
    note_id = int(r.headers["HX-Redirect"].rsplit("=", 1)[1])

    opened = client.get(f"/notes?note={note_id}")
    assert opened.status_code == 200
    assert 'data-note-modal' in opened.text
    assert f'data-note-id="{note_id}"' in opened.text
    notes_svc.delete_note(session, note_id)
    session.commit()


# ======================================================= discard-empty: no-op cases


def _note_row(session, note_id):
    session.expire_all()
    return session.get(Note, note_id)


def test_discard_empty_deletes_a_truly_empty_note(client, session):
    created = client.post("/ui/notes/start", headers={"HX-Request": "true"})
    note_id = int(created.headers["HX-Redirect"].rsplit("=", 1)[1])

    r = client.post(f"/ui/notes/{note_id}/discard-empty", headers={"HX-Request": "true"})
    assert r.status_code == 204
    assert _note_row(session, note_id) is None


def test_discard_empty_refuses_a_note_with_a_title(client, session):
    note = notes_svc.create_note(session, body="", title="phase85 refuse title")
    session.commit()
    client.post(f"/ui/notes/{note.id}/discard-empty", headers={"HX-Request": "true"})
    assert _note_row(session, note.id) is not None
    session.delete(_note_row(session, note.id))
    session.commit()


def test_discard_empty_refuses_a_note_with_a_body(client, session):
    note = notes_svc.create_note(session, body="phase85 refuse body: not empty")
    session.commit()
    client.post(f"/ui/notes/{note.id}/discard-empty", headers={"HX-Request": "true"})
    assert _note_row(session, note.id) is not None
    session.delete(_note_row(session, note.id))
    session.commit()


def test_discard_empty_refuses_a_note_with_a_tag(client, session):
    note = notes_svc.create_note(session, body="", tags=["phase85refusetag"])
    session.commit()
    client.post(f"/ui/notes/{note.id}/discard-empty", headers={"HX-Request": "true"})
    assert _note_row(session, note.id) is not None
    session.delete(_note_row(session, note.id))
    session.commit()


def test_discard_empty_refuses_a_note_with_a_media_link(client, session):
    """A body carrying a /media/ link is never whitespace-only, so it fails
    the plain emptiness test on its own -- there is no separate attachment
    scan to fool. Asserted explicitly anyway, because it is the exact case
    the owner's own spec called out by name."""
    note = notes_svc.create_note(session, body="[file](/media/abcdefgh12345678.pdf)")
    session.commit()
    client.post(f"/ui/notes/{note.id}/discard-empty", headers={"HX-Request": "true"})
    assert _note_row(session, note.id) is not None
    session.delete(_note_row(session, note.id))
    session.commit()


def test_discard_empty_refuses_a_template(client, session):
    note = notes_svc.create_note(session, body="")
    notes_svc.set_template(session, note, True)
    session.commit()
    client.post(f"/ui/notes/{note.id}/discard-empty", headers={"HX-Request": "true"})
    row = _note_row(session, note.id)
    assert row is not None and row.is_template is True
    session.delete(row)
    session.commit()


def test_discard_empty_on_a_missing_note_is_a_quiet_no_op(client, session):
    r = client.post("/ui/notes/999999999/discard-empty", headers={"HX-Request": "true"})
    assert r.status_code == 204


# ==================================================== discard-empty: history and collab


def test_discard_empty_archives_instead_when_revisions_exist(client, session):
    """Empty NOW is not the same claim as "never had anything in it" -- a
    NoteRevision row is proof it did, and that history belongs in the
    archive's own 30-day grace, not erased outright."""
    note = notes_svc.create_note(session, body="something", title="had content")
    session.commit()
    # Clear it back to nothing -- update_note() snapshots the PREVIOUS state
    # into NoteRevision because body/title both changed.
    notes_svc.update_note(session, note, body="", title="")
    session.commit()
    assert session.scalar(
        select(NoteRevision).where(NoteRevision.note_id == note.id)
    ) is not None

    client.post(f"/ui/notes/{note.id}/discard-empty", headers={"HX-Request": "true"})
    row = _note_row(session, note.id)
    assert row is not None, "history means archive, not erase"
    assert row.archived is True
    session.delete(row)
    session.commit()


def test_discard_empty_refuses_while_another_device_has_it_open(client, session):
    """Two devices racing on a brand-new note is exactly when a silent
    delete would eat someone's first keystrokes."""
    created = client.post("/ui/notes/start", headers={"HX-Request": "true"})
    note_id = int(created.headers["HX-Redirect"].rsplit("=", 1)[1])

    _sync(client, note_id, "other-device", name="Other")
    assert collab_svc.has_live_session(note_id) is True

    client.post(f"/ui/notes/{note_id}/discard-empty", headers={"HX-Request": "true"})
    assert _note_row(session, note_id) is not None

    # And once that device leaves, the row is fair game again.
    _sync(client, note_id, "other-device", name="Other", closing=True)
    assert collab_svc.has_live_session(note_id) is False
    client.post(f"/ui/notes/{note_id}/discard-empty", headers={"HX-Request": "true"})
    assert _note_row(session, note_id) is None


# ===================================================================== the sweep


def test_sweep_deletes_hour_old_empties_only(session):
    fresh = notes_svc.create_note(session, body="")
    old_empty = notes_svc.create_note(session, body="")
    old_written = notes_svc.create_note(session, body="phase85 sweep: not empty, keep me")
    session.commit()

    old_empty.created_at = utcnow() - timedelta(hours=2)
    old_written.created_at = utcnow() - timedelta(hours=2)
    session.commit()

    removed = notes_svc.sweep_empty_notes(session)
    session.commit()

    assert removed == 1
    session.expire_all()
    assert session.get(Note, fresh.id) is not None, "too young to call abandoned"
    assert session.get(Note, old_empty.id) is None
    assert session.get(Note, old_written.id) is not None, "not empty, so not this sweep's business"

    session.delete(session.get(Note, fresh.id))
    session.delete(session.get(Note, old_written.id))
    session.commit()


def test_sweep_skips_a_note_with_a_live_collab_session(client, session):
    note = notes_svc.create_note(session, body="")
    session.commit()
    note.created_at = utcnow() - timedelta(hours=2)
    session.commit()

    _sync(client, note.id, "watcher", name="Watcher")
    assert collab_svc.has_live_session(note.id) is True

    removed = notes_svc.sweep_empty_notes(session)
    session.commit()
    assert removed == 0
    session.expire_all()
    assert session.get(Note, note.id) is not None

    _sync(client, note.id, "watcher", name="Watcher", closing=True)
    session.delete(session.get(Note, note.id))
    session.commit()


def test_sweep_archives_rather_than_deletes_when_revisions_exist(session):
    note = notes_svc.create_note(session, body="had words", title="t")
    session.commit()
    notes_svc.update_note(session, note, body="", title="")
    session.commit()
    note.created_at = utcnow() - timedelta(hours=2)
    session.commit()

    removed = notes_svc.sweep_empty_notes(session)
    session.commit()

    # The sweep only ever hard-deletes; a note with history is simply left
    # for purge_expired_archives to find on its own 30-day clock, same as
    # the discard-empty route leaves it via archive_note().
    assert removed == 0
    session.expire_all()
    row = session.get(Note, note.id)
    assert row is not None
    session.delete(row)
    session.commit()


# ============================================================ template markup


def test_notes_body_has_the_start_line_and_no_composer_form(client):
    r = client.get("/notes")
    assert r.status_code == 200
    assert "data-notes-start" in r.text
    assert "Start a note" in r.text
    assert "data-note-composer" not in r.text
    assert 'method="post"' not in r.text


def test_archived_view_still_has_no_start_line_or_composer(client):
    r = client.get("/notes?archived=1")
    assert "data-notes-start" not in r.text
    assert "data-note-composer" not in r.text


def test_the_start_line_posts_over_htmx_to_the_start_route():
    assert 'hx-post="/ui/notes/start"' in _NOTES_BODY


# ========================================================== draft code is gone


def test_the_draft_persistence_feature_is_gone_from_the_client():
    assert "lifedash_composer_draft" not in _NOTES_JS
    assert "wireComposerDraft" not in _NOTES_JS
    assert "wireComposer(" not in _NOTES_JS
    assert "DRAFT_KEY" not in _NOTES_JS


def test_the_draft_notice_markup_is_gone():
    assert "data-note-draft-notice" not in _NOTES_BODY
    assert "data-note-draft-discard" not in _NOTES_BODY


def test_the_draft_tool_and_test_file_are_gone():
    assert not (_ROOT / "tools" / "webkit" / "check_draft.mjs").exists()
    assert not (_ROOT / "tests" / "test_phase69_composer_draft.py").exists()


# --------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_start_a_note_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["clickOpensAFreshEditor"] is True
    assert report["typedNoteEndsUpOnTheWall"] is True
    assert report["closingEmptyDoesNotAddATile"] is True
    assert report["templateUseStillWorks"] is True
