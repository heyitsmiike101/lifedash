"""The note round trip: markdown -> render() -> the editor's DOM -> markdown.

This is the test that was missing for the whole life of the notes editor. The
renderer half has always been covered (test_phase20, test_phase21, test_phase32);
the serializer half -- app/static/notes_serialize.js, the code that turns what
you typed back into the markdown that gets STORED -- was checked only by reading
it, which is why the same class of bug kept coming back.

What it does: renders a note the way the page does, parses that HTML with the
stdlib parser into the node shape a browser would hand the editor, pipes it
through the real serializer under node, and checks what comes back.

Two standards, and the difference matters:

* ROUND_TRIP -- the markdown must come back byte for byte. This is the bar for
  anything a person actually types.
* FIXPOINT -- the first save is allowed to normalize (rewrite "1)" as "1." and
  so on), but the SECOND one must not move, and the rendered result must not
  change. This is what "opening a note and closing it untouched doesn't rewrite
  it" means when the source was written by an agent over the API rather than by
  the editor.

Cases marked xfail are known bugs with a defect number; the marks are strict, so
fixing one without deleting its mark fails the suite.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from app.services.markdown import render

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None,
    reason="node runs the editor's serializer; the Dockerfile test stage installs it",
)

_HARNESS = Path(__file__).parent / "js" / "roundtrip.mjs"

# render() emits these childless. The parser has to know, or an <img> would
# swallow the rest of the note as its children.
_VOID = {"br", "hr", "img", "input"}


class _TreeBuilder(HTMLParser):
    """Rendered HTML -> the JSON node shape roundtrip.mjs rebuilds."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root: list[dict] = []
        self._stack: list[dict] = []

    def _push(self, node: dict) -> None:
        (self._stack[-1]["children"] if self._stack else self.root).append(node)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = {
            "type": "element",
            "tag": tag,
            # A valueless attribute (`checked`, `download`) is "" -- present is
            # what matters, and that is what the browser reports too.
            "attrs": {name: (value if value is not None else "") for name, value in attrs},
            "children": [],
        }
        self._push(node)
        if tag not in _VOID:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i]["tag"] == tag:
                del self._stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self._push({"type": "text", "text": data})


def _to_tree(html: str) -> list[dict]:
    parser = _TreeBuilder()
    parser.feed(html)
    parser.close()
    return parser.root


def _serialize_many(cases: dict[str, str], *, link_cards: bool = False) -> dict[str, str]:
    """Markdown in, markdown back out, one node process for the whole corpus."""
    payload = [
        {"name": name, "tree": _to_tree(render(markdown, link_cards=link_cards))}
        for name, markdown in cases.items()
    ]
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"serializer harness failed:\n{result.stderr}"
    return {entry["name"]: entry["markdown"] for entry in json.loads(result.stdout)}


def _serialize(markdown: str, *, link_cards: bool = False) -> str:
    return _serialize_many({"case": markdown}, link_cards=link_cards)["case"]


# --------------------------------------------------------------- the corpus
#
# Every construct render() can emit, in the shape a person would type it.

