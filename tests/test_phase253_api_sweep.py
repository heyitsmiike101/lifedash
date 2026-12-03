"""Phase 253: an all-rw agent key can read AND write every part of the API
(REST and MCP), and a narrower key gets exactly what its scopes say.

Found by sweeping every /api/v1 route and every MCP tool with real keys:

- `POST /bookmarks/import` rejected every real multipart upload (the handler
  checked `fastapi.UploadFile`, but `request.form()` yields Starlette's base
  class).
- weather / settings reads asked for `notes:r`, though the docs promise "r on
  any one resource" -- a lists-only or posts-only key got a 403.
- an archived project could not be restored over the API (DELETE archives, and
  nothing un-archives), though the docs call archiving reversible.
- `?hard=true` on a project DELETE was a 422 (only `?hard=1` parsed).
- MCP had no read tool for several GET routes (actor by handle, post tags,
  bookmark categories, a project's flat card list, a list's sections, one list
  item, geocode).
"""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import delete

from app.mcp.registry import TOOL_TABLE
from app.models import ApiKey
from app.services import api_keys as api_keys_svc

RESOURCES = ("notes", "bookmarks", "posts", "projects", "lists")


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


def _all_rw(client, handle="a253all"):
    return _key(client, handle, **{r: "rw" for r in RESOURCES})


def _h(key):
    return {"Authorization": f"Bearer {key}"}


class _Mcp:
    """One MCP session, JSON-RPC by hand (see test_phase147_mcp.py's docstring
    for why not the SDK client)."""

    def __init__(self, client, bearer):
        self.client = client
        self.h = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {bearer}"}
        self.n = 0
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "t253", "version": "1"}})
        self._rpc("notifications/initialized", note=True)

    def _rpc(self, method, params=None, note=False):
        body = {"jsonrpc": "2.0", "method": method}
        if not note:
            self.n += 1
            body["id"] = self.n
        if params is not None:
            body["params"] = params
        r = self.client.post("/mcp/", json=body, headers=self.h)
        if "mcp-session-id" in r.headers:
            self.h["Mcp-Session-Id"] = r.headers["mcp-session-id"]
        if note:
            return None
        for line in r.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())["result"]
        raise AssertionError(r.text)

    def call(self, tool, **arguments):
        result = self._rpc("tools/call", {"name": tool, "arguments": arguments})
        text = result["content"][0]["text"] if result.get("content") else ""
        if result.get("isError"):
            return None, text
        sc = result.get("structuredContent")
        if sc is not None:
            return (sc["result"] if set(sc) == {"result"} else sc), None
        return json.loads(text), None


# ------------------------------------------------------------ bookmarks import


def test_bookmarks_import_accepts_a_real_multipart_upload(client):
    key = _key(client, "a253bm", bookmarks="w")
    html = (
        '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p><DT><H3>F253</H3><DL><p>'
        '<DT><A HREF="https://a253.example.org/">A253</A></DL><p></DL>'
    )
    r = client.post(
        "/api/v1/bookmarks/import", headers=_h(key),
        files={"file": ("bookmarks.html", html, "text/html")},
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"imported": 1, "skipped": 0}
    # same file again: skipped as a duplicate
    r = client.post(
        "/api/v1/bookmarks/import", headers=_h(key),
        files={"file": ("bookmarks.html", html, "text/html")},
    )
    assert r.json() == {"imported": 0, "skipped": 1}


def test_bookmarks_import_multipart_without_a_file_field_is_still_422(client):
    key = _key(client, "a253bm2", bookmarks="w")
    r = client.post("/api/v1/bookmarks/import", headers=_h(key), data={"other": "x"})
    assert r.status_code == 422


# ----------------------------------------------------- any-read cross-cutting


@pytest.fixture
def _stub_net(monkeypatch):
    from app.services import location as location_svc
    from app.services import weather as weather_svc

    monkeypatch.setattr(weather_svc, "get_weather_assessment", lambda session: {"available": True})
    monkeypatch.setattr(
        location_svc, "geocode_zip", lambda z: {"lat": 1.0, "lon": 2.0, "display_name": "x"},
    )


READS = ("/api/v1/weather/current", "/api/v1/settings/location", "/api/v1/settings/notify",
         "/api/v1/settings/geocode?zip=33701")


@pytest.mark.parametrize("scopes", [{"lists": "rw"}, {"posts": "w"}, {"bookmarks": "r"}, {"projects": "r"}])
def test_any_one_read_scope_reads_weather_and_settings(client, _stub_net, scopes):
    key = _key(client, "a253any", **scopes)
    for url in READS:
        assert client.get(url, headers=_h(key)).status_code == 200, url


