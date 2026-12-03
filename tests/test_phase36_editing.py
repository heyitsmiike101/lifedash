"""What the keyboard does to a note, and what the two surfaces look like.

Same bind as test_phase33: a contenteditable's behaviour cannot be pressed
against from pytest. So each of these pins the thing that made the behaviour
WRONG -- the missing branch, the regex without its trailing space, the rule that
let a checkbox drift off its own line -- so an edit cannot quietly restore it.
The half that CAN be executed lives in test_phase35_roundtrip.py, which runs the
serializer under node.
"""

from __future__ import annotations

import re
from pathlib import Path

CSS = Path("app/static/app.css").read_text()
CSS_RULES = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
JS = Path("app/static/notes.js").read_text()

def _function(name: str) -> str:
    """The whole text of one function, by matching its braces.

    Was a fixed character count -- ``JS[start:start + 700]`` -- which is a
    window that silently slides off the end of the thing being asserted about
    the moment the function grows. A guard added at the top of pasteText was
    enough to push what the test was looking for out of view, and the test then
    failed for a reason that had nothing to do with the behaviour it names.
    """
    start = JS.index(name)
    depth, i, started = 0, start, False
    while i < len(JS):
        if JS[i] == "{":
            depth += 1
            started = True
        elif JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return JS[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


SERIALIZER = Path("app/static/notes_serialize.js").read_text()
# The serializer's header comment NAMES the browser APIs it is forbidden to
# use, so the check below has to read the code rather than the prose about it.
SERIALIZER_CODE = re.sub(r"/\*.*?\*/|//[^\n]*", "", SERIALIZER, flags=re.S)


# ------------------------------------------------------------------ to-dos


def test_backspace_at_the_start_of_a_task_takes_the_checkbox() -> None:
    """One press demotes the item; the next merges it. Nothing was handled."""
    assert "deleteContentBackward" in JS
    # Slice A1 (Notion-style block keys): the ladder is backspaceKey now, and
    # a to-do's first rung is still "take the checkbox".
    body = _function("function backspaceKey")
    assert "box.remove()" in body
    assert "dropTaskClass(block)" in body


def test_every_delete_repairs_the_task_it_touched() -> None:
    """A task whose box was deleted used to keep the class and save as a bullet."""
    # Slice A1: normalizeTasks was folded into the structure normalizer
    # (repairTasks), which runs from ed.changed() after every edit, deletes
    # included.
    assert "function repairTasks" in JS
    body = _function("function repairTasks")
    assert "dropTaskClass(li)" in body
    assert "insertBefore(box, li.firstChild)" in body
    assert 'classList.remove("note-task")' in _function("function dropTaskClass")
    assert "taskOffender(root)" in _function("function needsStructureRepair")


def test_an_empty_task_ends_its_list_without_the_browsers_help() -> None:
    """WebKit never sees an item that still holds its checkbox <input> as
    empty, so the default Enter appended to-dos forever: on a phone a
    checklist could not be ended. The exit is owned -- the default is
    cancelled and the editor outdents or ends the list itself.
    """
    # Slice A1: owned by enterInItem now, for bullets and numbers as well.
    body = _function("function enterInItem")
    assert "outdentLi(li)" in body                    # nested: one step out
    assert "liToParagraph(li)" in body                # top level: the list ends here
    assert 'createElement("p")' in _function("function liToParagraph")
    # The whole Enter is owned, and the browser's default is cancelled.
    wired = JS[JS.index('e.inputType === "insertParagraph"') :]
    assert wired.index("splitAtCaret(ed)") < wired.index("if (enterHandled) e.preventDefault();")


def test_the_slash_menu_applies_from_beforeinput_not_keydown() -> None:
    """keydown is dead on a phone (key:"Unidentified"), so a menu whose Enter
    lived there showed up, refused to apply, and left the "/h1" behind as
    text while the line split under it."""
    wired = JS[JS.index('e.inputType === "insertParagraph"') :]
    assert wired.index('querySelector(".note-slash")') < wired.index("chooseBlock")
    assert re.search(r"if \(active\) chooseBlock\(ed, active\.dataset\.block\)", wired)


def test_choosing_a_block_deletes_the_query_and_nothing_else() -> None:
    """It used to clear the caret's whole BLOCK -- and with the caret at the
    top level of the composer the nearest block is the editor itself, so a
    photo sitting above the "/" was deleted along with the query."""
    body = JS[JS.index("function clearSlashText") : JS.index("function chooseBlock")]
    # info.start, not 0, since round 9: mid-line the "/" no longer sits at
    # the text node's beginning, and deleting from 0 would eat the words
    # before it -- the range covers exactly the slash and its query.
    assert "setStart(info.node, info.start)" in body
    assert "setEnd(info.node, info.end)" in body
    chooser = _function("function chooseBlock")
    assert "clearBlockText" not in chooser


def test_a_slash_triggers_mid_line_after_whitespace_only() -> None:
    """Re-pinned for round 9: the owner asked for slash commands mid-line, so
    "start of the line" grew into "start of the line OR right after a
    space". The guard that mattered survives in its new shape: a "/" whose
    preceding character is a non-space (a digit in "3/4", a URL's own
    slashes) stays literal text and never opens the menu."""
    body = JS[JS.index("function slashInfo") : JS.index("function slashUpdate")]
    assert r"/\/(\S*)$/" in body                      # anchored at the caret
    assert r"/\s/.test(text.charAt(slashAt - 1))" in body  # space-before rule
    assert 'block.tagName === "PRE"' in body        # literal inside code


def test_a_continued_task_is_never_born_ticked() -> None:
    """Chrome clones the checked box into the new item; a new to-do isn't done."""
    # Slice A1: the new item is BUILT (splitBlock), never cloned from the old
    # one, so it carries a fresh unchecked box.
    made = _function("function splitBlock")
    assert 'document.createElement("input")' in made
    assert "checked" not in made


# ---------------------------------------------------------------- the keys


def test_enter_inside_a_code_block_is_a_newline() -> None:
    assert 'exec("insertLineBreak")' in JS
    assert 'closestIn(ed.el, "pre")' in JS


def test_underline_is_refused_rather_than_dropped_later() -> None:
    """Markdown has no underline; a <u> would vanish at save time instead."""
    assert 'key === "u"' in JS


def test_three_dashes_need_a_space_before_they_become_a_divider() -> None:
    """It used to fire on the third dash, mid-sentence, under the caret."""
    assert re.search(r"re:\s*/\^---\\s\$/", JS)
    assert not re.search(r"re:\s*/\^---\$/", JS)


def test_a_divider_is_hoisted_out_of_the_block_it_landed_in() -> None:
    """execCommand parks the <hr> inside the paragraph, where markdown can't go."""
    assert "function insertDivider" in JS
    assert "divider: insertDivider" in JS


def test_pasted_text_keeps_its_lines() -> None:
    """A pasted list used to arrive as one run-on paragraph."""
    body = _function("function pasteText")
    assert 'split("\\n")' in body
    assert 'exec("insertParagraph")' in body


def test_backspace_steps_down_the_whole_ladder() -> None:
    """Checkbox, bullet, paragraph, text -- one press per rung.

    The middle rung was missing: backspace at the start of a demoted bullet let
    the browser merge it into the line above, which put the caret back inside
    the checklist, where the next Enter grew a checkbox again. Deleting a to-do
    took three tries and then undid itself.
    """
    body = _function("function backspaceKey")
    assert "box.remove()" in body                      # rung 1: the checkbox
    assert "outdentLi(block)" in body                  # a nested item steps out
    assert "liToParagraph(block)" in body              # rung 2: the paragraph


def test_the_link_button_asks_in_the_page_not_a_popup() -> None:
    """window.prompt blocks the tab, matches nothing in the app, and shoves the
    page around on a phone."""
    # A CALL, not the comment explaining why there isn't one.
    js_code = re.sub(r"/\*.*?\*/|//[^\n]*", "", JS, flags=re.S)
    assert "window.prompt" not in js_code
    assert "link-entry" in JS


def test_the_code_button_makes_a_block() -> None:
    """It made INLINE code, which is not what anyone reaching for a code button
    on a toolbar means -- "the button doesn't work" was the accurate review."""
    fields = Path("app/templates/partials/note_fields.html").read_text()
    assert 'data-md="codeblock"' in fields
    assert 'data-md="code"' in fields, "inline code should still have a button"


def test_a_code_block_carries_its_own_language_picker() -> None:
    assert "function decorateCodeBlocks" in JS
    assert "data-editor-chrome" in JS
    assert "CODE_LANGS" in JS
    # And the picker is styled, pinned to the corner of the block.
    assert ".code-lang-pick" in CSS_RULES


def test_select_all_in_a_code_block_scopes_to_the_block() -> None:
    """Ctrl+A from inside a snippet means "this snippet", the way every code
    editor scopes it; the second press widens to the whole note."""
    assert "function selectCodeBlock" in JS
    assert 'key === "a" && selectCodeBlock(ed)' in JS


def test_the_nav_icons_are_not_emoji() -> None:
    """An emoji is drawn by the OS -- full colour, its own size per device,
    never matching the rail it sits in. The icons are SVG masks over
    currentColor now, so they take the row's own text colour."""
    for emoji in ("🏠", "🌀", "⚙", "📘", "📰", "📣", "📝", "📁", "🛰"):
        assert emoji not in CSS, f"{emoji} is still in the stylesheet"
    assert CSS.count("data:image/svg+xml") >= 9


def test_the_colour_border_is_one_and_a_half_pixels() -> None:
    """Two read as heavy; one at this mix is the invisible hairline that
    started all this."""
    assert re.search(r'note-color-[^{]*\{[^}]*border:\s*1\.5px', CSS_RULES) or \
           "border: 1.5px solid color-mix" in CSS_RULES


# ------------------------------------------------------------- the leftovers


def test_document_listeners_remove_themselves() -> None:
    """The wall is replaced on every write; these used to pile up per save."""
    assert JS.count("removeEventListener") >= 2
    assert "function closeMenuOutside" in JS
    assert "function onEscape" in JS


def test_the_serializer_never_reaches_for_a_browser() -> None:
    """It runs under a DOM shim in the round-trip test. These would break it."""
    for forbidden in ("document.", "execCommand", "cloneNode", "querySelector"):
        assert forbidden not in SERIALIZER_CODE, f"{forbidden} would not survive node"


def test_the_editor_reads_the_serializer_from_its_own_file() -> None:
    assert "window.lifedashSerialize.serialize" in JS
    assert "function serializeInline" not in JS, "the serializer moved out; this is a copy"


# ------------------------------------------------------------- saving at all


def _new_note(client, **fields) -> int:
    """Through /ui/notes, the route the (now-removed, see phase 85) composer
    used to post to -- the API refuses a note with no body, and a
    title-only note is exactly one of the cases being tested here."""
    form = {"body": "starting body", "title": "", "tags": ""}
    form.update(fields)
    client.post("/ui/notes", data=form, headers={"HX-Request": "true"})
    return max(note["id"] for note in client.get("/api/v1/notes").json())


def test_a_tag_saves_without_touching_the_body(client) -> None:
    """Reported straight from the wall: tags didn't stick unless you also typed.

    The autosave gate tested the body alone, so a post carrying only a new tag
    was dropped on the floor with a 200 and no sign anything had been lost.
    """
    note_id = _new_note(client)
    client.post(
        f"/ui/notes/{note_id}/edit",
        data={"body": "starting body", "title": "", "tags": "groceries"},
        headers={"HX-Request": "true"},
    )
    note = [n for n in client.get("/api/v1/notes").json() if n["id"] == note_id][0]
    assert "groceries" in note["tags"]


def test_a_title_only_note_can_be_retitled(client) -> None:
    note_id = _new_note(client, body="", title="first title")
    client.post(
        f"/ui/notes/{note_id}/edit",
        data={"body": "", "title": "second title", "tags": ""},
        headers={"HX-Request": "true"},
    )
    note = [n for n in client.get("/api/v1/notes").json() if n["id"] == note_id][0]
    assert note["title"] == "second title"


def test_a_body_can_be_cleared_on_purpose(client) -> None:
    note_id = _new_note(client, title="keeps its title")
    client.post(
        f"/ui/notes/{note_id}/edit",
        data={"body": "", "title": "keeps its title", "tags": ""},
        headers={"HX-Request": "true"},
    )
    note = [n for n in client.get("/api/v1/notes").json() if n["id"] == note_id][0]
    assert note["body"] == ""


def test_a_post_with_nothing_in_it_still_changes_nothing(client) -> None:
    """The backstop the gate exists for: a serializer bug must not empty a note."""
    note_id = _new_note(client, body="valuable text")
    client.post(
        f"/ui/notes/{note_id}/edit",
        data={"body": "", "title": "", "tags": ""},
        headers={"HX-Request": "true"},
    )
    note = [n for n in client.get("/api/v1/notes").json() if n["id"] == note_id][0]
    assert note["body"] == "valuable text"


def test_closing_a_note_keeps_the_wall_filtered() -> None:
    """Autosave posted empty filters, so closing a note left the #tag view."""
    assert "function addWallFilters" in JS
    assert 'body: new URLSearchParams({ tag: "", q: "" })' not in JS
    assert JS.count("addWallFilters(") >= 3


# ------------------------------------------------------- the wall's own asks
#
# The five things the owner filed on the feedback note that were features
# rather than breakage.


def test_the_editor_never_offers_tag_suggestion_chips(client) -> None:
    """"Show all available tags greyed out on the new notes section. Do not add
    it to existing note editor." was true while there were two editing
    surfaces to tell apart -- the composer (suggest=true) and the modal
    (no suggestions). Phase 85 removed the composer: every note, new or
    existing, now opens the same modal, with no special-cased "new note"
    treatment left anywhere (per the owner's own framing of instant-create).
    So the greyed-suggestions half of this feature has nowhere left to live;
    what survives is only the other half, which this checks directly."""
    client.post(
        "/ui/notes",
        data={"body": "tagged #alpha", "title": "", "tags": ""},
        headers={"HX-Request": "true"},
    )
    note_id = max(n["id"] for n in client.get("/api/v1/notes").json())

    modal = client.post(f"/ui/notes/{note_id}/editing", headers={"HX-Request": "true"}).text
    assert "data-tag-suggestion" not in modal


def test_the_attach_button_is_not_an_emoji() -> None:
    fields = Path("app/templates/partials/note_fields.html").read_text()
    assert "&#128206;" not in fields, "the paperclip emoji is back"
    assert 'data-md="attach"' in fields and "note-toolbar-icon" in fields


def test_a_fence_carries_its_language_into_the_markup() -> None:
    """Stored, round-tripped, and now actually shown and coloured."""
    from app.services.markdown import render

    html = render("```python\nprint(1)\n```")
    assert 'class="lang-python"' in html and 'data-lang="python"' in html


def test_the_highlighter_cannot_emit_markup() -> None:
    """It runs over note bodies an agent can write, so this is load-bearing."""
    hl = Path("app/static/highlight.js").read_text()
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", hl, flags=re.S)
    assert "innerHTML" not in code
    assert "createTextNode" in code and "textContent" in code


def test_a_palette_with_no_yellow_in_it() -> None:
    from app.services import notes as notes_svc

    assert len(notes_svc.NOTE_COLORS) == 8
    assert "yellow" not in notes_svc.NOTE_COLORS, "yellow is what pinned means"


def test_no_colour_is_its_own_choice(client) -> None:
    """Clearing used to mean clicking the selected swatch again -- a way back
    that nothing on screen mentioned."""
    client.post("/ui/notes", data={"body": "pick me", "title": "", "tags": ""},
                headers={"HX-Request": "true"})
    note_id = max(n["id"] for n in client.get("/api/v1/notes").json())
    modal = client.post(f"/ui/notes/{note_id}/editing", headers={"HX-Request": "true"}).text
    assert 'data-note-color=""' in modal, "no explicit 'no colour' swatch"
    assert modal.count("data-note-color=") == 9, "one per colour, plus none"


def test_the_open_note_shows_its_own_colour(client) -> None:
    """And repaints on the click rather than on the way out."""
    client.post("/ui/notes", data={"body": "colour me", "title": "", "tags": ""},
                headers={"HX-Request": "true"})
    note_id = max(n["id"] for n in client.get("/api/v1/notes").json())
    client.post(f"/ui/notes/{note_id}/color", data={"color": "teal"},
                headers={"HX-Request": "true"})
    modal = client.post(f"/ui/notes/{note_id}/editing", headers={"HX-Request": "true"}).text
    assert "note-modal-panel note-color-teal" in modal
    # The instant repaint is JS; the picker must not be htmx, which would swap
    # the wall behind the note and leave the panel as it was.
    assert "function wireColorPicker" in JS
    assert 'hx-post="/ui/notes/{{ note.id }}/color"' not in Path(
        "app/templates/partials/note_editor_modal.html").read_text()


def test_a_colour_can_be_set_and_cleared(client) -> None:
    client.post(
        "/ui/notes",
        data={"body": "colour me", "title": "", "tags": ""},
        headers={"HX-Request": "true"},
    )
    note_id = max(n["id"] for n in client.get("/api/v1/notes").json())

    def colour_of() -> str | None:
        return [n for n in client.get("/api/v1/notes").json() if n["id"] == note_id][0]["color"]

    client.post(f"/ui/notes/{note_id}/color", data={"color": "blue"},
                headers={"HX-Request": "true"})
    assert colour_of() == "blue"
    # Clicking the selected swatch again posts an empty colour.
    client.post(f"/ui/notes/{note_id}/color", data={"color": ""},
                headers={"HX-Request": "true"})
    assert colour_of() is None
    # A colour nobody offers is stored as none rather than raising at an agent.
    client.post(f"/ui/notes/{note_id}/color", data={"color": "chartreuse"},
                headers={"HX-Request": "true"})
    assert colour_of() is None


def test_a_pinned_note_keeps_the_pinned_ring(client) -> None:
    """One class or the other, never both -- see note_tile.html."""
    tile = Path("app/templates/partials/note_tile.html").read_text()
    assert "is-pinned" in tile and "elif note.color" in tile


def test_a_closed_note_keeps_its_three_controls_together(client) -> None:
    """Delete spent a version in the tile footer and came back up.

    On the note you have OPEN the footer is the right home for it -- the modal
    has its own. On a wall of closed tiles pin, edit and delete are one group,
    and splitting them sent your eye to two corners of the same note.
    """
    tile = Path("app/templates/partials/note_tile.html").read_text()
    actions, foot = tile.split("note-tile-foot")
    assert "/delete" in actions, "delete left the tile's action row again"
    assert "/delete" not in foot
    # The modal's own Delete is a different control and stays where it is.
    modal = Path("app/templates/partials/note_editor_modal.html").read_text()
    assert "data-note-modal-delete" in modal


# -------------------------------------------------------------- the geometry


def _rule(selector: str) -> str:
    """The body of the first rule whose selector list contains `selector`."""
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS_RULES):
        if selector in match.group(1):
            return match.group(2)
    raise AssertionError(f"no rule for {selector}")


