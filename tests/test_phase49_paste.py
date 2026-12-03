"""Pasting from Word keeps its shape.

The paste handler used to throw pasted HTML away and keep only the plain text,
with a good reason attached: this editor's safety argument is that the DOM
holds only tags render() emits, and an HTML sanitiser would be a second and
weaker gatekeeper for markup nobody asked to keep. That argument is still
right, so nothing here sanitises anything.

Instead the clipboard HTML is READ into markdown on the client, and that
markdown is rendered by the server. A paste from Word therefore arrives subject
to exactly the escaping, the URL checks and the closed tag set that a note
written by an agent over the API is. Nothing from a clipboard ever becomes an
element directly, which is the whole design and what the nastier cases below
are checking.

The browser check pastes REAL Word HTML -- mso-* styles, <o:p>, a stylesheet,
font-weight:700 instead of <strong> -- because a walker tested only against
handwritten HTML passes and then eats a real document.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_paste.mjs"
_WALKER_SRC = (_ROOT / "app" / "static" / "paste_markdown.js").read_text(encoding="utf-8")


def _uncommented(js: str) -> str:
    """The code, without the prose about it.

    Every assertion below is about what this file DOES. A comment explaining
    why innerHTML is not used contains the word innerHTML, and a test that
    greps the raw source fails on its own documentation -- which has happened
    in this repo often enough to be worth doing once, here, properly.
    """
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


_WALKER = _uncommented(_WALKER_SRC)
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


# ------------------------------------------------------- how it is built


def test_the_clipboard_is_parsed_not_assigned():
    """innerHTML on a live node runs <img onerror> before there is any chance
    to look at what arrived. DOMParser builds an inert document."""
    assert "DOMParser" in _WALKER
    assert "innerHTML" not in _WALKER


def test_it_writes_markdown_and_never_dom():
    """The one rule. If this file ever creates an element, the argument that
    pasted content goes through the same door as everything else is over."""
    assert "createElement" not in _WALKER
    assert "appendChild" not in _WALKER


def test_it_cannot_be_made_to_run_forever():
    """Word nests absurdly. Not a security boundary -- the boundary is that
    this produces text -- but an unbounded walk is a hung tab."""
    assert "MAX_DEPTH" in _WALKER
    assert "MAX_NODES" in _WALKER


def test_only_schemes_the_renderer_would_keep():
    """Two lists that disagree means the client offers a link the server then
    refuses, which reads as the paste eating it."""
    assert "https?:" in _WALKER
    assert "mailto:" in _WALKER


def test_stylesheets_and_scripts_are_not_walked_into():
    """Both have TEXT content, and Word pastes a stylesheet the size of the
    document -- walking either would put CSS in the note."""
    assert '"STYLE"' in _WALKER
    assert '"SCRIPT"' in _WALKER


def test_the_paste_falls_back_to_plain_text():
    """A paste must never do nothing. Server down, fetch timed out, response
    not what we expect -- all of it lands on the path that was there before."""
    start = _NOTES_JS.index("function pasteRendered")
    body = _NOTES_JS[start:_NOTES_JS.index("// ------", start)]
    assert "catch" in body
    assert "setTimeout" in body          # and a timeout, not only an error
    assert "plainInstead" in body


def test_an_image_paste_still_wins():
    """imageFromClipboard runs first and is untouched: a screenshot pasted into
    a note is an upload, not a document."""
    start = _NOTES_JS.index('el.addEventListener("paste"')
    body = _NOTES_JS[start:start + 2000]
    assert body.index("imageFromClipboard") < body.index("text/html")


def test_code_blocks_and_table_cells_paste_literally():
    """A code block holds literal text, so pasted formatting is exactly what
    must not be interpreted; a cell cannot hold blocks at all."""
    start = _NOTES_JS.index('el.addEventListener("paste"')
    body = _NOTES_JS[start:start + 2000]
    assert 'closestIn(ed.el, "pre")' in body
    assert "caretCell()" in body


# ------------------------------------------------------------ in a browser


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_a_real_document_survives_being_pasted(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    md = report["markdown"]

    # Word. Bold and italic survive even though Word writes neither tag -- it
    # writes font-weight:700 on a span, and a paste that lost every bold in the
    # document would not be doing the thing this was added for.
    assert "**headline**" in md["WORD"]
    assert "*up*" in md["WORD"]
    # Its table comes across as a table.
    assert "| North | 1,204 |" in md["WORD"]
    # Its links keep working.
    assert "[the full report](https://example.com/report)" in md["WORD"]
    # And none of its machinery arrives.
    assert "mso-" not in md["WORD"]
    assert "<o:p>" not in md["WORD"]
    assert "MsoNormal" not in md["WORD"]

    # Excel is a bare table, and lands as one.
    assert md["EXCEL"] == "| Item | Cost |\n| --- | --- |\n| Tea | 3.50 |\n| Coffee | 4.25 |"

    # An ordinary web page: headings, nested lists, code, quotes.
    assert "## How it works" in md["WEBPAGE"]
    assert "`deploy.sh`" in md["WEBPAGE"]
    assert "- check the logs\n  - errors only\n  - then everything" in md["WEBPAGE"]
    assert "> Nothing here is load-bearing." in md["WEBPAGE"]
    assert "```\ndocker ps -a\n```" in md["WEBPAGE"]
    assert "1. one\n2. two" in md["WEBPAGE"]

    # And the ones that must not work. Nothing ran, at any point.
    assert report["pwned"] is None
    assert report["pwnedAfterPaste"] is None
    assert "the only words that should survive" in md["NASTY"]
    assert "javascript:" not in md["NASTY"]
    assert "onerror" not in md["NASTY"]
    assert "display: none" not in md["NASTY"]
    assert "data:image" not in md["NASTY"]
    # A relative href is somebody else's site's path: pasting one makes a link
    # to THIS app that goes nowhere, so it keeps its words and loses its link.
    assert "a relative link" in md["NASTY"]
    assert "](/settings)" not in md["NASTY"]

    # Nested past the cap gives up and returns nothing, which is what makes the
    # handler fall through to the plain text rather than pasting a fragment.
    assert md["DEEP"] == ""

    # The whole path, not just the walker: pasted, autosaved, read back off
    # the server. What is stored is what was serialized.
    assert report["wordPasted"]["stored"] == report["wordPasted"]["serialized"]
    assert "| North | 1,204 |" in report["wordPasted"]["stored"]
    assert "**headline**" in report["wordPasted"]["stored"]
    assert "| Tea | 3.50 |" in report["excelPasted"]["stored"]
    assert "javascript" not in report["nastyPasted"]["stored"]

    # No HTML on the clipboard at all: the plain-text path, exactly as before.
    assert report["plainOnly"]["stored"] == "start\n\none\n\ntwo\n\nthree"
