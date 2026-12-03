"""Note history: every meaningful change to a note is recoverable.

update_note() (services/notes.py) snapshots the note's PREVIOUS body/title/
tags into a NoteRevision the moment an incoming write actually changes body
or title -- a pin, a colour, a tags-only or reminder-only write never
touches either field it compares, so none of those snapshot. Coalescing
(REVISION_COALESCE_S) caps this at roughly one revision per device per
source per ten minutes of continuous autosave, except a DIFFERENT device's
write always snapshots -- that's the collab case history exists to protect.
Retention (REVISION_MAX_PER_NOTE) prunes the oldest back to 50 per note
after every insert.

NoteRevision is a wholly new table, so Base.metadata.create_all() creates it
on its own (see migrations/versions.py::run_migrations) -- no MIGRATIONS
entry, no SCHEMA_VERSION bump, same as every other brand-new table in this
app's history (post, note_asset, link_preview, ...).

Three routes: GET .../history (the list, newest first), GET
.../history/{rev} (one version, rendered through the same markdown gate a
live note's body gets), POST .../history/{rev}/restore (a NORMAL save
through update_note() with actor_source="restore" -- which is what makes
the pre-restore state itself snapshot, so a restore is its own undo).

Most of the server-side behavior is a plain pytest; the parts only a real
DOM can answer (does the overlay actually sit above the note modal, does
Restore really put the old body back in the open editor) are proven in
tools/webkit/check_history.mjs, modeled on check_lightbox.mjs's live-WebKit
wrapper.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models import NoteRevision, utcnow
from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_history.mjs"
_UI_PY = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")

# Same rule test_phase18_no_insecure_forms.py enforces page-wide: no rendered
# fragment may contain a form that would navigate. method="get" would be
# fine (it navigates without submitting anything sensitive) but nothing here
# has a reason to use one either.
_POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)


def _upload(client, name, content, content_type="text/plain"):
    return client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(content), content_type)},
    )


def _revisions(session, note_id):
    return list(session.scalars(
        select(NoteRevision).where(NoteRevision.note_id == note_id)
        .order_by(NoteRevision.saved_at.desc())
    ).all())


def _sync(client, note_id, device_id, **kwargs):
    """Mirrors test_phase60_collab_server.py's own helper -- same shape,
    same defaults, so a collab push here behaves exactly like it does there."""
    payload = {
        "device_id": device_id, "name": kwargs.pop("name", device_id),
        "base_version": kwargs.pop("base_version", 0),
        "body": kwargs.pop("body", None),
        "caret": kwargs.pop("caret", None),
        "closing": kwargs.pop("closing", False),
    }
    payload.update(kwargs)
    return client.post(f"/ui/notes/{note_id}/collab/sync", json=payload)


# ============================================================= update_note


def test_a_body_change_snapshots_the_previous_body_with_attribution(client, session):
    note = notes_svc.create_note(session, body="version one")
    session.commit()

    notes_svc.update_note(
        session, note, body="version two", actor_device="Harry", actor_source="ui",
    )
    session.commit()

    revs = _revisions(session, note.id)
    assert len(revs) == 1
    assert revs[0].body == "version one"
    assert revs[0].device == "Harry"
    assert revs[0].source == "ui"
    assert note.body == "version two"


def test_a_title_only_change_snapshots(client, session):
    note = notes_svc.create_note(session, body="stays the same", title="Old title")
    session.commit()

    notes_svc.update_note(session, note, title="New title", actor_device="Ron")
    session.commit()

    revs = _revisions(session, note.id)
    assert len(revs) == 1
    assert revs[0].title == "Old title"
    assert revs[0].body == "stays the same"


@pytest.mark.parametrize("fields", [
    {"pinned": True},
    {"color": "blue"},
    {"tags": ["extra"]},
    {"remind_at": None},
])
def test_pin_color_tags_and_reminder_only_writes_never_snapshot(client, session, fields):
    note = notes_svc.create_note(session, body="untouched body", title="untouched title")
    session.commit()

    notes_svc.update_note(session, note, actor_device="Harry", **fields)
    session.commit()

    assert _revisions(session, note.id) == []


def test_setting_body_to_the_same_value_it_already_has_does_not_snapshot(client, session):
    """A write that TOUCHES the body field but doesn't CHANGE it (an autosave
    that fired on a pause with nothing new typed) is not a moment worth
    remembering -- the comparison is against the final value, not against
    whether the key was present."""
    note = notes_svc.create_note(session, body="same as before")
    session.commit()

    notes_svc.update_note(session, note, body="same as before", actor_device="Harry")
    session.commit()

    assert _revisions(session, note.id) == []


# ----------------------------------------------------------------- coalescing


def test_same_device_and_source_inside_the_window_coalesces(client, session):
    note = notes_svc.create_note(session, body="v1")
    session.commit()
    notes_svc.update_note(session, note, body="v2", actor_device="Harry", actor_source="ui")
    session.commit()
    assert len(_revisions(session, note.id)) == 1

    # Same device, same source, still inside REVISION_COALESCE_S -- the
    # "v2" state that's about to be displaced is never recorded on its own.
    notes_svc.update_note(session, note, body="v3", actor_device="Harry", actor_source="ui")
    session.commit()

    revs = _revisions(session, note.id)
    assert len(revs) == 1
    assert revs[0].body == "v1"
    assert note.body == "v3"


def test_a_different_device_inside_the_window_still_snapshots(client, session):
    """The collab case: two devices editing the same note is exactly when a
    history panel matters most, so a different actor always gets its own
    revision regardless of how recently the last one landed."""
    note = notes_svc.create_note(session, body="v1")
    session.commit()
    notes_svc.update_note(session, note, body="v2", actor_device="Harry", actor_source="ui")
    session.commit()

    notes_svc.update_note(session, note, body="v3", actor_device="Ron", actor_source="ui")
    session.commit()

    revs = _revisions(session, note.id)
    assert len(revs) == 2
    assert revs[0].body == "v2"   # newest: what Ron's write displaced
    assert revs[0].device == "Ron"   # attributed to the actor DOING the displacing
    assert revs[1].body == "v1"


def test_a_different_source_inside_the_window_still_snapshots(client, session):
    note = notes_svc.create_note(session, body="v1")
    session.commit()
    notes_svc.update_note(session, note, body="v2", actor_device="Harry", actor_source="ui")
    session.commit()

    notes_svc.update_note(session, note, body="v3", actor_device="Harry", actor_source="collab")
    session.commit()

    assert len(_revisions(session, note.id)) == 2


def test_same_device_and_source_outside_the_window_snapshots_again(client, session):
    note = notes_svc.create_note(session, body="v1")
    session.commit()
    notes_svc.update_note(session, note, body="v2", actor_device="Harry", actor_source="ui")
    session.commit()

    # Back-date the one revision on record past the coalescing window
    # instead of monkeypatching the clock everywhere update_note reads it.
    rev = _revisions(session, note.id)[0]
    rev.saved_at = utcnow() - timedelta(seconds=notes_svc.REVISION_COALESCE_S + 5)
    session.commit()

    notes_svc.update_note(session, note, body="v3", actor_device="Harry", actor_source="ui")
    session.commit()

    revs = _revisions(session, note.id)
    assert len(revs) == 2
    assert revs[0].body == "v2"
    assert revs[1].body == "v1"


def test_revision_count_is_capped_at_fifty_per_note(client, session):
    note = notes_svc.create_note(session, body="v0")
    session.commit()
    # A different device every time, so coalescing never eats a write and
    # every one of these 60 edits leaves its own revision behind.
    for i in range(60):
        notes_svc.update_note(
            session, note, body=f"v{i + 1}", actor_device=f"dev{i}", actor_source="ui",
        )
        session.commit()

    count = session.scalar(
        select(func.count()).select_from(NoteRevision).where(NoteRevision.note_id == note.id)
    )
    assert count == notes_svc.REVISION_MAX_PER_NOTE

    # And it's the newest 50 that survived, not an arbitrary 50.
    newest = _revisions(session, note.id)[0]
    assert newest.body == "v59"   # the state note.body == "v60" displaced


# ================================================================== API path


def test_api_patch_attributes_source_api_with_no_device(client, session):
    note = notes_svc.create_note(session, body="original")
    session.commit()

    r = client.patch(f"/api/v1/notes/{note.id}", json={"body": "changed by an agent"})
    assert r.status_code == 200

    revs = _revisions(session, note.id)
    assert len(revs) == 1
    assert revs[0].body == "original"
    assert revs[0].source == "api"
    assert revs[0].device is None


# =============================================================== collab path


def test_collab_body_push_attributes_the_pushing_device(client, session):
    note = notes_svc.create_note(session, body="original")
    session.commit()
    nid = note.id

    r = _sync(client, nid, "devA", name="Alice", base_version=1, body="original, edited by Alice")
    assert r.status_code == 200

    revs = _revisions(session, nid)
    assert len(revs) == 1
    assert revs[0].body == "original"
    assert revs[0].device == "Alice"
    assert revs[0].source == "collab"
    client.delete(f"/api/v1/notes/{nid}")


def test_collab_title_only_sync_still_attributes_and_snapshots(client, session):
    """The LWW-only branch in collab.py's handle_sync (body already matches
    canonical, only title/tags moved) does not bump the merge version -- but
    a title change is still exactly what update_note's own snapshot rule
    records, and this is the one path that could plausibly have been
    forgotten since it's not the ordinary body-push branch."""
    note = notes_svc.create_note(session, body="stays put", title="old title")
    session.commit()
    nid = note.id

    r = _sync(client, nid, "devB", name="Bob", base_version=1, title="new title")
    assert r.status_code == 200

    revs = _revisions(session, nid)
    assert len(revs) == 1
    assert revs[0].title == "old title"
    assert revs[0].device == "Bob"
    assert revs[0].source == "collab"
    client.delete(f"/api/v1/notes/{nid}")


