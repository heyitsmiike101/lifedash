"""Regression tests for the verified UI-review pass, [P2] "Desktop width is
used unevenly" (worktree ui-review-fixes).

At ~1280px, Projects and Lists rendered a narrow toolbar with cards
clustered top-left, and Home sat in a column with a large empty gutter on
the right of every card, while Notes already filled the width. Three
independent CSS causes, one per section:

* Home (`.home-grid`, since replaced by the `.home-layout` two-column feed
  layout) was `display: flex; flex-direction: column` -- one card per row,
  however wide the viewport. The tests below now pin the replacement.
* Projects' board view (`.board-col`) used `max-width: calc(25% - 9px)` to
  stop a lone column stretching edge to edge. Below roughly a 1340px strip
  (so, most desktop widths) that cap sat BELOW the column's own
  `min-width: 280px` -- an invalid max/min pair the spec resolves in favor
  of min-width, which silently threw away flex-grow and left every column
  pinned at 280px with a blank, unused strip of track to its right. A fixed
  `max-width: 420px` has no such crossover.
* Lists' open board (`#list-board`) had no max-width at all: every row
  under it is one line (a checkbox, a name, maybe a chip), so stretching it
  to `.main`'s full width just meant a short line on the left and a blank
  gutter the width of the sidebar on the right. The board INDEX
  (`.list-grid`) was already `auto-fill` tiles and is untouched.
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


# --------------------------------------------------------------------- home


def test_home_layout_is_two_thirds_one_third_grid():
    rule = _rule(".home-layout")
    assert "display: grid" in rule
    # minmax(0, ...) tracks: a bare fr's automatic minimum is the feed row's
    # un-truncated title width (see test_phase220_polish_pass.py).
    assert "minmax(0, 2fr) minmax(0, 1fr)" in rule


def test_home_layout_stacks_to_one_column_on_phone():
    # Same breakpoint the sidebar collapses to a bottom bar at.
    start = _APP_CSS.index(".home-layout {")
    block = _APP_CSS[start:start + 3200]
    m = re.search(
        r"@media \(max-width: 900px\), \(max-height: 560px\) \{\s*"
        r"\.home-layout \{\s*grid-template-columns: minmax\(0, 1fr\);\s*"
        r'grid-template-areas: "top" "feed" "bottom";',
        block,
    )
    assert m, "expected a single-column weather / feed / bookmarks stack on phone"
    # The feed only scrolls on its own on desktop; the page scrolls on a phone.
    assert re.search(r"\.home-feed \{ max-height: none; overflow: visible; \}", block)


def test_home_layout_uses_no_css_order():
    # Stacking order comes from grid areas, not `order`, so the DOM order
    # (weather, feed, bookmarks) stays the reading order for screen readers.
    start = _APP_CSS.index(".home-layout {")
    end = _APP_CSS.index(".home-card {", start)
    assert not re.search(r"(?<![\w-])order:", _APP_CSS[start:end])


# ---------------------------------------------------------------- projects


def test_board_col_max_width_is_a_fixed_cap_not_a_percentage():
    rule = _rule(".board-col")
    assert "max-width: 420px" in rule
    assert "calc(25%" not in rule
    # The floor still has to be below the cap, or the same min/max
    # crossover this test exists to prevent could recur.
    min_m = re.search(r"min-width:\s*(\d+)px", rule)
    max_m = re.search(r"max-width:\s*(\d+)px", rule)
    assert min_m and max_m
    assert int(min_m.group(1)) < int(max_m.group(1))


def test_board_col_no_longer_locked_to_its_min_width():
    # A three-column board (the default for a new project -- Backlog/Doing/
    # Done) is the common case the old percentage cap broke: at a ~1280px
    # viewport the strip has comfortably more than 3 * 280px to give, so the
    # columns should be free to grow past their floor.
    rule = _rule(".board-col")
    # 240px as of the 2026-09-28 polish pass (test_phase220_polish_pass.py) --
    # 280px still left a 4th column clipped at a 1366px desktop viewport.
    assert "flex: 1 1 240px" in rule
    assert "max-width: calc(25%" not in rule


# -------------------------------------------------------------------- lists


def test_open_list_board_is_a_capped_reading_column():
    rule = _rule("#list-board")
    assert "max-width: 760px" in rule


def test_list_index_grid_is_left_alone():
    # The board INDEX tile grid was already auto-fill and needed no change --
    # only the single-column reading view of an OPEN board did.
    rule = _rule(".list-grid")
    assert "display: grid" in rule
    assert "auto-fill" in rule
    assert "minmax(200px, 1fr)" in rule