def test_a_note_looks_the_same_on_the_tile_and_in_the_editor() -> None:
    """Lists used to shift when a note was opened: 20px vs 22px, -18 vs -20.

    Both surfaces are driven from one rule now, in em, so the geometry scales
    with each surface's own font size instead of being guessed twice in px.
    """
    shared = _rule(".note-tile-body ul")
    assert "em" in shared
    # The old divergence, in the form it took: two px paddings for one thing.
    assert not re.search(r"\.note-rich\s+ul[^{]*\{[^}]*padding-left:\s*22px", CSS_RULES)


def test_a_checkbox_sits_on_the_first_line_of_its_own_text() -> None:
    """The checkbox is absolutely positioned into the list gutter, nudged down
    by half the difference between the line box and its own height so that it
    centres on the FIRST line however many lines the text runs to.

    Absolute, not flex, and not only for looks: WebKit decides what Enter
    splits by consulting LAYOUT, and inside a flex <li> iOS Safari split the
    text <span> instead of the item -- the new line rendered beside the old
    one ("just does a tab or column") and no new to-do was ever made. Nothing
    the caret can live in may be a flex or grid container.
    """
    task = _rule("li.note-task")
    assert "flex" not in task
    assert "position: relative" in task
    box = _rule("li.note-task > input")
    assert "position: absolute" in box
    assert "top: calc((1.55em - 0.95em) / 2)" in box


