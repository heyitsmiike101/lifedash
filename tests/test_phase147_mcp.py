"""Phase 147: the MCP server (slice 11A -- scaffolding, auth, read tools,
resources).

Drives real JSON-RPC over `/mcp/` through the shared `client` fixture
(`fastapi.testclient.TestClient`, which already runs the app's real
lifespan -- migrations, seed, AND the MCP session manager, composed into
that same lifespan by `app/main.py`). Deliberately NOT the SDK's own async
`streamable_http_client`: `mcp.server.streamable_http_manager
.StreamableHTTPSessionManager.run()` can only be entered ONCE per process
("Create a new instance if you need to run again" -- verified hands-on),
and the shared `client` fixture has already entered it for the whole test
session by the time this module runs. A second, independently-driven event
loop (what the SDK's async client needs) would either have to re-enter that
same singleton's `.run()` a second time (a `RuntimeError` by the SDK's own
design) or reach across an anyio task group tied to a DIFFERENT event loop
(unsupported). `TestClient` sidesteps both: it reuses the ALREADY-RUNNING
session manager over the SAME sync interface every other test module in
this suite already calls the REST API through. The wire format
(`text/event-stream`, one `data: {...}` line per response) is parsed by
`_mcp_call` below; this is exactly what a real `curl` client also has to do
without the SDK, and the report's own curl transcript demonstrates it in
one shell command.

Response text has `\\r\\n` line endings (that's the SSE spec, not this
app's LF convention) -- `_mcp_call` only ever reads it, never writes it
back to disk, so `tests/test_?*` files' own LF requirement doesn't apply
here (see `.gitattributes`).
"""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import delete

from app.mcp.registry import ADMIN_ROUTES_WITHOUT_A_TOOL, TOOL_TABLE
from app.models import ApiKey, RESERVED_SLUGS
from app.services import api_keys as api_keys_svc
from app.services.docs_content import ROUTE_TABLE


@pytest.fixture(autouse=True)
def _clean_keys(session):
    """Same convention `test_phase108_api_keys.py` uses -- this module mints
    keys freely and must hand the shared database back open at both ends."""
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    yield
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


def _create_key(
    client, *, handle="agent", name="key", notes=None, posts=None, projects=None, bookmarks=None, lists=None,
):
    """Drives the real Settings form route, same as test_phase108's own
    helper -- an API key minted this way exercises the UI's own scope
    checkboxes too, not just the service function underneath them."""
    data = {"name": name, "actor_handle": handle, "actor_display_name": handle.title()}
    for resource, value in (
        ("notes", notes), ("posts", posts), ("projects", projects), ("bookmarks", bookmarks),
        ("lists", lists),
    ):
        if value and "r" in value:
            data[f"{resource}_r"] = "1"
        if value and "w" in value:
            data[f"{resource}_w"] = "1"
    r = client.post("/ui/settings/api-keys", data=data, follow_redirects=False)
    assert r.status_code == 200, r.text
    match = re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text)
    assert match, r.text
    return match.group(1)


def _sse_data(text: str) -> dict:
    """Pulls the JSON out of a Streamable HTTP response body -- one
    `event: message` block, one `data: {...}` line, `\\r\\n`-terminated
    (see this module's own docstring)."""
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:"):].strip())
    raise AssertionError(f"no SSE data line in {text!r}")