ROUND_TRIP: dict[str, str] = {
    "paragraph": "Just a sentence.",
    "two_paragraphs": "First thing.\n\nSecond thing.",
    "heading": "## A heading",
    "heading_deep": "#### Fourth level",
    "heading_then_text": "## A heading\n\nSome text under it.",
    "bold": "This is **bold** text.",
    "italic": "This is *italic* text.",
    "strike": "This is ~~struck~~ text.",
    "inline_code": "Run `pytest -v` to check.",
    "mixed_inline": "**Bold** and *italic* and `code` together.",
    "link": "See [the docs](https://example.com/docs) for more.",
    "bare_url": "See https://example.com/docs for more.",
    "link_title": '[the docs](https://example.com "The Docs")',
    "image_title": '![a shot](/media/x.png "The Shot")',
    "image": "![a diagram](/media/diagram.png)",
    "attachment": "[report.pdf](/media/report.pdf)",
    "inline_tag": "Filed under #groceries today.",
    "mention_open": "Ping @claude about this.",
    "mention_resolved": "Resolved: @claude ✓ thanks.",
    # Phase 2 generalised _MENTION from the literal "@claude" to any actor
    # handle (see markdown.py's own comment on _MENTION) -- these two cover
    # the feed's own multi-actor case, and the third confirms an email
    # address still never becomes one: the char before "@" is a word
    # character, which the pattern's own negative lookbehind refuses.
    "mention_other_handle": "Ping @owner about this.",
    "mention_resolved_other_handle": "Resolved: @scout ✓ thanks.",
    "email_is_not_a_mention": "Contact email@example.com for details.",
    "bullets": "- milk\n- eggs\n- bread",
    "ordered": "1. first\n2. second\n3. third",
    "literal_star": "2 \\* 3 is not emphasis",
    "literal_backtick": "a \\` backtick",
    "literal_bracket": "a \\[bracket] here",
    "literal_backslash": "a \\\\ backslash",
    "bold_italic": "This is ***both*** at once.",
    "fence_multiline": "```python\nimport os\nprint(os.getcwd())\n```",
    "tasks": "- [ ] not done\n- [x] done",
    "task_mixed_with_bullets": "- a plain bullet\n- [ ] a task",
    "nested_bullets": "- outer\n  - inner\n- outer again",
    "nested_tasks": "- [ ] outer\n  - [x] inner",
    "three_deep": "- one\n  - two\n    - three",
    "quote": "> Something worth quoting.",
    "rule": "---",
    "fence_plain": "```\nplain text\n```",
    "fence_lang": "```python\nprint(1)\n```",
    "deliberate_blank": "First.\n\n\\\n\nAfter a gap.",
    "escaped_bullet": "\\- not a bullet",
    "escaped_number": "\\1. not a list",
    "list_then_paragraph": "- an item\n\nA paragraph after.",
    "paragraph_then_list": "A paragraph before.\n\n- an item",
    "heading_list_quote": "## Title\n\n- item\n\n> quoted",
    "tag_in_list": "- buy milk #groceries",
    "everything": (
        "## Weekly\n\n"
        "- [ ] ship the **thing**\n"
        "- [x] read [the docs](https://example.com)\n\n"
        "> a note to self\n\n"
        "```python\nprint(1)\n```\n\n"
        "Filed under #work."
    ),
    # Slice 6D: a post is written in the same editor now, and the same closed
    # DOM vocabulary has to round-trip a post-SHAPED body -- title-less (a
    # post's title is a separate field, never part of the body markdown),
    # a mention of someone other than @claude, a tag the feed filters on, a
    # language-tagged code block, and an image, all in one body.
    "post_shaped": (
        "Ping @scout about this one -- can you take a look?\n\n"
        "```python\ndef total(items):\n    return sum(items)\n```\n\n"
        "![the graph](/media/graph.png)\n\n"
        "Filed under #ops."
    ),
    # Slice 16E: a quote is a block CONTAINER, not one blockquote per source
    # line -- see markdown.py's own comment on the _QUOTE branch and
    # notes_serialize.js's BLOCKQUOTE handling in serializeBlock. These are
    # the shapes that used to come back wrong.
    "quote_two_paragraphs": "> first para\n>\n> second para",
    "quote_flat_list": "> - a\n> - b",
    "quote_nested_list": "> - a\n>   - b\n> - c",
    "quote_task_list": "> - [ ] a\n> - [x] b",
    "quote_then_paragraph": "> quoted\n\nAfter the quote.",
    "paragraph_then_quote": "Before the quote.\n\n> quoted",
    "quote_with_mention_and_link": "> Ping @scout about [this](https://example.com).",
    # the owner's own post #100 on the live feed -- read, not re-derived: a reply
    # with a nested bullet list typed inside a quote used to come back as
    # seventeen one-line blockquotes and zero <ul>s, because render() made a
    # fresh blockquote per line and had nothing that ever looked at the
    # "- " sitting inside one as a list. This is the acceptance case for the
    # fix -- verbatim, not retyped, so a future refactor can't quietly drift
    # from what the actual bug report looked like.
    "post_100": (
        '> @claude-code I have some changes\n\n'
        '> - Sidebar\n'
        '>   - Theme options, text size, "lock and forget device" should all be under a settings section.\n'
        '>   - Terms, privacy, accessibility, help should be on the bottom of pages, not the sidebar. help should also be in settings.\n'
        '>   - The Data section should be in settings.\n'
        '>   - There should be a help link under all the main links in the sidebar.\n'
        ">     - Help should explain every part of the application and how to use it.\n"
        ">     - Each page should have it's section from help visible as an overlay to help a user configure. this hsould be linked in a way so that if the main help is edited, it edits it's section on the specific page.\n"
        ">     - Help should have a diagram of all different relationships\n"
        ">       - Household and members\n"
        ">       - Shared Households\n"
        ">       - Shared Items\n"
        ">       - Trustees\n"
        ">       - How the death delegations works\n"
        "> - Activity fails to load.\n"
        "> - Security should be in settings.\n"
        "> - Everything in setup should be on the home page."
    ),
}

