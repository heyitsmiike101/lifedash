"""Two devices, one note, both typing.

test_phase47_sync.py already covers the OLD editor endpoint's rule: refuse a
stale save, never merge it. That rule does not change here and this file does
not touch it -- /ui/notes/{id}/edit still refuses. What changes is that there
is now a SECOND way to save a note, /ui/notes/{id}/collab/sync, whose whole
purpose is to do the thing /edit deliberately does not: reconcile two bodies
that both moved, because on a device polling every 1.2s a "somebody else
wrote first" answer would just be a conflict popup every few seconds, not a
useful thing to ask a person to look at.

Two kinds of tests. merge3 is a pure function over three strings and gets a
plain unit battery with no server involved -- it is the part of this feature
where getting a single case wrong loses a paragraph, so it is tested harder
than anything else here. Everything else goes through the real route, because
locking, persistence and the JSON shape are only proven by actually calling
it.
"""

from __future__ import annotations

import threading
import time

from app.db import SessionLocal
from app.services import collab as collab_svc
from app.services.collab import merge3

# ------------------------------------------------------------------ merge3
#
# No client fixture anywhere in this section: merge3 takes three strings and
# returns one, and every case below is checkable without a database, a
# session or an HTTP request.


def test_disjoint_line_edits_both_survive():
    base = "line1\nline2\nline3\nline4\nline5"
    mine = "MINE1\nline2\nline3\nline4\nline5"
    theirs = "line1\nline2\nline3\nline4\nTHEIRS5"
    assert merge3(base, mine, theirs) == "MINE1\nline2\nline3\nline4\nTHEIRS5"


def test_edit_vs_untouched_the_edit_wins():
    base = "a\nb\nc"
    edited = "a\nB\nc"
    # theirs untouched -> mine's edit survives
    assert merge3(base, edited, base) == "a\nB\nc"
    # mine untouched -> theirs' edit survives
    assert merge3(base, base, edited) == "a\nB\nc"


def test_identical_edits_land_once():
    base = "a\nb\nc"
    same = "a\nB\nc"
    assert merge3(base, same, same) == "a\nB\nc"


def test_same_line_contested_incoming_wins_rest_of_doc_intact():
    base = "a\nb\nc\nd"
    mine = "a\nMINE\nc\nd"
    theirs = "a\nTHEIRS\nc\nd"
    out = merge3(base, mine, theirs)
    assert out == "a\nMINE\nc\nd"
    assert "THEIRS" not in out
    # the rest of the document is untouched either way
    assert out.startswith("a\n") and out.endswith("\nc\nd")


def test_insert_vs_insert_at_the_same_gap_both_survive_theirs_first():
    base = "a\nb"
    mine = "MINE-LINE\na\nb"    # inserted before line 1 -- gap 0
    theirs = "THEIRS-LINE\na\nb"  # inserted at the same gap
    assert merge3(base, mine, theirs) == "THEIRS-LINE\nMINE-LINE\na\nb"


def test_append_at_end_by_both_survives_theirs_first():
    base = "a\nb"
    mine = "a\nb\nmine-tail"
    theirs = "a\nb\ntheirs-tail"
    assert merge3(base, mine, theirs) == "a\nb\ntheirs-tail\nmine-tail"


def test_delete_vs_edit_of_same_line_incoming_wins_mine_deleted():
    base = "a\nb\nc"
    mine = "a\nc"          # mine deleted line "b"
    theirs = "a\nB-edit\nc"  # theirs edited it instead
    assert merge3(base, mine, theirs) == "a\nc"


def test_delete_vs_edit_of_same_line_incoming_wins_mine_edited():
    base = "a\nb\nc"
    mine = "a\nB-edit\nc"  # mine edited it
    theirs = "a\nc"        # theirs deleted it
    assert merge3(base, mine, theirs) == "a\nB-edit\nc"


def test_empty_base_both_type_survives_per_gap_rule():
    mine = "mine text"
    theirs = "theirs text"
    assert merge3("", mine, theirs) == "theirs text\nmine text"


