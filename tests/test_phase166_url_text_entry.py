"""Slice 15D -- typing around a URL in a note, the whole matrix, in a real
browser, and the renderer-side rule it exposed.

The owner, after three releases of link complaints in a row (v1.39 "can't edit a
URL at the very bottom", v1.40 "a plain click on a link always navigates so
the caret can never land inside it", then "it's sporadic and it happens on
multiple devices"): "please do a full ui/ux test on notes text entry around
a url." Rather than the next single complaint, this is every way a person
types near a link -- twenty-one cases in tools/webkit/check_url_entry.mjs,
driven with real keystrokes and real pointer events in WebKit -- with what
each one does written down here as an assertion, so the next report can be
matched to a case by name.

What the matrix found, and what changed because of it:

* ENTER AFTER A TYPED URL (case 1, and the likeliest of the "sporadic"
  complaints). Type a URL, press Enter, keep typing: the new paragraph
  went ABOVE the link and the words landed in front of the URL, on the
  same line, blue -- and inside a to-do the URL migrated into the NEXT
  item. The live autolink's wrap rebuilt the text node WebKit had already
  taken its split position from, and the default split then resolved that
  stale position to the line's start. The split is now issued as a fresh
  command after the wrap, off the live selection.
* WHERE A URL ENDS (cases 3, 16). "see https://example.com. next" linked
  "example.com." with the period inside the address, on both the live
  autolink (notes.js linkifyTyped) and the renderer (markdown.py); a
  parenthesised "(https://example.com)" made no link at all, on either.
  Both now apply one rule -- markdown.py::_split_url_tail and its mirror,
  notes.js's splitUrlTail: trailing sentence punctuation is the sentence's,
  a closing ")" is shed only when the address has no "(" to pair it with.
  The two are the same rule ON PURPOSE: a link that ends in one place while
  typing and another on the next render is content the closed vocabulary
  (markdown.render / notes.js / notes_serialize.js) cannot round-trip, and
  test_the_two_tail_rules_name_the_same_characters keeps them in step.
* TYPING OVER A SELECTED LINK (case 11). WebKit put the first letter typed
  inside the anchor and the rest outside -- "read [n](url)ew here". The link
  is now unlinked first (execCommand, so Ctrl+Z still restores) and the
  keystroke edits plain text.
* HAND-TYPED MARKDOWN (case 4). "[label](https://…)" stayed literal text,
  escaped, with no link in it. It now becomes the anchor render() would
  build, on the closing ")", the same "muscle memory still works" promise
  AUTOFORMAT makes for "## " and "- ".
* PASTE (cases 16-18). A pasted bare URL waited for a space nobody types
  after a paste; a URL pasted over selected text replaced the text; a copied
  link ("<a href>text</a>" straight under the clipboard body, which is how
  Safari and Chrome hand one over) lost its <a> in paste_markdown.js and
  arrived as bare text. All three now link.
* EVERYTHING ELSE (1, 2, 5-10, 12-15, 19-21) already behaved and is asserted
  here as evidence rather than left as folklore.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import markdown as md
from app.services.markdown import render
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_url_entry.mjs"
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_SERIALIZE_JS = (_ROOT / "app" / "static" / "notes_serialize.js").read_text(encoding="utf-8")
_PASTE_JS = (_ROOT / "app" / "static" / "paste_markdown.js").read_text(encoding="utf-8")

A = '<a href="{u}" target="_blank" rel="noopener noreferrer">{u}</a>'


# ============================================ the renderer's tail rule (3)


@pytest.mark.parametrize(
    "source, expected",
    [
        # Sentence punctuation belongs to the sentence.
        ("see https://example.com. next", "<p>see " + A.format(u="https://example.com") + ". next</p>"),
        ("see https://example.com, next", "<p>see " + A.format(u="https://example.com") + ", next</p>"),
        ("is it https://example.com? maybe", "<p>is it " + A.format(u="https://example.com") + "? maybe</p>"),
        ("go https://example.com!", "<p>go " + A.format(u="https://example.com") + "!</p>"),
        ("one: https://example.com: two", "<p>one: " + A.format(u="https://example.com") + ": two</p>"),
        # A run of it comes off whole.
        ("really https://example.com?!", "<p>really " + A.format(u="https://example.com") + "?!</p>"),
        # A closing paren with no opener in the address is the sentence's.
        ("see (https://example.com) next", "<p>see (" + A.format(u="https://example.com") + ") next</p>"),
        ("see (https://example.com).", "<p>see (" + A.format(u="https://example.com") + ").</p>"),
        # ...but one the address opened itself stays: Wikipedia's shape.
        (
            "see (https://example.com/a_(b)) next",
            "<p>see (" + A.format(u="https://example.com/a_(b)") + ") next</p>",
        ),
        (
            "https://en.wikipedia.org/wiki/Foo_(bar)",
            "<p>" + A.format(u="https://en.wikipedia.org/wiki/Foo_(bar)") + "</p>",
        ),
        # Quotes are entities by the time the pass runs, and are shed too.
        ('"https://example.com"', "<p>&quot;" + A.format(u="https://example.com") + "&quot;</p>"),
        # A query string's own punctuation is untouched, ampersand and all.
        (
            "https://example.com/p?a=1&b=2#frag",
            "<p>" + A.format(u="https://example.com/p?a=1&amp;b=2#frag") + "</p>",
        ),
        # A trailing "&" is the address's, not a semicolon's: the escaped
        # form ends in ";" and the walk must not peel that off.
        ("https://example.com/?q=x&", "<p>" + A.format(u="https://example.com/?q=x&amp;") + "</p>"),
    ],
)
def test_where_a_bare_url_ends(source: str, expected: str) -> None:
    assert render(source).strip() == expected


def test_a_scheme_and_a_full_stop_is_not_a_link() -> None:
    """Once the tail comes off, "https://." has no host left; it stays the
    text it is rather than becoming an anchor to nowhere."""
    assert render("https://. and https://").strip() == "<p>https://. and https://</p>"


def test_a_lone_url_with_a_trailing_period_is_a_link_not_a_card() -> None:
    """The card rule shares the tail rule: "https://example.com." on its own
    line is a link and a period, and takes the inline road."""
    html = render("https://example.com.", link_cards=True)
    assert "link-card" not in html
    assert A.format(u="https://example.com") + "." in html
    # ...while the genuine lone URL still gets its card.
    assert "link-card" in render("https://example.com", link_cards=True)


def test_the_tail_rule_in_isolation() -> None:
    assert md._split_url_tail("https://x.com/a).") == ("https://x.com/a", ").")
    assert md._split_url_tail("https://x.com/a_(b)") == ("https://x.com/a_(b)", "")
    assert md._split_url_tail("https://x.com/a_(b))") == ("https://x.com/a_(b)", ")")
    assert md._split_url_tail("https://x.com&quot;") == ("https://x.com", "&quot;")
    assert md._split_url_tail("https://x.com/?a&amp;") == ("https://x.com/?a&amp;", "")


def test_a_url_in_link_syntax_is_never_autolinked_on_its_own() -> None:
    """The one place "(" before a URL must still refuse: "](url)" is link
    syntax whether or not it parsed -- an escaped opener ("\\[not a
    link](…)", which test_phase35's escaping test pins and which is what
    the serializer used to store for a hand-typed link) must not come back
    half-rendered as brackets around a live URL. notes.js's linkifyTyped
    refuses the same shape so the live answer is the same."""
    assert "<a " not in render("\\[not a link](https://example.com)")
    assert "<a " not in render("see [x](https://example.com ) next")
    body = _js_block("function linkifyTyped(", "function linkifyTypedMarkdown")
    assert 'match[1] === "(" && before.charAt(match.index - 1) === "]"' in body


def test_a_markdown_link_still_wins_over_the_bare_pass() -> None:
    """Letting "(" precede a bare URL must not reach into "[label](url)":
    that anchor is built first, and the bare pass never starts inside an
    href or a link's own text."""
    html = render("[x](https://example.com) and (https://b.com).")
    assert html.count("<a ") == 2
    assert 'href="https://example.com"' in html and ">x</a>" in html
    assert "(" + A.format(u="https://b.com") + ")." in html


