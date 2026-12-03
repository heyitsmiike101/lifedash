"""Regression tests for the impeccable `polish` pass on app.css (UI review,
2026-09-28, worktree ui-polish).

Four independent fixes, pinned so a later edit can't silently undo any one
of them:

* `.home-grid`'s phone override, and the nested `.home-squares` grid inside
  a home card, both used a bare `1fr` track. A bare token's automatic
  minimum is the track's own min-content width, and the cards hold nowrap/
  ellipsis rows (a post title, a bookmark name) -- at a 485px viewport that
  resolved to a track wider than the screen, clipping every card and its
  "Open" control past the right edge. `minmax(0, 1fr)` overrides the
  automatic minimum so the track can actually shrink to the phone's width.
* Every OTHER text-ish surface in this app styles its own fields
  (`.settings-form input`, `.bm-cat input`, `.wx-location input`, ...) --
  Lists' new-board name/kind and its add-item box were the one place still
  rendering raw UA chrome. A single low-specificity `:where()` base rule now
  covers any input/select/textarea a component doesn't already claim.
* `.page-header` used `justify-content: space-between`, which scattered a
  header's middle control across open space on any page with three or more
  of them (Lists: h1 / Archived / Trash / "?"). `.page-header h1` now
  carries `margin-right: auto` instead, so the title owns the left edge and
  every other control groups flush right.
* Browser surfaces this stylesheet never draws directly -- text selection,
  native checkbox/radio/range colour -- were left at the UA default.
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


# ---------------------------------------------------------------- home grid


def test_home_layout_tracks_have_no_automatic_minimum():
    rule = _rule(".home-layout")
    assert "minmax(0, 2fr) minmax(0, 1fr)" in rule
    start = _APP_CSS.index(".home-layout {")
    block = _APP_CSS[start:start + 3200]
    assert "grid-template-columns: minmax(0, 1fr);" in block


def test_home_feed_and_side_columns_can_shrink_below_their_content():
    assert "min-width: 0" in _rule(".home-feed")
    assert "min-width: 0" in _rule(".home-side")


# ------------------------------------------------------------ form controls


def test_base_field_rule_covers_the_common_text_like_input_types():
    assert re.search(
        r":where\(\s*"
        r"input\[type=\"text\"\], input\[type=\"search\"\], input\[type=\"number\"\],\s*"
        r"input\[type=\"url\"\], input\[type=\"email\"\], input:not\(\[type\]\),\s*"
        r"select, textarea\s*"
        r"\)\s*\{",
        _APP_CSS,
    ), "expected a :where() base rule for the common text-like input types"


def test_base_field_rule_does_not_touch_checkbox_radio_file_hidden():
    # A positive check that nobody widens the :where() selector list to
    # include one of the types that wants its native rendering.
    rule_start = _APP_CSS.index(':where(\n  input[type="text"]')
    rule_end = _APP_CSS.index("{", rule_start)
    selector_text = _APP_CSS[rule_start:rule_end]
    for excluded in ("checkbox", "radio", "file", "hidden"):
        assert f'"{excluded}"' not in selector_text


def test_list_board_name_rename_field_stays_borderless():
    # A single class selector (0,1,0) always outranks the :where() base rule
    # (0,0,0) -- this is the one field that has to stay deliberately
    # borderless-until-hover, so pin that its own override is still there.
    rule = _rule(".list-board-name")
    assert "border: 1px solid transparent" in rule


def test_lists_new_and_add_fields_reach_the_44px_phone_target():
    # Several unrelated `@media (max-width: 700px)` blocks exist elsewhere in
    # the file -- anchor on the Lists-only rule right before it instead of
    # the first 700px match.
    start = _APP_CSS.index(".list-item-add-sub, .list-item-more { opacity: 1; }")
    block = _APP_CSS[start:start + 1600]
    assert ".list-new-name, .list-new-kind, .list-add-input { min-height: 44px; }" in block


# -------------------------------------------------------------- page header


def test_page_header_no_longer_spaces_its_children_apart():
    rule = _rule(".page-header")
    assert "justify-content" not in rule


def test_page_header_title_claims_the_leading_edge():
    rule = _rule(".page-header h1")
    assert "margin: 0 auto 0 0" in rule


def test_post_thread_header_keeps_its_link_on_the_trailing_edge():
    # .post-thread-header's own h1 sits inside a wrapper div, not directly in
    # .page-header, so the h1 rule's auto margin never reaches it -- it needs
    # its own equivalent.
    rule = _rule(".post-thread-header > a")
    assert "margin-left: auto" in rule


# ----------------------------------------------------------- browser chrome


def test_selection_checkbox_and_caret_are_themed():
    assert re.search(r"::selection\s*\{[^}]*color-mix\(in srgb, var\(--accent\)", _APP_CSS)
    # :root appears twice (the token block, and this one) -- search directly
    # for the second rather than use the _rule() helper, which only finds
    # the first match.
    assert re.search(r":root\s*\{\s*accent-color: var\(--accent\);\s*\}", _APP_CSS)
    assert re.search(r"input, textarea \{\s*caret-color: var\(--accent\);\s*\}", _APP_CSS)


# -------------------------------------------------------------- board width


def test_board_col_min_width_fits_four_columns_at_a_1366px_viewport():
    rule = _rule(".board-col")
    assert "flex: 1 1 240px" in rule
    assert "min-width: 240px" in rule