def test_a_key_with_no_scopes_cannot_read_weather_or_settings(client, _stub_net):
    key = _key(client, "a253none")
    for url in READS:
        r = client.get(url, headers=_h(key))
        assert r.status_code == 403, url
        assert r.json()["code"] == "scope_missing"
    assert client.get("/api/v1/weather/current").status_code == 401  # no key at all


def test_mcp_weather_and_settings_follow_any_read_too(client, _stub_net):
    lists_only = _Mcp(client, _key(client, "a253ml", lists="rw"))
    for tool in ("lifedash_weather_current", "lifedash_settings_get"):
        data, err = lists_only.call(tool)
        assert err is None, err
    nothing = _Mcp(client, _key(client, "a253mn"))
    for tool in ("lifedash_weather_current", "lifedash_settings_get"):
        _, err = nothing.call(tool)
        assert err and "scope_missing" in err


def test_settings_write_needs_w_on_every_resource_lists_included(client):
    almost = _key(client, "a253adm1", notes="w", bookmarks="w", posts="w", projects="w")
    r = client.patch("/api/v1/settings/notify", headers=_h(almost), json={"enabled": False})
    assert r.status_code == 403 and "lists:w" in r.json()["detail"]
    full = _all_rw(client)
    r = client.patch("/api/v1/settings/notify", headers=_h(full), json={"enabled": False})
    assert r.status_code == 200, r.text


# --------------------------------------------------------- projects restore


def test_archived_project_can_be_restored_over_rest(client):
    key = _all_rw(client)
    pid = client.post("/api/v1/projects", headers=_h(key), json={"name": "p253"}).json()["id"]
    assert client.delete(f"/api/v1/projects/{pid}", headers=_h(key)).json()["archived"] is True
    ids = [p["id"] for p in client.get("/api/v1/projects?archived=true", headers=_h(key)).json()]
    assert pid in ids
    r = client.patch(f"/api/v1/projects/{pid}", headers=_h(key), json={"archived": False})
    assert r.status_code == 200 and r.json()["archived"] is False
    ids = [p["id"] for p in client.get("/api/v1/projects", headers=_h(key)).json()]
    assert pid in ids
    r = client.patch(f"/api/v1/projects/{pid}", headers=_h(key), json={"archived": True})
    assert r.json()["archived"] is True
    # a plain rename leaves the archive state alone
    r = client.patch(f"/api/v1/projects/{pid}", headers=_h(key), json={"name": "p253b"})
    assert r.json()["archived"] is True and r.json()["name"] == "p253b"


def test_archived_project_can_be_restored_over_mcp(client):
    key = _all_rw(client)
    m = _Mcp(client, key)
    project, err = m.call("lifedash_projects_create", name="p253m")
    assert err is None
    pid = project["id"]
    m.call("lifedash_projects_delete", project_id=pid)
    data, err = m.call("lifedash_projects_update", project_id=pid, archived=False)
    assert err is None and data["archived"] is False
    data, _ = m.call("lifedash_projects_update", project_id=pid, archived=True)
    assert data["archived"] is True


def test_project_hard_delete_accepts_true_and_1(client):
    key = _all_rw(client)
    for value in ("true", "1"):
        pid = client.post("/api/v1/projects", headers=_h(key), json={"name": "h253"}).json()["id"]
        r = client.delete(f"/api/v1/projects/{pid}?hard={value}", headers=_h(key))
        assert r.status_code == 200 and r.json() == {"archived": False, "deleted": True}
        assert client.get(f"/api/v1/projects/{pid}", headers=_h(key)).status_code == 404


# ------------------------------------------------------- MCP read-tool parity


NEW_READ_TOOLS = (
    "lifedash_actors_get", "lifedash_posts_tags", "lifedash_bookmarks_categories",
    "lifedash_projects_items", "lifedash_list_sections_list", "lifedash_list_items_get",
    "lifedash_settings_geocode",
)


def test_new_mcp_read_tools_are_in_the_table_and_on_the_wire(client):
    table = {row.tool for row in TOOL_TABLE}
    assert set(NEW_READ_TOOLS) <= table
    m = _Mcp(client, _all_rw(client))
    listed = {t["name"] for t in m._rpc("tools/list")["tools"]}
    assert listed == table


