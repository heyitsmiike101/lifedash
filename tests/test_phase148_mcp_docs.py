"""Phase 148 (slice 11C): the MCP docs, client wiring and v1.39.0 release
bookkeeping.

Everything the actual server does (tools, resources, prompts, auth) is
already covered by `test_phase147_mcp.py`; this module covers the OTHER
half of 11C's brief -- that the docs describing that server can't silently
drift from it, and that the release bookkeeping landed. Reuses
`test_phase147_mcp.py::_McpSession` for the two wire-listing calls (an
established pattern in this suite -- see e.g.
`test_phase127_help.py`'s own `from tests.test_phase38_webkit_enter import
live_app`) rather than a second copy of the same JSON-RPC plumbing.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from app.mcp.registry import PROMPT_NAMES, RESOURCE_URIS, TOOL_TABLE
from app.version import APP_VERSION
from tests.test_phase147_mcp import _McpSession

_ROOT = Path(__file__).resolve().parent.parent


def _read_root_doc(*parts: str) -> str:
    """Reads a repo-root doc file the Docker test image doesn't copy in
    (see the Dockerfile's `test` stage: only `pyproject.toml`, `app/` and
    `tests/`) -- skipped rather than failed there, same reasoning
    `test_phase128_api_contract.py::test_docs_dont_reference_a_route_that_
    doesnt_exist` already uses for README.md/cowork/, so a run's summary is
    honest about not having checked rather than silently passing or failing
    an environment this slice can't fix."""
    path = _ROOT.joinpath(*parts)
    if not path.is_file():
        pytest.skip(f"{'/'.join(parts)} not present in this environment (e.g. the Docker test image)")
    return path.read_text(encoding="utf-8")

# ------------------------------------------------------------- docs content


def test_llms_txt_carries_every_tool_name():
    from app.services.docs_content import LLMS_TXT

    for row in TOOL_TABLE:
        assert row.tool in LLMS_TXT, row.tool


def test_api_docs_md_carries_every_tool_name():
    from app.services.docs_content import API_DOCS_MARKDOWN

    for row in TOOL_TABLE:
        assert row.tool in API_DOCS_MARKDOWN, row.tool


def test_api_docs_and_llms_txt_carry_the_client_snippets():
    from app.services.docs_content import API_DOCS_MARKDOWN, LLMS_TXT

    for text in (API_DOCS_MARKDOWN, LLMS_TXT):
        assert "mcp-remote" in text
        assert "claude mcp add" in text
        # The header value carries no space (mcp-remote's own README: some
        # hosts mangle spaces inside a config file's args when invoking
        # npx) -- the space lives in the env var instead.
        assert "Authorization:${LIFEDASH_KEY}" in text


def test_api_docs_mentions_the_stdio_entry_point():
    from app.services.docs_content import API_DOCS_MARKDOWN

    assert "python -m app.mcp --stdio" in API_DOCS_MARKDOWN
    assert "LIFEDASH_MCP_KEY" in API_DOCS_MARKDOWN


def test_endpoints_served_over_http_route(client):
    r = client.get("/api-docs.md")
    assert r.status_code == 200
    assert "## MCP server" in r.text
    for row in TOOL_TABLE:
        assert row.tool in r.text

    r = client.get("/llms.txt")
    assert r.status_code == 200
    assert "## MCP server" in r.text


# --------------------------------------------------------------- manifest


def test_manifest_mcp_block_is_machine_shaped(client):
    body = client.get("/api/v1/manifest").json()
    mcp = body["mcp"]
    assert mcp["url"].endswith("/mcp")
    assert mcp["tool_count"] == len(TOOL_TABLE)
    assert set(mcp["tools"]) == {row.tool for row in TOOL_TABLE}
    assert mcp["resource_count"] == len(RESOURCE_URIS)
    assert set(mcp["resources"]) == set(RESOURCE_URIS)
    assert set(mcp["prompts"]) == set(PROMPT_NAMES)
    assert mcp["docs_anchor"] == "/api-docs#mcp"
    assert "claude_desktop" in mcp["clients"]
    assert "claude_code" in mcp["clients"]
    assert "stdio" in mcp["clients"]


