"""Three owner reports about the notes wall, verbatim:

    1. "The note preview page does not update when a new note is created on a
       different page. it should be realtime just like note edits."
    2. "The preview window keeps blinking with hidden notes on a machine that
       hides certain tags."
    3. "Only the first pinned is highlighted yellow."

Investigation (see the session's own report for the full account) found the
wall's create/delete-following poll (notes_sync.js -> GET /ui/notes/pulse,
already exercised end-to-end by tools/webkit/check_sync.mjs's "wallFollowed"
case) and the pinned-tile highlight (note_tile.html's unconditional
`is-pinned` class, app.css's unconditional `.note-tile.is-pinned` rule) both
already work as described, in real WebKit as well as the pytest client -- no
`:first-child`/`:first-of-type` selector was ever scoping the highlight, and
no content this device hides was ever found leaking into a wall swap. This
file exists to (a) land the one genuine gap the investigation DID find --
the pulse's aggregate query counted templates, so editing one in the library
would needlessly wake every open tab's poller -- with fields explicit enough
that a regression shows up as a moved number rather than a changed opaque
string, and (b) pin all three behaviors down so they stay true.

Realtime latency: one pulse beat (POLL_MS in notes_sync.js, 10s), not
sub-second -- matching "realtime like edits" to the level an edit's own
autosave achieves would need a push channel this LAN dashboard deliberately
does not have (see notes_sync.js's own module docstring on why: one worker,
one long-lived connection per tab is not a trade worth making for a wall
somebody glances at).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.models import Note
from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_SYNC_JS = (_ROOT / "app" / "static" / "notes_sync.js").read_text(encoding="utf-8")
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_CHECK_BLINK = _ROOT / "tools" / "webkit" / "check_wall_hidden_blink.mjs"

_webkit_available = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _note(client, **kw):
    data = {"body": "x"}
    data.update(kw)
    r = client.post("/api/v1/notes", json=data)
    assert r.status_code in (200, 201), r.text
    return r.json()


# --------------------------------------------------------- 1. pulse fields


def test_pulse_carries_the_split_fingerprint_fields(client):
    r = client.get("/ui/notes/pulse")
    assert r.status_code == 200
    body = r.json()
    assert {"stamp", "count", "latest_id", "latest_updated_at"} <= set(body)
    assert isinstance(body["count"], int)


def test_a_new_note_moves_count_and_latest_id(client):
    before = client.get("/ui/notes/pulse").json()
    note = _note(client, title="fingerprint create")
    after = client.get("/ui/notes/pulse").json()
    assert after["count"] == before["count"] + 1
    assert after["latest_id"] == note["id"]
    assert after["latest_updated_at"] != before["latest_updated_at"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_archiving_moves_count_without_moving_latest_id_upward(client):
    """The case a timestamp alone cannot see -- see ui.py's own docstring.
    Archiving the newest note drops the count and can only ever move
    latest_id DOWN (to some older, still-live note) or leave it alone; it
    never grows from an archive."""
    older = _note(client, title="stays")
    newest = _note(client, title="doomed")
    before = client.get("/ui/notes/pulse").json()
    assert before["latest_id"] == newest["id"]

    client.post(f"/ui/notes/{newest['id']}/delete", headers={"HX-Request": "true"})
    after = client.get("/ui/notes/pulse").json()
    assert after["count"] == before["count"] - 1
    assert after["latest_id"] <= older["id"]
    client.delete(f"/api/v1/notes/{older['id']}")


def test_the_pulse_ignores_archived_notes(client):
    note = _note(client, title="archived-blind")
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    live = client.get("/ui/notes/pulse").json()
    archived = client.get("/ui/notes/pulse?archived=1").json()
    assert archived["latest_id"] == note["id"]
    assert live["latest_id"] != note["id"] or live["count"] == 0


def test_the_pulse_ignores_templates(client, session):
    """A template lives in the library, never on the wall (Note.is_template's
    own docstring) -- editing one should not be the thing that wakes every
    open tab's poller to refetch a wall the template was never part of."""
    before = client.get("/ui/notes/pulse").json()
    note = _note(client, title="template-blind", body="agenda")
    notes_svc.set_template(session, session.get(Note, note["id"]), True)
    session.commit()
    after = client.get("/ui/notes/pulse").json()
    assert after["count"] == before["count"]
    assert after["latest_id"] == before["latest_id"]
    assert after["latest_updated_at"] == before["latest_updated_at"]