# Not byte-stable by design -- one normalization pass is allowed -- but the
# result has to render the same and then hold still.
FIXPOINT: dict[str, str] = {
    "star_bullets": "* milk\n* eggs",
    "plus_bullets": "+ milk\n+ eggs",
    "ordered_paren": "1) first\n2) second",
    # The editor numbers what it sees, so a list written all-"1." (a common
    # style, because it reorders without renumbering) comes back counted.
    "ordered_all_ones": "1. first\n1. second\n1. third",
    "quote_two_lines": "> first line\n> second line",
    "four_space_nest": "- outer\n    - inner",
    "tab_nest": "- outer\n\t- inner",
    "top_heading": "# Top level",
    # The escape is redundant -- "#notatag" has no space, so it was never going
    # to be a heading -- and it renders identically either way. Losing it costs
    # nothing a reader can see.
    "escaped_hash": "\\#notatag at the start",
}

@pytest.mark.parametrize("name", sorted(ROUND_TRIP))
def test_markdown_survives_the_editor_untouched(name: str) -> None:
    """What you typed is what gets stored, byte for byte."""
    assert _serialize(ROUND_TRIP[name]) == ROUND_TRIP[name]


@pytest.mark.parametrize("name", sorted(FIXPOINT))
def test_normalized_markdown_then_holds_still(name: str) -> None:
    """One rewrite is allowed. A second one is a note that never stops changing."""
    source = FIXPOINT[name]
    once = _serialize(source)
    assert _serialize(once) == once, "the second save moved it again"
    assert render(once) == render(source), "normalizing changed what the note looks like"


def test_empty_list_rows_do_not_accrete() -> None:
    """Pressing Enter to leave a list used to store the empty row it left behind.

    The one deliberate case where a save does NOT preserve what it was given:
    an item with no text and nothing nested under it is dropped. the owner's own
    bug-report note had collected two of these at the end. A blank line inside
    a list is also what makes render() close the list early, so keeping them
    truncated whatever came next.
    """
    assert _serialize("- [ ] real one\n- [ ] \n- [ ] ") == "- [ ] real one"
    assert _serialize("- milk\n- \n- eggs") == "- milk\n- eggs"
    # Not an empty item: it has a sub-list hanging under it.
    assert _serialize("- \n  - nested") == "- \n  - nested"


