"""A note open in two places stays in step -- and never loses a paragraph.

Two things were asked for and a third was found on the way.

Asked for: the wall should follow what another machine writes, and an open
note should follow it too. Found: `ui_edit_note` had no conflict check of any
kind, so the same note open on two machines was last-writer-wins with no
message. Both people typed, one of them lost everything, and nothing anywhere
said so. That is fixed here rather than filed, because a sync feature that made
two machines edit the same note MORE often would have made it worse.

The rule is refuse, never merge. Merging two markdown bodies nobody asked to
have merged is how a paragraph disappears and is never traced.
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_sync.mjs"
_SYNC_JS = (_ROOT / "app" / "static" / "notes_sync.js").read_text(encoding="utf-8")


# --------------------------------------------------------------- the pulse


def _note(client, title="pulse note", body="x"):
    return client.post("/api/v1/notes", json={"title": title, "body": body}).json()


def test_the_pulse_is_small_and_says_when(client):
    r = client.get("/ui/notes/pulse")
    assert r.status_code == 200
    # `stamp` is the original opaque fingerprint; `count`/`latest_id`/
    # `latest_updated_at` are the same three numbers split out (phase97) so a
    # client can watch one move without parsing the others.
    assert set(r.json()) == {"stamp", "count", "latest_id", "latest_updated_at"}
    assert "|" in r.json()["stamp"]


def test_an_edit_moves_it(client):
    note = _note(client)
    before = client.get("/ui/notes/pulse").json()["stamp"]
    client.patch(f"/api/v1/notes/{note['id']}", json={"body": "changed"})
    assert client.get("/ui/notes/pulse").json()["stamp"] != before
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_new_note_moves_it(client):
    before = client.get("/ui/notes/pulse").json()["stamp"]
    note = _note(client, title="brand new")
    assert client.get("/ui/notes/pulse").json()["stamp"] != before
    client.delete(f"/api/v1/notes/{note['id']}")


def test_archiving_moves_it_too(client):
    """The case a timestamp alone cannot see. max(updated_at) goes BACKWARDS
    when the most recently touched note is the one that just left -- the new
    maximum is some older note -- so a client watching only for "is this
    different from what I had" would read a deletion as nothing happening. The
    count is what makes it visible."""
    note = _note(client, title="doomed")
    before = client.get("/ui/notes/pulse").json()["stamp"]
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    assert client.get("/ui/notes/pulse").json()["stamp"] != before


def test_reading_does_not_move_it(client):
    _note(client)
    first = client.get("/ui/notes/pulse").json()["stamp"]
    client.get("/notes")
    client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    assert client.get("/ui/notes/pulse").json()["stamp"] == first


def test_the_archive_has_its_own_pulse(client):
    live = client.get("/ui/notes/pulse").json()["stamp"]
    archived = client.get("/ui/notes/pulse?archived=1").json()["stamp"]
    assert live != archived


# ------------------------------------------------------ refusing to overwrite


def _stamp(client, note_id: int) -> str:
    return client.get(f"/api/v1/notes/{note_id}").json()["updated_at"]


def test_a_stale_save_is_refused_and_changes_nothing(client):
    note = _note(client, title="contested", body="original")
    opened_at = _stamp(client, note["id"])

    # Somebody else writes. The pause is so the two writes are separated by
    # real time, the way two people on two machines are -- not so the check
    # will pass. The tolerance it has to clear is ten milliseconds.
    time.sleep(0.05)
    client.patch(f"/api/v1/notes/{note['id']}", json={"body": "written elsewhere"})

    r = client.post(
        f"/ui/notes/{note['id']}/edit",
        data={"body": "written here", "title": "contested", "tags": "",
              "base_updated_at": opened_at},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 409
    assert r.json()["conflict"] is True
    # And the other machine's work is still there, untouched.
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "written elsewhere"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_current_save_goes_through_and_says_what_it_wrote(client):
    note = _note(client, title="fine", body="original")
    r = client.post(
        f"/ui/notes/{note['id']}/edit",
        data={"body": "second draft", "title": "fine", "tags": "",
              "base_updated_at": _stamp(client, note["id"])},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    # The editor checks its NEXT save against this, not against what it opened.
    assert "HX-Note-Updated" in r.headers
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "second draft"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_two_saves_in_a_row_from_the_same_editor_both_land(client):
    """The header has to be believed. If the editor kept sending the stamp it
    opened with, its own second save would be refused as a conflict with its
    own first -- which would be the check making the app unusable alone."""
    note = _note(client, title="sequential", body="one")
    stamp = _stamp(client, note["id"])
    for text in ("two", "three", "four"):
        r = client.post(
            f"/ui/notes/{note['id']}/edit",
            data={"body": text, "title": "sequential", "tags": "",
                  "base_updated_at": stamp},
            headers={"HX-Request": "true"},
        )
        assert r.status_code == 200, text
        stamp = r.headers["HX-Note-Updated"]
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "four"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_save_with_no_claim_is_trusted_as_it_always_was(client):
    """The composer and the API do not track this, and an override after
    "keep mine" deliberately drops it. None of them may start failing."""
    note = _note(client, title="unclaimed", body="original")
    client.patch(f"/api/v1/notes/{note['id']}", json={"body": "written elsewhere"})
    r = client.post(
        f"/ui/notes/{note['id']}/edit",
        data={"body": "written anyway", "title": "unclaimed", "tags": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "written anyway"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_nonsense_is_not_treated_as_a_conflict(client):
    """A client sending garbage should find out by not working, not by having
    its writes silently rejected."""
    note = _note(client, title="garbage", body="original")
    r = client.post(
        f"/ui/notes/{note['id']}/edit",
        data={"body": "still written", "title": "garbage", "tags": "",
              "base_updated_at": "not a timestamp"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_write_a_moment_apart_still_counts_as_a_conflict(client):
    """The tolerance is ten milliseconds, and the number matters in both
    directions. It was a full second first, which is long enough to MISS a real
    conflict -- two machines saving inside the same second is not a corner
    case, it is exactly what "we were both editing this" looks like."""
    note = _note(client, title="close call", body="original")
    opened_at = _stamp(client, note["id"])
    a_moment_earlier = (
        datetime.fromisoformat(opened_at).replace(tzinfo=UTC) - timedelta(milliseconds=100)
    ).isoformat()

    r = client.post(
        f"/ui/notes/{note['id']}/edit",
        data={"body": "mine", "title": "close call", "tags": "",
              "base_updated_at": a_moment_earlier},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 409
    client.delete(f"/api/v1/notes/{note['id']}")


def test_one_note_can_be_asked_for_by_id(client):
    note = _note(client, title="by id")
    assert client.get(f"/api/v1/notes/{note['id']}").json()["title"] == "by id"
    assert client.get("/api/v1/notes/999999").status_code == 404
    client.delete(f"/api/v1/notes/{note['id']}")


def test_asking_for_a_note_by_id_did_not_swallow_the_tags_route(client):
    """Starlette matches in registration order. /notes/{note_id} declared above
    /notes/tags eats it -- "tags" is not an int, so it 422s rather than falling
    through. Same rule as section_page in routers/ui.py, and it was broken for
    exactly as long as it took to run this."""
    assert client.get("/api/v1/notes/tags").status_code == 200


# ---------------------------------------------------------------- the poller


def test_a_hidden_tab_polls_nothing():
    """On a phone this is the difference between a dashboard and something
    that eats the battery in a pocket."""
    assert "document.hidden" in _SYNC_JS
    assert "visibilitychange" in _SYNC_JS


def test_the_baseline_is_taken_on_load_not_on_the_first_tick():
    """Setting it on the first interval left a ten-second hole at the top of
    every page load: anything written during it was folded into the baseline as
    though it had always been there, and the wall sat stale until the next
    change came along."""
    start = _SYNC_JS[_SYNC_JS.index("function start()"):]
    start = start[:start.index("function stop()")]
    assert "poll();" in start


def test_it_will_not_pull_the_page_out_from_under_anybody():
    busy = _SYNC_JS[_SYNC_JS.index("function busy()"):]
    busy = busy[:busy.index("function apply()")]
    assert "note-modal" in busy          # a note is open
    assert "isContentEditable" in busy   # something is being typed
    assert "getSelection" in busy        # text is selected on the wall


def test_what_it_held_back_gets_applied_later():
    """A change dropped because the page was busy has to arrive when it is
    free, or "busy" quietly becomes "never"."""
    assert "stale = true" in _SYNC_JS
    assert "if (stale && !busy()) apply();" in _SYNC_JS


def test_there_is_one_implementation_of_refreshing_the_wall():
    """Two would be two places to forget the filters, and forgetting them
    dumps you out of a #tag view into every note you have ever written."""
    assert "window.lifedashNotes.refreshWall" in _SYNC_JS
    assert "/ui/notes/wall" not in _SYNC_JS


