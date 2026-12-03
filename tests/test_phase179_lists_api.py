"""Phase 179: Lists (slice 17E) -- the REST API, its scoping, and the MCP
surface that mirrors it.

Same convention `test_phase111_projects_api.py` and `test_phase147_mcp.py`
already use: `_key_for`/`_auth` mint scoped keys directly against the
service layer (never through the Settings form -- that's exercised by
`test_phase147_mcp.py`'s own `_create_key` helper already), and a minimal
JSON-RPC session drives `/mcp/` for the two MCP checks this module owns
(the rest of the MCP surface -- auth, prompts, resources -- is
`test_phase147_mcp.py`'s job; this module only proves the `lists` tools
exist and one of them does what it says).
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import lists as lists_svc


def _key_for(session, handle, *, scopes=None):
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title())
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{handle}-key", actor=actor,
        scopes=scopes if scopes is not None else {"lists": "rw"},
    )
    # Same "this module is about lists' own scoping, not global gating" call
    # test_phase111_projects_api.py's own _key_for makes.
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _auth(plaintext):
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _clean_lists(session):
    def _wipe():
        session.execute(text("DELETE FROM list_item"))
        session.execute(text("DELETE FROM list_section"))
        session.execute(text("DELETE FROM list_board"))
        session.execute(text("DELETE FROM list_category_override"))
        session.execute(text("DELETE FROM list_vocab_term"))
        session.execute(text("DELETE FROM api_key WHERE name LIKE '%-key'"))
        session.execute(text("DELETE FROM actor WHERE handle != 'owner'"))
        session.commit()

    _wipe()
    yield
    _wipe()


# --------------------------------------------------------------- happy paths


def test_full_lists_api_happy_path(client, session):
    _, key = _key_for(session, "lists-agent1")
    h = _auth(key)

    r = client.post("/api/v1/lists", json={"name": "Costco run", "kind": "shopping"}, headers=h)
    assert r.status_code == 201
    board = r.json()
    assert board["kind"] == "shopping"
    assert board["completed_action"] == "move_bottom"
    assert board["open_count"] == 0 and board["total_count"] == 0

    r = client.get("/api/v1/lists", headers=h)
    assert r.status_code == 200 and any(b["id"] == board["id"] for b in r.json())

    r = client.patch(f"/api/v1/lists/{board['id']}", json={"completed_action": "strike_in_place"}, headers=h)
    assert r.status_code == 200 and r.json()["completed_action"] == "strike_in_place"

    r = client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "milk"}, headers=h)
    assert r.status_code == 201
    item = r.json()
    assert item["category"] == "dairy"
    assert item["checked"] is False

    r = client.get(f"/api/v1/lists/{board['id']}", headers=h)
    assert r.status_code == 200
    full = r.json()
    assert full["sections"] == []
    assert len(full["items"]) == 1

    r = client.get(f"/api/v1/lists/{board['id']}/items", headers=h, params={"checked": "false"})
    assert r.status_code == 200 and len(r.json()) == 1

    r = client.get(f"/api/v1/list-items/{item['id']}", headers=h)
    assert r.status_code == 200

    r = client.patch(f"/api/v1/list-items/{item['id']}", json={"category": "custom dairy"}, headers=h)
    assert r.status_code == 200 and r.json()["category"] == "custom dairy"

    r = client.patch(f"/api/v1/list-items/{item['id']}", json={"checked": True}, headers=h)
    assert r.status_code == 200 and r.json()["checked"] is True  # strike_in_place: still present

    r = client.get("/api/v1/lists/vocab", headers=h, params={"kind": "shopping", "q": "mi"})
    assert r.status_code == 200 and "milk" in r.json()

    r = client.delete(f"/api/v1/list-items/{item['id']}", headers=h)
    assert r.status_code == 204

    r = client.delete(f"/api/v1/lists/{board['id']}", headers=h)
    assert r.status_code == 204
    assert client.get(f"/api/v1/lists/{board['id']}", headers=h).status_code == 404


def test_todo_sections_happy_path(client, session):
    _, key = _key_for(session, "lists-agent2")
    h = _auth(key)

    board = client.post("/api/v1/lists", json={"name": "Chores", "kind": "todo"}, headers=h).json()
    r = client.post(f"/api/v1/lists/{board['id']}/sections", json={"name": "Errands"}, headers=h)
    assert r.status_code == 201
    section = r.json()

    assert client.get(f"/api/v1/lists/{board['id']}/sections", headers=h).status_code == 200

    r = client.patch(f"/api/v1/list-sections/{section['id']}", json={"name": "Weekend errands"}, headers=h)
    assert r.status_code == 200 and r.json()["name"] == "Weekend errands"

    r = client.post(
        f"/api/v1/lists/{board['id']}/items",
        json={"name": "call plumber", "section_id": section["id"]}, headers=h,
    )
    assert r.status_code == 201
    parent = r.json()
    assert parent["category"] is None  # never set on a todo board

    r = client.post(
        f"/api/v1/lists/{board['id']}/items",
        json={"name": "get quote", "parent_id": parent["id"]}, headers=h,
    )
    assert r.status_code == 201
    child = r.json()
    assert child["section_id"] == section["id"]  # inherited

    r = client.delete(f"/api/v1/list-sections/{section['id']}", headers=h)
    assert r.status_code == 204
    r = client.get(f"/api/v1/list-items/{parent['id']}", headers=h)
    assert r.status_code == 200 and r.json()["section_id"] is None


def test_move_route(client, session):
    _, key = _key_for(session, "lists-mover")
    h = _auth(key)
    board = client.post("/api/v1/lists", json={"name": "x", "kind": "todo"}, headers=h).json()
    a = client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "a"}, headers=h).json()
    b = client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "b"}, headers=h).json()

    r = client.post(f"/api/v1/list-items/{b['id']}/move", json={"position": a["position"]}, headers=h)
    assert r.status_code == 200
    moved = r.json()
    # Collision renumbered both -- b no longer sits exactly on a's old spot,
    # and the two are still distinct.
    after_a = client.get(f"/api/v1/list-items/{a['id']}", headers=h).json()
    assert moved["position"] != after_a["position"]


def test_vocab_route_ranks_by_use_and_caps_limit(client, session):
    _, key = _key_for(session, "lists-vocab")
    h = _auth(key)
    board = client.post("/api/v1/lists", json={"name": "x", "kind": "shopping"}, headers=h).json()
    client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "milk"}, headers=h)
    client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "milk"}, headers=h)
    client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "mint"}, headers=h)

    r = client.get("/api/v1/lists/vocab", headers=h, params={"kind": "shopping", "q": "mi"})
    assert r.status_code == 200
    names = r.json()
    assert names[0] == "milk"

    r = client.get("/api/v1/lists/vocab", headers=h, params={"kind": "shopping", "q": "mi", "limit": 999})
    assert r.status_code == 200  # limit is capped server-side, never a 422


# ------------------------------------------------------------------- scoping


def test_notes_w_only_key_is_403_on_lists_post(client, session):
    _, key = _key_for(session, "lists-wrongscope", scopes={"notes": "w"})
    r = client.post("/api/v1/lists", json={"name": "nope"}, headers=_auth(key))
    assert r.status_code == 403
    assert r.json()["code"] == "scope_missing"


def test_lists_r_key_is_403_on_a_write(client, session):
    _, key = _key_for(session, "lists-reader", scopes={"lists": "r"})
    r = client.post("/api/v1/lists", json={"name": "nope"}, headers=_auth(key))
    assert r.status_code == 403
    assert r.json()["detail"] == "key lacks lists:w"


def test_lists_r_key_can_read(client, session):
    _, key = _key_for(session, "lists-reader2", scopes={"lists": "r"})
    r = client.get("/api/v1/lists", headers=_auth(key))
    assert r.status_code == 200


# ------------------------------------------------------------------------ 404s


def test_missing_list_is_404(client, session):
    _, key = _key_for(session, "lists-404")
    r = client.get("/api/v1/lists/999999999", headers=_auth(key))
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


def test_missing_item_is_404(client, session):
    _, key = _key_for(session, "lists-404b")
    r = client.get("/api/v1/list-items/999999999", headers=_auth(key))
    assert r.status_code == 404


def test_missing_section_is_404(client, session):
    _, key = _key_for(session, "lists-404c")
    r = client.patch("/api/v1/list-sections/999999999", json={"name": "x"}, headers=_auth(key))
    assert r.status_code == 404


# --------------------------------------------------------------------- 422s


def test_bad_kind_is_422(client, session):
    _, key = _key_for(session, "lists-422a")
    r = client.post("/api/v1/lists", json={"name": "x", "kind": "wishlist"}, headers=_auth(key))
    assert r.status_code == 422
    assert r.json()["code"] == "validation"


def test_bad_completed_action_is_422(client, session):
    _, key = _key_for(session, "lists-422b")
    board = client.post("/api/v1/lists", json={"name": "x"}, headers=_auth(key)).json()
    r = client.patch(
        f"/api/v1/lists/{board['id']}", json={"completed_action": "explode"}, headers=_auth(key),
    )
    assert r.status_code == 422


def test_section_on_a_shopping_board_is_422(client, session):
    _, key = _key_for(session, "lists-422c")
    h = _auth(key)
    board = client.post("/api/v1/lists", json={"name": "x", "kind": "shopping"}, headers=h).json()
    r = client.post(f"/api/v1/lists/{board['id']}/sections", json={"name": "s"}, headers=h)
    assert r.status_code == 422


def test_nesting_two_levels_is_422(client, session):
    _, key = _key_for(session, "lists-422d")
    h = _auth(key)
    board = client.post("/api/v1/lists", json={"name": "x", "kind": "todo"}, headers=h).json()
    parent = client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "p"}, headers=h).json()
    child = client.post(
        f"/api/v1/lists/{board['id']}/items", json={"name": "c", "parent_id": parent["id"]}, headers=h,
    ).json()
    r = client.post(
        f"/api/v1/lists/{board['id']}/items",
        json={"name": "gc", "parent_id": child["id"]}, headers=h,
    )
    assert r.status_code == 422


def test_checked_remove_action_returns_204(client, session):
    _, key = _key_for(session, "lists-remove")
    h = _auth(key)
    board = client.post("/api/v1/lists", json={"name": "x", "kind": "todo"}, headers=h).json()
    client.patch(f"/api/v1/lists/{board['id']}", json={"completed_action": "remove"}, headers=h)
    item = client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "a"}, headers=h).json()
    r = client.patch(f"/api/v1/list-items/{item['id']}", json={"checked": True}, headers=h)
    assert r.status_code == 204
    assert client.get(f"/api/v1/list-items/{item['id']}", headers=h).status_code == 404


# ------------------------------------------------------------------------ MCP
#
# Minimal JSON-RPC session, same wire shape test_phase147_mcp.py's own
# `_McpSession` drives -- duplicated small rather than imported, since
# neither test module imports the other (no tests/__init__.py, and every
# other module here follows the same "self-contained file" convention).


class _MiniMcpSession:
    def __init__(self, client, bearer=None):
        self.client = client
        self.bearer = bearer
        self._id = 0
        self._session_id = None
        self._rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test_phase179", "version": "1"},
        })
        self._rpc("notifications/initialized", notification=True)

    def _headers(self):
        headers = {"Accept": "application/json, text/event-stream"}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self.bearer:
            headers["Authorization"] = f"Bearer {self.bearer}"
        return headers

    def _rpc(self, method, params=None, *, notification=False):
        self._id += 1
        body = {"jsonrpc": "2.0", "method": method}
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
        for line in r.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[len("data:"):].strip())
        raise AssertionError(f"no SSE data line in {r.text!r}")

    def list_tools(self):
        return self._rpc("tools/list")["result"]["tools"]

    def call_tool(self, name, arguments=None):
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}})["result"]


def _tool_data(result):
    sc = result.get("structuredContent")
    if sc is None:
        return json.loads(result["content"][0]["text"])
    if set(sc.keys()) == {"result"}:
        return sc["result"]
    return sc


def test_tools_list_carries_every_lists_tool(client):
    session = _MiniMcpSession(client)
    names = {t["name"] for t in session.list_tools()}
    lists_tool_names = {
        n for n in names if n.startswith("lifedash_lists_") or n.startswith("lifedash_list_")
    }
    expected = {
        "lifedash_lists_list", "lifedash_lists_get", "lifedash_lists_create",
        "lifedash_lists_update", "lifedash_lists_delete", "lifedash_lists_vocab",
        "lifedash_list_sections_create", "lifedash_list_sections_update",
        "lifedash_list_sections_delete", "lifedash_list_items_list",
        "lifedash_list_items_create", "lifedash_list_items_update",
        "lifedash_list_items_delete", "lifedash_list_items_move",
    }
    assert expected <= lists_tool_names


def test_list_items_create_tool_lands_an_item_with_an_inferred_category(client, session):
    _, key = _key_for(session, "lists-mcp-writer")
    mcp = _MiniMcpSession(client, bearer=key)
    board = _tool_data(mcp.call_tool("lifedash_lists_create", {"name": "mcp groceries", "kind": "shopping"}))
    item = _tool_data(mcp.call_tool(
        "lifedash_list_items_create", {"list_id": board["id"], "name": "beer"},
    ))
    assert item["category"] == "alcohol"
