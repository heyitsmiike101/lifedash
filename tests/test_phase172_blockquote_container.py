"""Slice 16E -- a quote is a block CONTAINER, not one blockquote per line.

The owner: "When replying to something in a post, when you post it, it loses all
its formatting." Reproduced on his own data, not re-derived: post #100 on the
live feed (`GET /api/v1/posts/100`, read-only) is a reply built by typing a
nested bullet list inside a quote in the real editor. Rendered through the OLD
`markdown.py`, that body came back as SEVENTEEN separate one-line
`<blockquote>` elements and not one `<ul>` -- every "- " sat there as literal
text, because `_QUOTE` matched one line at a time and never looked inside a
quote for anything but inline text.

The fix makes a blockquote a block container in all three files that share
the editor's closed vocabulary (CLAUDE.md): `markdown.py`'s `_QUOTE` branch
now gathers every consecutive ">" line into one run and feeds it back through
the SAME recursive block parser, `notes_serialize.js`'s BLOCKQUOTE handling in
`serializeBlock` walks its children the same way the document root does
(`serializeBlocks`) and re-quotes the result line by line, and `notes.js`
builds/edits a quote as a container (`toggleQuote`, `exitEmptyQuote`,
`unwrapQuoteOnBackspace`) instead of leaning on the browser's own
`formatBlock`, which wraps each selected block in its own blockquote rather
than one shared one.

The node-side round trip (render() -> notes_serialize.js under node) for
these same shapes, plus the owner's post #100 verbatim, lives in
tests/test_phase35_roundtrip.py's ROUND_TRIP corpus (see its own "Slice 16E"
comment) rather than being duplicated here -- this module is the renderer's
own half of the contract, checked directly against the HTML it builds.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app.services import markdown as md

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_blockquote.mjs"

# the owner's post #100, verbatim -- fetched once from the live host
# (`GET http://lifedash.example.lan/api/v1/posts/100`, read-only) and pinned here exactly
# as tests/test_phase35_roundtrip.py's ROUND_TRIP["post_100"] pins it, so both
# halves of the contract (render() alone, and render()+serialize() together)
# are checked against the same real bug report rather than two hand-typed
# approximations of it that could quietly drift apart.
POST_100 = (
    "> @claude-code I have some changes\n\n"
    "> - Sidebar\n"
    '>   - Theme options, text size, "lock and forget device" should all be under a settings section.\n'
    ">   - Terms, privacy, accessibility, help should be on the bottom of pages, not the sidebar. help should also be in settings.\n"
    ">   - The Data section should be in settings.\n"
    ">   - There should be a help link under all the main links in the sidebar.\n"
    ">     - Help should explain every part of the application and how to use it.\n"
    ">     - Each page should have it's section from help visible as an overlay to help a user configure. this hsould be linked in a way so that if the main help is edited, it edits it's section on the specific page.\n"
    ">     - Help should have a diagram of all different relationships\n"
    ">       - Household and members\n"
    ">       - Shared Households\n"
    ">       - Shared Items\n"
    ">       - Trustees\n"
    ">       - How the death delegations works\n"
    "> - Activity fails to load.\n"
    "> - Security should be in settings.\n"
    "> - Everything in setup should be on the home page."
)


def test_post_100_renders_as_one_quote_with_a_nested_list() -> None:
    """The acceptance case: exactly ONE blockquote holds the nested list (the
    other, "@claude-code I have some changes", is a separate quote -- the two
    are split by a genuinely blank, unquoted line in the source, same as two
    plain paragraphs would be), and every bullet is a real <li>, not text."""
    html = md.render(POST_100)
    assert html.count("<blockquote>") == 2
    # The SECOND blockquote is the one with the list -- find it by content.
    list_quote_start = html.index("<blockquote><ul>")
    list_quote_html = html[list_quote_start:]
    assert list_quote_html.count("<ul>") == 4      # top level + 3 nested levels
    assert list_quote_html.count("<li>") == 16     # every "- " line, none left as text
    assert "- Sidebar" not in html, "a bullet marker leaked through as literal text"
    assert "&gt;" not in html, "a quote marker leaked through as literal text"


def test_post_100_first_quote_is_a_plain_one_line_quote() -> None:
    html = md.render(POST_100)
    first_quote = html[: html.index("<blockquote><ul>")]
    assert "<blockquote>" in first_quote
    assert "I have some changes" in first_quote
    assert "<ul>" not in first_quote


@pytest.mark.parametrize(
    "name,source,expect_ul,expect_li_count",
    [
        ("flat_list", "> - a\n> - b", True, 2),
        ("nested_list", "> - a\n>   - b\n> - c", True, 3),
        ("task_list", "> - [ ] a\n> - [x] b", True, 2),
    ],
)
def test_a_list_inside_a_quote_becomes_a_real_list(
    name: str, source: str, expect_ul: bool, expect_li_count: int
) -> None:
    html = md.render(source)
    assert html.count("<blockquote>") == 1, name
    assert ("<ul>" in html) is expect_ul, name
    assert html.count("<li") == expect_li_count, name
    assert "- " not in html.replace("</li>", ""), f"{name}: a bullet marker leaked through as text"


def test_a_quote_with_two_paragraphs_keeps_them_apart() -> None:
    """A bare quoted "> " line is a blank line INSIDE the quote -- it must
    not end the quote (that takes a line with no ">" at all) and it must
    produce two <p>s, not one paragraph with the break silently dropped."""
    html = md.render("> first para\n>\n> second para")
    assert html.count("<blockquote>") == 1
    assert html.count("<p>") == 2
    assert "first para" in html and "second para" in html


def test_two_quoted_lines_with_no_blank_between_them_are_one_paragraph() -> None:
    """Consistent with how a plain paragraph already works in this renderer
    (two consecutive non-blank lines with no blank line between them are one
    lazily-continued paragraph): a quote is a block container that runs the
    SAME parser, so it gets the same lazy join, not the "one blockquote per
    physical line" special case this slice removed."""
    html = md.render("> first line\n> second line")
    assert html.count("<blockquote>") == 1
    assert html.count("<p>") == 1
    assert "first line second line" in html