def test_multiline_paste_vs_a_distant_edit():
    base = "\n".join(f"line{i}" for i in range(10))
    mine_lines = ["PASTE-A", "PASTE-B", "PASTE-C"] + [f"line{i}" for i in range(1, 10)]
    mine = "\n".join(mine_lines)
    theirs_lines = [f"line{i}" for i in range(9)] + ["line9-edited"]
    theirs = "\n".join(theirs_lines)
    out = merge3(base, mine, theirs)
    assert "PASTE-A" in out and "PASTE-B" in out and "PASTE-C" in out
    assert "line9-edited" in out


def test_unchanged_and_unchanged_returns_theirs_verbatim():
    base = "a\nb\nc"
    changed = "a\nB\nc"
    # mine untouched (== base) -> result is theirs, verbatim
    assert merge3(base, base, changed) == changed
    # theirs untouched (== base) -> result is mine, verbatim
    assert merge3(base, changed, base) == changed
    # nobody touched anything -> base, verbatim
    assert merge3(base, base, base) == base


def test_a_500_line_body_with_two_distant_edits_merges_fast():
    base_lines = [f"line {i}" for i in range(500)]
    mine_lines = list(base_lines)
    mine_lines[5] = "mine edit near the top"
    theirs_lines = list(base_lines)
    theirs_lines[490] = "theirs edit near the bottom"

    start = time.monotonic()
    out = merge3("\n".join(base_lines), "\n".join(mine_lines), "\n".join(theirs_lines))
    elapsed = time.monotonic() - start

    assert "mine edit near the top" in out
    assert "theirs edit near the bottom" in out
    assert elapsed < 0.05, f"merge3 took {elapsed * 1000:.1f}ms on 500 lines"


# -------------------------------------------------------------- the route