# ============================= the live autolink and the renderer agree


def _js_block(start: str, end: str) -> str:
    """notes.js from the first `start` to the first `end` AFTER it."""
    a = _NOTES_JS.index(start)
    return _NOTES_JS[a:_NOTES_JS.index(end, a)]


def test_the_two_tail_rules_name_the_same_characters() -> None:
    """The one assertion this slice most needs to leave behind. notes.js's
    splitUrlTail and markdown.py's _split_url_tail must shed the same
    characters, or a URL ends in one place on save and another on render.
    The JS set names raw quotes; the Python set names the entities
    html.escape has already turned them into by the time its pass runs."""
    js_set = re.search(r'var URL_TAIL_PUNCT = "((?:[^"\\]|\\.)*)"', _NOTES_JS)
    assert js_set, "notes.js lost URL_TAIL_PUNCT"
    js_chars = set(js_set.group(1).replace("\\", ""))
    assert js_chars - {'"', "'"} == set(md._URL_TAIL_PUNCT)
    assert {'"', "'"} <= js_chars
    assert "&quot;" in md._URL_TAIL_ENTITIES and "&#x27;" in md._URL_TAIL_ENTITIES
    # Both shed an unbalanced ")" and nothing else about parentheses.
    body = _js_block("function splitUrlTail", "var URL_HAS_HOST")
    assert 'last === ")"' in body and 'split("(")' in body


