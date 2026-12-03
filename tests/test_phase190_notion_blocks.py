"""Notion-style block keys in the note editor (slice A1 of the editing program).

Enter, Shift+Enter, Backspace, Delete and Tab/Shift+Tab are owned by
notes.js (plain DOM operations, not execCommand -- see "Notion-style block
keys" there), the structure normalizer repairs every shape the browser can
leave behind, select-all + delete/typing collapses to one clean paragraph, and
Enter in the title moves focus into the body. Pinned by
tools/webkit/check_notion_blocks.mjs, driven for real against both engines
(WebKit for the phone, Chromium for desktop Chrome/Edge).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_notion_blocks.mjs"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _run(engine: str, base: str) -> dict:
    result = subprocess.run(
        ["node", str(_CHECK), base, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=400,
        cwd=str(_ROOT / "tools" / "webkit"),
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


_TODO = '<li class="note-task"><input type="checkbox">'

_EXPECTED_HTML = {
    # (a) Enter adds an item; Enter on the empty one leaves the list
    "bulletEnterExit": "<ul><li>a</li><li>b</li></ul><p>after</p>",
    # (b) no heading continuation
    "headingEnter": "<h3>Head</h3><p>para</p>",
    # (c) real DOM nesting, then Shift+Tab undoes it
    "tabNest": "<ul><li>a<ul><li>bc</li></ul></li></ul>",
    "tabUnnest": "<ul><li>a</li><li>bc</li></ul>",
    # (d) / (e) an empty item exits to a paragraph -- bullets and to-dos alike
    "emptyItemExits": "<ul><li>a</li></ul><p>x</p>",
    "emptyTodoExits": f"<ul>{_TODO}t</li></ul><p><br></p>",
    "todoContinues": f"<ul>{_TODO}t</li>{_TODO}u</li></ul>",
    # (f) / (g) Backspace at a block start: heading -> p, bullet -> p
    "headingBackspace": "<p>Head</p>",
    "bulletBackspace": "<p>x</p>",
    "todoBackspaceLadder": "<p>x</p>",
    # (h) select-all + Delete leaves one clean paragraph
    "selectAllDelete": "<h3>Head</h3>",
    "selectAllType": "<p>z</p>",
    # (i) Shift+Enter is a soft break
    "softBreak": "<p>line<br>next</p>",
    # (k) Delete at a block's end joins the next block up
    "deleteJoins": "<p>ab</p>",
    "paragraphBackspaceJoins": "<p>abXcd</p>",
    "headingSplit": "<h3>He</h3><p>ad</p>",
    # Tab does nothing outside a list / code block / table
    "tabInParagraph": "<p>plain!</p>",
    "nestedEmptyOutdents": "<ul><li>a<ul><li>b</li></ul></li><li><br></li></ul>",
    "itemSplit": "<ul><li>ab</li><li>cd</li></ul>",
}


def _assert_report(report: dict, engine: str) -> None:
    for name, expected in _EXPECTED_HTML.items():
        entry = report[name]
        assert "error" not in entry, f"{engine}/{name}: {entry}"
        assert entry["html"] == expected, f"{engine}/{name}: {entry['html']!r} != {expected!r}"

    # the to-do ladder: to-do -> bullet on the first Backspace, paragraph on the second
    assert report["todoBackspaceLadder"]["rung1"] == "<ul><li>x</li></ul>", engine
    # select-all + Delete: exactly the empty-editor invariant, nothing stale
    assert report["selectAllDelete"]["afterDelete"] == "<p><br></p>", engine

    # Enter after a trailing link: link kept once, new line is a plain paragraph
    link = report["enterAfterLink"]
    assert link["anchors"] == 1, f"{engine}: {link}"
    # (the zero-width space after a fresh link is the caret's own scaffolding)
    assert link["html"].replace("​", "").endswith("</a></p><p>next</p>"), f"{engine}: {link['html']}"

    # (j) Enter in the title: focus lands in the body, nothing inserted anywhere
    title = report["titleEnter"]
    assert title["focusInBody"] is True, f"{engine}: {title}"
    assert title["title"] == "My title", f"{engine}: Enter changed the title: {title}"
    assert title["html"] == "<p>body text</p>", f"{engine}: {title}"


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_notion_block_keys(live_app: str, engine: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    report = _run(engine, base)
    _assert_report(report, engine)
