"""Slice 12D: Projects on a phone, redesigned rather than patched.

the owner's note #47 asked for UI/UX work on the mobile Projects page and, asked
how far to go, chose a redesign -- it is also the page he had previously
called "cheap and rushed". What was actually wrong at 375x812, looked at in
a real browser before anything was changed:

* four rows of chrome (back link, title, view tabs, control row) before the
  first card, on a screen that has room for about six;
* the four views were loose chips in a strip that scrolled sideways with its
  scrollbar hidden -- "Calendar" could sit past an edge with nothing saying
  so -- and carried `role="tab"` with no `aria-selected` at all, so a screen
  reader read four identical tabs and no selection;
* two visually identical pill rows stacked (the views, then the columns)
  meaning two completely different things;
* the board never owned the viewport: the page scrolled and its own foot sat
  clipped behind the fixed tab bar;
* List was a table pretending to be cards -- seven label/value lines an item,
  empty ones included, about 1.7 items to a screen;
* Calendar kept a desktop min-width and showed about two and a quarter of its
  seven columns, the rest behind a scrollbar inside the grid;
* Gantt was a dashed CSS `::before` apologising for itself over an empty
  chart, a dependency form running off the right edge, and no way at all to
  see your own schedule;
* a card's editor put ~280px of empty note body above the bucket/date/
  assignee strip you opened the card for, and the strip was a two-up desktop
  form whose selects overflowed the panel.

The redesign and what this module gates, split the way every phase in this
suite splits: markup and stylesheet text need no browser at all, and the
half only a laid-out page can answer (does the switcher FIT, is a control
really 44px, do seven columns really fit, does the day sheet really open)
lives in tools/webkit/check_projects_mobile.mjs and skips wherever that
harness isn't installed -- which is the Docker image, CI and a fresh
checkout.

The one prior contract this slice deliberately re-styles rather than keeps
is the phone list view's `::before`-labelled stacked cards (slice 9H); the
snap/drag/indicator contract from slice 10H (test_phase144_phone_board.py)
is unchanged and still green, which the webkit leg below re-checks from this
side too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")
_BODY = (_ROOT / "app" / "templates" / "partials" / "projects_body.html").read_text(encoding="utf-8")
_FILTER_BAR = (_ROOT / "app" / "templates" / "partials" / "projects_filter_bar.html").read_text(encoding="utf-8")
_GANTT = (_ROOT / "app" / "templates" / "partials" / "projects_gantt.html").read_text(encoding="utf-8")
_CALENDAR = (_ROOT / "app" / "templates" / "partials" / "projects_calendar.html").read_text(encoding="utf-8")

_CHECK = _ROOT / "tools" / "webkit" / "check_projects_mobile.mjs"
_AUDIT = _ROOT / "tools" / "webkit" / "audit_a11y.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


def _twelve_d_block() -> str:
    """The body of this slice's own `@media (max-width: 700px)` block.

    Found by the comment that opens the slice's section rather than by
    counting media queries, and closed with a plain brace counter -- this
    stylesheet nests comments and `calc()`/`color-mix()` braces that a regex
    alone mis-balances (same helper test_phase144_phone_board.py needed for
    the 10H block, for the same reason)."""
    start = _CSS.index("/* ------------------------------------------------------------ header")
    open_brace = _CSS.index("{", _CSS.rindex("@media", 0, start))
    depth = 0
    i = open_brace
    while True:
        if _CSS[i] == "{":
            depth += 1
        elif _CSS[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    return _CSS[open_brace:i + 1]


def _create_project(client, name="Phone projects") -> int:
    r = client.post("/api/v1/projects", json={"name": name})
    return r.json()["id"]


# ============================================================ the switcher


def test_the_four_views_render_as_a_segmented_control_with_a_selected_state(client):
    """The weakest part of the old page: four `role="tab"` links whose only
    "which one am I on" was a CSS class. `aria-selected` is what makes that
    answerable by anything that isn't looking at the screen."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=list").text

    assert '<div class="project-tabs" role="tablist" aria-label="View">' in html
    for view, expected in (("Board", "false"), ("List", "true"),
                           ("Gantt", "false"), ("Calendar", "false")):
        pattern = re.compile(
            r'class="chip project-tab[^"]*"\s+role="tab"\s+aria-selected="%s"[^>]*>%s<' % (expected, view)
        )
        assert pattern.search(html), f"no {view} tab with aria-selected={expected}"

    # Exactly one selected, on every view.
    for view in ("board", "list", "gantt", "calendar"):
        page = client.get(f"/projects?project={pid}&view={view}").text
        assert page.count('aria-selected="true"') == 1