def test_manifest_desktop_snippet_avoids_the_space_in_args_bug(client):
    """mcp-remote's own README: some hosts (incl. Claude Desktop on Windows)
    mangle spaces inside a config file's `args` when invoking `npx` -- so the
    `--header` value here must carry none; the space belongs in `env`
    instead. A regression here would hand Fable a snippet that fails exactly
    the manual verification 11C's brief asks for."""
    body = client.get("/api/v1/manifest").json()
    cfg = body["mcp"]["clients"]["claude_desktop"]["claude_desktop_config_json"]
    header_arg = cfg["mcpServers"]["lifedash"]["args"][-1]
    assert " " not in header_arg
    assert header_arg == "Authorization:${LIFEDASH_KEY}"
    env_value = cfg["mcpServers"]["lifedash"]["env"]["LIFEDASH_KEY"]
    assert env_value.startswith("Bearer ")


# ------------------------------------------------------- resources/prompts


def test_registry_resource_uris_match_the_wire(client):
    session = _McpSession(client)
    concrete = {r["uri"] for r in session.list_resources()}
    templated = {r["uriTemplate"] for r in session.list_resource_templates()}
    assert concrete | templated == set(RESOURCE_URIS)


def test_registry_prompt_names_match_the_wire(client):
    session = _McpSession(client)
    names = {p["name"] for p in session.list_prompts()}
    assert names == set(PROMPT_NAMES)


# --------------------------------------------------------------- help drawer


def test_every_let_ai_in_tab_mentions_the_mcp_anchor():
    """Every module with a "Let AI in" help tab gets a short "Or use MCP"
    pointer at /api-docs#mcp, per 11C's brief -- Files included, even though
    its paragraph explains there are no lifedash_files_* tools, for the same
    reason there's no REST route either."""
    help_dir = Path(__file__).resolve().parent.parent / "app" / "templates" / "help"
    modules = ["bookmarks", "files", "home", "notes", "posts", "projects", "settings", "weather"]
    for name in modules:
        text = (help_dir / f"{name}.html").read_text(encoding="utf-8")
        assert "let_ai_in" in text, name
        assert "/api-docs#mcp" in text, name


# --------------------------------------------------------- other docs pages


def test_readme_documents_the_mcp_server():
    readme = _read_root_doc("README.md")
    assert "mcp-remote" in readme
    assert "claude mcp add" in readme
    assert "/mcp" in readme


def test_claude_md_documents_the_mcp_server():
    claude_md = _read_root_doc("CLAUDE.md")
    assert "TOOL_TABLE" in claude_md
    assert "gzip" in claude_md.lower()
    assert "RESERVED_SLUGS" in claude_md


def test_feed_agent_brief_mentions_the_mcp_prompts():
    brief = _read_root_doc("cowork", "tasks", "feed-agent.example.md")
    assert "daily_standup" in brief
    assert "reply_in_thread" in brief


# --------------------------------------------------------------- release


def test_pyproject_version_matches_app_version():
    declared = tomllib.loads(
        (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    )["project"]["version"]
    assert declared == APP_VERSION


def test_app_version_is_1_50_0():
    assert APP_VERSION == "1.50.0"


def test_changelog_has_the_current_version():
    changelog = _read_root_doc("CHANGELOG.md")
    assert "## 1.50.0" in changelog


# ------------------------------------------------------------- stdio entry


def test_stdio_entry_help_exits_0():
    """`python -m app.mcp --help` -- run out of process (not imported) so a
    real `SystemExit` from argparse's own `--help` handling is exercised the
    same way a shell invocation would hit it."""
    import subprocess
    import sys

    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "-m", "app.mcp", "--help"],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "--stdio" in result.stdout


def test_stdio_entry_requires_the_mcp_key_env_var(monkeypatch):
    from app.mcp.__main__ import main

    monkeypatch.delenv("LIFEDASH_MCP_KEY", raising=False)
    assert main(["--stdio"]) == 1