# ==================================================================== routes


def test_history_list_is_empty_for_a_fresh_note(client, session):
    note = notes_svc.create_note(session, body="never edited")
    session.commit()
    r = client.get(f"/ui/notes/{note.id}/history")
    assert r.status_code == 200
    assert "No history yet" in r.text


def test_history_list_shows_newest_first_with_device_source_and_size(client, session):
    note = notes_svc.create_note(session, body="one two three")
    session.commit()
    notes_svc.update_note(session, note, body="one two three four five", actor_device="Harry")
    session.commit()

    r = client.get(f"/ui/notes/{note.id}/history")
    assert r.status_code == 200
    assert "Harry" in r.text
    assert "~3 word" in r.text   # the previous body, "one two three"


def test_history_view_renders_the_body_and_offers_restore(client, session):
    note = notes_svc.create_note(session, body="new body", title="new title")
    session.commit()
    notes_svc.update_note(
        session, note, body="old body", title="old title", actor_device="Harry",
    )
    session.commit()
    # The one revision on record is what the write above displaced -- the
    # "new" state the note opened with.
    rev = _revisions(session, note.id)[0]

    r = client.get(f"/ui/notes/{note.id}/history/{rev.id}")
    assert r.status_code == 200
    assert "new body" in r.text
    assert "new title" in r.text
    assert f'data-history-restore="{rev.id}"' in r.text