def test_the_tab_strip_no_longer_scrolls_sideways_on_a_phone():
    """A hidden-scrollbar strip and a control that fits look identical in a
    screenshot; the difference is whether "Calendar" is reachable. The old
    rules are gone and the track splits its width four ways instead."""
    block = _twelve_d_block()
    assert "overflow-x: auto" not in block
    assert "flex: 1 1 0" in block          # four equal segments, zero basis
    assert ".project-tabs .project-tab.is-active" in block
    # And the superseded scrolling rules really were removed, not just
    # overridden from further down the file.
    assert ".project-tabs::-webkit-scrollbar" not in _CSS


def test_the_back_link_moved_into_the_header_and_keeps_its_name(client):
    """One row of the four bought back. The arrow alone is what a phone
    shows, so the link carries an `aria-label` rather than relying on the
    word it now hides."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    head_at = html.index('class="page-header project-head"')
    back_at = html.index('class="project-back-link"')
    title_at = html.index('class="project-title')
    assert head_at < back_at < title_at
    assert 'aria-label="All projects"' in html
    assert 'class="project-back-word"' in html
    # Desktop is unchanged: a 100% flex-basis keeps it on its own first line.
    assert ".project-head > .project-back-link { flex: 0 0 100%; order: -1; }" in _CSS


def test_the_header_arranges_itself_with_order_not_a_different_dom(client):
    """test_phase137 pins the DESKTOP order of this header (switcher, then
    the menu, then + Add) and check_phone_headers.mjs re-checks it in a real
    browser. The phone's two-row layout is `order` only, so both still
    hold."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert (html.index('class="project-switcher-menu"')
            < html.index('class="project-menu"')
            < html.index('class="project-tabs"')
            < html.index('class="quick-add-popover"'))
    block = _twelve_d_block()
    for child, order in (("project-back-link", 0), ("project-title", 1),
                         ("project-menu", 2), ("help-btn", 3),
                         ("project-head-break", 4), ("project-tabs", 5),
                         ("quick-add-popover", 6)):
        assert re.search(
            r"\.project-head > \.%s \{[^}]*order: %d;" % (child, order), block
        ), f"{child} is not ordered {order} on a phone" 


# =============================================================== the sheets


