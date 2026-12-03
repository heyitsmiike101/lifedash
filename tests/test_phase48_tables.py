"""Tables.

The first thing in this editor that is two-dimensional, and it exists on three
sides at once: markdown.render() builds the DOM, notes.js edits it,
notes_serialize.js walks it back into markdown on every pause in typing. Those
three are a contract rather than three implementations of an idea -- a shape
one of them does not recognise is a table that quietly disappears the next time
the note saves. Most of what follows is about the round trip for that reason.

The rest is about NOT seeing a table where there isn't one. A line with a pipe
in it is very often just a line with a pipe in it, and turning prose into a
table because somebody wrote "a | b" would be worse than having no tables.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.services.markdown import plain_text, render
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_tables.mjs"
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")

SIMPLE = "| Name | Qty |\n| --- | --- |\n| Apples | 3 |"


def _cells(html: str, tag: str) -> list[str]:
    # \b after the tag name, or "<th[^>]*>" cheerfully matches "<thead>" and
    # the first cell comes back as "<tr><th>Name".
    return re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", html, re.S)


# ------------------------------------------------------------- what renders


def test_a_table_renders_as_one():
    html = render(SIMPLE)
    assert '<table class="note-table">' in html
    assert _cells(html, "th") == ["Name", "Qty"]
    assert _cells(html, "td") == ["Apples", "3"]


def test_alignment_is_a_class_never_an_inline_style():
    """The editable DOM is a closed vocabulary the serializer reads back. A
    style attribute is something it would have to parse rather than recognise,
    and parsing CSS to find out what a note said is not a road to start down."""
    html = render("| l | c | r |\n| :--- | :---: | ---: |\n| 1 | 2 | 3 |")
    assert "style=" not in html
    assert 'class="ta-left"' in html
    assert 'class="ta-center"' in html
    assert 'class="ta-right"' in html


def test_the_default_alignment_says_nothing():
    assert "ta-" not in render(SIMPLE)


def test_a_cell_is_still_markdown():
    html = render("| a | b |\n| --- | --- |\n| **bold** | [x](https://example.com) |")
    assert "<strong>bold</strong>" in html
    assert 'href="https://example.com"' in html


def test_a_tag_in_a_cell_still_filters():
    html = render("| a |\n| --- |\n| #medical |")
    assert 'href="/notes?tag=medical"' in html


def test_an_escaped_pipe_is_a_pipe_in_a_cell():
    html = render("| a | b |\n| --- | --- |\n| x \\| y | z |")
    assert _cells(html, "td") == ["x | y", "z"]


def test_a_ragged_row_is_padded_not_dropped():
    """A half-typed table is the normal state of a table being typed."""
    html = render("| a | b | c |\n| --- | --- | --- |\n| 1 |")
    assert _cells(html, "td") == ["1", "", ""]


def test_an_overlong_row_is_truncated_to_the_header():
    html = render("| a | b |\n| --- | --- |\n| 1 | 2 | 3 | 4 |")
    assert _cells(html, "td") == ["1", "2"]


def test_a_cell_cannot_carry_markup():
    html = render("| a |\n| --- |\n| <script>alert(1)</script> |")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


# ---------------------------------------------------- what is NOT a table


def test_a_line_with_a_pipe_in_it_is_just_a_line():
    html = render("the cost is 3 | 4 depending on the day")
    assert "<table" not in html


def test_no_delimiter_row_means_no_table():
    html = render("| a | b |\n| 1 | 2 |")
    assert "<table" not in html


def test_a_delimiter_of_the_wrong_width_means_no_table():
    """Two headers and three delimiters is somebody mid-edit, not a table --
    and guessing which they meant is how you rearrange their note for them."""
    assert "<table" not in render("| a | b |\n| --- | --- | --- |\n| 1 | 2 |")


def test_a_table_inside_a_code_fence_is_code():
    html = render("```\n| a | b |\n| --- | --- |\n| 1 | 2 |\n```")
    assert "<table" not in html
    assert "<pre>" in html


def test_a_table_too_wide_is_left_as_text():
    """Agent-writable input. An unbounded row loop building strings is a memory
    problem rather than a formatting one."""
    wide = "| " + " | ".join(str(i) for i in range(40)) + " |\n"
    wide += "| " + " | ".join("---" for _ in range(40)) + " |\n"
    wide += "| " + " | ".join("x" for _ in range(40)) + " |"
    assert "<table" not in render(wide)


def test_a_table_too_long_is_left_as_text():
    long = "| a |\n| --- |\n" + "\n".join("| x |" for _ in range(300))
    html = render(long)
    assert "<table" not in html
    # And it does not raise, and it does not silently render the first 200
    # rows with the rest dropped where nobody would look.
    assert "x" in html


def test_a_table_does_not_break_what_follows_it():
    html = render("| a |\n| --- |\n| 1 |\n\n# A heading after it")
    assert "<h2>A heading after it</h2>" in html


def test_a_table_closes_an_open_list():
    html = render("- one\n- two\n\n| a |\n| --- |\n| 1 |")
    assert html.index("</ul>") < html.index("<table")


# --------------------------------------------------------------- snippets


def test_a_snippet_of_a_table_reads_as_words():
    """A search result that opens with a row of dashes is quoting punctuation
    at the reader."""
    assert plain_text(SIMPLE) == "Name Qty Apples 3"


def test_a_snippet_does_not_lose_an_ordinary_pipe():
    assert plain_text("a note about a | b") == "a note about a b"


# ------------------------------------------------------------- the render route


def test_markdown_can_be_rendered_for_the_editor(client):
    r = client.post("/ui/notes/render", data={"markdown": "**bold**"})
    assert r.status_code == 200
    assert "<strong>bold</strong>" in r.text


def test_the_render_route_is_the_same_gatekeeper(client):
    """Whatever reaches it is subject to the escaping and the URL checks that
    an agent's note is. It is not a second, weaker door."""
    r = client.post("/ui/notes/render", data={"markdown": "[x](javascript:alert(1))"})
    # It comes back as the literal text somebody typed, which is the correct
    # answer and still contains the word -- what must not exist is a link to it.
    assert "<a" not in r.text
    assert 'href="javascript:' not in r.text
    r = client.post("/ui/notes/render", data={"markdown": "<script>alert(1)</script>"})
    assert "<script>" not in r.text