def _note(client, body="hello", title=None):
    payload = {"body": body}
    if title is not None:
        payload["title"] = title
    r = client.post("/api/v1/notes", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _sync(client, note_id, device_id, **kwargs):
    payload = {
        "device_id": device_id, "name": kwargs.pop("name", device_id),
        "base_version": kwargs.pop("base_version", 0),
        "body": kwargs.pop("body", None),
        "caret": kwargs.pop("caret", None),
        "closing": kwargs.pop("closing", False),
    }
    payload.update(kwargs)
    return client.post(f"/ui/notes/{note_id}/collab/sync", json=payload)


def test_join_returns_version_1_canonical_body_and_no_cursors(client):
    note = _note(client, body="hello world")
    r = _sync(client, note["id"], "devA", name="Alice", base_version=0)
    assert r.status_code == 200
    data = r.json()
    assert data["version"] == 1
    assert data["body"] == "hello world"
    assert data["cursors"] == []
    assert data["gone"] is False
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_push_from_a_is_seen_by_b_on_the_next_pull(client):
    note = _note(client, body="original")
    nid = note["id"]

    rA = _sync(client, nid, "devA", name="A", base_version=1, body="original, edited by A")
    assert rA.status_code == 200
    assert rA.json()["version"] == 2
    # An uncontested push gets null back: A already has the words it just sent.
    assert rA.json()["body"] is None

    rB = _sync(client, nid, "devB", name="B", base_version=1, body=None)
    dataB = rB.json()
    assert dataB["version"] == 2
    assert dataB["body"] == "original, edited by A"
    client.delete(f"/api/v1/notes/{nid}")


def test_concurrent_pushes_at_the_same_base_both_land_and_b_is_rebased(client):
    body0 = "\n".join(f"line{i}" for i in range(1, 6))  # line1..line5
    note = _note(client, body=body0)
    nid = note["id"]

    lines = body0.splitlines()
    a_lines = list(lines)
    a_lines[0] = "A-changed-line1"
    rA = _sync(client, nid, "devA", name="A", base_version=1, body="\n".join(a_lines))
    assert rA.json()["version"] == 2

    b_lines = list(lines)
    b_lines[4] = "B-changed-line5"
    rB = _sync(client, nid, "devB", name="B", base_version=1, body="\n".join(b_lines))
    dataB = rB.json()
    assert dataB["version"] == 3
    assert dataB["rebased"] is True
    assert "A-changed-line1" in dataB["body"]
    assert "B-changed-line5" in dataB["body"]
    client.delete(f"/api/v1/notes/{nid}")


def test_cursors_are_reported_to_others_and_vanish_on_close(client):
    note = _note(client, body="x")
    nid = note["id"]

    rA = _sync(client, nid, "devA", name="Alice", base_version=1, caret={"block": 2, "offset": 5})
    assert rA.status_code == 200

    rB = _sync(client, nid, "devB", name="Bob", base_version=1)
    cursors = rB.json()["cursors"]
    assert len(cursors) == 1
    assert cursors[0]["name"] == "Alice"
    assert cursors[0]["block"] == 2
    assert cursors[0]["offset"] == 5
    assert isinstance(cursors[0]["color"], str) and cursors[0]["color"]

    # A closes the tab.
    rA_close = _sync(client, nid, "devA", name="Alice", base_version=1, closing=True)
    assert rA_close.status_code == 200

    rB_after = _sync(client, nid, "devB", name="Bob", base_version=1)
    assert rB_after.json()["cursors"] == []
    client.delete(f"/api/v1/notes/{nid}")


def test_title_and_tags_pass_through_as_last_write_wins(client):
    note = _note(client, body="body text", title="old title")
    nid = note["id"]

    r = _sync(
        client, nid, "devA", name="A", base_version=1,
        title="new title", tags=["alpha", "beta"],
    )
    assert r.status_code == 200
    # Title/tags alone do not move the body's merge version.
    assert r.json()["version"] == 1

    got = client.get(f"/api/v1/notes/{nid}").json()
    assert got["title"] == "new title"
    assert set(got["tags"]) >= {"alpha", "beta"}
    client.delete(f"/api/v1/notes/{nid}")


def test_an_external_write_is_folded_into_the_next_sync(client):
    note = _note(client, body="start")
    nid = note["id"]

    # Join first, so a session exists to have something folded into it.
    joined = _sync(client, nid, "devA", name="A", base_version=0)
    assert joined.json()["version"] == 1

    # An agent (or the old non-collab editor) writes the note directly.
    patched = client.patch(f"/api/v1/notes/{nid}", json={"body": "changed via the API"})
    assert patched.status_code == 200

    r = _sync(client, nid, "devA", name="A", base_version=1)
    data = r.json()
    assert data["body"] == "changed via the API"
    assert data["version"] == 2
    client.delete(f"/api/v1/notes/{nid}")


def test_lost_base_reports_the_flag_and_applies_nothing(client):
    note = _note(client, body="original")
    nid = note["id"]

    r = _sync(client, nid, "devA", name="A", base_version=999, body="an orphaned edit")
    data = r.json()
    assert data["lost_base"] is True

    still = client.get(f"/api/v1/notes/{nid}").json()
    assert still["body"] == "original"
    client.delete(f"/api/v1/notes/{nid}")


def test_sync_against_a_deleted_note_is_404(client):
    note = _note(client)
    nid = note["id"]
    client.delete(f"/api/v1/notes/{nid}")

    r = _sync(client, nid, "devA", name="A", base_version=0)
    assert r.status_code == 404


def test_bad_payloads_are_rejected(client):
    note = _note(client)
    nid = note["id"]

    # Missing device_id.
    r1 = client.post(
        f"/ui/notes/{nid}/collab/sync",
        json={"name": "A", "base_version": 0, "body": None, "closing": False},
    )
    assert r1.status_code == 422

    # body of the wrong type.
    r2 = client.post(
        f"/ui/notes/{nid}/collab/sync",
        json={"device_id": "devA", "name": "A", "base_version": 0, "body": 12345, "closing": False},
    )
    assert r2.status_code == 422

    # A body far past the cap.
    huge = "x" * (10 * 1024 * 1024)
    r3 = client.post(
        f"/ui/notes/{nid}/collab/sync",
        json={"device_id": "devA", "name": "A", "base_version": 0, "body": huge, "closing": False},
    )
    assert r3.status_code == 413

    client.delete(f"/api/v1/notes/{nid}")


def test_pulse_carries_editing_presence_and_it_expires(client, monkeypatch):
    note = _note(client)
    nid = note["id"]

    _sync(client, nid, "devA", name="Presence Al", base_version=0)

    pulse = client.get("/ui/notes/pulse").json()
    assert pulse.get("editing", {}).get(str(nid)) == ["Presence Al"]

    # Expire the cursor without sleeping eight real seconds for it.
    monkeypatch.setattr(collab_svc, "CURSOR_TTL_S", 0)
    time.sleep(0.01)

    pulse_after = client.get("/ui/notes/pulse").json()
    assert str(nid) not in pulse_after.get("editing", {})
    client.delete(f"/api/v1/notes/{nid}")


def test_adjacent_lines_edited_by_two_people_both_survive():
    """The bug the first build shipped: hunks that merely TOUCH in base
    coordinates ([2,3) and [3,4) -- two people editing neighbouring table
    rows) were grouped into one contested region, "mine wins" was applied to
    the union, and the second person's row vanished. Adjacency is not
    overlap: no shared base line, no contest."""
    base = "| a |\n| - |\n| 1 |\n| 3 |"
    mine = base.replace("| 1 |", "| X |")
    theirs = base.replace("| 3 |", "| Y |")
    assert collab_svc.merge3(base, mine, theirs) == "| a |\n| - |\n| X |\n| Y |"


def test_the_winner_keeps_its_untouched_lines_inside_a_contested_region():
    """When the LOSER's hunk is what stretched the region, the winner's
    replacement must be its full view of that region -- base lines it never
    touched included. Emitting only the winner's own hunk content (the first
    build) threw away lines BOTH sides had left alone."""
    base = "a\nb\nc\nd\ne"
    mine = "a\nB\nc\nd\ne"          # touches only line b
    theirs = "a\nx\ny\nz\ne"        # rewrites b..d, stretching the region
    got = collab_svc.merge3(base, mine, theirs)
    assert "B" in got
    assert "c" in got and "d" in got, "mine never touched c or d; they stay"


def test_no_line_untouched_by_both_sides_is_ever_lost():
    """A property, not an example: whatever the merge decides about contested
    lines, a line NEITHER side touched is not the merge's to spend. Three
    hundred random trials; deterministic seed so a failure is reproducible."""
    import random

    rng = random.Random(7)
    for _ in range(300):
        base = [f"line{i}" for i in range(12)]
        mine, theirs = list(base), list(base)
        mtouch = set(rng.sample(range(12), 3))
        ttouch = set(rng.sample(range(12), 3))
        for i in mtouch:
            mine[i] = f"M{i}"
        for i in ttouch:
            theirs[i] = f"T{i}"
        got = collab_svc.merge3("\n".join(base), "\n".join(mine), "\n".join(theirs))
        for i in set(range(12)) - mtouch - ttouch:
            assert f"line{i}" in got


def test_closing_with_a_dirty_body_pushes_and_still_leaves(client):
    """A tab flushes its last edit on the way out. That final sync carries
    closing=True AND a body -- the edit must land, and the cursor must NOT be
    re-registered by the push path, or the device haunts the cursor list for
    a TTL after it is gone."""
    note = client.post("/api/v1/notes", json={"title": "ghost", "body": "a"}).json()
    try:
        join = client.post(f"/ui/notes/{note['id']}/collab/sync", json={
            "device_id": "leaver", "name": "Leaver", "base_version": 0,
            "body": None, "caret": None, "closing": False,
        }).json()
        r = client.post(f"/ui/notes/{note['id']}/collab/sync", json={
            "device_id": "leaver", "name": "Leaver",
            "base_version": join["version"], "body": "a\nfinal words",
            "caret": None, "closing": True,
        }).json()
        assert r.get("lost_base") is not True
        watcher = client.post(f"/ui/notes/{note['id']}/collab/sync", json={
            "device_id": "watcher", "name": "W", "base_version": 0,
            "body": None, "caret": None, "closing": False,
        }).json()
        assert "final words" in watcher["body"], "the parting edit landed"
        assert watcher["cursors"] == [], "and the leaver is gone, not a ghost"
    finally:
        # "watcher" never sent its OWN closing sync, so without this its
        # cursor sits in the in-memory session (collab.py's presence has no
        # idea the note below is about to go) until CURSOR_TTL_S expires --
        # up to 8 real seconds during which /ui/notes/pulse's `editing` map
        # would report a device watching a note this test already deleted,
        # to whichever test happens to run next. Same courtesy "leaver"
        # already showed above.
        client.post(f"/ui/notes/{note['id']}/collab/sync", json={
            "device_id": "watcher", "name": "W", "base_version": 0,
            "body": None, "caret": None, "closing": True,
        })
        client.delete(f"/api/v1/notes/{note['id']}")


# ------------------------------------------------------------- the long-poll
#
# wait=True turns an otherwise-empty answer into a park on the session's
# Condition instead of an immediate return -- see handle_sync's own wait loop.
# Every test below patches WAIT_TIMEOUT_S and/or WAIT_DB_RECHECK_S down to
# something a test suite can afford to actually sit through; the module
# defaults (20s / 2.0s) are sized for a browser tab, not a pytest run.


def test_wait_with_nothing_new_returns_after_the_timeout_unchanged(client, monkeypatch):
    monkeypatch.setattr(collab_svc, "WAIT_TIMEOUT_S", 0.5)
    note = _note(client, body="hello")
    nid = note["id"]
    joined = _sync(client, nid, "devA", name="A", base_version=0)
    assert joined.json()["version"] == 1

    start = time.monotonic()
    r = _sync(client, nid, "devA", name="A", base_version=1, wait=True)
    elapsed = time.monotonic() - start

    assert r.status_code == 200
    data = r.json()
    assert data["version"] == 1
    assert data["body"] is None
    # Comfortably past the patched timeout (proves it actually waited, not
    # returned instantly) and comfortably under any reasonable test budget.
    assert 0.4 <= elapsed < 3.0, f"waited {elapsed:.2f}s"
    client.delete(f"/api/v1/notes/{nid}")


def test_capacity_refusal_returns_immediately_instead_of_waiting(client, monkeypatch):
    """MAX_WAITERS_PER_NOTE=0: a wait=True sync never even enters the wait
    branch -- see handle_sync's guard -- and the client is left to fall back
    to interval polling on its own rather than take a thread here."""
    monkeypatch.setattr(collab_svc, "MAX_WAITERS_PER_NOTE", 0)
    monkeypatch.setattr(collab_svc, "WAIT_TIMEOUT_S", 5)
    note = _note(client, body="x")
    nid = note["id"]
    joined = _sync(client, nid, "devA", name="A", base_version=0)
    assert joined.json()["version"] == 1

    start = time.monotonic()
    r = _sync(client, nid, "devA", name="A", base_version=1, wait=True)
    elapsed = time.monotonic() - start

    assert r.status_code == 200
    assert elapsed < 1.0, f"capacity refusal took {elapsed:.2f}s -- should be immediate"
    client.delete(f"/api/v1/notes/{nid}")


def test_a_push_wakes_a_waiting_pull_within_the_timeout(client, monkeypatch):
    """The core claim of the whole redesign, proven at the service layer with
    a real second thread and a real second db session -- not just through the
    route -- so this is also the test that proves the lock/Condition
    interplay itself: thread A parks inside `with sess.lock:` via cond.wait
    (which releases the lock for the duration), the main thread's push takes
    the SAME lock, merges, bumps the version, and notifies; A's cond.wait
    wakes, reacquires the lock, sees the version moved, and returns B's
    words."""
    monkeypatch.setattr(collab_svc, "WAIT_TIMEOUT_S", 5)
    note = _note(client, body="hello")
    nid = note["id"]
    joined = _sync(client, nid, "devA", name="A", base_version=0)
    assert joined.json()["version"] == 1

    holder: dict = {}

    def waiter() -> None:
        db = SessionLocal()
        try:
            holder["data"] = collab_svc.handle_sync(
                db, nid, device_id="devA", name="A", base_version=1,
                body=None, caret=None, closing=False, wait=True,
            )
        finally:
            db.close()

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.2)

    db_b = SessionLocal()
    try:
        pushed = collab_svc.handle_sync(
            db_b, nid, device_id="devB", name="B", base_version=1,
            body="hello, edited by B", caret=None, closing=False, wait=False,
        )
        assert pushed["version"] == 2
    finally:
        db_b.close()

    thread.join(timeout=3)
    assert not thread.is_alive(), "the waiter never woke up"
    data = holder["data"]
    assert data["version"] == 2
    assert data["body"] == "hello, edited by B"
    client.delete(f"/api/v1/notes/{nid}")