def test_a_quote_keeps_its_paragraph_break() -> None:
    """<blockquote><p>a</p><p>b</p></blockquote> used to serialize to "> ab" --
    a block-carrying element was flattened by joining its serialized children
    with nothing between them. Slice 16E made a quote a block CONTAINER (see
    markdown.py and notes_serialize.js), so the fix is no longer "join with a
    blank line between two separate quotes" (that was the OLD flattening bug's
    own fix, and re-glued a quote's two paragraphs into two SEPARATE
    blockquotes instead of one two-paragraph one) -- it is "keep them apart
    inside the one blockquote a bare quoted '>' line stands for"."""
    assert (
        _serialize("> first line\n>\n> second line")
        == "> first line\n>\n> second line"
    )


def test_two_quoted_lines_with_no_blank_between_them_join_like_a_paragraph() -> None:
    """A blockquote is a block container now: markdown.py runs the SAME block
    parser inside it as outside it, and two plain lines with no blank line
    between them are one lazily-continued paragraph everywhere else in this
    renderer too (see the "two_paragraphs" ROUND_TRIP case's own single-line
    counterpart). A quote used to be special-cased to one blockquote per
    source line, which is what let a nested list typed inside one -- the owner's
    post #100 -- come back as one blockquote per line and no list at all."""
    once = _serialize("> first line\n> second line")
    assert once == "> first line second line"
    assert _serialize(once) == once
    assert render(once) == render("> first line\n> second line")


def test_a_link_title_actually_renders() -> None:
    '''`[text](url "title")` builds a title=, and used to build nothing at all.

    _inline html.escapes the whole line before the link pattern runs, so a
    pattern written to find a \\" quote found nothing and the whole link fell
    through as literal text -- with title-building code sitting right there
    reading like a working feature. The patterns look for &quot; now.
    '''
    html = render('[the docs](https://example.com "The Docs")')
    assert 'title="The Docs"' in html and "<a " in html
    assert 'title="The Shot"' in render('![a shot](/media/x.png "The Shot")')


def test_an_escaped_character_cannot_start_formatting() -> None:
    """The whole point of escaping: inert, not merely unpaired."""
    assert render("2 \\* 3 \\* 4") == "<p>2 * 3 * 4</p>"
    assert "<em>" not in render("\\*not italic\\*")
    assert "<code>" not in render("a \\` backtick \\` pair")
    assert "<a " not in render("\\[not a link](https://example.com)")


def test_bold_italic_together() -> None:
    """*** used to leave a stray asterisk outside the tag it just built."""
    assert render("***both***") == "<p><strong><em>both</em></strong></p>"


def test_the_whole_corpus_is_stable_in_one_pass() -> None:
    """Belt and braces: every case at once, so a case can't pass only alone."""
    both = {**ROUND_TRIP, **FIXPOINT}
    once = _serialize_many(both)
    twice = _serialize_many(once)
    moved = [name for name in once if twice[name] != once[name]]
    assert not moved, f"these notes rewrite themselves forever: {moved}"


LINKY = {
    "lone_url": "https://example.com/a-page",
    "url_after_text": "Look at this.\n\nhttps://example.com/a-page",
    "url_between_text": "Before.\n\nhttps://example.com/a-page\n\nAfter.",
    "two_urls": "https://example.com/one\n\nhttps://example.com/two",
    "url_in_a_sentence": "I read https://example.com/a-page today.",
    "url_in_a_list": "- https://example.com/a-page",
}


@pytest.mark.parametrize("name", sorted(LINKY))
def test_a_preview_card_goes_back_to_the_url_it_came_from(name: str) -> None:
    """The editor shows cards now, which puts an element in the editable DOM
    that no markdown describes.

    That is only allowed because the card carries the URL it was built from and
    the serializer reads it back out. If this ever fails, opening a note with a
    link in it and closing it would save the card's TITLE into the note.
    """
    assert _serialize(LINKY[name], link_cards=True) == LINKY[name]