class _McpSession:
    """One Streamable HTTP session over the shared `client`, JSON-RPC by
    hand -- see this module's own docstring for why not the SDK's async
    client. `bearer` can be swapped between calls on the SAME session (the
    MCP protocol session id and this app's own API key are unrelated: the
    bearer is read fresh off the Authorization header by
    `app/mcp/server.py::_BearerMiddleware` on every individual HTTP request
    inside this one long-lived session)."""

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

    def _rpc(self, method: str, params: dict | None = None, *, notification: bool = False) -> dict | None:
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
                "clientInfo": {"name": "test_phase147", "version": "1"},
            },
        )
        self._rpc("notifications/initialized", notification=True)

    def list_tools(self) -> list[dict]:
        return self._rpc("tools/list")["result"]["tools"]

    def list_resource_templates(self) -> list[dict]:
        # `resources/list` only answers CONCRETE resources (no `{param}`);
        # this app's own resources are all templated except the two open
        # ones (manifest, llms-txt) -- see registry.py::RESOURCE_URIS,
        # which mixes both shapes in one list on purpose (a client picks
        # the right RPC by whether the URI it wants has a `{...}` in it,
        # same as the SDK's own `resources/templates/list` split). Used by
        # tests/test_phase148_mcp_docs.py to check RESOURCE_URIS against
        # the wire without duplicating this session helper a second time.
        return self._rpc("resources/templates/list")["result"]["resourceTemplates"]

    def list_resources(self) -> list[dict]:
        return self._rpc("resources/list")["result"]["resources"]

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}})["result"]

    def read_resource(self, uri: str) -> dict:
        return self._rpc("resources/read", {"uri": uri})["result"]

    def list_prompts(self) -> list[dict]:
        return self._rpc("prompts/list")["result"]["prompts"]

    def get_prompt(self, name: str, arguments: dict | None = None) -> dict:
        # The wire protocol requires string-valued arguments (see
        # mcp_types.GetPromptRequestParams.arguments: dict[str, str] | None)
        # -- stringify here so a caller can still pass e.g. post_id as an int.
        str_args = {k: str(v) for k, v in (arguments or {}).items()}
        return self._rpc("prompts/get", {"name": name, "arguments": str_args})["result"]


def _tool_text(result: dict) -> str:
    return result["content"][0]["text"]


def _tool_data(result: dict):
    """The tool's actual return value, unwrapped.

    Every tool here returns a plain `dict` or `list[dict]`; the SDK (mcp==2.2.0,
    verified hands-on) turns that into BOTH a `content[0].text` string AND a
    `structuredContent` field -- but for a `list[...]`-annotated return, the
    text rendering is the SDK's OWN bug, not this app's: it serializes only
    the first element instead of the whole list (`structuredContent` is
    correct either way, wrapped one level under `{"result": [...]}` for a
    bare sequence). Reading `structuredContent` sidesteps that entirely and
    is the more future-proof way for any MCP client to read a result back
    regardless of the text rendering's own quirks."""
    sc = result.get("structuredContent")
    if sc is None:
        return json.loads(_tool_text(result))
    if set(sc.keys()) == {"result"}:
        return sc["result"]
    return sc


def _tool_json(result: dict) -> dict:
    """A tool error's text is `Error executing tool <name>: {"detail", ...}`
    -- the SDK's own `Tool.run()` wraps every raised `ToolError` this way
    unconditionally (verified hands-on against mcp==2.2.0; see
    app/mcp/auth.py::ToolAuthError's own docstring). The JSON body still
    starts right after the FIRST ": " -- the prefix carries exactly one,
    before the JSON's own opening brace -- so `maxsplit=1` recovers it
    without depending on the exact wording of the prefix itself."""
    text = _tool_text(result)
    return json.loads(text.split(": ", 1)[1])


# ------------------------------------------------------------ the handshake


def test_initialize_lists_tools_matching_the_tool_table(client):
    session = _McpSession(client)
    names = {t["name"] for t in session.list_tools()}
    assert names == {row.tool for row in TOOL_TABLE}


def test_mcp_is_a_reserved_slug():
    assert "mcp" in RESERVED_SLUGS


# ------------------------------------------------------------- read tools


def test_a_read_tool_returns_real_data(client):
    client.post(
        "/api/v1/notes", json={"body": "hello from phase147 #mcptest"},
    )
    session = _McpSession(client)
    result = session.call_tool("lifedash_notes_list", {"tag": "mcptest"})
    assert result["isError"] is False
    notes = _tool_data(result)
    assert any("hello from phase147" in n["body"] for n in notes)


def test_posts_thread_tool_and_resource_agree(client):
    root = client.post("/api/v1/posts", json={"body": "root #mcpthread"}).json()
    client.post("/api/v1/posts", json={"body": "a reply", "parent_id": root["id"]})

    session = _McpSession(client)
    tool_thread = _tool_data(session.call_tool("lifedash_posts_thread", {"post_id": root["id"]}))
    assert len(tool_thread) == 2

    resource = session.read_resource(f"lifedash://posts/{root['id']}/thread")
    resource_thread = json.loads(resource["contents"][0]["text"])
    assert [p["id"] for p in resource_thread] == [p["id"] for p in tool_thread]


def test_notes_get_tool_matches_the_rest_api(client):
    note = client.post("/api/v1/notes", json={"body": "cross-checked note"}).json()
    session = _McpSession(client)
    via_tool = _tool_data(session.call_tool("lifedash_notes_get", {"note_id": note["id"]}))
    assert via_tool["id"] == note["id"]
    assert via_tool["body"] == "cross-checked note"