def test_a_quote_followed_by_a_plain_paragraph_stays_two_blocks() -> None:
    html = md.render("> quoted\n\nAfter the quote.")
    assert html.index("<blockquote>") < html.index("<p>After the quote.</p>")
    assert html.count("<blockquote>") == 1


def test_a_plain_paragraph_followed_by_a_quote_stays_two_blocks() -> None:
    html = md.render("Before the quote.\n\n> quoted")
    assert html.index("<p>Before the quote.</p>") < html.index("<blockquote>")
    assert html.count("<blockquote>") == 1


def test_a_mention_and_a_link_inside_a_quote_still_render() -> None:
    html = md.render("> Ping @scout about [this](https://example.com).")
    assert html.count("<blockquote>") == 1
    assert 'data-handle="scout"' in html
    assert 'href="https://example.com"' in html


def test_one_level_of_nested_quote_falls_out_for_free() -> None:
    """`> > x` strips one "> " to get "x" as the (already-quoted) inner line,
    then recurses -- a nested blockquote comes out of the SAME mechanism that
    handles a list inside a quote, with no special case written for it."""
    html = md.render("> > nested quote")
    assert html.count("<blockquote>") == 2
    assert "nested quote" in html


def test_escaping_a_quote_marker_still_refuses_to_be_one() -> None:
    """Guards the existing test_phase20 assertion this slice must not move:
    an escaped ">" is forced plain text and must never open a quote, nested
    grouping included."""
    html = md.render("\\> not a quote\n\\> still not a quote")
    assert "<blockquote>" not in html


# --------------------------------------------------------- real browser


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    port = _free_port()
    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit_bq") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_a_quote_with_a_nested_list_built_by_hand_in_the_reply_box_round_trips(
    live_app: str,
) -> None:
    """The exact path the owner used: real WebKit, real contenteditable, the Posts
    reply box, a quote built with the "> " shortcut then a bullet list typed
    inside it with one nested item. See tools/webkit/check_blockquote.mjs."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["editorDom"]["hasBlockquoteWithList"], report
    assert report["stored"]["found"], report
    assert report["stored"]["oneQuoteBlock"], report["stored"]
    assert report["renderedCard"]["blockquoteWithListCount"] >= 1, report
    assert report["renderedCard"]["onlyOneBlockquoteInReply"] == 1, report
