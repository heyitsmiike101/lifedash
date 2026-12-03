"""Regression tests for round 2 of the polish pass (worktree ui-polish-2,
2026-09-28), covering five verified findings from a live Chrome review at
desktop (1366px) and phone (~400px). This module owns only app.css -- a
parallel agent's template/JS changes for the same review are covered by its
own test modules.

1. [P2] The note modal's editable body ran the full 1257px-wide panel at
   14px type -- ~180 characters per line. The prose block types inside
   `.note-modal-body` (p, headings, lists, blockquote) are now capped at
   `max-width: 75ch`. Reversed 2026-10-15 (the owner: text should run the whole
   box); the panel is now also most of the window tall on desktop.
2. [P2] Editor toolbar buttons were 28x26px at desktop and stayed there on
   phone (only the indent/outdent pair and the modal's own Close button had
   ever been given a bigger target). Desktop buttons are now 32x32 with a
   4px gap; every toolbar button -- letterform, icon, mobile indent/outdent,
   and the modal's Close -- is 44x44 under the 640px phone breakpoint.
3. [P2] Settings -> Global -> Trash's "Keep deleted things for" field was a
   full-width text box with "days" wrapping onto its own line below, because
   `.settings-form label`'s base rule is `flex-direction: column`, which
   stacks the input AND the trailing "days" text node each onto their own
   row regardless of width. A `:has()` rule scoped to the one label wrapping
   `archive_days` switches it to a row and gives the input a `10ch` width.
4. [P2] Settings -> Global -> Menu rows' custom-name input had `min-width: 0`
   inside a row whose container (`.menu-order`) is capped at `max-width:
   420px` on every viewport, not just a phone -- so the placeholder clipped
   on desktop too. The input now floors at `140px` and the row's wrap +
   two-line layout (previously gated behind `max-width: 619px`, as if only a
   phone viewport were ever this tight) applies unconditionally.
5. [P3] Lists Trash's empty state (`.list-empty`, now a single wrapper div --
   see test_phase226_polish_pass2.py's own test for that markup change) sat
   in `.list-grid`'s auto-fill grid as one ordinary ~200px-wide grid item.
   It now spans the full row (`grid-column: 1 / -1`).
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    pattern = re.escape(selector) + r"\s*\{([^}]*)\}"
    m = re.search(pattern, _APP_CSS)
    assert m, f"no {selector!r} rule found in app.css"
    return m.group(1)


def _block(anchor: str, length: int = 1200) -> str:
    idx = _APP_CSS.index(anchor)
    return _APP_CSS[idx: idx + length]


# ------------------------------------------------------- 1: editor measure


def test_note_modal_body_has_no_reading_measure_cap():
    # Reversed 2026-10-15 at the owner's request: the 75ch cap made typing wrap
    # halfway across the editor. Text now uses the full panel width.
    assert "max-width: 75ch" not in _APP_CSS
    assert ".note-modal-body :where(" not in _APP_CSS


def test_note_modal_panel_fills_most_of_the_window_on_desktop():
    rule = _rule(".note-modal-panel")
    assert "min-height: 88vh" in rule
    assert "flex-direction: column" in rule
    assert "flex: 1 0 auto" in _rule(".note-modal-body")


# ------------------------------------------------------- 2: toolbar targets


def test_toolbar_buttons_are_32px_at_desktop():
    rule = _rule(".note-toolbar button")
    assert "min-width: 32px" in rule
    assert "height: 32px" in rule


def test_toolbar_gap_grew_alongside_the_bigger_buttons():
    rule = _rule(".note-toolbar")
    assert "gap: 4px" in rule


def test_toolbar_buttons_reach_44px_under_the_phone_breakpoint():
    block = _block(".note-toolbar-hint { display: none; }", 1800)
    assert re.search(r"\.note-toolbar button \{ min-width: 44px; height: 44px; \}", block), (
        "expected a 44x44 override for plain toolbar buttons on phone"
    )


def test_mobile_indent_outdent_buttons_match_the_44px_floor():
    block = _block(".note-toolbar-hint { display: none; }", 1800)
    m = re.search(r"button\.note-toolbar-mobile \{[^}]*\}", block, flags=re.S)
    assert m, "expected button.note-toolbar-mobile rule in the phone block"
    assert "min-width: 44px" in m.group(0)
    assert "height: 44px" in m.group(0)


def test_modal_close_button_matches_the_44px_floor_on_phone():
    rule = _rule(".note-modal-scroll .note-toolbar .note-toolbar-close")
    assert "height: 44px" in rule
    assert "min-width: 44px" in rule


# -------------------------------------------------- 3: settings trash field


def test_archive_days_label_switches_to_a_row_layout():
    rule = _rule('.settings-form label:has(input[name="archive_days"])')
    assert "flex-direction: row" in rule
    assert "flex-wrap: wrap" in rule


def test_archive_days_input_sizes_to_its_content():
    rule = _rule(
        '.settings-form label:has(input[name="archive_days"]) '
        'input[name="archive_days"]'
    )
    assert "width: 10ch" in rule
    assert "flex: none" in rule


# --------------------------------------------------- 4: settings menu rows


def test_menu_order_name_has_a_content_min_width():
    rule = _rule(".menu-order-name")
    assert "min-width: 140px" in rule
    assert "min-width: 0" not in rule


def test_menu_order_row_wraps_unconditionally_not_just_on_phone():
    # The old rule lived only inside `@media (max-width: 619px)`; .menu-order
    # itself is capped at max-width: 420px on every viewport, so the row
    # needs to be free to wrap everywhere, not just below 619px. Anchor on
    # the exact run of rules this slice put at the top level, right after
    # .menu-order-show/.menu-order-phone's shared input rule and BEFORE the
    # settings-tabs section's own (unrelated) `@media (max-width: 619px)`.
    start = _APP_CSS.index(".menu-order-show input, .menu-order-phone input")
    end = _APP_CSS.index("------------------------------------------------------------- projects")
    block = _APP_CSS[start:end]
    # A literal `@media (max-width: 619px) {` block-open, not just any
    # mention of the string (a comment nearby explains the history) --
    # that's what would actually re-gate the rule behind a viewport check.
    assert "@media (max-width: 619px) {" not in block, (
        "the menu-order-row wrap rules should no longer be phone-gated"
    )
    assert ".menu-order-row { flex-wrap: wrap; }" in block


def test_menu_order_name_still_takes_its_own_full_line_when_wrapped():
    block = _block(".menu-order-row { flex-wrap: wrap; }", 700)
    assert '.menu-order-name { flex-basis: 100%; order: 2; }' in block


# -------------------------------------------------------- 5: lists trash


def test_list_empty_spans_the_full_grid_row():
    rule = _rule(".list-empty")
    assert "grid-column: 1 / -1" in rule