def test_the_live_autolink_accepts_a_parenthesis_before_the_url() -> None:
    assert re.search(r"var TYPED_URL = /\(\^\|\[\\s\(\]\)", _NOTES_JS)
    assert re.search(r"var ENDED_URL = /\(\^\|\[\\s\(\]\)", _NOTES_JS)
    # No minimum length past the scheme any more -- markdown.py never had one.
    assert "{4,}" not in _js_block("var TYPED_URL", "function splitUrlTail")


def test_both_sides_refuse_a_scheme_with_no_host() -> None:
    assert md._URL_HAS_HOST.pattern == r"^https?://[^\s/]"
    assert re.search(r"var URL_HAS_HOST = /\^https\?:\\/\\/\[\^\\s/\]/i", _NOTES_JS)


# ========================================== the editor-side decisions


def test_enter_after_a_typed_url_splits_from_the_live_selection() -> None:
    """Case 1b. After linkifyTyped has rebuilt the line, the default
    insertParagraph works from a position it captured BEFORE the wrap and
    splits at the line's start; the split has to be re-issued as a command
    against the selection the wrap just set. The plain-link path just
    above it (blockEndingInLinkAtCaret -> insertParagraphAfterBlock, phase
    107) keeps its ordering: it runs first, for a link that already was
    one."""
    body = _js_block('if (e.inputType === "insertParagraph")', 'e.inputType.indexOf("insert") === 0')
    # Slice A1: the split is no longer a command re-issued after the wrap, it
    # is OWNED -- splitAtCaret reads the live selection linkifyTyped just set,
    # so the stale pre-wrap position can never be used at all.
    assert "linkifyTyped(ed, true);" in body
    owned = body[body.index("linkifyTyped(ed, true);"):]
    assert "splitAtCaret(ed)" in owned
    assert "e.preventDefault();" in body
    # The zero-width scaffolding a fresh link leaves is not content: the
    # owned split still recognises a block that ends in that link.
    ending = _js_block("function blockEndingInLinkAtCaret", "function insertParagraphAfterBlock")
    assert 'replace(/\\u200b/g, "")' in ending


