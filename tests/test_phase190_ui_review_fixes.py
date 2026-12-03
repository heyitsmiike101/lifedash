"""Phase 190: three verified UI review findings, fixed statically.

1. The Gantt toolbar (projects.js::wireToolbar) is called from wire() on
   EVERY body-level htmx:afterSettle, not just a #projects-body swap --
   notes.js opening an unrelated note fires the same event. Before this
   slice, wireToolbar re-added a click listener to every `.gantt-mode-btn`
   and a submit listener to `#gantt-dep-form` with no guard, so after N
   unrelated swaps one real click posted N times. It's now guarded with a
   one-time `dataset.ganttWired` marker per element, the same pattern
   lists.js already uses for its own re-wired controls (dataset.listWired).
   initChart, the only other function wire() calls, was checked too: it
   tears the whole `#gantt-chart` container down with `innerHTML = ""` and
   rebuilds it from a fresh fetch every time, so it has nothing to
   duplicate -- the old chart's own listeners go with the DOM they were
   attached to. It IS wasteful (a full re-fetch+redraw on an unrelated
   settle elsewhere on the page), but that isn't the bug this phase covers.

2. Three notes.js overlays that sit on top of the note modal -- the history
   viewer (buildHistoryOverlay), the templates library
   (buildTemplatesLibrary), and the image lightbox (openLightbox) -- did not
   move focus in on open, trap Tab, or restore focus on close. app.js
   already has a generic mechanism for exactly this: any element carrying
   `[data-focus-trap]` gets picked up by a body-wide MutationObserver
   (app.js ~590-726), which focuses its first control, traps Tab inside the
   most-recently-added trapped container ("topmost wins"), and returns focus
   to whatever had it when the container appeared, the moment the container
   leaves the DOM. All three overlays now set `data-focus-trap`,
   `role="dialog"`, `aria-modal="true"` and an accessible name (
   aria-labelledby a heading, or a plain aria-label for the lightbox, which
   has none) when they build their backdrop, and are appended to
   document.body AFTER the note modal's own trapped backdrop -- which is
   what makes the overlay win the "topmost" race while it's open, and lets
   the modal's own trap resume the moment the overlay's node is removed.

3. The Files rename/delete/new-folder prompt (files.js, swapped into
   #files-modal from files_prompt.html) gets the same treatment, but from
   JS rather than the template: files.js is the only file this slice owns,
   and [data-focus-trap] works identically wherever the attribute comes
   from. Because app.js's own auto-focus depends on reading
   document.activeElement at the moment the trap is first noticed, the
   input is no longer focused synchronously in the htmx:afterSwap handler
   (that would make app.js remember the INPUT as the opener to return focus
   to, instead of whatever button actually opened the dialog) -- selecting
   its text is deferred to a microtask queued after app.js's own
   MutationObserver callback has already focused it.

4. fileview.js's `.file-viewer-backdrop` (shared by notes.js's attachment
   chips and files.js's NAS rows -- see that file's own header comment) had
   the same missing-focus-management gap as the three notes.js overlays
   above, and gets the identical fix: `data-focus-trap`, `role="dialog"`,
   `aria-modal="true"` and `aria-labelledby` (pointing at the existing
   `.file-viewer-name` span, given an id) set on the backdrop before it's
   appended to document.body. closeFileViewer() already removes the node
   outright (`viewer.backdrop.remove()`) on every close path (the close
   button, Escape in view mode, and a backdrop click), so app.js's
   MutationObserver sees the trap leave the DOM and restores focus the same
   way it does for the other overlays.

5. projects.js's Gantt `wire()` called `initChart(view)` on every body-level
   `htmx:afterSettle`, including ones with nothing to do with the Gantt view
   (opening a note, any other unrelated swap) -- initChart tears down
   `#gantt-chart` and rebuilds it from a fresh `gantt.json` fetch every
   time, so an unrelated settle re-fetched and redrew the whole chart for no
   reason. Fixed by marking the drawn `#gantt-chart` element with
   `dataset.ganttDrawn` once its chart is built, and skipping the redraw in
   initChart when that flag is already set AND no explicit mode override
   was passed. A swap that actually replaces the Gantt DOM (the dependency
   form's `#projects-body` swap, or refreshBoard() after a failed drag)
   brings a brand-new `#gantt-chart` with no flag, so those redraws still
   happen; the mode buttons call `initChart(view, mode)` directly with an
   override, which always redraws the existing element.

This module is deliberately static (source-regex assertions, no browser):
tools/webkit has no dedicated check for these three overlays or the Gantt
toolbar yet, so there is nothing to drive live WebKit against beyond what
the rest of the suite already runs.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_PROJECTS_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_FILES_JS = (_ROOT / "app" / "static" / "files.js").read_text(encoding="utf-8")
_FILEVIEW_JS = (_ROOT / "app" / "static" / "fileview.js").read_text(encoding="utf-8")


# ================================================== 1: gantt toolbar guard


def test_gantt_mode_buttons_are_wired_at_most_once():
    """wireToolbar's forEach over .gantt-mode-btn must check-and-set a
    dataset marker before calling addEventListener, or a re-run of wire()
    on an unrelated htmx:afterSettle re-adds the click handler."""
    m = re.search(
        r'querySelectorAll\("\.gantt-mode-btn"\)\.forEach\(function \(btn\) \{(.*?)\n    \}\);',
        _PROJECTS_JS, re.S,
    )
    assert m, "couldn't find the .gantt-mode-btn wiring block in projects.js"
    body = m.group(1)
    assert re.search(r"if\s*\(\s*btn\.dataset\.\w+\s*\)\s*return;", body), (
        "gantt-mode-btn wiring has no guard against being re-added on a "
        "later htmx:afterSettle"
    )
    assert re.search(r"btn\.dataset\.\w+\s*=\s*[\"']1[\"'];", body), (
        "gantt-mode-btn wiring never sets the marker it (should) guard on"
    )
    assert body.index(re.search(r"if\s*\(\s*btn\.dataset\.\w+\s*\)\s*return;", body).group(0)) < body.index(
        "addEventListener"
    ), "the guard must run before addEventListener, not after"


def test_gantt_dep_form_is_wired_at_most_once():
    """Same bug, same fix, for the single #gantt-dep-form submit listener."""
    m = re.search(r'var depForm = document\.getElementById\("gantt-dep-form"\);\s*\n\s*if \((.*?)\)\s*\{', _PROJECTS_JS)
    assert m, "couldn't find the #gantt-dep-form guard clause in projects.js"
    assert re.search(r"depForm\.dataset\.\w+", m.group(1)), (
        "depForm's own `if` no longer checks a dataset marker before wiring it"
    )
    # And the marker actually gets set inside that block, before the
    # listener goes on -- not just checked and forgotten.
    after = _PROJECTS_JS[m.end():]
    set_marker = re.search(r"depForm\.dataset\.\w+\s*=\s*[\"']1[\"'];", after[:200])
    listener = after.index("addEventListener")
    assert set_marker and set_marker.start() < listener, (
        "depForm's wired-marker must be set before its submit listener is added"
    )


