"""Phase 98: the toolbar's block-format lamp.

The owner's ask, verbatim: "Headings don't highlight if I choose a heading
that's already created and then go to edit that line. This should show the
formatting in the formatting bar for anything that is selected." Before this,
syncToolbar (see test_phase39's own pin) only ever asked
document.queryCommandState about bold/italic/strike -- a caret parked in an
existing H2 left the H1 button dark, because nothing checked the BLOCK the
caret sat in at all.

A contenteditable's live selection state cannot be driven from pytest (see
test_phase36's own header on this), so -- same discipline as that file --
these are source assertions against the mapping and the rules it encodes, not
a browser-driven check of the lit pixel itself.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

JS = Path("app/static/notes.js").read_text()


def _function(name: str) -> str:
    """The whole text of one function, by matching its braces (copied from
    test_phase36's own helper -- see its comment on why a fixed slice is the
    wrong tool)."""
    start = JS.index(name)
    depth, i, started = 0, start, False
    while i < len(JS):
        if JS[i] == "{":
            depth += 1
            started = True
        elif JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return JS[start : i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


SYNC = _function("function syncToolbar")
MATCH = _function("function blockMatchesKey")
SELECTED = _function("function selectedBlocks")


# --------------------------------------------------------- the tag mapping


def test_heading_offset_is_read_from_the_cmd_table_not_reinvented():
    """CMD.h1 builds an H2 (toggleBlock(ed.el, "H2")), CMD.h2 an H3, CMD.h3 an
    H4 -- the toolbar's H1/H2/H3 labels are one tag below what they build.
    BLOCK_MD_TAGS has to encode that same offset, or the lamp lights the
    wrong button."""
    assert 'h1: function (ed) { toggleBlock(ed.el, "H2"); }' in JS
    assert 'h2: function (ed) { toggleBlock(ed.el, "H3"); }' in JS
    assert 'h3: function (ed) { toggleBlock(ed.el, "H4"); }' in JS

    tags_start = JS.index("var BLOCK_MD_TAGS")
    tags = JS[tags_start : JS.index(";", tags_start)]
    assert 'h1: "H2"' in tags
    assert 'h2: "H3"' in tags
    assert 'h3: "H4"' in tags
    assert 'quote: "BLOCKQUOTE"' in tags
    assert 'codeblock: "PRE"' in tags
    # "text" (paragraph) is deliberately absent -- see blockMatchesKey's own
    # comment on why it gets no lamp at all.
    assert '"text"' not in tags and "text:" not in tags


def test_quote_and_codeblock_match_their_own_tag():
    assert 'if (tag) return block.tagName === tag;' in MATCH


def test_task_is_an_li_with_the_task_class():
    assert 'if (key === "task") return block.tagName === "LI" ' \
        '&& block.classList.contains("note-task");' in MATCH


def test_bullet_and_number_read_the_containing_list_not_the_li_itself():
    assert 'block.tagName !== "LI"' in MATCH
    assert 'nearestList(block)' in MATCH
    assert 'list.tagName === (key === "bullet" ? "UL" : "OL")' in MATCH


def test_a_task_item_does_not_also_light_the_bullet_button():
    """A task <li> lives in a <ul> too (toggleTask calls insertUnorderedList
    before it adds the class) -- bullet's own check has to exclude
    note-task, or every to-do would light two buttons for one format."""
    assert 'block.classList.contains("note-task")) return false;' in MATCH


def test_nearest_list_is_the_lis_own_parent_not_some_outer_ancestor():
    """Nested lists: the NEAREST enclosing list wins. render() and
    execCommand both nest a sub-list INSIDE the <li> it hangs under, so
    closest("ul, ol") from the li lands on that innermost list, never a
    grandparent's."""
    fn = _function("function nearestList")
    assert 'li.closest("ul, ol")' in fn


# ------------------------------------------------------- selection -> blocks


def test_selected_blocks_uses_range_intersection_not_just_the_caret():
    assert "range.intersectsNode(all[i])" in SELECTED
    assert "el.querySelectorAll(BLOCKISH)" in SELECTED


def test_selected_blocks_drops_wrapper_blocks_keeping_only_leaves():
    assert "touched.some(function (o) { return o !== b && b.contains(o); })" in SELECTED


# ------------------------------------------------------------- syncToolbar


def test_sync_toolbar_resolves_blocks_once_and_reuses_them_per_button():
    assert "var blocks = live ? selectedBlocks(ed.el) : [];" in SYNC


def test_sync_toolbar_lights_block_buttons_through_the_shared_matcher():
    assert "blockMatchesKey(b, key)" in SYNC
    # Gated on the same set of keys blockMatchesKey actually understands --
    # not every non-inline key blindly, which would try to light "link" or
    # "image" too.
    assert 'BLOCK_MD_TAGS[key] || key === "bullet" || key === "number" || key === "task"' in SYNC