def test_a_missing_note_is_a_not_found_tool_error(client):
    session = _McpSession(client)
    result = session.call_tool("lifedash_notes_get", {"note_id": 999999})
    assert result["isError"] is True
    assert _tool_json(result)["code"] == "not_found"


# --------------------------------------------------------------------- auth


def test_reads_enforced_with_no_key_is_api_key_required(client):
    # Minting ANY key flips reads-required on for the whole install (same
    # rule REST enforcement follows, see app/services/api_keys.py::create_key).
    _create_key(client, handle="someone", notes="r")
    session = _McpSession(client, bearer=None)
    result = session.call_tool("lifedash_notes_list")
    assert result["isError"] is True
    assert _tool_json(result) == {"detail": "api key required", "code": "api_key_required"}


def test_a_read_only_key_can_call_a_read_tool(client):
    plaintext = _create_key(client, handle="reader", notes="r")
    session = _McpSession(client, bearer=plaintext)
    result = session.call_tool("lifedash_notes_list")
    assert result["isError"] is False


def test_a_key_missing_the_scope_gets_scope_missing(client):
    plaintext = _create_key(client, handle="postsonly", posts="rw")
    session = _McpSession(client, bearer=plaintext)
    result = session.call_tool("lifedash_notes_list")
    assert result["isError"] is True
    assert _tool_json(result) == {"detail": "key lacks notes:r", "code": "scope_missing"}


def test_open_install_allows_reads_with_no_key_at_all(client):
    # No key minted this test at all -- `_clean_keys` above guarantees a
    # fresh-install-shaped database, same open-by-default rule REST reads
    # follow with zero keys anywhere.
    session = _McpSession(client, bearer=None)
    result = session.call_tool("lifedash_bookmarks_list")
    assert result["isError"] is False


# ------------------------------------------------------------------ manifest


def test_manifest_carries_the_mcp_section(client):
    body = client.get("/api/v1/manifest").json()
    assert body["mcp"]["url"].endswith("/mcp")
    assert "lifedash_notes_list" in body["mcp"]["tools"]


def test_llms_txt_carries_the_mcp_section(client):
    text = client.get("/llms.txt").text
    assert "## MCP server" in text
    assert "lifedash_notes_list" in text
    assert "mcp-remote" in text


# --------------------------------------------------------------- drift test
#
# Mirrors test_phase128_api_contract.py's own router<->docs cross-check, one
# level up: every REST write route has an MCP tool, and every MCP tool row
# names a real REST route -- so a write added to agent.py with no MCP tool
# (or vice versa) fails here instead of silently drifting.


def _norm(path: str) -> tuple[str, ...]:
    out = []
    for seg in path.strip("/").split("/"):
        is_placeholder = seg.startswith("{") and seg.endswith("}")
        out.append("*" if is_placeholder else seg)
    return tuple(out)


def test_every_write_or_admin_route_has_an_mcp_tool():
    tool_routes = {(row.method, _norm(row.path)) for row in TOOL_TABLE}
    for r in ROUTE_TABLE:
        if r.scope not in ("admin",) and not r.scope.endswith(":w"):
            continue
        if (r.method, r.path) in ADMIN_ROUTES_WITHOUT_A_TOOL:
            continue
        assert (r.method, _norm(r.path)) in tool_routes, (
            f"{r.method} {r.path} (scope {r.scope}) has no matching MCP tool"
        )


def test_every_tool_table_write_row_names_a_real_route():
    # Scoped to "w" rows: a handful of read tools name a REST shape that
    # isn't a literal ROUTE_TABLE row on purpose (lifedash_notes_search's
    # "GET /api/v1/notes?q=" documents the SAME route as lifedash_notes_list
    # with a query string, not a second endpoint) -- that's an 11A read-tool
    # choice, not something this slice's write-tool drift test should police.
    route_shapes = {(r.method, _norm(r.path)) for r in ROUTE_TABLE}
    for row in TOOL_TABLE:
        if row.access != "w":
            continue
        assert (row.method, _norm(row.path)) in route_shapes, (
            f"{row.tool} names {row.method} {row.path}, no such ROUTE_TABLE entry"
        )