def test_gantt_mode_buttons_and_dep_form_use_the_same_marker_name():
    """Not load-bearing on its own, but a second marker name for the same
    kind of guard in the same function would just be confusing -- pin them
    to match."""
    btn_marker = re.search(r"btn\.dataset\.(\w+)\s*=", _PROJECTS_JS)
    form_marker = re.search(r"depForm\.dataset\.(\w+)\s*=", _PROJECTS_JS)
    assert btn_marker and form_marker
    assert btn_marker.group(1) == form_marker.group(1)


# ============================================ 2: notes.js overlay focus traps


def _backdrop_block(var_name: str, class_name: str) -> str:
    m = re.search(
        rf'var backdrop = document\.createElement\("div"\);\s*\n'
        rf'\s*backdrop\.className = "{re.escape(class_name)}";'
        rf"(.*?)"
        rf'document\.body\.appendChild\(backdrop\);\s*\n\s*{var_name} = backdrop;',
        _NOTES_JS, re.S,
    )
    assert m, f"couldn't find the {class_name} backdrop build in notes.js"
    return m.group(1)


def test_history_overlay_opts_into_the_generic_focus_trap():
    block = _backdrop_block("historyViewer", "note-history-backdrop")
    assert 'backdrop.setAttribute("data-focus-trap"' in block
    assert 'backdrop.setAttribute("role", "dialog")' in block
    assert 'backdrop.setAttribute("aria-modal", "true")' in block
    assert "aria-labelledby" in block or "aria-label" in block


def test_templates_library_opts_into_the_generic_focus_trap():
    block = _backdrop_block("templatesLibrary", "note-library-backdrop")
    assert 'backdrop.setAttribute("data-focus-trap"' in block
    assert 'backdrop.setAttribute("role", "dialog")' in block
    assert 'backdrop.setAttribute("aria-modal", "true")' in block
    assert "aria-labelledby" in block or "aria-label" in block


def test_lightbox_opts_into_the_generic_focus_trap():
    block = _backdrop_block("lightbox", "lightbox-backdrop")
    assert 'backdrop.setAttribute("data-focus-trap"' in block
    assert 'backdrop.setAttribute("role", "dialog")' in block
    assert 'backdrop.setAttribute("aria-modal", "true")' in block
    # No heading in this one's markup -- it must carry its own name.
    assert 'backdrop.setAttribute("aria-label"' in block


def test_all_three_overlay_backdrops_get_an_id_free_of_collision():
    """The two overlays that DO point aria-labelledby at a heading (history,
    templates) must use two different ids -- both can in principle be
    triggered from the same open note, so one id used twice would make the
    second overlay's aria-labelledby resolve to the wrong (or a removed)
    element once both have opened at least once."""
    ids = re.findall(r'id="(note-\w+-title)"', _NOTES_JS)
    assert len(ids) == len(set(ids)) >= 2


# =============================================== 3: files.js rename prompt


