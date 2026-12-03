"""Notion-style editor history, inline autoformat and shortcuts (slice A2).

Undo/redo belongs to notes.js (snapshots pushed before every command and
coalesced for plain typing), `**bold**` / `*i*` / `_i_` / `code` / `~~s~~`
convert on the closing marker, and Ctrl+E / Ctrl+Shift+X / Ctrl+K /
Ctrl+Shift+0-8 / Ctrl+D / Alt+Shift+Arrow are handled in capture phase so
palette.js never sees them. Pinned by tools/webkit/check_notion_keys.mjs,
driven for real against both engines (WebKit for the phone, Chromium for
desktop Chrome/Edge).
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
_CHECK = _ROOT / "tools" / "webkit" / "check_notion_keys.mjs"
_STATIC = _ROOT / "app" / "static"

_TODO = '<li class="note-task"><input type="checkbox">'


def _run(engine: str, base: str) -> dict:
    result = subprocess.run(
        ["node", str(_CHECK), base, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        cwd=str(_ROOT / "tools" / "webkit"),
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _html(report: dict, name: str, engine: str) -> str:
    entry = report[name]
    assert "error" not in entry, f"{engine}/{name}: {entry}"
    return entry["html"].replace("&nbsp;", " ").replace("\xa0", " ")


def _eq(report: dict, name: str, expected: str, engine: str) -> None:
    got = _html(report, name, engine)
    assert got == expected, f"{engine}/{name}: {got!r} != {expected!r}"


def _field(report: dict, name: str, key: str, engine: str) -> str:
    entry = report[name]
    assert "error" not in entry, f"{engine}/{name}: {entry}"
    value = entry[key]
    return value.replace("&nbsp;", " ").replace("\xa0", " ") if isinstance(value, str) else value


def _struck(html: str, text: str) -> bool:
    return bool(re.fullmatch(rf"<p>hello <(s|strike|del)>{text}</\1></p>", html))


# --- static contract (no browser): the palette stands aside inside the editor


def test_palette_ignores_ctrl_k_inside_an_editor() -> None:
    src = (_STATIC / "palette.js").read_text(encoding="utf-8")
    assert '[contenteditable="true"]' in src, "palette.js must ignore Ctrl+K inside a contenteditable"


def test_editor_owns_its_shortcut_keys_in_capture_phase() -> None:
    src = (_STATIC / "notes.js").read_text(encoding="utf-8")
    assert "function editorShortcut(" in src
    assert "function inlineAutoformat(" in src
    # undo/redo: keydown in capture phase + the beforeinput history types
    assert "historyUndo" in src and "historyRedo" in src
    wired = src[src.index("handled = editorShortcut(ed, e);"):]
    assert "e.stopPropagation();" in wired[:200] and "}, true);" in wired[:300]


pytestmark_browser = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _assert_autoformat(r: dict, e: str) -> None:
    _eq(r, "boldAuto", "<p><strong>bold</strong> x</p>", e)
    assert _field(r, "boldAuto", "typed", e) == "<p><strong>bold</strong></p>", e
    _eq(r, "codeAuto", "<p><code>c</code> x</p>", e)
    assert _field(r, "codeAuto", "typed", e) == "<p><code>c</code></p>", e
    _eq(r, "strikeAuto", "<p><s>s</s> x</p>", e)
    assert _field(r, "strikeAuto", "typed", e) == "<p><s>s</s></p>", e
    _eq(r, "emStarAuto", "<p><em>i</em> x</p>", e)
    assert _field(r, "emStarAuto", "typed", e) == "<p><em>i</em></p>", e
    _eq(r, "emUnderscoreAuto", "<p><em>i</em> x</p>", e)
    # snake_case_name is a word, not italics; spaced markers are not a run
    _eq(r, "snakeCase", "<p>snake_case_name and a*b*c</p>", e)
    _eq(r, "spacedMarkersStayText", "<p>** not bold **</p>", e)
    # mid-text: the run lands between the letters and typing resumes plain
    assert _field(r, "boldMidText", "typed", e) == "<p>x<strong>b</strong>y</p>", e
    _eq(r, "boldMidText", "<p>x<strong>b</strong>Zy</p>", e)
    # never inside a code block
    html = _html(r, "noAutoformatInCode", e)
    assert "<strong>" not in html and "**x**" in html, f"{e}: {html!r}"
    _eq(r, "boldInListItem", "<ul><li>a <strong>b</strong> c</li></ul>", e)
    # one undo step puts the raw markers back
    _eq(r, "boldAutoUndo", "<p>**bold**</p>", e)


def _assert_shortcuts(r: dict, e: str) -> None:
    on = _field(r, "ctrlECode", "on", e)
    assert on == "<p>hello <code>world</code></p>", f"{e}: {on!r}"
    _eq(r, "ctrlECode", "<p>hello world</p>", e)
    assert _struck(_field(r, "ctrlShiftXStrike", "on", e), "world"), e
    _eq(r, "ctrlShiftXStrike", "<p>hello world</p>", e)

    link = r["ctrlKLink"]
    assert "error" not in link, f"{e}: {link}"
    assert link["linkCard"] is True, f"{e}: Ctrl+K did not open the link card: {link}"
    assert link["paletteOpen"] is False, f"{e}: the palette opened over the editor: {link}"

    h = r["headings"]
    assert "error" not in h, f"{e}: {h}"
    assert h["h2"] == "<h2>para</h2>", e
    assert h["p"] == "<p>para</p>", e
    assert h["h3"] == "<h3>para</h3>", e
    assert h["h4"] == "<h4>para</h4>", e
    assert h["off"] == "<p>para</p>", e

    ls = r["listShortcuts"]
    assert "error" not in ls, f"{e}: {ls}"
    assert ls["bullet"] == "<ul><li>para</li></ul>", e
    assert ls["todo"] == f"<ul>{_TODO}para</li></ul>", e
    assert ls["backToBullet"] == "<ul><li>para</li></ul>", e
    assert ls["numbered"] == "<ol><li>para</li></ol>", e
    assert ls["leftList"] == "<p>para</p>", e
    _eq(r, "todoFromParagraph", f"<ul>{_TODO}task!</li></ul>", e)

    assert _field(r, "codeBlockShortcut", "pre", e) is True, e
    _eq(r, "codeBlockShortcut", "<p>code here</p>", e)

    assert _field(r, "duplicate", "dup", e) == "<p>one</p><p>two</p><p>two</p>", e
    _eq(r, "duplicate", "<p>one</p><p>two</p><p>twoX</p>", e)
    _eq(r, "duplicateListItem", "<ul><li>a</li><li>b</li><li>b</li></ul>", e)
    _eq(r, "moveUp", "<p>a</p><p>c!</p><p>b</p>", e)
    _eq(r, "moveDown", "<p>b</p><p>a!</p>", e)
    assert _field(r, "moveListItem", "up", e) == "<ul><li>b</li><li>a</li></ul>", e
    _eq(r, "moveListItem", "<ul><li>b</li><li>a</li></ul>", e)


def _assert_history(r: dict, e: str) -> None:
    # Ctrl+B / Ctrl+I toggle with nothing typed yet, in a note and in a post
    html = _html(r, "boldItalicKeys", e)
    assert re.fullmatch(r"<p><(strong|b)>x</(?:strong|b)><(em|i)>y</(?:em|i)>z</p>", html), f"{e}: {html!r}"
    posted = r["postsBold"]["html"].replace("​", "")
    assert re.fullmatch(r"<p><(strong|b)>B</(?:strong|b)>p</p>", posted), f"{e}: {r['postsBold']}"
    # the owner's bug report: select-all + Delete, then Ctrl+Z brings it all back
    assert _field(r, "selectAllDeleteUndo", "wiped", e) == "<p><br></p>", e
    _eq(r, "selectAllDeleteUndo", "<p>line one</p><p>line two</p>", e)
    # "- a" Enter "b": undo b, then undo the Enter
    assert _field(r, "listEnterUndo", "afterFirst", e) == "<ul><li>a</li><li><br></li></ul>", e
    _eq(r, "listEnterUndo", "<ul><li>a</li></ul>", e)
    # typing a run is one step; Ctrl+Y and Ctrl+Shift+Z both redo it
    assert _field(r, "typingRunUndoRedo", "undone", e) == "<p><br></p>", e
    assert _field(r, "typingRunUndoRedo", "redoneY", e) == "<p>hello world</p>", e
    _eq(r, "typingRunUndoRedo", "<p>hello world</p>", e)
    # a pause splits typing into two steps
    _eq(r, "typingPauseSplits", "<p>one</p>", e)
    # Tab, autoformat and a heading shortcut are each their own step
    assert _field(r, "tabUndo", "nested", e) == "<ul><li>a<ul><li>b</li></ul></li></ul>", e
    _eq(r, "tabUndo", "<ul><li>a</li><li>b</li></ul>", e)
    assert _field(r, "autoformatUndo", "heading", e) == "<h3><br></h3>", e
    _eq(r, "autoformatUndo", "<p>## </p>", e)
    _eq(r, "headingShortcutUndo", "<p>para</p>", e)
    # a new edit after an undo throws the redo stack away
    _eq(r, "newEditClearsRedo", "<p>X</p>", e)
    # nothing to undo is harmless
    _eq(r, "undoWithNothingToUndo", "<p><br></p>", e)
    # a ticked box is still ticked after the round trip
    assert _field(r, "checkedSurvivesUndo", "checked", e) is True, e
    # a toolbar button is not an editor command but is still undoable
    assert re.search(r"<(strong|b)>world</(strong|b)>", _field(r, "toolbarBoldUndo", "bold", e)), e
    _eq(r, "toolbarBoldUndo", "<p>hello world</p>", e)

    posts = r["postsHistory"]
    assert "error" not in posts, f"{e}: {posts}"
    # typed "first" Enter "second": undo takes the word, then the Enter; redo
    # brings the Enter back. No autosave is involved in the composer.
    assert posts["typed"] == "<p>first</p><p>second</p>", f"{e}: {posts}"
    assert posts["afterOne"] == "<p>first</p><p><br></p>", f"{e}: {posts}"
    assert posts["afterTwo"] == "<p>first</p>", f"{e}: {posts}"
    assert posts["redone"] == "<p>first</p><p><br></p>", f"{e}: {posts}"
    assert posts["paletteOpen"] is False, f"{e}: {posts}"


@pytestmark_browser
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_notion_keys(live_app: str, engine: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    report = _run(engine, base)
    _assert_autoformat(report, engine)
    _assert_shortcuts(report, engine)
    _assert_history(report, engine)
