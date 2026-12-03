"""Editor bug hunt: three reported bugs plus what the trail led to.

The owner reported three notes-editor bugs. Chasing them in a real browser (per
tools/webkit/README.md's own discipline: nothing here is mocked) turned up a
shared root cause behind more of the editor than the original three, plus a
handful of unrelated fixes bundled into the same slice once found. All of it
is pinned by tools/webkit/check_structure_repair.mjs, driven for real against
both engines this app ships against (WebKit for the phone, Chromium for
desktop Chrome/Edge -- the owner uses both).

THE SHARED ROOT CAUSE: a browser command meaning to REPLACE the current
(often empty) <p> instead nests the new thing INSIDE it --
execCommand("insertUnorderedList"/"insertOrderedList") does this on some
engines, and so does Range.insertNode (insertTable, insertUpload). "- " on an
empty line used to produce <p><ul><li></li></ul></p>, and every edit made
afterwards -- typing more items, exiting the list, then choosing Quote --
happened INSIDE that same stray <p>, which is how "Quote" ended up wrapping
an entire section instead of one line (ownTopLevel, in wrapInQuote, reads
"the level a blockquote hangs at" off the editor's actual DOM structure, and
a <p>-nested list lies about what that level is). The other half of the same
defect: the FIRST line of a fresh note, and the line right after a command
like Divider that leaves the selection past everything, can end up as a bare
text node sitting directly in the editor root with no <p> at all -- nowhere
currentBlock()'s BLOCKISH lookup can find it.

notes.js's normalizeStructure() (called from ed.changed(), so every edit)
repairs both: flattenMisnestedParagraph splits a <p> that contains a block
child into a proper sequence of top-level siblings, and wrapBareInlineAtRoot
folds bare inline content at the root into a <p> of its own -- skipping
insignificant whitespace text nodes (render()'s own pretty-printed HTML
leaves these between top-level blocks) so it never manufactures a blank <p>
that was never in the note. A move can relocate the node the live caret sits
in, and while that preserves any Range referencing it by spec, WebKit's own
internal typing-insertion-point cache does not reliably follow -- observed
live as every keystroke typed right after such a move landing as ITS OWN new
paragraph at the root, one letter per <p>, until normalizeStructure started
explicitly re-applying the saved Range afterward.

Bug 1 (reported): a bulleted list whose second-to-last item goes also takes
the LAST item, deleted with it (repeated Backspace, or a selection spanning
into it), even though it was never selected. Extensive testing against
unfixed main -- both engines, plain bullets and bullets with sub-bullets,
API-seeded lists and lists built by hand with the "- " shortcut, backspace-
repeat and selection-delete -- never reproduced this directly: every attempt
left the last item exactly where it was, live in the DOM and after an
autosave round trip through the API. What DID reproduce, reliably, on the
"- " shortcut path (the one a real person actually types) is the <p>-nested-
list defect above, which is exactly the kind of structural corruption that
would make list-editing logic (removeEmptyListItem, outdentItemOnBackspace)
walk the wrong tree. Fixed at its root either way; check_structure_repair.mjs
pins deleting the second-to-last bullet, by both gestures, on lists built the
same way the owner would type them.

Bug 2 (reported): clicking in the empty space to the right of a line's text
in a plain paragraph should place the caret at the end of that line. Slice
17B (test_phase175_line_end_caret.py) already fixed the one real bug in this
area (a click past a wrapped block's FIRST line landing at the end of the
whole block instead) and pinned every single-line case, plain paragraphs
included, as already correct. Retested here on top of everything else in
this file -- single-paragraph notes, multi-paragraph notes, first/middle/last
line, both engines -- and none of it reproduces a second bug. The bare-root-
text-node half of the shared root cause above is the closest remaining
suspect (a bare text node has no BLOCKISH block for wireBlockEndClicks to
even find), fixed regardless by normalizeStructure.

Bug 3 (reported): Ctrl+Z (Cmd+Z on Mac) does nothing after selecting all of a
note's body and deleting it. This is native, unowned browser undo -- notes.js
has no keydown handler for it at all. Extensive testing (both engines, single-
and multi-block bodies, delays from instant up to 21s -- past collab.js's own
20s long-poll window, the one place in this app that COULD rewrite the live
DOM out from under a native undo stack) never reproduced a failure: undo
always restored the deleted content. collab.js's applyRemoteBody was read in
full and never touches bodyEl on the editing device's own write in any of its
three branches (accepted-verbatim, no-op-same-content, or a stale round trip
whose current-DOM-vs-snapshot guard makes it bail before touching anything).
Not reproduced; not guess-fixed.

Bugs found and fixed along the way, each with a test below:
 - exec()'s explicit `null` (rather than omitting the argument) is not
   equivalent for every command: insertHorizontalRule read it as a literal
   id to stamp on the <hr>, and String(null) is "null" -- every Divider
   carried a stray id="null".
 - A code block at the very end of a note had no way out: Enter always
   added one more blank line inside the <pre>, and ArrowDown on its last
   line went nowhere. Fixed the same "empty row means I'm done" way
   exitEmptyQuote/exitEmptyTask already work (exitEmptyCode), plus an
   ArrowDown escape when there is nothing after the block at all.
 - There was no markdown shortcut for a code block -- "```" plus a space now
   does what the slash-menu "codeblock" command does, following the same
   trailing-space convention as every other AUTOFORMAT rule.
 - The slash-menu query used a regex anchored on "no spaces after the slash",
   which cannot match once a space follows it -- "/heading 1", "/code block",
   "/to-do list" all closed
   the menu on the first space. Rewritten around the LAST "/" in the text
   run, with no length limit of its own (filterMenu already closes the menu
   the moment the query stops matching any BLOCKS label).

A REGRESSION THIS SLICE ITSELF INTRODUCED, found and fixed before finishing:
normalizeStructure hoisting a list out of the stray <p> insertUnorderedList
built it in (toggleTask's own creation path) is exactly right, but it also
stops the BROWSER's own native list-item split from cloning a checkbox onto
a new item the way it did on the old, still-<p>-nested shape -- so a checklist
item created after this fix has to fall back on continueTask's setTimeout(0)
follow-up to add the missing checkbox. That follow-up is a real macrotask,
not instant, and continueTask's old unconditional
`if (closestIn(ed.el, "li") === item) caretAfterCheckbox(item);` reset the
caret to the item's own START whenever it fired WHILE the caret was still in
that item -- which realistic (or even just non-instant synthetic) typing
speed now reaches essentially every time. "Beta task" typed one keystroke
after Enter came out "eta taskB" (the reset fired after "B" landed, throwing
everything typed after it to the FRONT); continuing from there with more
edits fed a table and a paragraph into that same misplaced caret, landing a
whole table INSIDE the to-do's own <li> and eating the list-exit Enter. Fixed
by only ever parking the caret there while the item is still genuinely
empty (`item.textContent` past the checkbox) -- once real text follows, the
caret is wherever typing actually left it, and nothing resets it out from
under that again.

A SECOND layer of the SAME regression, found on a follow-up pass: even with
the caret fixed, Chromium's own list-item split can keep the SAME <li>
object (identical reference) for whichever half the caret ends up in,
reassigning that object's own content in place, while a brand-new element --
attributes (the "note-task" class included) copied over, reading as an
ordinary clone -- picks up the OTHER half instead. continueTask's own
"whatever <li> wasn't in the list before the split" identity check can name
either half depending on which side got the fresh object, and named the
WRONG one often enough at normal (or even just non-instant synthetic) typing
speed that the caret's own item never got a checkbox at all -- not late,
never, until the next save re-rendered the whole note from markdown. Fixed
by dropping identity for the "does this item need a box" question entirely:
every <li> in the checklist missing its own checkbox gets one, unconditionally,
regardless of which side of a split it is. Identity is still used, but only
for the narrower "was THIS one just split off and cloned with an already-
checked box on it" question, which stays correctly scoped to items `before`
actually didn't contain -- a genuinely pre-existing finished item elsewhere
in the list is never a candidate for either pass, so it can never be
unticked by mistake.

Covered by `taskContinuation` / `taskContinuationSlash` (a checkbox is
present ~100ms after Enter plus typing into the next item, typed at
Playwright's own default speed -- no artificial delay at all, no save wait,
in both engines, both "[] " and slash "To-do list" starts) and `taskCascade`
(the full reported sequence, including a real ~2s autosave/collab pause
mid-sequence: exit the list, a code block, a paragraph, a table -- none of
it ever lands inside the to-do's own <li>).

A THIRD find from the same follow-up pass: typing a trailing space, then
"/link", and picking a note glued the link onto the word in front of it
("see" + link, no space) with a stray trailing &nbsp; left dangling AFTER
the link instead. Two independent bugs stacked here. First,
execCommand("delete") clearing "/link" back to the very end of a text node
whose remaining last character is a (necessarily &nbsp;) trailing space can
leave the caret ONE POSITION SHORT of where the deletion actually left it --
immediately BEFORE that space rather than after it -- a native quirk,
confirmed live, not anything the deleted Range itself asked for. Fixed in
clearSlashText by placing the caret explicitly at the position the delete is
SUPPOSED to leave it (info.node's own text, now trimmed back to exactly
info.start characters) rather than trusting a second read of the Selection.
Second, and only visible once the first was fixed: selectionchange -- the
event ed.caret's own rememberCaret() rides -- is dispatched asynchronously
and coalesced, not once per synchronous Range mutation, so it never got a
turn between clearSlashText's own fix-up and openLinkToPanel moving focus
into its search input in the SAME synchronous stack; ed.caret was still
whatever an earlier, unrelated selectionchange had last remembered, and
insertPickedLink built the link against THAT stale position, landing it at
the very start of the paragraph. Fixed by chooseBlock forcing an explicit
rememberCaret() right after clearSlashText, before any command can move
focus away. Checked against the plain Link card on a collapsed
trailing-space caret and @-mention autocomplete too -- neither goes through
clearSlashText's delete-to-end-of-line shape or a focus-elsewhere command in
the same synchronous stack, and neither reproduces either half of this.
Covered by `linkAfterTrailingSpace`.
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
_CHECK = _ROOT / "tools" / "webkit" / "check_structure_repair.mjs"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _run(engine: str, base: str) -> dict:
    result = subprocess.run(
        ["node", str(_CHECK), base, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _assert_report(report: dict, engine: str) -> None:
    # -- list built with "- ", then exited: never nested in a stray <p> ------
    html = report["listExit"]["html"]
    assert "<p><ul>" not in html, f"{engine}: list still nested in a <p>: {html}"
    assert html == "<p>Intro</p><ul><li>Bullet A</li><li>Bullet B</li></ul><p>After</p>", \
        f"{engine}: {html}"
    assert report["listExit"]["stored"] == "Intro\n\n- Bullet A\n- Bullet B\n\nAfter"

    # -- Quote chosen after a list+paragraph only wraps the ONE line typed
    #    afterward, never the list and everything before it -------------
    html = report["quoteAfterList"]["html"]
    assert html == (
        "<p>Intro</p><ul><li>Bullet A</li><li>Bullet B</li></ul>"
        "<p>After</p><blockquote><p>Quoted</p></blockquote>"
    ), f"{engine}: Quote swallowed more than its own line: {html}"
    assert report["quoteAfterList"]["stored"] == (
        "Intro\n\n- Bullet A\n- Bullet B\n\nAfter\n\n> Quoted"
    )

    # -- a table from the slash menu is never nested in a <p> either --------
    html = report["tableInsert"]["html"]
    assert "<p><table" not in html, f"{engine}: table nested in a <p>: {html}"
    assert html.startswith("<p>Line before table</p><table")

    # -- Divider: no id="null", and the line typed after it is a real <p> ---
    html = report["divider"]["html"]
    assert 'id="null"' not in html, f"{engine}: stray id=\"null\" on <hr>: {html}"
    assert html == "<p>Top</p><hr><p>Below divider</p>", f"{engine}: {html}"

    # -- the first line of a brand fresh note is a real <p>, not bare text --
    assert report["firstLine"]["html"] == "<p>First line</p>"

    # -- "```" + space builds a code block, same as the slash command -------
    assert "<pre" in report["backtickShortcut"]["html"]

    # -- Enter on two already-blank trailing lines exits the code block, and
    #    leaves no blank lines behind inside the fence ----------------------
    html = report["exitCodeBlock"]["html"]
    assert html.endswith("</pre><p>After code</p>"), f"{engine}: {html}"
    assert ">let a = 1;<" in html.replace("\n", ""), f"{engine}: code text corrupted: {html}"

    # -- ArrowDown on the last line of a trailing code block escapes it ------
    html = report["arrowDownOutOfCode"]["html"]
    assert html.endswith("</pre><p>After arrowdown</p>"), f"{engine}: {html}"

    # -- a slash query containing a space still filters and picks -----------
    state = report["slashWithSpace"]["menuState"]
    assert state["open"] and state["activeLabel"] == "Heading 1", f"{engine}: {state}"
    assert report["slashWithSpace"]["html"] == "<h2>Heading text</h2>"

    # -- deleting the second-to-last bullet never takes the last one ---------
    assert report["bulletBackspace"]["html"] == "<ul><li>one</li><li>two</li><li>four</li></ul>"
    assert report["bulletBackspace"]["stored"] == "- one\n- two\n- four"
    assert report["bulletSelection"]["html"] == "<ul><li>one</li><li>four</li></ul>"
    assert report["bulletSelection"]["stored"] == "- one\n- four"

    # -- a to-do's checkbox is there on the very next tick, before any save
    #    round trip could possibly have supplied it -- both start paths ------
    assert report["taskContinuation"]["html"] == (
        '<ul><li class="note-task"><input type="checkbox">Alpha task</li>'
        '<li class="note-task"><input type="checkbox">Beta task</li></ul>'
    ), f"{engine}: checkbox missing or caret reset garbled the text: {report['taskContinuation']['html']}"
    assert report["taskContinuationSlash"]["html"] == (
        '<ul><li class="note-task"><input type="checkbox">Task one</li>'
        '<li class="note-task"><input type="checkbox">Task two</li></ul>'
    ), f"{engine}: {report['taskContinuationSlash']['html']}"

    # -- the full reported cascade: exiting the list, a code block, a plain
    #    paragraph and a table all land at TOP LEVEL -- nothing ever trapped
    #    inside the to-do's own <li> the way a reset caret used to leave it --
    html = report["taskCascade"]["html"]
    assert html.startswith(
        '<ul><li class="note-task"><input type="checkbox">Alpha task</li>'
        '<li class="note-task"><input type="checkbox">Beta task</li></ul><pre'
    ), f"{engine}: list/code-block boundary wrong: {html}"
    assert "</li></ul><pre" in html and "<table" in html and "<table" not in html.split("</ul>")[0], \
        f"{engine}: something landed inside the to-do's own <li>: {html}"
    assert "<p>After code</p>" in html, f"{engine}: {html}"
    assert report["taskCascade"]["stored"] == (
        "- [ ] Alpha task\n- [ ] Beta task\n\n"
        "```\nconst x = 1;\nreturn x;\n```\n\n"
        "After code\n\n"
        "| Col1 | Col2 |  |\n| --- | --- | --- |\n|  |  |  |\n|  |  |  |"
    ), f"{engine}: {report['taskCascade']['stored']}"

    # -- "/link" right after a typed trailing space keeps the space BEFORE
    #    the link, not glued onto the word in front of it -----------------
    html = report["linkAfterTrailingSpace"]["html"]
    assert html.startswith('<p>Below divider see&nbsp;<a href="/notes?note='), \
        f"{engine}: space/link order wrong: {html}"
    assert html.endswith('">structure-repair link target</a></p>'), f"{engine}: {html}"
    assert report["linkAfterTrailingSpace"]["stored"].startswith(
        "Below divider see [structure-repair link target]("
    ), f"{engine}: {report['linkAfterTrailingSpace']['stored']}"


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_structure_repair_and_editor_fixes(live_app: str, engine: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    report = _run(engine, base)
    _assert_report(report, engine)
