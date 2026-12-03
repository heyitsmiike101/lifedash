"""Phase 96 gate: "There's no way to get back to overview on mobile. If
you're on a page" -- the owner's report, verbatim.

"/" is deliberately absent from the sidebar (see CLAUDE.md and
test_phase43_home.py's test_the_homepage_is_not_a_row_in_the_rail): the brand
title at the top of the rail is the way back, the way it is on every site.
That holds on a desktop. Below 860px (or a short window) the rail becomes a
fixed bottom tab bar and the brand title is hidden along with the rest of
`.sidebar-footer`/`.brand` -- so on a phone there was truly nowhere to tap
your way back to "/" once you'd left it.

The fix is a Home entry in `_sidebar.html`, off by default (`.nav-home-item
{ display: none }`, next to `.nav-list`'s own rule) and switched back on by
exactly the media query that turns the rail into a tab bar -- the same
query, and the same on/off mechanism, that already hides the brand it is
standing in for. It is NOT the overview section row: no data-slug, not
looped from nav_sections, so test_phase43_home's and test_phase17's own
`'data-slug="overview"' not in rail` assertions are untouched -- this is a
new, distinct entry, not a resurrection of the retired Dashboard row.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SIDEBAR = (_ROOT / "app" / "templates" / "_sidebar.html").read_text(encoding="utf-8")
# The Home row and the section loop both moved into this macro (a later round
# extracted them so the sidebar's normal render and the in-place OOB swap that
# follows a menu rename/show/move -- see partials/menu_panel_oob.html -- share
# one definition instead of two copies that could drift). _sidebar.html itself
# now just calls it; that call is asserted below too, so this file still
# fails honestly if the sidebar ever stops rendering the shared markup.
_NAV_LIST = (_ROOT / "app" / "templates" / "partials" / "nav_list.html").read_text(
    encoding="utf-8"
)
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


def test_the_sidebar_calls_the_shared_nav_list_macro():
    assert 'import "partials/nav_list.html"' in _SIDEBAR
    assert "navlist.render(nav_sections" in _SIDEBAR


def test_the_sidebar_has_a_home_entry_ahead_of_the_sections():
    home_at = _NAV_LIST.index('class="nav-item nav-home-item"')
    loop_at = _NAV_LIST.index("{% for s in nav_sections %}")
    assert home_at < loop_at, "Home must render before the section rows"

    entry = _NAV_LIST[home_at:_NAV_LIST.index("</li>", home_at)]
    assert 'href="/"' in entry
    assert 'data-icon="home"' in entry
    assert ">Home<" in entry


def test_the_home_entry_is_not_the_overview_row():
    """It must never carry the overview section's own marker -- that's the
    row the existing sidebar tests already pin as absent from the rail."""
    li_at = _NAV_LIST.rindex("<li", 0, _NAV_LIST.index('class="nav-item nav-home-item"'))
    entry = _NAV_LIST[li_at:_NAV_LIST.index("</li>", li_at)]
    assert "data-slug" not in entry


def test_home_is_hidden_by_default_and_shown_only_in_the_compact_query():
    """Off outside any media query -- the desktop rail is untouched -- and
    switched on inside the exact block that hides the brand and turns the
    rail into a bottom bar, so the two states can never drift apart."""
    default_rule = re.search(r"\.nav-home-item\s*\{\s*display:\s*none", _CSS)
    assert default_rule is not None
    # Not inside any @media block -- i.e. it's not preceded, since the last
    # unmatched "@media" before it, by an unclosed brace.
    before = _CSS[:default_rule.start()]
    assert before.rstrip().endswith("}") or before.count("{") == before.count("}")

    compact_at = _CSS.index("@media (max-width: 860px), (max-height: 620px)")
    compact_block = _CSS[compact_at:_CSS.index("\n}\n", compact_at)]
    assert ".nav-home-item { display: block; }" in compact_block
    # Same query that hides the brand -- one on/off switch for both.
    assert ".brand, .sidebar-footer { display: none; }" in compact_block


def test_home_renders_on_every_page_and_stays_off_the_desktop_semantics(client):
    """The row exists in every page's HTML now (CSS decides visibility, not
    the server) -- pinned here so a template change can't silently drop it --
    while the overview-row assertions the other sidebar tests make keep
    passing, since Home is a distinct element from that row."""
    html = client.get("/notes").text
    rail = html[html.index('class="sidebar"'):html.index("</nav>")]
    assert 'nav-home-item' in rail
    assert 'data-slug="overview"' not in rail