# ------------------------------------------------------------ two machines


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_two_machines_looking_at_the_same_notes(live_app: str) -> None:  # noqa: F811
    """Two real browser contexts against one server -- as close to "the laptop
    and the phone" as a test gets."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # The wall follows what the other machine writes.
    assert report["wallFollowed"] == {"before": False, "after": True}
    assert report["deletionFollowed"] is True

    # An idle open note just shows what they wrote. There is no work to lose,
    # so asking a question about it would be a question about nothing. Same
    # observable outcome collab.js gives it now, by a different mechanism --
    # see the comment on this case in check_sync.mjs.
    assert report["idleNoteFollowed"] is True
    assert report["idleNoteAskedAnyway"] is False

    # Two disjoint edits -- one typed, one an external write to a paragraph
    # the typing never touched -- both survive, and nobody is asked anything.
    # This USED to assert the opposite (asked True, tookTheirs False, a
    # conflict bar) back when the only way this app knew to reconcile two
    # writers was to refuse and ask. Collab replaces that refusal with an
    # actual merge for exactly this shape of edit -- see collab.py's module
    # docstring on why a line-level three-way merge, guided by visible
    # cursors, is the right amount of cleverness here -- and the bar staying
    # down for a disjoint edit is the improvement this feature exists to
    # make, not a regression in what got tested. The bar itself is still very
    # much alive; it just answers to lost_base now, see
    # test_phase60_collab_server.py, and to a genuinely unmergeable same-line
    # contest, which is no longer what this case is about (see the rewritten
    # case 4 in check_sync.mjs for exactly why it moved to a disjoint edit).
    assert report["contested"]["asked"] is False
    assert report["contested"]["keptMyWords"] is True
    assert report["contested"]["tookTheirs"] is True
    assert report["contestedStoredHasBoth"] is True
    assert report["keptMineWon"] is None

    # And nothing moves while the page is being used.
    assert report["heldWhileSelecting"] is True
    assert report["appliedAfterSelection"] is True
    assert report["pollsWhileHidden"] == 0