def test_history_view_escapes_a_script_body(client, session):
    # The script content has to become a PAST state to end up in a revision
    # at all -- update_note snapshots the state a write displaces, not the
    # state it writes -- so this note is BORN with the script body and then
    # edited away from it.
    note = notes_svc.create_note(session, body="<script>alert(1)</script>")
    session.commit()
    notes_svc.update_note(session, note, body="now clean", actor_device="Harry")
    session.commit()
    rev = _revisions(session, note.id)[0]
    assert rev.body == "<script>alert(1)</script>"

    r = client.get(f"/ui/notes/{note.id}/history/{rev.id}")
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_restore_round_trip_puts_the_old_body_back_and_snapshots_the_new_one(client, session):
    note = notes_svc.create_note(session, body="old body", title="old title")
    session.commit()
    notes_svc.update_note(
        session, note, body="new body", title="new title", actor_device="Harry",
    )
    session.commit()
    old_rev = _revisions(session, note.id)[0]
    assert old_rev.body == "old body"

    r = client.post(
        f"/ui/notes/{note.id}/history/{old_rev.id}/restore", headers={"HX-Request": "true"},
    )
    assert r.status_code == 204
    assert r.headers["HX-Redirect"] == f"/notes?note={note.id}"

    session.refresh(note)
    assert note.body == "old body"
    assert note.title == "old title"

    # The pre-restore state ("new body"/"new title") is itself now history --
    # a restore is its own undo, for free, through the same machinery.
    revs = _revisions(session, note.id)
    assert len(revs) == 2
    assert revs[0].body == "new body"
    assert revs[0].title == "new title"
    assert revs[0].source == "restore"


