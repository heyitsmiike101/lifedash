"""MCP search is filtered to the caller's read scopes; note PATCH takes an
optional base_updated_at (REST and MCP)."""

import json
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete

from app.models import ApiKey
from app.services import api_keys as api_keys_svc

WORD = "zq252needle"


@pytest.fixture(autouse=True)
def _clean_keys(session):
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    yield
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


def _key(client, handle, **scopes):
    data = {"name": handle, "actor_handle": handle, "actor_display_name": handle.title()}
    for resource, value in scopes.items():
        for flag in value:
            data[f"{resource}_{flag}"] = "1"
    r = client.post("/ui/settings/api-keys", data=data)
    assert r.status_code == 200, r.text
    return re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text).group(1)


def _mcp(client, bearer, tool, arguments):
    h = {"Accept": "application/json, text/event-stream"}
    if bearer:
        h["Authorization"] = f"Bearer {bearer}"

    def rpc(method, params=None, note=False):
        body = {"jsonrpc": "2.0", "method": method}
        if not note:
            body["id"] = 1
        if params is not None:
            body["params"] = params
        r = client.post("/mcp/", json=body, headers=h)
        if "mcp-session-id" in r.headers:
            h["Mcp-Session-Id"] = r.headers["mcp-session-id"]
        if note:
            return None
        for line in r.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())["result"]
        raise AssertionError(r.text)

    rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}})
    rpc("notifications/initialized", note=True)
    return rpc("tools/call", {"name": tool, "arguments": arguments})


def _data(result):
    sc = result.get("structuredContent")
    if sc is None:
        return json.loads(result["content"][0]["text"])
    return sc["result"] if set(sc) == {"result"} else sc


def _seed(client):
    note = client.post("/api/v1/notes", json={"body": f"note {WORD}"}).json()
    post = client.post("/api/v1/posts", json={"body": f"post {WORD}", "title": f"post {WORD}"}).json()
    client.post("/api/v1/bookmarks", json={"category": "c252", "name": f"bm {WORD}", "url": "https://example.com/252"})
    return note, post


def _kinds(result):
    return {row["kind"] for row in _data(result)}


def test_open_install_returns_every_resource_but_never_files(client):
    _seed(client)
    kinds = _kinds(_mcp(client, None, "lifedash_search", {"q": WORD}))
    assert {"note", "post", "bookmark"} <= kinds
    assert "file" not in kinds


def test_search_is_filtered_to_the_keys_read_scopes(client):
    _seed(client)
    notes_only = _key(client, "s252notes", notes="r")
    posts_only = _key(client, "s252posts", posts="r")
    nothing = _key(client, "s252none", bookmarks="w")  # w implies r on bookmarks only
    assert _kinds(_mcp(client, notes_only, "lifedash_search", {"q": WORD})) == {"note"}
    assert _kinds(_mcp(client, posts_only, "lifedash_search", {"q": WORD})) == {"post"}
    assert _kinds(_mcp(client, nothing, "lifedash_search", {"q": WORD})) == {"bookmark"}


def test_kind_narrowed_search_needs_the_matching_scope(client):
    _seed(client)
    posts_only = _key(client, "s252posts2", posts="r")
    assert _data(_mcp(client, posts_only, "lifedash_search", {"q": WORD, "kind": "notes"})) == []
    notes_key = _key(client, "s252notes2", notes="r")
    assert len(_data(_mcp(client, notes_key, "lifedash_search", {"q": WORD, "kind": "notes"}))) >= 1


def test_search_without_a_key_is_refused_once_reads_are_enforced(client, session):
    api_keys_svc.set_require_key_for_reads(session, True)
    session.commit()
    result = _mcp(client, None, "lifedash_search", {"q": WORD})
    assert result.get("isError") is True


# ---------------------------------------------------- note concurrency


def test_rest_patch_without_base_is_unchanged(client):
    note = client.post("/api/v1/notes", json={"body": "c252 a"}).json()
    r = client.patch(f"/api/v1/notes/{note['id']}", json={"body": "c252 b"})
    assert r.status_code == 200 and r.json()["body"] == "c252 b"


def test_rest_patch_with_current_base_applies_in_any_offset_spelling(client):
    note = client.post("/api/v1/notes", json={"body": "c252 a"}).json()
    stamp = datetime.fromisoformat(note["updated_at"])
    other = stamp.astimezone(datetime.now().astimezone().tzinfo).isoformat()
    r = client.patch(f"/api/v1/notes/{note['id']}", json={"body": "c252 b", "base_updated_at": other})
    assert r.status_code == 200, r.text
    assert r.json()["body"] == "c252 b"


def test_rest_patch_with_stale_base_is_409_with_current_stamp(client):
    note = client.post("/api/v1/notes", json={"body": "c252 a"}).json()
    stale = (datetime.fromisoformat(note["updated_at"]) - timedelta(seconds=30)).isoformat()
    r = client.patch(f"/api/v1/notes/{note['id']}", json={"body": "clobber", "base_updated_at": stale})
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "conflict" and body["detail"]
    assert datetime.fromisoformat(body["updated_at"]) == datetime.fromisoformat(note["updated_at"])
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "c252 a"


def test_rest_patch_rejects_a_garbage_base(client):
    note = client.post("/api/v1/notes", json={"body": "c252 a"}).json()
    r = client.patch(f"/api/v1/notes/{note['id']}", json={"body": "x", "base_updated_at": "nope"})
    assert r.status_code == 422


def test_mcp_update_honours_base_updated_at(client):
    note = client.post("/api/v1/notes", json={"body": "c252 m"}).json()
    stale = (datetime.fromisoformat(note["updated_at"]) - timedelta(seconds=30)).isoformat()
    bad = _mcp(client, None, "lifedash_notes_update",
               {"note_id": note["id"], "body": "clobber", "base_updated_at": stale})
    assert bad["isError"] is True
    payload = json.loads(bad["content"][0]["text"].split(": ", 1)[1])
    assert payload["code"] == "conflict"
    assert datetime.fromisoformat(payload["updated_at"]) == datetime.fromisoformat(note["updated_at"])
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "c252 m"
    ok = _mcp(client, None, "lifedash_notes_update",
              {"note_id": note["id"], "body": "c252 m2", "base_updated_at": note["updated_at"]})
    assert not ok.get("isError")
    assert client.get(f"/api/v1/notes/{note['id']}").json()["body"] == "c252 m2"