def test_new_mcp_read_tools_return_the_rest_data(client, _stub_net):
    key = _all_rw(client, "a253mcp")
    h = _h(key)
    m = _Mcp(client, key)

    post = client.post("/api/v1/posts", headers=h, json={"body": "x", "tags": ["t253"]}).json()
    tags, err = m.call("lifedash_posts_tags")
    assert err is None and {"tag": "t253", "count": 1} in tags
    actor, err = m.call("lifedash_actors_get", handle="a253mcp")
    assert err is None and actor["handle"] == "a253mcp"
    assert m.call("lifedash_actors_get", handle="nobody253")[1] is not None
    assert post["id"]

    client.post("/api/v1/bookmarks", headers=h, json={"category": "c253", "name": "b", "url": "https://example.com/253"})
    cats, err = m.call("lifedash_bookmarks_categories")
    assert err is None and "c253" in [c["name"] for c in cats]

    pid = client.post("/api/v1/projects", headers=h, json={"name": "mp253"}).json()["id"]
    client.post(f"/api/v1/projects/{pid}/items", headers=h, json={"title": "hi", "priority": "high"})
    client.post(f"/api/v1/projects/{pid}/items", headers=h, json={"title": "lo", "priority": "low"})
    items, err = m.call("lifedash_projects_items", project_id=pid)
    assert err is None and {i["title"] for i in items} == {"hi", "lo"}
    assert items == client.get(f"/api/v1/projects/{pid}/items", headers=h).json()
    items, _ = m.call("lifedash_projects_items", project_id=pid, priority="high")
    assert [i["title"] for i in items] == ["hi"]
    assert m.call("lifedash_projects_items", project_id=pid, since="garbage")[1] is not None
    assert m.call("lifedash_projects_items", project_id=999999)[1] is not None

    lid = client.post("/api/v1/lists", headers=h, json={"name": "l253", "kind": "todo"}).json()["id"]
    client.post(f"/api/v1/lists/{lid}/sections", headers=h, json={"name": "S"})
    item = client.post(f"/api/v1/lists/{lid}/items", headers=h, json={"name": "i"}).json()
    sections, err = m.call("lifedash_list_sections_list", list_id=lid)
    assert err is None and [s["name"] for s in sections] == ["S"]
    got, err = m.call("lifedash_list_items_get", item_id=item["id"])
    assert err is None and got == client.get(f"/api/v1/list-items/{item['id']}", headers=h).json()
    assert m.call("lifedash_list_items_get", item_id=999999)[1] is not None

    geo, err = m.call("lifedash_settings_geocode", zip="33701")
    assert err is None and geo["lat"] == 1.0


def test_new_mcp_read_tools_are_scope_checked(client):
    m = _Mcp(client, _key(client, "a253narrow", notes="r"))
    for tool, args in (
        ("lifedash_posts_tags", {}),
        ("lifedash_actors_get", {"handle": "owner"}),
        ("lifedash_bookmarks_categories", {}),
        ("lifedash_projects_items", {"project_id": 1}),
        ("lifedash_list_sections_list", {"list_id": 1}),
        ("lifedash_list_items_get", {"item_id": 1}),
    ):
        _, err = m.call(tool, **args)
        assert err and "scope_missing" in err, tool


# ------------------------------------------------------------- all-rw sweep


def test_all_rw_key_reads_every_parameterless_get_route(client, _stub_net):
    key = _all_rw(client)
    spec = client.get("/openapi.json").json()
    checked = 0
    for path, methods in spec["paths"].items():
        if not path.startswith("/api/v1") or "{" in path or "get" not in methods:
            continue
        needs_query = any(p.get("required") for p in methods["get"].get("parameters", []))
        url = path
        if "geocode" in path:
            url += "?zip=33701"
        elif "vocab" in path:
            url += "?kind=shopping"
        elif needs_query:
            continue
        r = client.get(url, headers=_h(key))
        assert r.status_code == 200, (path, r.status_code, r.text[:200])
        checked += 1
    assert checked >= 15


def test_narrow_keys_get_exactly_their_scopes(client):
    notes_r = _key(client, "a253nr", notes="r")
    lists_rw = _key(client, "a253lr", lists="rw")
    assert client.get("/api/v1/notes", headers=_h(notes_r)).status_code == 200
    r = client.post("/api/v1/notes", headers=_h(notes_r), json={"body": "x"})
    assert r.status_code == 403 and r.json()["code"] == "scope_missing"
    assert client.get("/api/v1/posts", headers=_h(notes_r)).status_code == 403
    assert client.get("/api/v1/lists", headers=_h(notes_r)).status_code == 403
    assert client.post("/api/v1/lists", headers=_h(lists_rw), json={"name": "n253"}).status_code == 201
    assert client.get("/api/v1/notes", headers=_h(lists_rw)).status_code == 403
    assert client.get("/api/v1/actors", headers=_h(lists_rw)).status_code == 403