def test_the_dead_mobile_grid_rule_is_gone() -> None:
    """.note-grid is a CSS columns element; grid-template-columns did nothing."""
    assert not re.search(r"\.note-grid\s*\{[^}]*grid-template-columns", CSS_RULES)
    # And it is still the multi-column element the removed rule misread.
    assert re.search(r"\.note-grid\s*\{[^}]*columns:", CSS_RULES)


def test_an_inline_tag_looks_like_something_you_can_click() -> None:
    tag = _rule(".note-inline-tag")
    assert "background" in tag and "border-radius" in tag


def test_the_masonry_constants_match_the_stylesheet() -> None:
    """Both files carry a "must match" comment and nothing checked it."""
    gap = int(re.search(r"GAP\s*=\s*(\d+)", JS).group(1))
    min_col = int(re.search(r"MIN_COL\s*=\s*(\d+)", JS).group(1))
    max_cols = int(re.search(r"MAX_COLS\s*=\s*(\d+)", JS).group(1))
    columns = re.search(r"\.note-grid\s*\{[^}]*columns:\s*(\d+)\s+(\d+)px", CSS_RULES)
    column_gap = re.search(r"\.note-grid\s*\{[^}]*column-gap:\s*(\d+)px", CSS_RULES)
    assert int(columns.group(1)) == max_cols
    assert int(columns.group(2)) == min_col
    assert int(column_gap.group(1)) == gap
