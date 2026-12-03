"""Hard line breaks: Shift+Enter's <br> survives the round trip.

Spelling is the CommonMark backslash hard break: a line ending in ONE backslash
(an odd count -- two is an escaped backslash) continues the same paragraph /
list item / quote paragraph with a <br> instead of a space. A line that is
exactly one backslash keeps its older meaning, a blank paragraph.

Two halves, as in test_phase35_roundtrip: render() is called directly, and the
real notes_serialize.js runs under node (tests/js/roundtrip.mjs) on either
render() output or hand-built editor DOM.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from app.services.markdown import plain_text, render
from tests.test_phase35_roundtrip import _HARNESS, _to_tree

B = "\\"  # one backslash

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node runs the serializer")


def _serialize_html(cases: dict[str, str]) -> dict[str, str]:
    """Editor DOM (as HTML) -> markdown through the real serializer."""
    payload = [{"name": k, "tree": _to_tree(v)} for k, v in cases.items()]
    result = subprocess.run(
        ["node", str(_HARNESS)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return {e["name"]: e["markdown"] for e in json.loads(result.stdout)}


def _ser(html: str) -> str:
    return _serialize_html({"c": html})["c"]


def _roundtrip(md: str) -> str:
    return _serialize_html({"c": render(md)})["c"]


# ------------------------------------------------------------- render()


def test_paragraph_hard_break() -> None:
    assert render(f"one{B}\ntwo") == "<p>one<br>two</p>"


def test_paragraph_plain_newline_still_a_space() -> None:
    assert render("one\ntwo") == "<p>one two</p>"


def test_several_breaks_and_empty_line_between() -> None:
    assert render(f"a{B}\nb{B}\nc") == "<p>a<br>b<br>c</p>"
    assert render(f"a{B}\n{B}\nb") == "<p>a<br><br>b</p>"


def test_list_item_continuation_indented() -> None:
    out = render(f"- one{B}\n  two\n- next")
    assert out == "<ul>\n<li>one<br>two</li>\n<li>next</li>\n</ul>"


def test_ordered_and_task_continuation() -> None:
    assert "<li>one<br>two</li>" in render(f"1. one{B}\n   two")
    task = render(f"- [ ] one{B}\n  two")
    assert "<span>one<br>two</span>" in task and 'aria-label="one two"' in task


def test_list_line_without_break_still_ends_the_list() -> None:
    assert render("- one\n  two") == "<ul>\n<li>one</li>\n</ul>\n<p>two</p>"


def test_list_continuation_that_looks_like_a_block_must_be_escaped() -> None:
    # Unescaped, "- x" after a break is a new item; escaped it is item text.
    assert f"<li>a{B}</li>\n<li>x</li>" in render(f"- a{B}\n- x")
    assert "<li>a<br>- x</li>" in render(f"- a{B}\n  {B}- x")


def test_nested_list_after_continuation() -> None:
    out = render(f"- a{B}\n  b\n  - c")
    assert "<li>a<br>b" in out and "<li>c</li>" in out


def test_blockquote_paragraph_hard_break() -> None:
    assert render(f"> one{B}\n> two") == "<blockquote><p>one<br>two</p></blockquote>"


def test_blockquote_list_continuation() -> None:
    assert "<li>one<br>two</li>" in render(f"> - one{B}\n>   two")


def test_heading_is_one_line() -> None:
    # A heading cannot hold a break; the backslash stays text, the next line is a paragraph.
    assert render(f"## h{B}\nx") == f"<h3>h{B}</h3>\n<p>x</p>"


def test_line_that_is_exactly_a_backslash_is_still_a_blank_paragraph() -> None:
    assert render(B) == '<p class="note-blank"><br></p>'
    assert render(f"a\n\n{B}\n\nb") == '<p>a</p>\n<p class="note-blank"><br></p>\n<p>b</p>'


def test_trailing_escaped_backslash_is_text_not_a_break() -> None:
    assert render(B * 2 + "\nb") == f"<p>{B} b</p>"
    # three = escaped backslash + break
    assert render(B * 3 + "\nb") == f"<p>{B}<br>b</p>"


def test_trailing_backslash_on_last_line_is_left_alone() -> None:
    assert render(f"a{B}") == f"<p>a{B}</p>"


def test_break_inside_emphasis_and_url_line() -> None:
    assert render(f"**a{B}\nb**") == "<p><strong>a<br>b</strong></p>"
    out = render(f"see https://example.com{B}\nnext")
    assert 'href="https://example.com"' in out and "<br>next" in out


def test_plain_text_drops_the_break_backslash() -> None:
    assert plain_text(f"a{B}\nb") == "a b"
    assert plain_text(f"a{B * 2}\nb").startswith(f"a{B}")


# --------------------------------------------------- serializer (node)


@needs_node
def test_serializer_paragraph_br() -> None:
    assert _ser("<p>one<br>two</p>") == f"one{B}\ntwo"


@needs_node
def test_serializer_li_br_indents_continuation() -> None:
    assert _ser("<ul><li>one<br>two</li><li>next</li></ul>") == f"- one{B}\n  two\n- next"
    assert _ser("<ol><li>one<br>two</li></ol>") == f"1. one{B}\n  two"
    assert _ser("<ul><li>a<ul><li>b<br>c</li></ul></li></ul>") == f"- a\n  - b{B}\n    c"


@needs_node
def test_serializer_blockquote_br() -> None:
    assert _ser("<blockquote><p>one<br>two</p></blockquote>") == f"> one{B}\n> two"


@needs_node
def test_serializer_heading_br_becomes_space() -> None:
    assert _ser("<h3>one<br>two</h3>") == "## one two"


@needs_node
def test_serializer_trailing_and_leading_br_are_ignored() -> None:
    assert _ser("<p>text<br></p>") == "text"
    assert _ser("<p>text<br><br></p>") == "text"
    assert _ser("<p><br>text</p>") == "text"
    assert _ser("<ul><li>x<br></li></ul>") == "- x"


@needs_node
def test_serializer_empty_paragraph_is_still_the_blank_line() -> None:
    assert _ser("<p>a</p><p><br></p><p>b</p>") == f"a\n\n{B}\n\nb"


@needs_node
def test_serializer_double_br_and_block_like_line_are_escaped() -> None:
    assert _ser("<p>a<br><br>b</p>") == f"a{B}\n{B}\nb"
    assert _ser("<p>a<br>- b</p>") == f"a{B}\n{B}- b"


@needs_node
def test_serializer_table_cell_br_is_space() -> None:
    out = _ser("<table><tr><th>a<br>b</th></tr><tr><td>c</td></tr></table>")
    assert out.splitlines()[0] == "| a b |"


@needs_node
def test_text_ending_in_a_backslash_round_trips() -> None:
    # The serializer escapes a literal backslash to two, so the line is "a\\".
    assert _ser(f"<p>a{B}</p>") == f"a{B}{B}"
    assert render(f"a{B}{B}") == f"<p>a{B}</p>"
    # ...and still does when a <br> follows it (three backslashes, odd).
    assert _ser(f"<p>a{B}<br>b</p>") == f"a{B * 3}\nb"
    assert render(f"a{B * 3}\nb") == f"<p>a{B}<br>b</p>"


@needs_node
@pytest.mark.parametrize(
    "md",
    [
        f"one{B}\ntwo",
        f"one{B}\ntwo{B}\nthree",
        f"a{B}\n{B}\nb",
        f"- one{B}\n  two\n- next",
        f"1. one{B}\n   two\n2. next",
        f"- [ ] one{B}\n  two",
        f"- a\n  - b{B}\n    c",
        f"> one{B}\n> two",
        f"para{B}\nbreak\n\n- list{B}\n  break\n\n## head",
    ],
)
def test_round_trip_is_a_fixpoint(md: str) -> None:
    once = _roundtrip(md)
    assert render(once) == render(md)
    assert _roundtrip(once) == once


@needs_node
def test_round_trip_text_is_byte_stable_for_canonical_spellings() -> None:
    for md in (f"one{B}\ntwo", f"- one{B}\n  two\n- next", f"> one{B}\n> two"):
        assert _roundtrip(md) == md


# ----------------------------------- the two content-loss shapes (node)


@needs_node
def test_text_directly_inside_a_list_is_an_item() -> None:
    assert _ser("<ul>bare</ul>") == "- bare"
    assert _ser("<ul>one<b>two</b><li>real</li></ul>") == "- one**two**\n- real"
    assert _ser("<ol>x<li>y</li></ol>") == "1. x\n2. y"
    assert _ser("<ul>  <li>y</li>  </ul>") == "- y"


@needs_node
def test_wrapped_checkbox_is_still_a_task() -> None:
    assert _ser('<ul><li><span><input type="checkbox"></span> buy</li></ul>') == "- [ ] buy"
    assert _ser('<ul><li><label><input type="checkbox" checked> done</label></li></ul>') == "- [x] done"
    assert _ser('<ul><li><p><input type="checkbox"> para</p></li></ul>') == "- [ ] para"
    # direct child still works, and a checkbox that is not first is not hoisted here
    assert _ser('<ul><li><input type="checkbox"> a</li></ul>') == "- [ ] a"