def test_both_phone_sheets_carry_a_scrim_and_a_done_button(client):
    """A bottom sheet covers the control that opened it, so it needs a way
    out that isn't that control. Neither is a real form and neither posts
    anything -- projects.js closes the enclosing <details>."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    for owner in ('class="project-menu"', 'class="view-options-sheet"'):
        at = html.index(owner)
        chunk = html[at:html.index("</details>", at)]
        assert 'class="sheet-scrim" data-sheet-close' in chunk, owner
        assert "sheet-done\" data-sheet-close>Done<" in chunk, owner
    # Both are furniture that does not exist above the breakpoint.
    assert re.search(r"\.sheet-scrim, \.sheet-head,[^}]*display: none;", _CSS, re.S)


def test_projects_js_closes_a_sheet_from_its_scrim_or_its_done_button():
    assert "data-sheet-close" in _JS
    assert "details.open = false" in _JS
    # Delegated on `document`, not re-wired per swap -- every one of these
    # lives inside #projects-body, which is replaced on every write.
    idx = _JS.index("phone sheets (12D)")
    section = _JS[idx:]
    assert "document.addEventListener(\"click\"" in section
    assert 'addEventListener("htmx:afterSettle"' not in section


def test_the_phone_board_owns_the_viewport_and_drops_its_page_foot():
    """The board used to grow to its content and let the PAGE scroll, which
    put its own foot behind the fixed tab bar. Same flexbox chain the
    desktop fix uses, plus `flex: none` -- .shell is a column flex container
    at this width and .main carries `flex: 1`, so without it flex layout
    sizes .main and the height is silently ignored.

    The Linked panel goes with it, and BOTH of its selectors are load-
    bearing: `.project-linked-foot` is only the lazy placeholder, which
    hx-swaps its own outerHTML for `.linked-panel` the moment that load
    lands."""
    block = _twelve_d_block()
    assert ".main:has(> #projects-body > .board-view) {" in block
    assert "flex: none;" in block
    assert "height: calc(100dvh - var(--nav-h) - var(--safe-b));" in block
    assert ".main:has(> #projects-body > .board-view) .project-linked-foot," in block
    assert ".main:has(> #projects-body > .board-view) > #projects-body > .linked-panel" in block
    # A grouped board (swimlanes) is left out of the stretch, exactly as it
    # is on desktop -- `> .board-col-strip` never matches a lane's own strip.
    assert ".board-view > .board-col-strip { flex: 1; min-height: 0; align-items: stretch; }" in block


# ================================================================== list


def test_the_list_view_is_rows_not_a_labelled_form():
    """Every field got a `::before` label of its own, empty ones included --
    seven lines an item. The labels are gone, blank cells take no room, and
    the meta cells are placed explicitly so the assignee lands at the end of
    the meta line instead of on a row of its own."""
    block = _twelve_d_block()
    assert ".projects-table td::before { content: none; }" in block
    assert ".projects-table td:nth-child(n+2):not(:has(*)) { display: none; }" in block
    assert ".projects-table td:nth-child(7) { grid-row: 2; grid-column: 4; justify-self: end; }" in block
    # The old stacked-card rules are gone from the file, not just overridden.
    assert 'content: attr(data-label)' not in _CSS
    # The desktop table is untouched: it still labels nothing and still draws
    # its due colour on the first cell.
    assert ".projects-table tr.due-overdue td:first-child { border-left: 2px solid var(--skip); }" in _CSS


def test_the_desktop_table_still_carries_its_data_labels(client):
    """The `data-label` attributes stay in the markup even though no phone
    rule reads them any more -- they are what an assistive reader announces
    a cell as, and removing them to match a CSS change would be a
    regression dressed up as a cleanup."""
    pid = _create_project(client)
    board = client.get(f"/api/v1/projects/{pid}/board").json()
    item = client.post(
        f"/api/v1/projects/{pid}/items",
        json={"title": "A labelled row", "bucket_id": board[0]["bucket"]["id"]},
    ).json()
    try:
        html = client.get(f"/projects?project={pid}&view=list").text
        for label in ("Title", "Bucket", "Priority", "Due", "Assignee", "Tags"):
            assert f'data-label="{label}"' in html
    finally:
        client.delete(f"/api/v1/notes/{item['note_id']}")


# ================================================================== gantt


def test_gantt_has_a_real_read_only_state_instead_of_a_css_apology(client):
    """`.gantt-view::before` used to render "Read-only on a phone -- open on
    a larger screen…" as a dashed box over an empty chart. It says the same
    thing now in markup that can also POINT somewhere, and the schedule
    itself is rendered as rows underneath."""
    assert ".gantt-view::before" not in _CSS
    assert "Read-only on a phone" in _GANTT
    assert 'class="gantt-phone"' in _GANTT

    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=gantt").text
    assert f'href="/projects?project={pid}&view=list"' in html
    assert f'href="/projects?project={pid}&view=calendar"' in html
    # The chart itself is still rendered -- a phone hides it in CSS, a
    # desktop still gets it, and there is exactly one of it either way.
    assert html.count('id="gantt-chart"') == 1


def test_the_gantt_phone_list_renders_the_same_rows_the_chart_draws(client):
    """`gantt.tasks` is what the chart is drawn from (services/projects.py::
    gantt_rows). The phone list renders that same list, so the two can never
    disagree about what is scheduled -- there is no second query behind it."""
    pid = _create_project(client)
    board = client.get(f"/api/v1/projects/{pid}/board").json()
    bucket = board[0]["bucket"]["id"]
    item = client.post(
        f"/api/v1/projects/{pid}/items",
        json={"title": "Dated phone item", "bucket_id": bucket, "due_date": "2026-03-04"},
    ).json()
    try:
        html = client.get(f"/projects?project={pid}&view=gantt").text
        assert "Scheduled &mdash; 1" in html or "Scheduled — 1" in html
        row_at = html.index('class="gantt-phone-row')
        row = html[row_at:html.index("</button>", row_at)]
        assert "Dated phone item" in row
        assert f'/ui/notes/{item["note_id"]}/editing' in row
        assert 'datetime="2026-03-04"' in row
    finally:
        client.delete(f"/api/v1/notes/{item['note_id']}")


def test_the_gantt_chart_and_its_pointer_toolbar_are_off_below_the_breakpoint():
    block = _twelve_d_block()
    assert ".gantt-view > .gantt-toolbar, .gantt-view > .gantt-chart { display: none; }" in block
    assert ".gantt-phone { display: block;" in block
    # projects.js already refuses to make Frappe editable at this size; that
    # decision is what this markup is honest about, so it must still be there.
    assert 'readonly: window.matchMedia("(max-width: 600px)").matches' in _JS


# =============================================================== calendar


def test_the_calendar_grid_can_actually_fit_seven_columns():
    """A grid item's default `min-width: auto` is its content's min-content
    width, and a chip title is `white-space: nowrap` -- so the seven `1fr`
    columns were quietly sized by the longest item title and overflowed. Not
    a phone-only bug, so not a phone-only fix."""
    assert ".calendar-cell { min-width: 0; }" in _CSS
    assert ".calendar-chip-title { min-width: 0; }" in _CSS
    # And the guards are OUTSIDE the phone media query.
    block = _twelve_d_block()
    assert ".calendar-cell { min-width: 0; }" not in block


def test_every_calendar_cell_offers_a_day_and_the_sheet_it_opens(client):
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=calendar").text
    # One opener per cell, each naming its own day and how much is on it.
    assert html.count("data-day-open=") == html.count('class="calendar-cell')
    assert re.search(r'aria-label="\d+ items? on \d{4}-\d{2}-\d{2}"', html)
    assert 'class="calendar-day-sheet" data-day-sheet hidden' in html
    assert "data-day-sheet-list" in html
    assert 'class="sheet-scrim" data-sheet-close' in html


def test_a_calendar_cell_renders_every_item_not_just_the_first_three(client):
    """The desktop cell shows three and a "+N more" link. There is no room
    for that link at 375, and the day sheet clones the cell's own buttons --
    so the rest are rendered and marked, not left out."""
    pid = _create_project(client)
    board = client.get(f"/api/v1/projects/{pid}/board").json()
    bucket = board[0]["bucket"]["id"]
    made = [
        client.post(
            f"/api/v1/projects/{pid}/items",
            json={"title": f"Same day {n}", "bucket_id": bucket, "due_date": "2026-04-08"},
        ).json()
        for n in range(5)
    ]
    try:
        html = client.get(f"/projects?project={pid}&view=calendar&month=2026-04").text
        for n in range(5):
            assert f"Same day {n}" in html
        assert html.count("calendar-chip-overflow") == 2      # the 4th and 5th
        assert ".calendar-chip-overflow" in _CSS
        # The desktop "+2 more" link is still rendered for desktop to use.
        assert "+2\n        more" in html or "+2" in html
    finally:
        for item in made:
            client.delete(f"/api/v1/notes/{item['note_id']}")


def test_projects_js_fills_the_day_sheet_by_cloning_the_cells_own_chips():
    """Clones, not a second server rendering of the same day: each row keeps
    its own hx-post, so the sheet opens exactly what the grid opens. htmx
    only wires markup it has processed, hence the process() call -- same
    reason pulse.js makes one after its own replaceWith()."""
    idx = _JS.index("day sheet")
    section = _JS[idx:]
    assert "cloneNode(true)" in section
    assert "window.htmx.process(list)" in section
    assert "calendar-chip-overflow" in section
    assert 'e.key !== "Escape"' in _JS


# ================================================================= editor


def test_the_item_editor_is_reshaped_with_css_and_no_wrapper_class():
    """note_editor_modal.html and item_strip.html belong to another slice, so
    the card editor's phone shape is found with `:has(.item-strip)` rather
    than a class this slice would have had to add to one of them."""
    assert ".note-modal-scroll:has(.item-strip)" in _CSS
    # The strip comes before the body -- an item's bucket, dates and
    # assignee are what you opened the card for, and they used to sit under
    # a note body that on most cards is empty.
    strip_order = re.search(
        r"\.note-modal-scroll:has\(\.item-strip\) > \.item-strip \{ order: (\d+); \}", _CSS)
    body_order = re.search(
        r"\.note-modal-scroll:has\(\.item-strip\) > \.note-modal-body \{ order: (\d+); \}", _CSS)
    assert strip_order and body_order
    assert int(strip_order.group(1)) < int(body_order.group(1))
    # A <select>'s min-content width is its widest OPTION, which is what made
    # the two-column strip run off the panel's right edge at 375.
    assert ".item-strip-field { gap: 5px; font-size: 12px; min-width: 0; }" in _CSS


def test_the_item_strip_is_untouched_markup(client):
    """This slice changed how the strip LOOKS on a phone and nothing about
    what it is -- every control still posts to the same field route."""
    pid = _create_project(client)
    board = client.get(f"/api/v1/projects/{pid}/board").json()
    item = client.post(
        f"/api/v1/projects/{pid}/items",
        json={"title": "Strip item", "bucket_id": board[0]["bucket"]["id"]},
    ).json()
    try:
        html = client.get(f"/projects?project={pid}&view=board&item={item['note_id']}").text
        assert 'id="item-strip"' in html
        assert f'/ui/projects/items/{item["id"]}/field' in html
    finally:
        client.delete(f"/api/v1/notes/{item['note_id']}")


# ================================================== the gates this can trip


def test_no_real_post_form_was_added_to_any_projects_view(client):
    pid = _create_project(client)
    for view in ("board", "list", "gantt", "calendar"):
        html = client.get(f"/projects?project={pid}&view={view}").text
        for m in re.finditer(r"<form\b[^>]*>", html):
            if 'method="post"' in m.group(0) or "method='post'" in m.group(0):
                pytest.fail(f"insecure real POST form on {view}: {m.group(0)}")


def test_no_new_static_file_so_the_speed_needs_map_is_unchanged(client):
    """Everything in this slice went into files the page already loads --
    app.css and projects.js -- so tests/test_phase50_speed.py's `_NEEDS` map
    needed no edit. Re-confirmed here rather than asserting that module's
    own internals."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert html.count('<script src="/static/projects') == 1
    for ref in re.findall(r'(?:src|href)="(/static/[^"]+)"', html):
        assert "?v=" in ref, ref