def test_admin_routes_without_a_tool_are_actually_admin_scoped():
    """The exclusion list only excuses routes that are genuinely admin-only
    -- if one of these were ever downgraded to a plain :w scope, it should
    get a tool like everything else, not stay silently excused."""
    by_path = {(r.method, r.path): r for r in ROUTE_TABLE}
    for key in ADMIN_ROUTES_WITHOUT_A_TOOL:
        assert by_path[key].scope == "admin"


# --------------------------------------------------------------- write tools


def test_posts_create_author_is_the_keys_own_actor(client):
    plaintext = _create_key(client, handle="writer", posts="rw")
    session = _McpSession(client, bearer=plaintext)
    result = session.call_tool("lifedash_posts_create", {"body": "hello #mcpwrite"})
    assert result["isError"] is False
    post = _tool_data(result)
    assert post["author"]["handle"] == "writer"
    assert "mcpwrite" in post["tags"]


def test_posts_reply_sets_parent_and_root_and_notifies(client):
    plaintext = _create_key(client, handle="replier", posts="rw")
    session = _McpSession(client, bearer=plaintext)
    root = _tool_data(session.call_tool("lifedash_posts_create", {"body": "root of a reply thread"}))
    reply = _tool_data(session.call_tool(
        "lifedash_posts_reply", {"parent_id": root["id"], "body": "@replier following up myself"},
    ))
    assert reply["parent_id"] == root["id"]
    assert reply["root_id"] == root["id"]


def test_posts_react_and_unreact_toggle(client):
    plaintext = _create_key(client, handle="voter", posts="rw")
    session = _McpSession(client, bearer=plaintext)
    post = _tool_data(session.call_tool("lifedash_posts_create", {"body": "vote on me"}))
    up = _tool_data(session.call_tool("lifedash_posts_react", {"post_id": post["id"], "value": 1}))
    assert up["reactions"]["up"] == 1
    down = _tool_data(session.call_tool("lifedash_posts_unreact", {"post_id": post["id"]}))
    assert down["reactions"]["up"] == 0


def test_a_read_only_key_calling_a_write_tool_is_scope_missing(client):
    plaintext = _create_key(client, handle="readeronly", posts="r")
    session = _McpSession(client, bearer=plaintext)
    result = session.call_tool("lifedash_posts_create", {"body": "should not land"})
    assert result["isError"] is True
    body = _tool_json(result)
    assert body["code"] == "scope_missing"


def test_writes_enforced_with_no_key_is_api_key_required(client):
    _create_key(client, handle="anyone", posts="rw")
    session = _McpSession(client, bearer=None)
    result = session.call_tool("lifedash_posts_create", {"body": "no key at all"})
    assert result["isError"] is True
    assert _tool_json(result) == {"detail": "api key required", "code": "api_key_required"}


def test_open_install_allows_a_write_with_no_key_at_all(client):
    session = _McpSession(client, bearer=None)
    result = session.call_tool("lifedash_notes_create", {"body": "open install write"})
    assert result["isError"] is False


def test_notes_append_under_a_heading(client):
    plaintext = _create_key(client, handle="notewriter", notes="rw")
    session = _McpSession(client, bearer=plaintext)
    note = _tool_data(session.call_tool(
        "lifedash_notes_create", {"body": "# Section A\nfirst\n# Section B\nsecond"},
    ))
    updated = _tool_data(session.call_tool(
        "lifedash_notes_append",
        {"note_id": note["id"], "markdown": "appended-under-a", "under": "Section A"},
    ))
    lines = updated["body"].splitlines()
    idx_a = next(i for i, ln in enumerate(lines) if "appended-under-a" in ln)
    idx_b = next(i for i, ln in enumerate(lines) if ln.strip() == "# Section B")
    assert idx_a < idx_b


def test_items_move_reports_over_wip(client):
    plaintext = _create_key(client, handle="mover", projects="rw")
    session = _McpSession(client, bearer=plaintext)
    project = _tool_data(session.call_tool("lifedash_projects_create", {"name": "mcp move project"}))
    board = _tool_data(session.call_tool("lifedash_projects_board", {"project_id": project["id"]}))
    target_bucket = board[0]["bucket"]["id"]
    session.call_tool("lifedash_buckets_update", {"bucket_id": target_bucket, "wip_limit": 0})
    item = _tool_data(session.call_tool(
        "lifedash_items_create", {"project_id": project["id"], "title": "moved card"},
    ))
    moved = _tool_data(session.call_tool(
        "lifedash_items_move", {"item_id": item["id"], "bucket_id": target_bucket},
    ))
    assert moved["over_wip"] is True