def test_mixed_selection_lights_nothing_the_honest_answer():
    """A selection spanning a heading and a plain paragraph is "on" for
    neither -- blocks.every(...) with an empty selection also short-circuits
    to false via the length check, so a selection with no blocks at all
    (shouldn't happen, but) doesn't read as universally "on"."""
    assert "on = blocks.length > 0 && blocks.every(function (b) { return blockMatchesKey(b, key); });" in SYNC


def test_inline_state_still_goes_through_query_command_state():
    """The pre-existing bold/italic/strike path (test_phase39's own pin) is
    untouched by the block-state addition -- still gated on `live`, still
    queryCommandState, still classList.toggle("is-on"."""
    assert "try { on = document.queryCommandState(command); } catch (err) { on = false; }" in SYNC
    assert 'button.classList.toggle("is-on", on);' in SYNC
    assert 'button.setAttribute("aria-pressed", on ? "true" : "false");' in SYNC


def test_sync_toolbar_still_runs_on_selection_change():
    """Same trigger test_phase39 already pins -- click into a heading moves
    the selection, which fires selectionchange, which calls syncToolbar; no
    new listener was needed for "click into a heading" to be covered."""
    start = JS.index("function onSelectionChange")
    body = JS[start : JS.index("document.addEventListener(\"selectionchange\"", start)]
    assert "syncToolbar(ed);" in body


# ------------------------------------------------- the right-click menu

def test_format_menu_still_shows_no_state():
    """openFormatMenu builds plain buttons with no is-on/aria-pressed of its
    own -- confirmed unchanged, per the owner's ask to leave it alone if it
    shows no state today."""
    start = JS.index("function openFormatMenu")
    end = JS.index("function wireFormatContextMenu")
    body = JS[start:end]
    assert "is-on" not in body
    assert "aria-pressed" not in body


# ------------------------------------------------ bullet-list selection


_ROOT = Path(__file__).resolve().parent.parent
_BULLET_CHECK = _ROOT / "tools" / "webkit" / "check_bullet_select.mjs"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    """The app as a real HTTP server on a scratch DB (copied from
    test_phase38's own fixture -- same shape, a separate module-scoped one
    because pytest fixtures don't cross files)."""
    port = _free_port()
    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("bulletselect") / "check.db")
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
@pytest.mark.parametrize("engine", ["webkit", "chromium"])
def test_bullet_list_selection_gestures_behave_in_both_engines(live_app: str, engine: str) -> None:
    """The owner's ask, verbatim: "I'm having issues editing bulleted lists -
    particularly selecting a part of full line when it is a bullet." Honest
    outcome after driving every mouse/keyboard selection gesture a person
    would try (double-click a word, triple-click a line, drag mid-line to
    end, drag from a line's very first character, drag across two items, the
    same on a task item's checkbox-adjacent text) against real WebKit AND
    real Chromium (the owner uses Edge, which is Chromium): NONE of them
    reproduced a defect in the app itself.

    Three things looked like bugs on the first pass and were not:
    - clicking at a FRACTION of the <li>'s bounding-box WIDTH landed in blank
      space past a short line's last character (an <li> is a block and spans
      the full editor width, unrelated to how long its text is) -- fixed by
      placing every click with a Range around the actual character.
    - dragging to the MIDDLE of the last character's glyph resolved to
      either side of it depending on engine rounding, reading as "one
      character short" -- fixed by dragging to that character's edge
      instead of its center.
    - a drag starting exactly where the PREVIOUS scenario's selection still
      ended (Shift+Home had just selected the whole note) was interpreted as
      dragging the existing selected text rather than starting a new one,
      and collapsed -- fixed by collapsing the selection (ArrowRight)
      between scenarios, which made the result deterministic and correct in
      both engines.

    One thing DID look odd and reproduces identically in both engines: an
    unmodified Shift+End/Shift+Home run past the current line into every
    following block. It is not a bullet-list defect, though -- the SAME
    thing happens on plain <p> paragraphs, and on a bare contenteditable
    <div> with none of Life Dash's CSS or JS at all (checked by hand against
    a blank page, not by this script). It is native browser/synthetic-input
    behavior this app's markup does not cause, so it is not asserted here
    and nothing was changed to chase it -- see the task's own report for the
    full note.
    """
    result = subprocess.run(
        ["node", str(_BULLET_CHECK), live_app, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Chromium on Windows selects a double-clicked word WITH its trailing
    # space (the platform's own convention -- Chrome's "select trailing
    # whitespace" behaviour, on for Windows only), so a word followed by a
    # space reads "bravo " there and "bravo" everywhere else. Exact either
    # way: only that one space is allowed, and only on that engine+platform.
    def double_clicked(word: str) -> str:
        return word + " " if (engine == "chromium" and sys.platform == "win32") else word

    assert report["doubleClickWord"]["text"] == double_clicked("bravo")
    assert report["tripleClickLine"]["text"].strip("\n") == "delta echo foxtrot"
    assert report["dragMidToEnd"]["text"] == "hotel india"
    assert report["dragFromMarkerGutter"]["text"] == "delta ech"
    assert report["dragAcrossItems"]["text"] == "avo charlie\ndelta ech"
    assert report["doubleClickTaskWord"]["text"] == double_clicked("task")