def test_files_prompt_opts_into_the_generic_focus_trap_from_js():
    """files_prompt.html is out of this slice's scope, so the attribute has
    to be set here instead -- app.js's [data-focus-trap] mechanism reacts to
    the attribute being present in the DOM regardless of which side put it
    there."""
    m = re.search(
        r"Focus the input as soon as the dialog lands.*?\n  \}\);",
        _FILES_JS, re.S,
    )
    assert m, "couldn't find the #files-modal rename-prompt htmx:afterSwap handler in files.js"
    body = m.group(0)
    assert 'setAttribute("data-focus-trap"' in body
    assert 'setAttribute("role", "dialog")' in body
    assert 'setAttribute("aria-modal", "true")' in body
    assert "aria-labelledby" in body


def test_files_prompt_input_is_not_focused_ahead_of_the_generic_trap():
    """Regression guard for the ordering bug this fix could easily
    reintroduce: focusing the rename input synchronously, in the same
    htmx:afterSwap handler that sets data-focus-trap, would make app.js's
    own MutationObserver read the input itself as the dialog's "opener" (the
    element focus returns to on close) instead of whatever button actually
    opened it -- see app.js's rememberOpener(). The old
    `input.focus(); input.select();` pair must be gone from that handler;
    any remaining focus-management for the input must be deferred (a
    microtask/promise/rAF), not run inline."""
    m = re.search(
        r"Focus the input as soon as the dialog lands.*?\n  \}\);",
        _FILES_JS, re.S,
    )
    assert m
    body = m.group(0)
    assert "input.focus(); input.select();" not in body
    assert "Promise.resolve()" in body or "requestAnimationFrame" in body or "setTimeout" in body


# ========================================= 4: fileview.js focus trap


def test_file_viewer_backdrop_opts_into_the_generic_focus_trap():
    m = re.search(
        r'var backdrop = document\.createElement\("div"\);\s*\n'
        r'\s*backdrop\.className = "file-viewer-backdrop";'
        r"(.*?)"
        r'document\.body\.appendChild\(backdrop\);',
        _FILEVIEW_JS, re.S,
    )
    assert m, "couldn't find the .file-viewer-backdrop build in fileview.js"
    block = m.group(1)
    assert 'backdrop.setAttribute("data-focus-trap"' in block
    assert 'backdrop.setAttribute("role", "dialog")' in block
    assert 'backdrop.setAttribute("aria-modal", "true")' in block
    assert "aria-labelledby" in block or "aria-label" in block


def test_file_viewer_close_paths_remove_the_backdrop_node():
    """app.js's focus-trap restore only fires when the trapped container
    actually leaves the DOM -- confirm closeFileViewer() still removes it
    (rather than e.g. hiding it), and that both Escape and a backdrop click
    route through closeFileViewer instead of re-implementing the teardown."""
    assert re.search(r"viewer\.backdrop\.remove\(\)", _FILEVIEW_JS), (
        "closeFileViewer() no longer removes the backdrop node -- focus "
        "restore in app.js depends on the trapped element leaving the DOM"
    )
    assert "wireBackdropClose(backdrop, closeFileViewer)" in _FILEVIEW_JS
    assert "else closeFileViewer();" in _FILEVIEW_JS  # Escape in view mode


# ==================================== 5: gantt redraw-on-unrelated-swap guard


def test_gantt_init_chart_skips_redraw_on_an_already_drawn_container():
    m = re.search(
        r"function initChart\(view, modeOverride\) \{(.*?)\n    var root",
        _PROJECTS_JS, re.S,
    )
    assert m, "couldn't find initChart's guard clause in projects.js"
    guard = m.group(1)
    assert re.search(r"if\s*\(\s*!modeOverride\s*&&\s*container\.dataset\.\w+\s*\)\s*return;", guard), (
        "initChart must skip redrawing an already-drawn #gantt-chart unless "
        "an explicit mode override was passed"
    )


def test_gantt_init_chart_sets_the_drawn_marker_after_fetching():
    marker = re.search(r"container\.dataset\.(\w+)\s*=\s*[\"']1[\"'];", _PROJECTS_JS)
    assert marker, "initChart never sets the dataset marker its own guard checks"
    guard = re.search(r"if\s*\(\s*!modeOverride\s*&&\s*container\.dataset\.(\w+)\s*\)\s*return;", _PROJECTS_JS)
    assert guard, "couldn't find the redraw guard to cross-check the marker name"
    assert marker.group(1) == guard.group(1), (
        "the marker initChart sets and the one its guard checks must be the same dataset key"
    )
    # Set inside the fetch's success handler, not before the fetch -- a
    # failed fetch must not permanently poison the container as "drawn".
    fetch_idx = _PROJECTS_JS.index("fetch(container.dataset.jsonUrl)")
    assert marker.start() > fetch_idx


def test_gantt_mode_buttons_still_force_a_redraw():
    """The mode buttons call initChart with an explicit override -- that
    must keep bypassing the drawn-marker guard, or switching Day/Week/Month
    view on an already-drawn chart would silently do nothing."""
    assert re.search(r"initChart\(view,\s*mode\)", _PROJECTS_JS)
