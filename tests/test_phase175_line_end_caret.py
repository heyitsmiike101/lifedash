"""Slice 17B -- clicking at the end of a line puts the caret there.

The owner: "I am having issues clicking at the end of some lines to type at the
end of a line." Asked whether it was only a line ending in a
link/#ref/@mention/attachment: "Plain text lines too."

Ten cases (BRIEF_17B_line_end_caret.md), driven for real in
tools/webkit/check_line_end_caret.mjs against both WebKit and Chromium, with
the diagnosis run against unfixed main saved alongside this slice's own
report. What the matrix found:

* THE REAL BUG (cases 1 and 9, both engines): wireBlockEndClicks answers
  "click past the end of what's rendered here" with placeCaretAtEndOfBlock
  -- correct for a block's LAST visual line, and wrong by however many
  lines separate it from whichever one was actually clicked. A click just
  past the right edge of a wrapped paragraph's FIRST line landed the caret
  at the very end of the block, several lines below where it was aimed --
  reproduced identically on a wrapped plain paragraph and a wrapped list
  item, which is exactly "plain text lines too". clickPastTarget now names
  WHICH rendered line (rect) a "past" click landed on, and
  placeCaretAtLineEnd places the caret at the end of THAT line;
  placeCaretAtEndOfBlock is only reached when no line matched at all
  (above the first line or below the last one).
* A LINE-GROUPING TRAP THE FIX ITSELF HIT: Range.getClientRects() hands
  back one rect per rendered BOX, not per visual line -- a plain <a> on the
  same line as text is a second box at the same y. Answering off the FIRST
  y-matching rect (the leading text run) called a click on the link's own
  tail "past" a whole line early, one level down from the bug above.
  mergedLineRects folds same-row boxes into one line first.
* A TERMINAL-ATOM TRAP THE FIX ALSO HIT: caretRangeFromPoint does its own
  hit-testing on rendered glyphs with no notion of editability, and for a
  line ending in an attachment chip (contenteditable="false") it happily
  returned a position INSIDE the chip's own label -- which the browser then
  silently refused to type into. lastChildOnLine + placeCaretAtLineEnd's
  atom branch answers a terminal atom (attachment chip, #note-ref, @mention
  pill) with caretAfterAnchor instead, ahead of the general text-geometry
  path.
* NOT REPRODUCED (cases 2-8, 10, both before and after): a click past the
  end of a short plain line, a wrapped block's LAST line, or a SINGLE-line
  block ending in a plain autolink / markdown link / #ref / @mention /
  attachment chip / blockquote line all already landed correctly on
  unfixed main -- the single line IS the block's last line, so
  placeCaretAtEndOfBlock's answer happened to be right for all of them.
  the owner's "some lines... plain text lines too" is explained fully by the one
  bug above; there was no second, atom-specific bug to find in the
  single-line case (the caretRangeFromPoint/atom trap above was introduced
  by this slice's OWN first attempt at a fix, not present on main).
* SAME EITHER WAY: a synthetic dispatched click and a real mouse
  down/move/up gesture landed identically in every case, on both engines --
  ruled out as a distinguishing factor.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_line_end_caret.mjs"
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


def _function(name: str) -> str:
    """The whole text of one function, matched by braces (test_phase36/107's
    own helper)."""
    start = _NOTES_JS.index(name)
    depth, i, started = 0, start, False
    while i < len(_NOTES_JS):
        if _NOTES_JS[i] == "{":
            depth += 1
            started = True
        elif _NOTES_JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return _NOTES_JS[start : i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


# =============================================== the fix, read as source


def test_click_past_end_is_scoped_to_block_level_targets_still() -> None:
    """The round 10 gate this slice must not loosen: only the editor root
    or a block element itself may trigger the override."""
    body = _function("function wireBlockEndClicks")
    assert 'e.target === ed.el' in body
    assert "matches(BLOCKISH)" in body
    assert "if (!onRoot && !onBlock) return;" in body


def test_a_past_click_names_which_line_not_just_whether() -> None:
    """clickPastTarget returns "block", null, or the specific line rect --
    the caller decides between placeCaretAtEndOfBlock and
    placeCaretAtLineEnd off that, rather than always falling through to the
    block."""
    body = _function("function clickPastTarget")
    assert 'return "block";' in body
    assert "x >= lines[i].right ? lines[i] : null" in body
    wired = _function("function wireBlockEndClicks")
    assert 'target === "block"' in wired
    assert "placeCaretAtLineEnd(block, target)" in wired


def test_same_row_boxes_are_merged_before_deciding_past() -> None:
    """A plain <a> on the same line as text is its own getClientRects() box
    -- answering off the first y-matching one alone would call a click on
    the link's own tail "past" a whole line early. mergedLineRects folds
    vertically-overlapping boxes into one line before clickPastTarget looks
    at any of them."""
    body = _function("function mergedLineRects")
    assert "box.top < lines[j].bottom && box.bottom > lines[j].top" in body
    target_body = _function("function clickPastTarget")
    assert "mergedLineRects(block)" in target_body


def test_a_terminal_atom_is_answered_before_caret_range_from_point() -> None:
    """caretRangeFromPoint hit-tests rendered glyphs with no notion of
    editability and can return a position INSIDE a contenteditable="false"
    atom's own label -- silently untypable. placeCaretAtLineEnd checks
    lastChildOnLine for an atom FIRST and answers with caretAfterAnchor,
    never reaching caretRangeFromPoint for that line at all."""
    body = _function("function placeCaretAtLineEnd")
    assert 'getAttribute("contenteditable") === "false"' in body
    assert "caretAfterAnchor(last)" in body
    assert body.index("caretAfterAnchor(last)") < body.index("caretRangeFromPoint")


def test_line_end_falls_through_to_block_only_when_no_line_matched() -> None:
    wired = _function("function wireBlockEndClicks")
    assert 'target === "block") placeCaretAtEndOfBlock(block);' in wired
    assert "else placeCaretAtLineEnd(block, target);" in wired


# ================================================== the real browser


@pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_a_click_past_a_lines_end_lands_the_caret_on_that_line(live_app: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    result = subprocess.run(
        ["node", str(_CHECK), base],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for engine, cases in report.items():
        for key, case in cases.items():
            assert "error" not in case, f"{engine}/{key}: {case.get('error')}"
            assert case["saved"] is True, f"{engine}/{key}: the save never landed"

        # -- 1: click past a wrapped paragraph's FIRST visual line: the
        #       marker lands at the END of that line, not the block's ------
        c1 = cases["c1_wrappedLine1End"]
        assert c1["point"]["lineCount"] >= 3, "the seed text must actually wrap"
        assert "MARK1" in c1["after"]
        assert not c1["after"].endswith("MARK1")   # NOT the end of the block
        line1_words = c1["after"].split("MARK1")[0].split()
        # Whichever words rendering put on line 1, MARK1 sits immediately
        # after the last of them and before whatever follows -- a real
        # mid-block position, never the tail of the full 40-word paragraph.
        assert len(line1_words) < 40

        # ...and the synthetic-dispatch variant agrees with the real
        # mouse gesture: not a distinguishing factor.
        c1s = cases["c1_wrappedLine1End_synthetic"]
        plain_position = c1["after"].index("MARK1")
        synth_position = c1s["after"].index("MARK1S")
        assert plain_position == synth_position, "synthetic vs real click disagreed"

        # -- 2: click past the wrapped block's LAST line (control): the end
        #       of the block IS the end of that line ------------------------
        c2 = cases["c2_wrappedLastLineEnd_control"]
        assert c2["after"].endswith("MARK2")

        # -- 3: a short plain line, click in the margin (control) -----------
        assert cases["c3_shortLineMargin_control"]["after"] == "shortMARK3"

        # -- 4-8: a single-line block ending in a plain autolink / markdown
        #    link / #ref chip / @mention pill / attachment chip -- the
        #    marker lands right after the rendered content, never inside it -
        assert cases["c4_plainAutolinkEnd"]["after"] == "line ending https://example.com/xMARK4"
        assert cases["c5_markdownLinkEnd"]["after"] == "line ending in [text](https://example.com/y)MARK5"
        assert cases["c6_noteRefChipEnd"]["after"] == "see #99999MARK6"
        assert cases["c7_mentionPillEnd"]["after"] == "ping @ownerMARK7"
        assert cases["c8_attachmentChipEnd"]["after"] == "get [report.pdf](/media/fake123abc.pdf)MARK8"

        # -- 9: a wrapped LIST ITEM, click past its first visual line --------
        c9 = cases["c9_listItemWrappedLine1End"]
        assert c9["point"]["lineCount"] >= 3
        assert "MARK9" in c9["after"]
        assert not c9["after"].endswith("MARK9")
        assert len(c9["after"].split("MARK9")[0].split()) < 40

        # -- 10: a line inside a blockquote container --------------------
        assert cases["c10_blockquoteLineEnd"]["after"] == "> quotedMARK10"