def test_a_loaded_card_also_goes_back_to_its_url() -> None:
    """The placeholder swaps itself for the real card once it loads, so the
    shape the serializer meets is usually that one, not the one render() built.

    Both are checked here by feeding the loaded card's own markup -- title,
    description and picture included -- and requiring the URL back out. None of
    the words on the card may end up in the note.
    """
    url = "https://example.com/a-page"
    loaded = (
        f'<a class="link-card" href="{url}" contenteditable="false" '
        f'data-link-url="{url}" data-link-style="card">'
        '<img class="link-card-image" src="/preview-image/x.jpg" alt="">'
        '<span class="link-card-text"><span class="link-card-site">Example</span>'
        '<span class="link-card-title">A Page You Did Not Write</span>'
        '<span class="link-card-desc">Nor this sentence.</span></span></a>'
    )
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps([{"name": "loaded", "tree": _to_tree(loaded)}]),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout)[0]["markdown"]
    assert got == url
    assert "A Page" not in got and "Nor this" not in got


def test_the_shapes_left_by_ending_a_checklist_serialize_cleanly() -> None:
    """Enter on an empty to-do is the editor's own move (exitEmptyTask in
    notes.js): WebKit never treats an item still holding its checkbox <input>
    as empty, so left to the browser a checklist on a phone could not be ended
    at all. These are the exact DOMs that exit builds -- list ended into a
    paragraph, list split around one, an item stepped out of a sub-list --
    and none of them may store a phantom row.
    """
    ended = (
        '<ul><li class="note-task"><input type="checkbox"><span>done thing</span></li></ul>'
        "<p><br></p>"
    )
    split = (
        '<ul><li class="note-task"><input type="checkbox"><span>above</span></li></ul>'
        "<p><br></p>"
        '<ul><li class="note-task"><input type="checkbox"><span>below</span></li></ul>'
    )
    outdent = (
        '<ul><li class="note-task"><input type="checkbox"><span>parent</span>'
        '<ul><li class="note-task"><input type="checkbox"><span>child</span></li></ul></li>'
        '<li class="note-task"><input type="checkbox"><span></span></li></ul>'
    )
    cases = [
        {"name": "ended", "tree": _to_tree(ended)},
        {"name": "split", "tree": _to_tree(split)},
        {"name": "outdent", "tree": _to_tree(outdent)},
    ]
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps(cases),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    got = {c["name"]: c["markdown"] for c in json.loads(result.stdout)}
    assert got["ended"] == "- [ ] done thing"
    # The blank between the halves is what keeps them two lists; it must
    # survive the trip -- and this exact string is itself a fixpoint.
    assert got["split"] == "- [ ] above\n\n\\\n\n- [ ] below"
    assert got["split"] == _serialize(got["split"])
    # The still-empty stepped-out row exists in the DOM but not in storage.
    assert got["outdent"] == "- [ ] parent\n  - [ ] child"


def test_an_empty_sibling_sublist_serializes_to_nothing_not_a_blank_line() -> None:
    """Enter then Tab, before anything is typed into the new subbullet, is
    shape B (see serializeList's own comment) with one still-empty <li>
    inside it. The per-item nested[] path already drops an empty sub-list
    via .filter(Boolean); the sibling path used to push serializeList's
    return value unconditionally, so an all-empty shape-B sublist put an
    empty string into `lines` and came out as a spurious trailing blank
    line -- "- outer\\n" instead of "- outer".

    That one extra "\\n" was invisible on screen and cost nothing by itself,
    but str.splitlines() on the SERVER absorbs a single trailing newline, so
    collab.py's own canonical copy of the same content came back one
    character shorter than what this device had just serialized. To
    collab.js's applyRemoteBody that reads as "the server changed
    something" (see collab.js's own comment on applyRemoteBody): it ran a
    real render+patch
    that replaced the whole list block, evicting the still-empty, still-
    focused <li> the phantom line came from, and the next keystroke landed
    in the PARENT item's text instead of the subbullet that had just been
    created -- "make a subbullet and it pops back up to the main bullet",
    reproduced end to end in tools/webkit/repro_indent3.mjs.
    """
    solo = '<ul><li>outer</li><ul><li><br></li></ul></ul>'
    followed = '<ul><li>outer</li><ul><li><br></li></ul><li>outer2</li></ul>'
    task = (
        '<ul><li>outer</li><ul><li class="note-task">'
        '<input type="checkbox"><span></span></li></ul></ul>'
    )
    cases = [
        {"name": "solo", "tree": _to_tree(solo)},
        {"name": "followed", "tree": _to_tree(followed)},
        {"name": "task", "tree": _to_tree(task)},
    ]
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps(cases),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    got = {c["name"]: c["markdown"] for c in json.loads(result.stdout)}
    assert got["solo"] == "- outer"
    assert got["followed"] == "- outer\n- outer2"
    assert got["task"] == "- outer"