def test_typing_over_a_whole_link_unlinks_it_through_the_undo_stack() -> None:
    """Case 11: execCommand("unlink"), never a DOM unwrap -- one Ctrl+Z has
    to put the link back, and the browser's undo stack only sees commands.
    Gated on EVERY touched link being covered whole, because a partial
    selection is the case the browser already gets right (case 12)."""
    body = _js_block("function unlinkFullySelected", "function linkUnder")
    assert 'exec("unlink")' in body
    assert "found.partial.length" in body
    wired = _js_block('el.addEventListener("beforeinput"', 'el.addEventListener("keydown"')
    assert "unlinkFullySelected(ed)" in wired
    assert wired.index("unlinkFullySelected(ed)") < wired.index('e.inputType === "insertParagraph"')


def test_a_hand_typed_markdown_link_becomes_the_anchor_render_would_build() -> None:
    """Case 4. Only http(s) and the app's own /-relative deep links: a
    scheme markdown.py would refuse must not become a link here that the
    next render turns back into text."""
    assert "function linkifyTypedMarkdown" in _NOTES_JS
    assert re.search(r"var TYPED_MD_LINK = .*https\?:.*\|\\/", _NOTES_JS)
    handler = _js_block('el.addEventListener("input"', 'el.addEventListener("beforeinput"')
    assert "linkifyTypedMarkdown(ed)" in handler
    # An escaped "\[" is a literal bracket the serializer wrote on purpose.
    assert r"(^|[^\\])\[" in _NOTES_JS


def test_a_pasted_url_is_linked_as_it_lands() -> None:
    """Case 16: the same road Enter takes (linkifyTyped(ed, true)), once per
    pasted line, so a paste is never the one way into a note that shows a
    URL as plain text until the next open."""
    body = _js_block("function pasteText", "function linkSelectionWith")
    assert "linkifyTyped(ed, true)" in body


def test_a_url_pasted_over_a_selection_labels_a_link() -> None:
    """Case 17: createLink, so it is one undo step; refused when the
    selection already touches a link or crosses a block."""
    body = _js_block("function linkSelectionWith", "// A paste that kept its shape.")
    assert 'exec("createLink", url)' in body
    assert "anchorsInSelection(ed)" in body
    assert "blockOfNode(ed.el, range.startContainer) !== blockOfNode(ed.el, range.endContainer)" in body
    paste = _js_block('el.addEventListener("paste"', "// A checkbox inside a contenteditable")
    assert "linkSelectionWith(ed, plain)" in paste


def test_the_serializer_never_writes_an_empty_link() -> None:
    """Invariant from the brief: no "[]()" in stored markdown. An anchor
    whose every letter was backspaced away is dropped; an href-less one
    is its text."""
    branch = _SERIALIZE_JS[_SERIALIZE_JS.index('if (tag === "A") {'):]
    branch = branch[: branch.index('if (tag === "IMG")')]
    assert "if (!label.trim()) return label;" in branch
    assert "if (!href) return label;" in branch


def test_the_paste_converter_keeps_a_top_level_inline_element() -> None:
    """Case 18: "<a href=…>text</a>" as a direct child of the clipboard body
    is how a copied link arrives. block() used to walk into its children
    and lose the element; now an inline node where a block was expected is
    handed to inline(), and loose runs are gathered by container()."""
    assert "if (!isBlockTag(tag)) return hardBreaks(inline(node, depth));" in _PASTE_JS
    assert "function container(node, depth)" in _PASTE_JS
    assert "return container(doc.body, 0)" in _PASTE_JS


# ================================================== the real browser


@pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_the_url_matrix_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    # LIFEDASH_WEBKIT_BASE points the harness at an already-running server
    # instead of the fixture's own uvicorn -- the Docker `base` stage with a
    # mapped port, which is how this slice was signed off (the image is the
    # authoritative Python; the browser still has to live on the host).
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    result = subprocess.run(
        ["node", str(_CHECK), base],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    DOCS = "https://example.com/docs"

    # -- the invariants, after every case, before anything else -----------
    for key, case in report.items():
        assert "error" not in case, f"{key}: {case.get('error')}"
        assert case["saved"] is True, f"{key}: the save never landed"
        inv = case["invariants"]
        for flag in ("emptyAnchor", "nestedAnchor", "hrefless", "looseText",
                     "emptyLinkInSource", "doubledScheme", "tornLink"):
            assert inv[flag] is False, f"{key}: {flag} -- {inv['stored']!r}"
        assert inv["liveMarkdownMatchesStored"], f"{key}: DOM serializes to {case['md']!r}, stored {inv['stored']!r}"
        assert inv["rerenderRoundTrips"], f"{key}: {inv['stored']!r} re-renders to {inv['rerendered']!r}"
        assert inv["anchorsAgree"], f"{key}: live {inv['liveAnchors']} vs rendered {inv['rerenderedAnchors']}"

    # -- 1: a bare URL links on the space, not before, caret outside it ------
    c1 = report["c1_typeUrlThenSpace"]
    assert c1["beforeSpace"] == []
    assert c1["afterSpace"] == [["https://example.com/path", "https://example.com/path"]]
    assert c1["caretAfterSpace"]["inLink"] is False
    assert c1["invariants"]["stored"] == "start\n\nhttps://example.com/path"

    # -- 1b: ...and on Enter: link intact, the new line BELOW it, the next
    #        words plain and on that new line. (Broken on main: the new
    #        paragraph went above and the words landed in front of the URL.)
    c1b = report["c1_typeUrlThenEnter"]
    assert c1b["anchors"] == [["https://example.com/path", "https://example.com/path"]]
    assert c1b["caretAfterEnter"]["inLink"] is False
    assert c1b["caretAfterTyping"]["inLink"] is False
    assert c1b["invariants"]["stored"] == "start\n\nhttps://example.com/path\n\nnext line"
    c1c = report["c1_typeUrlThenEnterInTask"]
    assert c1c["anchors"] == [["https://example.com/t", "https://example.com/t"]]
    assert c1c["invariants"]["stored"] == "- [ ] first https://example.com/t\n- [ ] second"

    # -- 2: prose after the URL stays prose ---------------------------------
    c2 = report["c2_urlThenProse"]
    assert c2["anchors"] == [["https://example.com/path", "https://example.com/path"]]
    assert c2["invariants"]["stored"].endswith("https://example.com/path and then some words")

    # -- 3: punctuation ends the link; parentheses wrap it -------------------
    for name in ("period", "parens", "comma", "question"):
        case = report["c3_punct_" + name]
        assert case["anchors"] == [["https://example.com", "https://example.com"]], name
    assert report["c3_punct_parensWithPath"]["anchors"] == [
        ["https://example.com/a_(b)", "https://example.com/a_(b)"]
    ]
    assert report["c3_punct_period"]["invariants"]["stored"].endswith("see https://example.com. next")
    assert report["c3_punct_parens"]["invariants"]["stored"].endswith("see (https://example.com) next")
    # "](https://…" is link syntax, not a citation: no link on either side
    # (the invariants above already proved the render agrees).
    assert report["c3_punct_linkSyntax"]["anchors"] == []
    assert report["c3_punct_linkSyntax"]["invariants"]["stored"].endswith(r"see \[x](https://example.com ) next")

    # -- 4: hand-typed [label](url) is a link with that label ----------------
    c4 = report["c4_typedMarkdownLink"]
    assert c4["liveAnchors"] == [["https://example.com", "label"]]
    assert c4["invariants"]["stored"].endswith("[label](https://example.com) after")
    c4b = report["c4_typedMarkdownLinkThenEnter"]
    assert c4b["anchors"] == [["https://example.com", "label"]]
    assert c4b["caretAfterTyping"]["inLink"] is False
    assert c4b["invariants"]["stored"] == "start\n\n[label](https://example.com)\n\nnext"

    # -- 5: query string and fragment, & escaped in the DOM, bare in the source
    c5 = report["c5_queryAndFragment"]
    assert c5["anchors"] == [["https://example.com/p?a=1&b=2#frag"] * 2]
    assert 'href="https://example.com/p?a=1&amp;b=2#frag"' in c5["dom"]
    assert c5["invariants"]["stored"].endswith("https://example.com/p?a=1&b=2#frag")

    # -- 6: a bare relative deep link is prose on both sides (type #5 for a
    #       chip; the picker inserts a full [title](/notes?note=5)) ----------
    c6 = report["c6_relativeDeepLink"]
    assert c6["anchors"] == []
    assert c6["invariants"]["rerenderedAnchors"] == []

    # -- 7: click inside, type: label edited, href untouched, nothing opened -
    c7 = report["c7_typeInsideLink"]
    assert c7["popupOpened"] is False
    assert c7["caretBefore"]["inLink"] is True
    assert c7["anchors"] == [[DOCS, "the Zdocs"]]

    # -- 8: click at the end, type: after it, plain -- mid-line and at eol ---
    for name in ("midLine", "endLine"):
        c8 = report["c8_typeAtLinkEnd_" + name]
        assert c8["anchors"] == [[DOCS, "the docs"]], name
        assert c8["caretAfter"]["inLink"] is False, name
        assert f"[the docs]({DOCS})XY" in c8["invariants"]["stored"], name

    # -- 9: click at the start, type: before it, plain -----------------------
    c9 = report["c9_typeAtLinkStart"]
    assert c9["anchors"] == [[DOCS, "the docs"]]
    assert c9["invariants"]["stored"] == f"read Q[the docs]({DOCS}) here"

    # -- 10: Backspace eats the label one letter at a time; the empty anchor
    #        goes with the last letter, and the next letter typed is plain --
    c10 = report["c10_backspaceThroughLink"]
    labels = [s["anchors"][0][1].replace(" ", " ") if s["anchors"] else None for s in c10["steps"]]
    assert labels[:7] == ["the doc", "the do", "the d", "the ", "the", "th", "t"]
    assert labels[7] is None                      # no empty <a> left behind
    assert c10["afterTyping"]["anchors"] == []
    assert c10["afterTyping"]["caret"]["inLink"] is False

    # -- 11: type over the whole label: plain text, link gone ---------------
    c11 = report["c11_typeOverSelectedLink"]
    assert c11["selected"] == "the docs"
    assert c11["anchors"] == []
    assert c11["invariants"]["stored"] == "read new here"
    drag = report["c11_dragWholeLabelAndType"]
    assert drag["selected"] == "the docs"
    assert drag["anchors"] == []
    assert drag["invariants"]["stored"] == "read new here"
    bsp = report["c11_backspaceSelectedLink"]
    assert bsp["afterDelete"]["anchors"] == []                       # no empty <a> survives
    assert bsp["anchors"] == []
    assert bsp["invariants"]["stored"] == "read gone here"

    # -- 12: delete across the boundary: the rest of the link survives ------
    c12 = report["c12_deleteAcrossBoundary"]
    assert c12["anchors"] == [[DOCS, "docs"]]
    assert c12["invariants"]["stored"] == f"re[docs]({DOCS}) here"

    # -- 13: Enter inside a link splits it into two links, one per line, and
    #        the next letter on the new line is plain ------------------------
    c13 = report["c13_enterInsideLink"]
    assert len(c13["blocks"]) == 2
    assert [a[0] for a in c13["anchors"]] == [DOCS, DOCS]
    assert c13["caretAfterTyping"]["inLink"] is False
    assert c13["invariants"]["stored"] == f"read [the ]({DOCS})\n\nW[docs]({DOCS}) here"

    # -- 14: Enter after a link at eol: new line, link intact, typing plain -
    c14 = report["c14_enterAfterLinkAtEol"]
    assert c14["caretOnNewLine"]["inLink"] is False
    assert c14["caretOnNewLine"]["blockIndex"] == 1
    assert c14["anchors"] == [[DOCS, "the docs"]]
    assert c14["invariants"]["stored"] == f"read [the docs]({DOCS})\n\nplain"

    # -- 15: Ctrl+Z after each of 7-14 restores the source exactly -----------
    # (c13/c14 are Enter, a DOM split owned by notes.js; the editor's own
    # history -- slice A2 -- is what undoes it, native undo cannot see it.)
    for name in ("c7", "c8", "c9", "c10", "c11", "c12", "c13", "c14"):
        c15 = report["c15_undo_" + name]
        assert c15["after"] != c15["before"], f"{name}: the edit itself did nothing"
        assert c15["restored"] is True, f"{name}: undo left {c15['mdAfterUndo']!r}"

    # -- 16: a pasted URL is a link the moment it lands ---------------------
    c16 = report["c16_pasteBareUrl"]
    assert c16["beforeSpace"] == [["https://example.com/pasted"] * 2]
    assert c16["invariants"]["stored"] == "before https://example.com/pasted"

    # -- 17: a URL pasted over selected text labels a link ------------------
    c17 = report["c17_pasteUrlOverSelection"]
    assert c17["selected"] == "docs"
    assert c17["anchors"] == [["https://example.com/over", "docs"]]
    assert c17["caretAfterTyping"]["inLink"] is False
    assert c17["anchorsAfterTyping"] == [["https://example.com/over", "docs"]]
    assert c17["invariants"]["stored"] == "click the [docs](https://example.com/over)X now"

    # -- 18: a copied link pastes as a link with the same href -------------
    c18 = report["c18_pasteHtmlAnchor"]
    assert c18["anchors"] == [["https://example.com/rich", "the docs"]]
    assert c18["invariants"]["stored"] == "start [the docs](https://example.com/rich)"

    # -- 19: a note that is nothing but a URL (the owner's note 89). The body is
    #        a link CARD, contenteditable="false" and atomic, so "inside the
    #        link" is the editable line the editor guarantees beside it. -----
    only = "https://example.com/only-a-link"
    a = report["c19_only_clickAndType"]
    assert a["popupOpened"] is False
    assert a["caretBefore"]["inEditor"] is True and a["caretBefore"]["inLink"] is False
    assert a["invariants"]["stored"] == f"{only}\n\ntyped beside"
    b = report["c19_only_backspace"]
    assert b["after1"]["anchors"] == [] and b["after1"]["md"] == ""   # the card goes whole
    assert b["after2"]["md"] == ""                                     # and nothing breaks after
    c = report["c19_only_enterThenType"]
    assert c["caretAfterEnter"]["inLink"] is False
    assert c["anchors"][0][0] == only
    assert c["invariants"]["stored"] == f"{only}\n\n\\\n\nbelow"        # a deliberate blank line
    d = report["c19_only_selectAllTypeOver"]
    assert d["anchors"][0][0] == only                                  # the card is atomic: delete it to replace it
    assert d["invariants"]["stored"] == f"{only}\n\nreplaced"
    e = report["c19_only_undo"]
    # the card going away is a DOM edit; the editor's own history brings it back
    assert e["after"] == ""
    assert e["restored"] is True, f"undo left {e['mdAfterUndo']!r}"

    # -- 20: the last line of a long note, scrolled to: no jump ---------------
    c20 = report["c20_lastLineScrolled"]
    assert c20["linkStartedBelowFold"] is True
    assert c20["before"]["panel"] > 0
    assert c20["jumped"] is False
    assert c20["linkVisible"] is True
    assert c20["invariants"]["stored"].endswith(f"finally [the docs]({DOCS}) tail")

    # -- 21: phone preset -- a tap places the caret and opens nothing --------
    c21 = report["c21_touch"]
    assert c21["tapOpenedPopup"] is False and c21["stillOnNotes"] is True
    assert c21["caretAfterTap"]["inLink"] is True
    assert c21["linkBarAfterTap"] is True
    assert c21["anchorsAfterTapType"] == [[DOCS, "the Tdocs"]]
    assert c21["wobbleTapOpenedPopup"] is False
    assert c21["caretAfterWobbleTap"]["inEditor"] is True
    assert c21["holdOpenedPopup"] is False and c21["stillOnNotesAfterHold"] is True
    assert c21["invariants"]["stored"] == f"read [the Tdocs]({DOCS}) here"