def test_restore_reapplies_the_files_tag_reconciliation(client, session):
    up = _upload(client, "kept.txt", b"kept", "text/plain").json()
    note = notes_svc.create_note(session, body=f"see [{up['label']}]({up['url']})")
    session.commit()
    assert "files" in note.tags

    notes_svc.update_note(session, note, body="no attachment now", actor_device="Harry")
    session.commit()
    assert "files" not in note.tags
    rev = _revisions(session, note.id)[0]
    assert up["url"] in rev.body

    r = client.post(f"/ui/notes/{note.id}/history/{rev.id}/restore")
    assert r.status_code in (200, 303, 204)

    session.refresh(note)
    assert up["url"] in note.body
    assert "files" in note.tags


def test_history_list_404s_for_a_missing_note(client):
    assert client.get("/ui/notes/999999/history").status_code == 404


def test_history_view_404s_for_a_missing_note(client):
    assert client.get("/ui/notes/999999/history/1").status_code == 404


def test_history_view_404s_for_a_revision_that_exists_on_another_note(client, session):
    a = notes_svc.create_note(session, body="note a, v1")
    b = notes_svc.create_note(session, body="note b, v1")
    session.commit()
    notes_svc.update_note(session, a, body="note a, v2", actor_device="Harry")
    session.commit()
    rev = _revisions(session, a.id)[0]

    r = client.get(f"/ui/notes/{b.id}/history/{rev.id}")
    assert r.status_code == 404


def test_restore_404s_for_a_revision_that_exists_on_another_note(client, session):
    a = notes_svc.create_note(session, body="note a, v1")
    b = notes_svc.create_note(session, body="note b, v1")
    session.commit()
    notes_svc.update_note(session, a, body="note a, v2", actor_device="Harry")
    session.commit()
    rev = _revisions(session, a.id)[0]

    r = client.post(f"/ui/notes/{b.id}/history/{rev.id}/restore")
    assert r.status_code == 404


def test_restore_404s_for_a_missing_revision(client, session):
    note = notes_svc.create_note(session, body="x")
    session.commit()
    r = client.post(f"/ui/notes/{note.id}/history/999999/restore")
    assert r.status_code == 404


# ==================================================== no navigating forms


def test_history_partials_have_no_navigating_form(client, session):
    note = notes_svc.create_note(session, body="v1")
    session.commit()
    notes_svc.update_note(session, note, body="v2", actor_device="Harry")
    session.commit()
    rev = _revisions(session, note.id)[0]

    list_html = client.get(f"/ui/notes/{note.id}/history").text
    view_html = client.get(f"/ui/notes/{note.id}/history/{rev.id}").text
    assert not _POST_FORM.search(list_html)
    assert not _POST_FORM.search(view_html)


# ==================================================== registration order
#
# Same regression class test_phase76's own version covers: section_page's
# bare /{slug} is registered LAST on purpose, and Starlette matches in
# registration order with no static-beats-dynamic precedence.


@pytest.mark.parametrize("decorator", [
    '@router.get("/ui/notes/{note_id}/history")',
    '@router.get("/ui/notes/{note_id}/history/{rev_id}")',
    '@router.post("/ui/notes/{note_id}/history/{rev_id}/restore")',
])
def test_history_routes_are_registered_before_the_bare_slug_route(decorator):
    assert decorator in _UI_PY
    assert _UI_PY.index(decorator) < _UI_PY.index("def section_page(")


# ---------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_history_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