def test_escaping_still_holds_for_a_title_rendered_into_every_new_surface(client):
    """The Gantt phone row, the calendar chip and the day-sheet clone all
    render an item's own title. Same assertion every phase in this suite
    makes where HTML is built: the source must be escaped and the raw form
    must never appear."""
    pid = _create_project(client)
    board = client.get(f"/api/v1/projects/{pid}/board").json()
    nasty = '<img src=x onerror=alert(1)>'
    item = client.post(
        f"/api/v1/projects/{pid}/items",
        json={"title": nasty, "bucket_id": board[0]["bucket"]["id"], "due_date": "2026-05-06"},
    ).json()
    try:
        for view, month in (("gantt", ""), ("calendar", "&month=2026-05")):
            html = client.get(f"/projects?project={pid}&view={view}{month}").text
            assert nasty not in html
            assert "&lt;img src=x onerror=alert(1)&gt;" in html
    finally:
        client.delete(f"/api/v1/notes/{item['note_id']}")


# =========================================================== real webkit
#
# Layout facts only. Skips cleanly wherever the harness isn't installed --
# the Docker image, CI, a fresh checkout -- same as every other *_webkit_*
# module in this suite.

pytestmark_webkit = pytest.mark.skipif(
    not _webkit_available,
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_the_phone_redesign_holds_up_in_a_real_browser_at_375(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for view, entry in report["views"].items():
        # Nothing overflows the page sideways on any view.
        assert entry["scrollWidth"] <= entry["innerWidth"], (view, entry)
        # The segmented control FITS: its track has nothing scrolled out.
        assert entry["tabsOverflow"] == 0, (view, entry["tabsOverflow"])
        assert entry["tablist"] is True, view
        assert len(entry["tabs"]) == 4, view
        assert [t["selected"] for t in entry["tabs"]].count("true") == 1, view
        # 44px on every primary control the brief names.
        assert entry["smallTargets"] == [], (view, entry["smallTargets"])

    board = report["board"]
    # 10H's contract, unchanged: one column at a time with an honest peek of
    # the next, and snapping suspended for the span of a card drag (without
    # which SortableJS's own autoscroll is dead in this engine).
    assert board["snapType"] == "x mandatory"
    assert board["snapDuringDrag"] == "none"
    assert 20 < board["peek"] < 90, board["peek"]
    assert board["indicatorPills"] == 3
    # test_phase137's own gate, re-checked from this side.
    assert board["firstCardTop"] < 260, board["firstCardTop"]
    # The board owns the viewport instead of running under the tab bar.
    assert board["bodyScrolls"] is False
    assert board["mainHeight"] <= 812 - 58 + 1, board["mainHeight"]

    sheet = report["viewOptionsSheet"]
    assert sheet["open"] is True
    assert sheet["scrimVisible"] is True
    assert sheet["hasDone"] is True
    assert sheet["closedByDone"] is True

    editor = report["editor"]
    assert editor["scrollWidth"] <= editor["innerWidth"], editor
    assert editor["panelOverflow"] <= 0, editor["panelOverflow"]
    assert editor["stripAboveBody"] is True
    assert editor["stripSmallControls"] == [], editor["stripSmallControls"]

    cal = report["calendar"]
    assert cal["gridOverflow"] <= 0, cal
    assert cal["weekdayCount"] == 7
    assert cal["lastWeekdayRight"] <= cal["innerWidth"], cal
    assert cal["dayOpeners"] == 42          # six rows of seven, always
    # A 47px cell has no room for a title; the chips are dots here.
    assert cal["chipTitlesVisible"] == 0, cal

    day = report["daySheet"]
    assert day["opened"] is True
    assert day["visible"] is True
    assert day["rows"] >= 1, day
    assert day["rowsCarryHx"] is True
    assert day["tallEnough"] is True
    assert day["titleText"], day
    assert day["closedByEscape"] is True

    gantt = report["gantt"]
    assert gantt["chartVisible"] is False
    assert gantt["toolbarVisible"] is False
    assert gantt["phoneVisible"] is True
    assert gantt["phoneRows"] >= 1, gantt
    assert any("view=list" in h for h in gantt["noteLinks"]), gantt
    assert any("view=calendar" in h for h in gantt["noteLinks"]), gantt
    assert gantt["unscheduledStillThere"] is True


@pytestmark_webkit
def test_every_projects_view_has_zero_a11y_offenders_at_375(live_app: str) -> None:  # noqa: F811
    """audit_a11y.mjs already walks all four project views at 375; this
    filters its report to them. Minting a fully-scoped key first is the same
    dance test_phase144 documents: creating a database's FIRST key flips
    both enforcement toggles on for the rest of that database's life, so a
    plain unauthenticated /api/v1 call afterwards gets a 401."""
    key_resp = urllib.request.urlopen(urllib.request.Request(
        live_app + "/ui/settings/api-keys",
        data=urllib.parse.urlencode({
            "name": "12d-audit-seed", "new_actor_handle": "phoneauditseed",
            "actor_display_name": "Phone Audit Seed",
            "notes_r": "1", "notes_w": "1", "posts_r": "1", "posts_w": "1",
            "projects_r": "1", "projects_w": "1",
        }).encode(),
        method="POST",
    ), timeout=10).read().decode()
    m = re.search(r'id="api-key-plaintext" value="([^"]+)"', key_resp)
    assert m, "couldn't mint a seed api key: " + key_resp[:500]
    auth = {"Authorization": f"Bearer {m.group(1)}"}

    def post(path: str, data: dict) -> dict:
        req = urllib.request.Request(
            live_app + path, data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", **auth}, method="POST",
        )
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    note_id = json.loads(urllib.request.urlopen(
        urllib.request.Request(live_app + "/api/v1/notes", headers=auth), timeout=5
    ).read())[0]["id"]
    post_row = post("/api/v1/posts", {"body": "phone projects a11y post"})
    project = post("/api/v1/projects", {"name": "phone projects a11y"})
    board = json.loads(urllib.request.urlopen(urllib.request.Request(
        live_app + f"/api/v1/projects/{project['id']}/board", headers=auth), timeout=5
    ).read())
    post(f"/api/v1/projects/{project['id']}/items", {
        "title": "An a11y card", "bucket_id": board[0]["bucket"]["id"],
        "due_date": "2026-06-10",
    })

    env = dict(os.environ)
    env["AUDIT_NOTE_ID"] = str(note_id)
    env["AUDIT_POST_ID"] = str(post_row["id"])
    env["AUDIT_PROJECT_ID"] = str(project["id"])

    result = subprocess.run(
        ["node", str(_AUDIT), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600, cwd=_ROOT, env=env,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    offenders = []
    for entry in report:
        if entry["width"] != 375 or "/projects" not in entry["path"]:
            continue
        o = entry["offenders"]
        total = (len(o["unnamedControls"]) + len(o["divAsButton"]) + len(o["noFocusRing"])
                 + len(o["lowContrast"]) + len(o["imagesNoAlt"]) + len(o["headingIssues"]))
        if total:
            offenders.append((entry["path"], o))

    assert not offenders, json.dumps(offenders, indent=2)[:4000]