def test_a_caret_content_change_wakes_a_waiter_but_a_heartbeat_does_not(client, monkeypatch):
    monkeypatch.setattr(collab_svc, "WAIT_TIMEOUT_S", 5)
    note = _note(client, body="x")
    nid = note["id"]
    _sync(client, nid, "devA", name="A", base_version=0)
    _sync(client, nid, "devB", name="B", base_version=1, caret={"block": 0, "offset": 0})

    holder: dict = {}

    def waiter() -> None:
        r = _sync(
            client, nid, "devA", name="A", base_version=1,
            caret={"block": 0, "offset": 0}, wait=True,
        )
        holder["data"] = r.json()

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.2)

    # A pure heartbeat from B: the exact same block/offset re-sent. The
    # cursor dict content is unchanged (only `seen` moves), so this must NOT
    # notify -- see handle_sync's content_changed check.
    _sync(client, nid, "devB", name="B", base_version=1, caret={"block": 0, "offset": 0})
    time.sleep(0.3)
    assert thread.is_alive(), "a heartbeat with no content change woke the waiter"

    # Now B's caret actually moves -- this must wake A well inside the 5s
    # patched timeout.
    _sync(client, nid, "devB", name="B", base_version=1, caret={"block": 2, "offset": 5})
    thread.join(timeout=3)
    assert not thread.is_alive(), "a real cursor move never woke the waiter"
    cursors = holder["data"]["cursors"]
    assert len(cursors) == 1
    assert cursors[0]["block"] == 2 and cursors[0]["offset"] == 5
    client.delete(f"/api/v1/notes/{nid}")