def test_the_render_route_leaves_cards_out(client):
    """A card is markup no markdown describes, so it must not exist inside an
    editor -- the serializer would have to invent a way to write it back."""
    r = client.post("/ui/notes/render", data={"markdown": "https://example.com"})
    assert "link-card" not in r.text


def test_the_render_route_has_a_ceiling(client):
    r = client.post("/ui/notes/render", data={"markdown": "x" * (300 * 1024)})
    assert r.status_code == 413


# ------------------------------------------------------------------- the CSS


def test_a_wide_table_scrolls_inside_itself():
    """The page must fit the device -- a table is the one block that cannot be
    made narrower by wrapping its text."""
    rule = re.search(r"\.note-body \.note-table,[^{]*\{([^}]*)\}", _CSS)
    assert rule and "overflow-x: auto" in rule.group(1)


def test_the_inner_table_has_a_floor_not_a_ceiling():
    """width:100% is both, so a fourteen-column table obediently squeezed into
    the panel and never overflowed -- which meant it never scrolled either, and
    the scroll box was decoration."""
    rule = re.search(r"\.note-body \.note-table > \*,[^{]*\{([^}]*)\}", _CSS)
    assert rule
    assert "min-width: 100%" in rule.group(1)
    assert re.search(r"(?<!min-)width: 100%", rule.group(1)) is None


# --------------------------------------------------------------- in a browser


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_tables_survive_being_edited(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Every shape in, the same shape out. This is the contract.
    for case in report["roundTrip"]:
        assert case["same"], f"{case['source']!r} came back as {case['out']!r}"

    # Inserted from the slash menu, filled in by tabbing, and still there after
    # a real save and a reopen.
    assert report["inserted"].startswith("start here\n\n| Item |")
    assert "| Item | Cost | Note |" in report["tabbed"]
    assert report["storedAfterClose"] == report["tabbed"]

    # Tab in the last cell adds a row rather than escaping the editor.
    assert report["tabAtEnd"].endswith("| new |  |")

    # Enter moves down instead of splitting the cell. Left to the browser it
    # makes a <p> inside the <td> -- markup no markdown describes.
    assert report["noParagraphInCell"] is True
    assert report["enterInCell"].endswith("| below |  |")

    # Rows and columns, from the menu that a phone can also reach.
    assert "Insert row below" in report["menuItems"]
    assert "Delete table" in report["menuItems"]
    assert report["afterInsertRow"] == "| a | b |\n| --- | --- |\n| 1 | 2 |\n|  |  |"
    assert report["afterInsertColumn"].startswith("| a |  | b |")

    # The header row cannot be deleted out from under the table: a table with
    # no header is not a shape the markdown has.
    assert report["headerSurvivedDelete"] == "| a | b |\n| --- | --- |\n| 1 | 2 |"

    # Wide tables scroll; the page never does.
    assert report["wide"]["tableScrolls"] is True
    assert report["wide"]["pageScrollsSideways"] is False
