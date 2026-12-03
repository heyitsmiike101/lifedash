"""The remote cursor bug: "should show where the user is typing, not the
beginning of the note."

The wire format for a cursor has always carried both {block, offset} (see
app/services/collab.py's `cursors` list in handle_sync), but paintCursors in
app/static/collab.js only ever painted the BLOCK's own bounding rect -- full
paragraph height, left edge -- and threw offset away entirely. For a
single-block note that reads exactly like the bug report: no matter how far
into the paragraph the far side actually is, their cursor sits at its start.

The fix resolves {block, offset} to the same DOM position placeCaret already
knew how to find (the walk is now shared, via resolveCaretPosition/
caretRange) and measures a COLLAPSED Range there with getClientRects(),
falling back to the block's own rect only when that measurement comes back
empty (an empty block has nothing for a collapsed range to hug).

Two kinds of tests, same split test_phase61_collab_client.py already uses:
source assertions for what a plain read of collab.js can prove -- the paint
path actually consults offset and getClientRects, and never touches the live
selection the way placeCaret is allowed to -- and one real-WebKit check for
the thing only an actual DOM and an actual round trip can prove: that a
cursor typed at the far end of a long line paints well to the right of the
block's own left edge, not at it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_collab.mjs"
_COLLAB_JS = (_ROOT / "app" / "static" / "collab.js").read_text(encoding="utf-8")


def _uncommented(js: str) -> str:
    """The code, without the prose about it. Copied from
    test_phase61_collab_client.py rather than imported -- a helper this small
    earns its keep twice over more cheaply than a shared-test-utils module
    would."""
    out, i, n = [], 0, len(js)
    while i < n:
        two = js[i:i + 2]
        if two == "//":
            i = js.find("\n", i)
            if i == -1:
                break
        elif two == "/*":
            end = js.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(js[i])
            i += 1
    return "".join(out)


_COLLAB = _uncommented(_COLLAB_JS)


def _function_body(name: str, stop_at: str) -> str:
    start = _COLLAB.index("function " + name)
    end = _COLLAB.index(stop_at, start)
    return _COLLAB[start:end]


# --------------------------------------------------------------- source


def test_paint_cursors_resolves_the_character_offset_not_just_the_block():
    body = _function_body("paintCursors", "function repositionCursors")
    # The old bug, restated as its own absence: a version of this function
    # that only ever reads c.block and calls block.getBoundingClientRect()
    # would pass a test that merely checked "cursors get painted somewhere".
    # Requiring c.offset and getClientRects in the same function is what
    # actually pins the fix -- both have to be there for a position to be
    # resolved character-by-character instead of block-by-block.
    assert "c.offset" in body
    assert "getClientRects" in body
    assert "caretRange(bodyEl" in body


def test_paint_cursors_still_falls_back_to_the_block_rect():
    """An empty block (or a browser refusing to measure a collapsed range)
    has nothing for getClientRects to hug -- the block-level position this
    file always used is still the right answer there, not a blank cursor."""
    body = _function_body("paintCursors", "function repositionCursors")
    assert "blockBox.height" in body
    assert "blockBox.top" in body
    assert "blockBox.left" in body


def test_paint_path_never_touches_the_live_selection():
    """paintCursors runs on every pull/push response, including ones that
    have nothing to do with THIS device's own typing -- it must never step
    on whatever the local user currently has selected. Only placeCaret,
    which is a completely different caller of the shared walk, is allowed
    to move the real selection."""
    body = _function_body("paintCursors", "function repositionCursors")
    assert "removeAllRanges" not in body
    assert "getSelection" not in body
    assert "addRange" not in body


def test_caret_range_helper_only_ever_builds_a_throwaway_range():
    body = _function_body("caretRange", "function placeCaret")
    assert "document.createRange()" in body
    assert "removeAllRanges" not in body
    assert "getSelection" not in body


def test_place_caret_still_owns_the_real_selection():
    """The refactor's whole point is that placeCaret and paintCursors share
    the position-finding walk (resolveCaretPosition/caretRange) but only
    placeCaret goes on to touch window.getSelection() -- this is the one
    place removeAllRanges/addRange are still allowed to appear."""
    body = _function_body("placeCaret", "function wireAll")
    assert "caretRange(bodyEl" in body
    assert "removeAllRanges" in body
    assert "sel.addRange(range)" in body


def test_resolve_caret_position_is_the_one_walk_both_callers_share():
    assert _COLLAB.count("function resolveCaretPosition") == 1
    # Both placeCaret (by way of caretRange) and paintCursors now go through
    # it -- there is exactly one walk over a block's text nodes in this file,
    # not two copies that could drift apart on the next edit.
    walk_body = _function_body("resolveCaretPosition", "function caretRange")
    assert "textContent.length" in walk_body
    assert walk_body.count("function walk") == 1


# ------------------------------------------------------------ in a browser

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_a_remote_cursor_shows_where_the_typing_is(live_app: str) -> None:  # noqa: F811
    """The regression proof: Machine A types a long line and moves its own
    caret to the end of it; Machine B -- which only ever sees the OTHER
    device's cursor -- has to see that cursor sitting well to the right of
    the block's own left edge, and caret-thin rather than as tall as the
    whole paragraph. Before the fix this failed on both counts: the bar sat
    at the block's left edge (barX ~= blockX) and was exactly as tall as the
    block (see check_collab.mjs's own comment on the case, and this fix's
    stash-verified before/after run)."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["pageErrors"] == []

    pos = report["cursorPosition"]
    geometry = pos["geometry"]
    assert geometry is not None, "Machine B never saw A's cursor bar at all"
    assert pos["latencyMs"] >= 0, "the cursor never moved past the block's left edge within the cap"
    assert geometry["barX"] > geometry["blockX"] + 100, geometry
    assert geometry["barHeight"] < 40, geometry
    assert pos["farRight"] is True
    assert pos["caretThin"] is True