def test_an_external_write_wakes_a_waiter_via_the_periodic_db_recheck(client, monkeypatch):
    """Nothing about an agent's PATCH to /api/v1/notes/{id} ever touches
    collab.py, so nothing calls notify_all() for it -- the waiter's own
    periodic recheck (WAIT_DB_RECHECK_S, patched down here so the test does
    not have to sit through the real 2s) is the only thing that can notice
    it, by going and looking at the database itself."""
    monkeypatch.setattr(collab_svc, "WAIT_TIMEOUT_S", 5)
    monkeypatch.setattr(collab_svc, "WAIT_DB_RECHECK_S", 0.3)
    note = _note(client, body="start")
    nid = note["id"]
    joined = _sync(client, nid, "devA", name="A", base_version=0)
    assert joined.json()["version"] == 1

    holder: dict = {}

    def waiter() -> None:
        r = _sync(client, nid, "devA", name="A", base_version=1, wait=True)
        holder["data"] = r.json()

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.1)

    patched = client.patch(f"/api/v1/notes/{nid}", json={"body": "changed via the API"})
    assert patched.status_code == 200

    thread.join(timeout=3)
    assert not thread.is_alive(), "the waiter never noticed the external write"
    data = holder["data"]
    assert data["body"] == "changed via the API"
    assert data["version"] == 2
    client.delete(f"/api/v1/notes/{nid}")
