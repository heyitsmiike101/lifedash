"""Notion-style block handle, "+", floating selection bar, caret hint (slice D),
and the undo-vs-collaborator rebase.

The handle (⋮⋮ drag / click menu) and "+" sit in the left gutter of the block
under the pointer, a bar floats over a text selection, and the empty block you
are standing in shows "Type / for commands" -- all desktop pointers only, all
through ed.command so one action is one undo step. collab.js tells the editor
(`lifedash:remote-patched`) when it rewrote blocks under it, so Ctrl+Z undoes
only your own typing. Pinned by tools/webkit/check_notion_blocks_ui.mjs,
driven for real against both engines.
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
_CHECK = _ROOT / "tools" / "webkit" / "check_notion_blocks_ui.mjs"
_STATIC = _ROOT / "app" / "static"
_TEMPLATES = _ROOT / "app" / "templates"


def _run(engine: str, base: str) -> dict:
    result = subprocess.run(
        ["node", str(_CHECK), base, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
        cwd=str(_ROOT / "tools" / "webkit"),
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _ok(report: dict, name: str, engine: str) -> dict:
    entry = report[name]
    assert "error" not in entry, f"{engine}/{name}: {entry}"
    return entry


def _h(entry: dict) -> str:
    return entry["html"].replace("&nbsp;", " ").replace("\xa0", " ")


# --- static contract (no browser)


def test_help_names_the_new_editor_shortcuts() -> None:
    notes = (_TEMPLATES / "help" / "notes.html").read_text(encoding="utf-8")
    assert "Inside a note: add a link" in notes
    for needle in ("Undo / redo", "Inline code", "Strikethrough", "Duplicate the block",
                   "Move the block up / down", "Line break inside the block"):
        assert needle in notes, needle
    using = (_TEMPLATES / "help" / "_using_notes.html").read_text(encoding="utf-8")
    assert "Block handle" in using and "**bold**" in using and "~~strike~~" in using
    posts = (_TEMPLATES / "help" / "posts.html").read_text(encoding="utf-8")
    assert "Inside a post box: add a link" in posts


def test_collab_announces_its_patches_to_the_editor() -> None:
    collab = (_STATIC / "collab.js").read_text(encoding="utf-8")
    assert 'new CustomEvent("lifedash:remote-patched"' in collab
    notes = (_STATIC / "notes.js").read_text(encoding="utf-8")
    assert '"lifedash:remote-patched"' in notes
    assert "function wireBlockTools(" in notes and "function turnTopBlock(" in notes


pytestmark_browser = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _assert_handle(r: dict, e: str) -> None:
    a = _ok(r, "handleAppears", e)
    assert a["hiddenBefore"] is True, f"{e}: gutter visible before any hover: {a}"
    assert a["hasHandle"] and a["hasPlus"], f"{e}: {a}"
    assert a["gutterLeftOfText"] is True, f"{e}: gutter not in the left margin: {a}"
    assert a["gutterAlignsWithBlock"] is True, f"{e}: gutter not on the hovered line: {a}"
    assert a["labels"] == ["Turn into", "Duplicate", "Move up", "Move down", "Delete"], f"{e}: {a}"
    assert a["sub"] == ["Text", "Heading 1", "Heading 2", "Heading 3", "Bulleted list",
                        "Numbered list", "To-do list", "Quote", "Code block"], f"{e}: {a}"

    t = _ok(r, "turnIntoHeading2", e)
    assert t["afterTurn"] == "<h3>alpha</h3><p>beta</p><p>gamma</p>", f"{e}: {t}"
    assert t["current"] == ["Heading 2"], f"{e}: {t}"
    assert t["toList"] == "<ul><li>alpha</li></ul><p>beta</p><p>gamma</p>", f"{e}: {t}"
    assert t["undone"] == "<h3>alpha</h3><p>beta</p><p>gamma</p>", f"{e}: one menu action is one undo step: {t}"

    d = _ok(r, "duplicate", e)
    assert d["afterDup"] == "<p>alpha</p><p>beta</p><p>beta</p><p>gamma</p>", f"{e}: {d}"
    assert d["undone"] == "<p>alpha</p><p>beta</p><p>gamma</p>", f"{e}: {d}"

    m = _ok(r, "moveDown", e)
    assert m["upDisabled"] is True, f"{e}: {m}"
    assert m["afterDown"] == "<p>beta</p><p>alpha</p><p>gamma</p>", f"{e}: {m}"
    assert m["backUp"] == "<p>alpha</p><p>beta</p><p>gamma</p>", f"{e}: {m}"

    last = _ok(r, "deleteLast", e)
    assert last["afterDelete"] == "<p><br></p>", f"{e}: the editor must never end up empty: {last}"
    mid = _ok(r, "deleteMiddle", e)
    assert mid["afterDelete"] == "<p>alpha</p><p>gamma</p>", f"{e}: {mid}"
    assert mid["undone"] == "<p>alpha</p><p>beta</p><p>gamma</p>", f"{e}: {mid}"

    k = _ok(r, "menuKeyboard", e)
    assert k["focusedFirst"] == "Turn into", f"{e}: {k}"
    assert k["subFocused"] == "Text", f"{e}: ArrowRight did not open the submenu: {k}"
    assert k["subGone"] and k["menuStill"], f"{e}: Escape in the submenu closes only the submenu: {k}"
    assert k["second"] == "Duplicate", f"{e}: {k}"
    assert k["afterEnter"] == "<p>alpha</p><p>beta</p><p>beta</p><p>gamma</p>", f"{e}: {k}"
    assert k["menuClosed"] and k["editorKept"], f"{e}: {k}"


def _assert_drag(r: dict, e: str) -> None:
    d = _ok(r, "dragReorder", e)
    if d.get("skipped"):
        # WebKit on Windows cannot always synthesise the pointer drag; every
        # other engine must do it.
        assert e == "webkit" and os.name == "nt", f"{e}: drag did not reorder: {d}"
        return
    assert d["lineShown"] is True, f"{e}: no drop indicator while dragging: {d}"
    assert d["lineGone"] is True, f"{e}: {d}"
    assert d["reordered"] == "<p>beta</p><p>alpha</p><p>gamma</p>", f"{e}: {d}"
    assert d["undone"] == "<p>alpha</p><p>beta</p><p>gamma</p>", f"{e}: a drag is one undo step: {d}"


def _assert_plus(r: dict, e: str) -> None:
    p = _ok(r, "plusOpensSlash", e)
    assert p["afterPlus"] == "<p>alpha</p><p>/</p><p>beta</p>", f"{e}: {p}"
    assert p["items"] >= 9, f"{e}: {p}"
    assert p["caretIn"] == 1, f"{e}: caret is not in the new paragraph: {p}"
    assert p["filtered"] == 1, f"{e}: typing after + does not filter the slash menu: {p}"
    assert p["afterPick"].startswith("<p>alpha</p><h3>"), f"{e}: {p}"
    empty = r["plusEmptyReuse"]
    assert "error" not in empty, f"{e}: {empty}"
    assert empty["before"] == empty["after"], f"{e}: + on an empty paragraph added another: {empty}"


def _assert_bar(r: dict, e: str) -> None:
    b = _ok(r, "floatBar", e)
    assert b["selected"] == "alpha", f"{e}: {b}"
    assert b["aboveSelection"] is True and b["inViewport"] is True, f"{e}: {b}"
    assert b["labels"] == ["Bold", "Italic", "Strikethrough", "Inline code", "Link", "Turn into"], f"{e}: {b}"
    assert re.fullmatch(r"<p>one</p><p>two</p><p><(strong|b)>alpha ?</(?:strong|b)> ?beta</p><p>gamma</p>", b["bold"]), f"{e}: {b}"
    assert _ok(r, "floatBarTop", e)["clearOfToolbar"] is True, f"{e}: bar sits over the pinned toolbar"
    assert b["boldOn"] is True and b["toolbarBoldOn"] is True, f"{e}: active state out of sync: {b}"
    assert "<code>" in b["code"], f"{e}: {b}"
    assert b["turnLabels"][0] == "Text" and "Code block" in b["turnLabels"], f"{e}: {b}"
    assert "<ul><li>" in b["bullet"] and "alpha" in b["bullet"], f"{e}: {b}"
    assert b["hiddenAfterTurn"] is True, f"{e}: {b}"
    assert "<ul>" not in b["undone"], f"{e}: {b}"

    h = _ok(r, "floatBarHides", e)
    assert h["hiddenOnCollapse"] is True and h["hiddenOnType"] is True, f"{e}: {h}"
    assert _ok(r, "floatBarInCode", e)["barInPre"] is False, f"{e}: bar shown inside a code block"
    t = _ok(r, "floatBarInTable", e)
    assert t["turnHidden"] is True and t["inline"] == 5, f"{e}: {t}"


def _assert_hint(r: dict, e: str) -> None:
    h = _ok(r, "caretHint", e)
    assert h["onFilled"] is False, f"{e}: {h}"
    assert h["onEmpty"] is True, f"{e}: hint class not set on an empty focused paragraph: {h}"
    assert "Type / for commands" in h["content"], f"{e}: {h}"
    assert h["innerClean"] is True, f"{e}: the hint class leaked into the document: {h}"
    assert h["afterTyping"] is False and h["second"] is True and h["afterBlur"] is False, f"{e}: {h}"
    assert _ok(r, "caretHintEntirelyEmpty", e)["onEmptyNote"] is False, f"{e}: the empty-note placeholder owns that case"


def _assert_touch(r: dict, e: str) -> None:
    t = r["touch"]
    assert "error" not in t, f"{e}: {t}"
    assert t["selected"].strip(), f"{e}: the touch check selected nothing: {t}"
    assert t["gutterVisible"] is False, f"{e}: handle shown on a touch device: {t}"
    assert t["barVisible"] is False, f"{e}: floating bar shown on a touch device: {t}"
    assert t["caretHint"] is False, f"{e}: {t}"
    assert t["toolbarStillThere"] is True, f"{e}: {t}"


def _assert_collab(r: dict, e: str) -> None:
    c = r["collabUndo"]
    assert "error" not in c, f"{e}: {c}"
    assert c["landed"] is True, f"{e}: B's edit never reached A: {c}"
    assert c["patched"] >= 1, f"{e}: collab.js did not announce its patch: {c}"
    assert "AAA" in c["beforeUndo"] and "three BBB" in c["beforeUndo"], f"{e}: {c}"
    # Ctrl+Z undoes ONLY A's own typing run; B's text stays
    assert c["afterUndo"] == "<p>one</p><p>two</p><p>three BBB</p>", f"{e}: {c}"
    assert "three BBB" in c["afterSecondUndo"], f"{e}: a second undo rolled back the collaborator: {c}"
    assert "three BBB" in c["stored"], f"{e}: {c}"


@pytestmark_browser
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_notion_block_ui(live_app: str, engine: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    report = _run(engine, base)
    # WebKit logs every fetch aborted by a navigation as "due to access control
    # checks"; that is the harness leaving a page, not a script error.
    errors = [m for m in report["pageErrors"] if "access control checks" not in m]
    assert errors == [], f"{engine}: {errors}"
    _assert_handle(report, engine)
    _assert_drag(report, engine)
    _assert_plus(report, engine)
    _assert_bar(report, engine)
    _assert_hint(report, engine)
    _assert_touch(report, engine)
    _assert_collab(report, engine)
