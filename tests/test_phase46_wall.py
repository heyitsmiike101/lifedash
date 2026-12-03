"""The tile always shows the last thing that was saved.

Reported as "sometimes after a note is updated, the preview doesn't update",
and "sometimes" is again the interesting word. Two mechanisms, neither of them
reliable enough to notice on purpose:

* The wall the editor holds on to was whatever response LANDED last, not
  whatever write was SENT last. Two saves in flight and a slow first one, and
  the tile was rebuilt from the older of the two -- missing the edit that came
  after it.
* When the last save failed outright there was no held wall at all, and
  closing simply left whatever the tile said before.

The first is fixed by sequence-numbering the writes; the second by asking the
server for the wall when nothing is held but something was written.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


def _region(name: str) -> str:
    start = _NOTES_JS.index(name)
    depth, i, started = 0, start, False
    while i < len(_NOTES_JS):
        if _NOTES_JS[i] == "{":
            depth += 1
            started = True
        elif _NOTES_JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return _NOTES_JS[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


# ------------------------------------------------------------- the route


def _note(client, body="first"):
    r = client.post("/api/v1/notes", json={"title": "wall test", "body": body})
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_the_wall_can_be_asked_for(client):
    note = _note(client)
    r = client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "wall test" in r.text
    client.delete(f"/api/v1/notes/{note['id']}")


def test_it_carries_the_filter_it_was_given(client):
    keep = client.post("/api/v1/notes",
                       json={"title": "tagged one", "body": "x", "tags": ["wallfilter"]}).json()
    other = client.post("/api/v1/notes", json={"title": "untagged one", "body": "y"}).json()

    r = client.get("/ui/notes/wall?tag=wallfilter", headers={"HX-Request": "true"})
    assert "tagged one" in r.text
    assert "untagged one" not in r.text

    client.delete(f"/api/v1/notes/{keep['id']}")
    client.delete(f"/api/v1/notes/{other['id']}")


def test_the_archive_is_a_wall_too(client):
    """The filters the editor sends come off two bare hidden inputs at the
    top of #notes-wall, which the archive view does not have -- so without
    its own flag a refresh would swap the archive out for the live wall."""
    note = _note(client, body="archive me")
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})

    live = client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    assert "archive me" not in live.text

    archived = client.get("/ui/notes/wall?archived=1", headers={"HX-Request": "true"})
    assert "archive me" in archived.text


def test_a_person_who_typed_the_url_gets_the_page(client):
    """Not the bare partial, which would be a wall with no page around it."""
    r = client.get("/ui/notes/wall", follow_redirects=False)
    assert r.status_code in (200, 302, 303, 307)
    if r.status_code == 200:
        assert "HX-Redirect" in r.headers or "<html" in r.text.lower()


def test_it_does_not_write_anything(client):
    """A GET that changed something would be a GET that a browser prefetch
    could fire. Same note, same updated_at, after asking twice."""
    note = _note(client, body="unchanged")
    before = client.get("/api/v1/notes").json()
    client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    after = client.get("/api/v1/notes").json()
    assert before == after
    client.delete(f"/api/v1/notes/{note['id']}")


# ------------------------------------------------------------- the wiring


def test_the_newest_write_wins_not_the_newest_response():
    body = _region("function wirePanel(panel, opts)")
    assert "writeSeq" in body and "walledSeq" in body
    # Every place that sets pendingWall has to be behind the guard, or the one
    # that isn't becomes the way a stale wall gets through.
    for chunk in body.split("pendingWall = html")[:-1]:
        assert "seq < walledSeq" in chunk or "walledSeq = ++writeSeq" in chunk


def test_a_delete_outranks_a_straggling_save():
    """The wall a delete returns already has the note gone. A save that lands
    afterwards must not put it back on screen."""
    body = _region("function wirePanel(panel, opts)")
    assert "walledSeq = ++writeSeq" in body


def test_nothing_held_and_something_written_asks_the_server():
    body = _region("function applyPendingWall()")
    assert "writeSeq > 0" in body
    assert "refreshWall()" in body


def test_a_failed_refresh_leaves_the_wall_alone():
    """A stale tile is what we already had. Blanking the wall over a failed
    fetch would be worse than the bug being fixed."""
    body = _region("function refreshWall()")
    assert "catch" in body
    assert "innerHTML = \"\"" not in body


def test_the_refresh_keeps_the_view_it_is_refreshing():
    body = _region("function refreshWall()")
    assert "addWallFilters" in body
    assert "archived" in body
