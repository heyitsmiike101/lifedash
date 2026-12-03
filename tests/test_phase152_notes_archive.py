"""Phase 152 (slice 12B): a real Archive for notes, separate from Trash.

From note #47 (`feedback note`): "There should be an archive (separate of
trash) for notes ... they should always show in search." Two decisions
confirmed with the owner before this landed: the Archive gets its own browsable
page (like Trash), and a note already trashed today keeps meaning exactly
that -- Trash's own 30-day purge, untouched.

State model chosen: `Note.archived`/`archived_at` stay Trash, unchanged in
every way from before this slice (migration v10) -- a long-lived install's
"already archived" rows read as trashed after the migration for the same
reason they did before it: nothing about those two columns changed. A new,
SEPARATE pair -- `Note.shelved`/`shelved_at` (migration v31) -- is the owner's own
"put this away" archive: it leaves the wall the same way Trash does, but it
never auto-purges and it never leaves search, the command palette, the link
picker or the linked panel. A note is in exactly one of live/shelved/trashed
at a time; `shelve_note()`/`unshelve_note()`/`archive_note()` in
services/notes.py all keep that true. Scoped to `kind="note"` only -- a
project item lives on a board and was not part of what note #47 asked for.

Every test below tags its own rows with MARK so a shared sqlite database
(this suite's `session`/`client` fixtures are NOT per-test) never lets one
test's note answer a query written for another's.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import delete, text

from app.migrations.versions import _v31_notes_shelved
from app.models import KVSetting, ApiKey, Note, utcnow
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import links as links_svc
from app.services import notes as notes_svc

MARK = "phase152zz"


@pytest.fixture(autouse=True)
def _cleanup(client, session):
    # `client` (session-scoped) is what actually runs migrations + seed --
    # touching it here (even just referencing the fixture) guarantees the
    # schema exists before a test that only uses `session` directly runs
    # first, same convention test_phase128_api_contract.py's own _cleanup
    # follows.
    yield
    session.execute(delete(Note).where(Note.body.like(f"%{MARK}%")))
    session.execute(delete(Note).where(Note.title.like(f"%{MARK}%")))
    session.execute(delete(ApiKey).where(ApiKey.name.like(f"{MARK}%")))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


def _auth(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


# ------------------------------------------------------------- the migration


def test_the_migration_adds_both_columns_and_is_idempotent(session):
    cols = {r[1] for r in session.execute(text("PRAGMA table_info(note)"))}
    assert "shelved" in cols
    assert "shelved_at" in cols
    # Idempotent against a second run on a table that already has both --
    # every ALTER in this migration file is gated on PRAGMA table_info for
    # exactly this reason.
    _v31_notes_shelved(session.connection())
    _v31_notes_shelved(session.connection())
    cols_again = {r[1] for r in session.execute(text("PRAGMA table_info(note)"))}
    assert cols_again == cols


def test_a_note_already_trashed_reads_as_trashed_not_shelved(session):
    """The migration moves no data -- `archived`/`archived_at` meant Trash
    before this slice and still do, so a row trashed "today" (or any day)
    simply has `shelved=False` by the column's own default, which is
    correct: it was never put on the shelf, it was thrown in Trash."""
    note = notes_svc.create_note(session, body=f"{MARK} already trashed")
    session.commit()
    assert notes_svc.archive_note(session, note.id) is True
    session.commit()
    session.refresh(note)
    assert note.archived is True
    assert note.shelved is False
    assert note.shelved_at is None


# ------------------------------------------------------------- live / shelf


def test_a_live_note_is_on_the_wall_and_in_search(session):
    note = notes_svc.create_note(session, body=f"{MARK} plain live note")
    session.commit()

    wall_ids = [n.id for n in notes_svc.list_notes(session)]
    assert note.id in wall_ids

    hit_ids = [n.id for n in notes_svc.list_notes(session, q=f"{MARK} plain live", shelved=None)]
    assert note.id in hit_ids


def test_shelving_leaves_the_wall_but_stays_in_search_and_is_marked(session):
    note = notes_svc.create_note(session, title=f"{MARK} Shelved Title", body="body text")
    session.commit()

    assert notes_svc.shelve_note(session, note.id) is True
    session.commit()
    session.refresh(note)
    assert note.shelved is True
    assert note.shelved_at is not None
    assert note.archived is False

    wall_ids = [n.id for n in notes_svc.list_notes(session)]
    assert note.id not in wall_ids

    hits = notes_svc.list_notes(session, q=f"{MARK} Shelved Title", shelved=None)
    assert note.id in [n.id for n in hits]
    assert next(n for n in hits if n.id == note.id).shelved is True

    # A second shelve is a no-op, same "returns False" shape archive_note()
    # already uses for a note already trashed.
    assert notes_svc.shelve_note(session, note.id) is False


def test_shelving_is_scoped_to_plain_notes_not_items_or_templates(session):
    item = notes_svc.create_note(session, body=f"{MARK} an item", kind="item")
    session.commit()
    assert notes_svc.shelve_note(session, item.id) is False

    template = notes_svc.create_note(session, body=f"{MARK} a template")
    notes_svc.set_template(session, template, True)
    session.commit()
    assert notes_svc.shelve_note(session, template.id) is False


def test_a_trashed_note_cannot_be_shelved_and_vice_versa(session):
    note = notes_svc.create_note(session, body=f"{MARK} mutually exclusive")
    session.commit()
    notes_svc.archive_note(session, note.id)
    session.commit()
    assert notes_svc.shelve_note(session, note.id) is False

    other = notes_svc.create_note(session, body=f"{MARK} mutually exclusive 2")
    session.commit()
    notes_svc.shelve_note(session, other.id)
    session.commit()
    # Trashing a shelved note clears the shelf side -- a note is in exactly
    # one of the three states.
    assert notes_svc.archive_note(session, other.id) is True
    session.commit()
    session.refresh(other)
    assert other.archived is True
    assert other.shelved is False
    assert other.shelved_at is None


def test_unshelve_restores_to_the_wall(session):
    note = notes_svc.create_note(session, body=f"{MARK} unshelve me")
    session.commit()
    notes_svc.shelve_note(session, note.id)
    session.commit()

    assert notes_svc.unshelve_note(session, note.id) is True
    session.commit()
    session.refresh(note)
    assert note.shelved is False
    assert note.shelved_at is None

    wall_ids = [n.id for n in notes_svc.list_notes(session)]
    assert note.id in wall_ids


def test_trash_still_purges_but_the_archive_never_does(session):
    trashed = notes_svc.create_note(session, body=f"{MARK} old trash row")
    session.commit()
    notes_svc.archive_note(session, trashed.id)
    trashed.archived_at = utcnow() - timedelta(days=notes_svc.retention_days(session) + 1)

    shelved = notes_svc.create_note(session, body=f"{MARK} very old shelf row")
    session.commit()
    notes_svc.shelve_note(session, shelved.id)
    shelved.shelved_at = utcnow() - timedelta(days=3650)
    session.commit()

    notes_svc.purge_expired_archives(session)
    session.commit()

    assert session.get(Note, trashed.id) is None
    assert session.get(Note, shelved.id) is not None


def test_a_shelved_note_stays_linkable(session):
    target = notes_svc.create_note(session, title=f"{MARK} Link Target", body="x")
    session.commit()
    notes_svc.shelve_note(session, target.id)
    session.commit()

    source = notes_svc.create_note(session, body=f"See #{target.id} {MARK} referrer")
    session.commit()

    groups = links_svc.linked(session, "note", target.id)
    referenced_ids = {row["id"] for row in groups["notes"]}
    assert source.id in referenced_ids


# ----------------------------------------------------------- surface checks


def test_homepage_and_pulse_exclude_a_shelved_note(client, session):
    note = notes_svc.create_note(session, body=f"{MARK} off the homepage")
    session.commit()

    before = client.get("/ui/notes/pulse").json()

    notes_svc.shelve_note(session, note.id)
    session.commit()

    home = client.get("/").text
    assert f"{MARK} off the homepage" not in home

    after = client.get("/ui/notes/pulse").json()
    # Shelving is off the live wall, so the live pulse's own count must not
    # have grown (the note that left more than compensates for whatever else
    # this shared database picked up between the two calls in this same
    # process).
    assert after["count"] <= before["count"]


def test_reminders_skip_a_shelved_note(session):
    note = notes_svc.create_note(session, body=f"{MARK} reminder note")
    session.commit()
    note.remind_at = utcnow() - timedelta(minutes=1)
    session.commit()

    notes_svc.shelve_note(session, note.id)
    session.commit()

    notes_svc.due_reminders_tick(session)
    session.commit()
    session.refresh(note)
    # Never touched: due_reminders_tick's own query excludes a shelved note
    # entirely, so remind_sent_at is never stamped for it.
    assert note.remind_sent_at is None


def test_ui_search_marks_a_shelved_note_and_a_live_one_stays_plain(client, session):
    live = notes_svc.create_note(session, title=f"{MARK} Findable Live", body="x")
    shelved = notes_svc.create_note(session, title=f"{MARK} Findable Shelved", body="x")
    session.commit()
    notes_svc.shelve_note(session, shelved.id)
    session.commit()

    r = client.get("/ui/search", params={"q": f"{MARK} Findable"})
    assert r.status_code == 200
    assert f"{MARK} Findable Live" in r.text
    assert f"{MARK} Findable Shelved" in r.text
    assert "Archived" in r.text

    r_notes_json = client.get(
        "/ui/search", params={"q": f"{MARK} Findable Shelved", "kind": "notes", "format": "json"}
    )
    rows = r_notes_json.json()
    hit = next(row for row in rows if row["id"] == shelved.id)
    assert "(Archived)" in hit["title"]

    r_live_json = client.get(
        "/ui/search", params={"q": f"{MARK} Findable Live", "kind": "notes", "format": "json"}
    )
    live_hit = next(row for row in r_live_json.json() if row["id"] == live.id)
    assert "(Archived)" not in live_hit["title"]


def test_command_palette_and_link_picker_include_a_shelved_note(client, session):
    note = notes_svc.create_note(session, title=f"{MARK} Palette Target", body="x")
    session.commit()
    notes_svc.shelve_note(session, note.id)
    session.commit()

    r = client.get("/ui/search", params={"q": f"{MARK} Palette", "kind": "all", "format": "json"})
    rows = r.json()
    note_rows = [row for row in rows if row["kind"] == "note" and row["id"] == note.id]
    assert note_rows, rows
    assert "(Archived)" in note_rows[0]["title"]

    r2 = client.get("/ui/links/picker", params={"q": f"{MARK} Palette"})
    assert r2.status_code == 200
    assert "(Archived)" in r2.text


# --------------------------------------------------------------- the UI page


def test_the_archive_page_lists_a_shelved_note(client, session):
    note = notes_svc.create_note(session, title=f"{MARK} Archive Page Row", body="x")
    session.commit()
    notes_svc.shelve_note(session, note.id)
    session.commit()

    r = client.get("/notes", params={"shelf": 1})
    assert r.status_code == 200
    assert f"{MARK} Archive Page Row" in r.text
    # Not the live wall's own composer, not Trash's retention line.
    assert "Start a note" not in r.text
    assert "gone for good" not in r.text


def test_notes_header_shows_archive_next_to_trash(client, session):
    r = client.get("/notes")
    assert "Archive" in r.text
    assert "Trash" in r.text
    assert 'href="/notes?shelf=1"' in r.text
    assert 'href="/notes?archived=1"' in r.text


def test_the_archive_action_moves_a_note_off_the_wall_via_htmx(client, session):
    note = notes_svc.create_note(session, body=f"{MARK} toggle from wall")
    session.commit()

    r = client.post(
        f"/ui/notes/{note.id}/archive", data={"on": "1"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert f"{MARK} toggle from wall" not in r.text
    session.refresh(note)
    assert note.shelved is True


def test_unshelve_and_shelf_trash_actions_from_the_archive_view(client, session):
    note = notes_svc.create_note(session, body=f"{MARK} archive actions")
    session.commit()
    notes_svc.shelve_note(session, note.id)
    session.commit()

    r = client.post(
        f"/ui/notes/{note.id}/archive", data={"on": "0"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    session.refresh(note)
    assert note.shelved is False

    notes_svc.shelve_note(session, note.id)
    session.commit()
    r2 = client.post(f"/ui/notes/{note.id}/shelf-trash", headers={"HX-Request": "true"})
    assert r2.status_code == 200
    session.refresh(note)
    assert note.archived is True
    assert note.shelved is False


# ------------------------------------------------------------------ the API


def test_api_get_notes_search_includes_a_shelved_note_marked(client, session):
    note = notes_svc.create_note(session, title=f"{MARK} Api Findable", body="x")
    session.commit()
    notes_svc.shelve_note(session, note.id)
    session.commit()

    r = client.get("/api/v1/notes", params={"q": f"{MARK} Api Findable"})
    assert r.status_code == 200
    body = r.json()
    hit = next(row for row in body if row["id"] == note.id)
    assert hit["shelved"] is True

    # A bare listing (no q) stays wall-shaped, same as before this slice.
    r2 = client.get("/api/v1/notes")
    assert note.id not in [row["id"] for row in r2.json()]

    # Explicit filter still works regardless of q.
    r3 = client.get("/api/v1/notes", params={"shelved": "true"})
    assert note.id in [row["id"] for row in r3.json()]


def test_api_patch_can_set_and_clear_shelved(client, session):
    note = notes_svc.create_note(session, body=f"{MARK} api patch shelved")
    session.commit()

    r = client.patch(f"/api/v1/notes/{note.id}", json={"shelved": True})
    assert r.status_code == 200
    assert r.json()["shelved"] is True
    session.refresh(note)
    assert note.shelved is True

    r2 = client.patch(f"/api/v1/notes/{note.id}", json={"shelved": False})
    assert r2.status_code == 200
    assert r2.json()["shelved"] is False


def test_api_patch_shelved_true_clears_trash_and_vice_versa(client, session):
    note = notes_svc.create_note(session, body=f"{MARK} api mutual exclusion")
    session.commit()
    client.patch(f"/api/v1/notes/{note.id}", json={"archived": True})
    session.refresh(note)
    assert note.archived is True

    client.patch(f"/api/v1/notes/{note.id}", json={"shelved": True})
    session.refresh(note)
    assert note.shelved is True
    assert note.archived is False

    client.patch(f"/api/v1/notes/{note.id}", json={"archived": True})
    session.refresh(note)
    assert note.archived is True
    assert note.shelved is False


def test_api_write_scope_is_required_to_set_shelved(client, session):
    actor = actors_svc.get_or_create(session, f"{MARK}-scope", display_name="Scope Bot")
    _, plaintext = api_keys_svc.create_key(
        session, name=f"{MARK}-scope-key", actor=actor, scopes={"notes": "r"},
    )
    session.commit()
    note = notes_svc.create_note(session, body=f"{MARK} scope check")
    session.commit()

    r = client.patch(
        f"/api/v1/notes/{note.id}", json={"shelved": True}, headers=_auth(plaintext),
    )
    assert r.status_code == 403


# ------------------------------------------------------------------ the MCP


def _sse_data(text_body: str) -> dict:
    for line in text_body.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:"):].strip())
    raise AssertionError(f"no SSE data line in {text_body!r}")


class _McpSession:
    """A minimal Streamable HTTP session, same wire dance
    tests/test_phase147_mcp.py's own `_McpSession` uses -- duplicated here
    (rather than imported across test modules) so this file stands alone."""

    def __init__(self, client, bearer: str | None = None):
        self.client = client
        self.bearer = bearer
        self._id = 0
        self._session_id: str | None = None
        self._initialize()

    def _headers(self) -> dict:
        headers = {"Accept": "application/json, text/event-stream"}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self.bearer:
            headers["Authorization"] = f"Bearer {self.bearer}"
        return headers

    def _rpc(self, method: str, params: dict | None = None, *, notification: bool = False):
        self._id += 1
        body: dict = {"jsonrpc": "2.0", "method": method}
        if not notification:
            body["id"] = self._id
        if params is not None:
            body["params"] = params
        r = self.client.post("/mcp/", json=body, headers=self._headers())
        if notification:
            assert r.status_code == 202, r.text
            return None
        assert r.status_code == 200, r.text
        if self._session_id is None:
            self._session_id = r.headers.get("mcp-session-id")
        return _sse_data(r.text)

    def _initialize(self) -> None:
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test_phase152", "version": "1"},
            },
        )
        self._rpc("notifications/initialized", notification=True)

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}})["result"]


def _tool_data(result: dict):
    sc = result.get("structuredContent")
    if sc is not None:
        return sc["result"] if set(sc.keys()) == {"result"} else sc
    text_body = result["content"][0]["text"]
    return json.loads(text_body)


def test_mcp_notes_update_can_shelve_a_note(client, session):
    note = notes_svc.create_note(session, body=f"{MARK} mcp shelve")
    session.commit()

    mcp = _McpSession(client)
    result = mcp.call_tool("lifedash_notes_update", {"note_id": note.id, "shelved": True})
    data = _tool_data(result)
    assert data["shelved"] is True
    session.refresh(note)
    assert note.shelved is True


def test_mcp_notes_list_shelved_true_returns_it_and_search_finds_it(client, session):
    note = notes_svc.create_note(session, title=f"{MARK} Mcp Findable", body="x")
    session.commit()
    notes_svc.shelve_note(session, note.id)
    session.commit()

    mcp = _McpSession(client)

    listed = _tool_data(mcp.call_tool("lifedash_notes_list", {"shelved": True}))
    assert note.id in [row["id"] for row in listed]

    plain_list = _tool_data(mcp.call_tool("lifedash_notes_list", {}))
    assert note.id not in [row["id"] for row in plain_list]

    searched = _tool_data(mcp.call_tool("lifedash_notes_search", {"q": f"{MARK} Mcp Findable"}))
    hit = next(row for row in searched if row["id"] == note.id)
    assert hit["shelved"] is True


def test_trash_purge_follows_the_configured_retention(session):
    """The sweep on opening Notes used a hardcoded 30 days; it must use the
    Settings -> Trash value (default 90)."""
    note = notes_svc.create_note(session, body=f"{MARK} retention row")
    session.commit()
    notes_svc.archive_note(session, note.id)
    note.archived_at = utcnow() - timedelta(days=45)
    session.commit()
    assert notes_svc.retention_days(session) == 90
    notes_svc.purge_expired_archives(session)
    session.commit()
    assert session.get(Note, note.id) is not None
    session.get(KVSetting, "archive_days").value = 30
    session.commit()
    notes_svc.purge_expired_archives(session)
    session.commit()
    assert session.get(Note, note.id) is None