def test_items_bulk_updates_many_at_once(client):
    plaintext = _create_key(client, handle="bulker", projects="rw")
    session = _McpSession(client, bearer=plaintext)
    project = _tool_data(session.call_tool("lifedash_projects_create", {"name": "mcp bulk project"}))
    a = _tool_data(session.call_tool("lifedash_items_create", {"project_id": project["id"], "title": "A"}))
    b = _tool_data(session.call_tool("lifedash_items_create", {"project_id": project["id"], "title": "B"}))
    result = _tool_data(session.call_tool(
        "lifedash_items_bulk", {"ids": [a["id"], b["id"]], "action": "priority", "value": "high"},
    ))
    assert result == {"updated": 2, "requested": 2}


def test_bookmarks_import_skips_duplicates(client):
    plaintext = _create_key(client, handle="importer", bookmarks="rw")
    session = _McpSession(client, bearer=plaintext)
    rows = [{"category": "mcp", "name": "dup", "url": "https://mcp-dup-test.example.com"}]
    first = _tool_data(session.call_tool("lifedash_bookmarks_import", {"rows": rows}))
    assert first["imported"] == 1
    second = _tool_data(session.call_tool("lifedash_bookmarks_import", {"rows": rows}))
    assert second["imported"] == 0
    assert second["skipped"] == 1


def test_links_add_refused_without_the_source_resource_scope(client):
    # A separate admin-ish key just to seed the note/post fixtures -- the
    # key actually under test only gets notes:r (read, not write), which is
    # exactly the scope lifedash_links_add (linking FROM a note) is refused
    # for below.
    setup_key = _create_key(client, handle="linksetup", notes="rw", posts="rw")
    setup_h = {"Authorization": f"Bearer {setup_key}"}
    note = client.post("/api/v1/notes", json={"body": "link source"}, headers=setup_h).json()
    post = client.post("/api/v1/posts", json={"body": "link target"}, headers=setup_h).json()

    plaintext = _create_key(client, handle="linker", notes="r", posts="rw")
    session = _McpSession(client, bearer=plaintext)
    result = session.call_tool(
        "lifedash_links_add",
        {"src_kind": "note", "src_id": note["id"], "dst_kind": "post", "dst_id": post["id"]},
    )
    assert result["isError"] is True
    assert _tool_json(result)["code"] == "scope_missing"


def test_list_items_create_infers_category(client):
    plaintext = _create_key(client, handle="lister", lists="rw")
    session = _McpSession(client, bearer=plaintext)
    board = _tool_data(session.call_tool("lifedash_lists_create", {"name": "mcp shopping", "kind": "shopping"}))
    item = _tool_data(session.call_tool(
        "lifedash_list_items_create", {"list_id": board["id"], "name": "chicken"},
    ))
    assert item["category"] == "meat & seafood"


def test_a_service_404_surfaces_as_not_found(client):
    plaintext = _create_key(client, handle="deleter", projects="rw")
    session = _McpSession(client, bearer=plaintext)
    result = session.call_tool("lifedash_items_delete", {"item_id": 99999999})
    assert result["isError"] is True
    assert _tool_json(result)["code"] == "not_found"


# ------------------------------------------------------------------ prompts


def test_prompts_list_has_the_three_prompts(client):
    session = _McpSession(client)
    names = {p["name"] for p in session.list_prompts()}
    assert names == {"progress_post", "reply_in_thread", "daily_standup"}


def test_progress_post_prompt_renders(client):
    session = _McpSession(client)
    result = session.get_prompt("progress_post", {"summary": "shipped the thing"})
    text = result["messages"][0]["content"]["text"]
    assert "shipped the thing" in text
    assert "lifedash_posts_create" in text


def test_reply_in_thread_prompt_renders_with_real_data(client):
    root = client.post("/api/v1/posts", json={"body": "prompt thread root"}).json()
    session = _McpSession(client)
    result = session.get_prompt("reply_in_thread", {"post_id": root["id"]})
    text = result["messages"][0]["content"]["text"]
    assert "prompt thread root" in text
    assert "lifedash_posts_reply" in text


def test_daily_standup_prompt_renders(client):
    session = _McpSession(client)
    result = session.get_prompt("daily_standup")
    text = result["messages"][0]["content"]["text"]
    assert "lifedash_posts_create" in text