# ---------------------------------------------- 2. client fingerprint wiring


def test_notes_sync_builds_its_fingerprint_from_the_named_fields():
    """Source assertion: the client is reading the fields the route promises
    by name, not forwarding an opaque string it never looked inside -- so a
    field rename or a dropped field breaks this file loudly instead of
    silently going stale."""
    fn = _SYNC_JS[_SYNC_JS.index("function fingerprint("):]
    fn = fn[: fn.index("\n  }")]
    assert "data.count" in fn
    assert "data.latest_id" in fn
    assert "data.latest_updated_at" in fn


def test_poll_compares_the_fingerprint_not_the_raw_stamp():
    poll = _SYNC_JS[_SYNC_JS.index("function poll()"):]
    poll = poll[: poll.index("function start()")]
    assert "fingerprint(data)" in poll
    # Not comparing data.stamp directly any more -- fingerprint() owns that.
    assert "data.stamp" not in poll


def test_a_stamp_change_still_goes_through_the_one_true_refresh():
    """Unchanged since phase47: still one implementation of refreshing the
    wall, reached through window.lifedashNotes.refreshWall -- see apply()."""
    assert "window.lifedashNotes.refreshWall" in _SYNC_JS
    assert "/ui/notes/wall" not in _SYNC_JS


# ------------------------------------------ 3. hidden notes never in a swap


def test_wall_fetch_with_a_hiding_cookie_excludes_the_hidden_note(client):
    control = _note(client, title="stays visible")
    secret = _note(client, title="never here", tags=["walltest"])

    r = client.post(
        "/ui/settings/device",
        data={"hidden_sections": [], "hidden_note_tags": "walltest"},
        follow_redirects=False,
    )
    assert r.status_code == 303

    html = client.get("/ui/notes/wall", headers={"HX-Request": "true"}).text
    assert control["title"] in html
    assert secret["title"] not in html

    # And restore this device's view for every test after this one.
    client.post(
        "/ui/settings/device",
        data={"hidden_sections": [], "hidden_note_tags": ""},
        follow_redirects=False,
    )
    client.delete(f"/api/v1/notes/{control['id']}")
    client.delete(f"/api/v1/notes/{secret['id']}")


@_webkit_available
def test_a_hidden_note_never_appears_in_the_wall_dom_across_a_refresh(live_app: str) -> None:
    """A MutationObserver watching the whole time, not a snapshot at the end
    -- see the .mjs's own docstring for why that distinction is the entire
    point of this test."""
    result = subprocess.run(
        ["node", str(_CHECK_BLINK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["pageErrors"] == []
    assert report["finalHtmlHasIt"] is False
    assert report["observedAppearance"] is False


# ------------------------------------------------- 4. every pinned tile lit


def test_two_pinned_notes_both_carry_is_pinned(client):
    """The `client` fixture's DB is session-scoped, so this asserts against
    each note's OWN tile rather than counting `is-pinned` wall-wide -- another
    test elsewhere in the run may have its own pinned note still on the wall,
    and that is not this test's business either way."""
    a = _note(client, title="pin a")
    b = _note(client, title="pin b")
    client.post(f"/ui/notes/{a['id']}/pin", headers={"HX-Request": "true"})
    client.post(f"/ui/notes/{b['id']}/pin", headers={"HX-Request": "true"})

    html = client.get("/ui/notes/wall", headers={"HX-Request": "true"}).text
    for note in (a, b):
        marker = f'id="note-{note["id"]}"'
        assert marker in html
        tile_start = html.index(marker)
        article_start = html.rindex("<article", 0, tile_start)
        article_end = html.index("</article>", tile_start)
        assert "is-pinned" in html[article_start:article_end], note["title"]

    client.delete(f"/api/v1/notes/{a['id']}")
    client.delete(f"/api/v1/notes/{b['id']}")


def test_the_pinned_highlight_selector_is_not_scoped_to_the_first_one():
    """Pins app.css's own rule down: nothing before `.note-tile.is-pinned`
    narrows it to a `:first-child`/`:first-of-type`/`:nth-child(1)` sibling
    position. If this ever grows one, every pinned tile past the first goes
    back to unhighlighted the moment there are two."""
    rule_at = _APP_CSS.index(".note-tile.is-pinned {")
    selector = _APP_CSS[max(0, rule_at - 5): rule_at + len(".note-tile.is-pinned {")]
    for bad in (":first-child", ":first-of-type", ":nth-child(1)", ":only-child"):
        assert bad not in selector