def test_a_browsers_non_breaking_space_does_not_reach_the_note() -> None:
    """contenteditable emits &nbsp; for a space at the end of a run.

    So every space that finished a word -- and every space typed after a URL,
    once typing one started making a link -- was stored as U+00A0. It LOOKS
    like a space, which is exactly why it was worth catching: the note reads
    correctly while its source holds a character that is not a space to
    anything matching on one, including this serializer's own patterns.
    """
    nbsp = " "
    tree = _to_tree(f"<p>see{nbsp}the{nbsp}thing</p>")
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps([{"name": "nbsp", "tree": tree}]),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout)[0]["markdown"]
    assert nbsp not in got
    assert got == "see the thing"


def test_editor_furniture_never_reaches_the_markdown() -> None:
    """The language picker is a <select> sitting INSIDE the editable <pre>.

    It is the editor's, not the note's: without the data-editor-chrome skip its
    option labels -- "plain", "Python", "YARA"... -- would serialize as the
    first line of everybody's code.
    """
    pre = (
        '<pre class="lang-python">'
        '<select data-editor-chrome="1" contenteditable="false">'
        "<option>plain</option><option>Python</option><option>YARA</option>"
        "</select>"
        "import os</pre>"
    )
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps([{"name": "chrome", "tree": _to_tree(pre)}]),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout)[0]["markdown"]
    assert got == "```python\nimport os\n```"
    assert "plain" not in got and "YARA" not in got


def test_highlight_spans_serialize_back_to_plain_code() -> None:
    """The editor colours its code blocks now, which fills the <pre> with
    hl-* spans and turns its <br>s into newline text. Both have to be
    invisible to the serializer: the stored fence is the CODE, never the
    markup the colouring wrapped it in.
    """
    painted = (
        '<pre class="lang-python">'
        '<button data-editor-chrome="1" contenteditable="false">Python ▾</button>'
        '<span class="hl-kw">import</span> os\n'
        '<span class="hl-com"># a comment</span></pre>'
    )
    result = subprocess.run(
        ["node", str(_HARNESS)],
        input=json.dumps([{"name": "painted", "tree": _to_tree(painted)}]),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout)[0]["markdown"]
    assert got == "```python\nimport os\n# a comment\n```"
    assert "hl-" not in got and "Python ▾" not in got


def test_a_code_block_keeps_the_spacing_it_was_given() -> None:
    """The nbsp rule must not reach into a fence, where every character is the
    point -- preText does not go through escapeText, and this says so."""
    source = "```\n    indented = True\n```"
    assert _serialize(source) == source


def test_a_ticked_task_still_toggles_after_a_round_trip() -> None:
    """The serializer and notes.toggle_task have to agree on which line is which.

    toggle_task finds the nth task by counting lines in the stored markdown
    (app/services/notes.py). If a save ever renumbered or reordered the tasks,
    ticking a box on the wall would tick a different one.
    """
    from app.services.notes import _TASK_LINE

    source = "- [ ] alpha\n- [ ] beta\n  - [ ] nested\n- [ ] gamma"
    stored = _serialize(source)
    assert stored == source
    tasks = [line for line in stored.split("\n") if _TASK_LINE.match(line)]
    assert len(tasks) == 4
    assert "alpha" in tasks[0] and "gamma" in tasks[3]
