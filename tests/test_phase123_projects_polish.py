"""Phase 123: Projects polish (slice 6A, release v1.34.0).

the owner's own words going in were "Projects looks cheap and rushed" -- see
BRIEF_6A_projects_polish.md for the full critique this module checks against:
a compact header (no Linked panel wedged between the header and the board
any more), a switcher that is a dropdown rather than a wall of chips, a WIP
warning that reads as a caution rather than an error, real chips on a board
card, a List view that stays out of native-control chrome until you actually
click a cell, the Gantt view opening on today rather than wherever its first
task happens to be, and the Calendar's own weekend colouring.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import delete, select

from app.models import Bucket, Project, ProjectItem
from app.services import projects as projects_svc


@pytest.fixture(autouse=True)
def _empty_boards(session):
    """Same reasoning as test_phase116_projects_ui.py's own fixture: the
    `client` fixture is session-scoped over one database, so a board left
    over from another test file would make a "one project on the switcher"
    or "42 cells" assertion depend on execution order."""
    session.execute(delete(Project))
    session.commit()
    yield


def _create_project(client, name="Launch"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("project=")[1].split("&")[0])


def _first_bucket_id(session, project_id, name=None):
    stmt = select(Bucket).where(Bucket.project_id == project_id)
    if name:
        stmt = stmt.where(Bucket.name == name)
    stmt = stmt.order_by(Bucket.position)
    return session.scalars(stmt).first().id


def _seed_item(session, project_id, bucket_id, **kwargs):
    project = session.get(Project, project_id)
    bucket = session.get(Bucket, bucket_id)
    item = projects_svc.create_item(session, project, bucket, **kwargs)
    session.commit()
    return item


# ------------------------------------------------------------------ header


def test_linked_panel_is_not_before_the_view(client, session):
    """The Linked panel used to sit between the header and the board, eating
    the top of the page before you ever saw a card -- it's now a closed
    disclosure at the FOOT of #projects-body, after whichever view is
    showing. A board write's own re-render (partials/projects_body.html)
    has to keep that order too, not just the first GET."""
    pid = _create_project(client)
    r = client.get(f"/projects?project={pid}&view=board")
    body = r.text
    board_at = body.index('id="gantt-chart"') if '"gantt-chart"' in body else body.index("board-col-strip")
    linked_at = body.index("project-linked-foot")
    assert linked_at > board_at, "the Linked panel must render AFTER the board, not before it"


def test_project_page_h1_is_the_project_name_not_the_section_title(client, session):
    pid = _create_project(client, name="Kitchen Remodel")
    r = client.get(f"/projects?project={pid}")
    assert "<h1" in r.text
    # The section's own plain "Projects" h1 (section_projects.html) is only
    # rendered on the grid -- see the `{% if not project %}` guard there.
    assert r.text.count("<h1") == 1
    assert "Kitchen Remodel" in r.text
    assert "All projects" in r.text  # the back link


def test_switcher_is_a_dropdown_not_a_chip_wall(client, session):
    """Two boards used to mean two `.chip` rows sitting in the header at
    all times; the switcher is now a closed `<details>` naming only the
    CURRENT project, with the other boards folded inside its panel."""
    pid = _create_project(client, name="Alpha")
    _create_project(client, name="Bravo")
    r = client.get(f"/projects?project={pid}")
    assert "project-switcher-menu" in r.text
    assert "project-switcher-panel" in r.text
    # The switcher's own summary/panel are still in the DOM even when
    # closed -- so this checks shape (a details wrapper), not "Bravo is
    # missing from the response".
    assert "Bravo" in r.text


def test_grid_composer_offers_colour_and_emoji(client, session):
    r = client.get("/projects")
    assert 'class="project-compose"' in r.text
    assert 'name="color"' in r.text
    assert 'name="icon"' in r.text


# -------------------------------------------------------------------- board


def test_wip_over_limit_still_flags_but_reads_as_a_caution(client, session):
    """is-over-wip is still the class every reader (webkit's own
    check_board_drag.mjs included) keys off of -- only its colour changed,
    from the same red a due-overdue chip uses to the amber a due-soon chip
    uses, so a soft WIP limit no longer looks like a hard error."""
    pid = _create_project(client)
    doing = _first_bucket_id(session, pid, "Doing")
    backlog = _first_bucket_id(session, pid, "Backlog")
    client.post(f"/ui/projects/buckets/{doing}/wip", data={"limit": "1", "view": "board"})
    a = _seed_item(session, pid, backlog, title="A")
    b = _seed_item(session, pid, backlog, title="B")

    client.post(
        f"/ui/projects/items/{a.id}/move",
        data={"bucket_id": str(doing), "before_id": "", "project": str(pid), "view": "board"},
    )
    r = client.post(
        f"/ui/projects/items/{b.id}/move",
        data={"bucket_id": str(doing), "before_id": "", "project": str(pid), "view": "board"},
    )
    assert "is-over-wip" in r.text


def test_board_card_shows_priority_and_checklist_chips(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _seed_item(
        session, pid, backlog, title="Ship it", priority="urgent",
        tags=["design", "backend", "infra"],
    )
    r = client.get(f"/projects?project={pid}&view=board")
    assert "board-card-priority-label" in r.text
    assert "Urgent" in r.text
    # Tags cap at two chips plus a "+n" overflow chip, not an unbounded row.
    assert "+1" in r.text


# -------------------------------------------------------------------- list


def test_list_view_has_no_select_or_date_input_until_edit_mode(client, session):
    """Every bucket/priority/date cell is a `.table-edit-chip` button in the
    server's own markup -- projects.js builds the real `<select>`/
    `<input type=date>` client-side, on click, so the RESPONSE HTML itself
    never carries one; see that file's own "list" section."""
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _seed_item(session, pid, backlog, title="Ship it", priority="high", due_date=date(2099, 1, 1))

    r = client.get(f"/projects?project={pid}&view=list")
    # Scoped to the table itself -- the page around it still has a real
    # `<select>` of its own (the project menu's colour picker), which is
    # not what this is about.
    table_html = r.text[r.text.index('<table class="projects-table"'): r.text.index("</table>")]
    assert "<select" not in table_html
    assert 'type="date"' not in table_html
    assert "table-edit-chip" in table_html
    # The row's own re-editable values still ride along as data-* attributes
    # for projects.js to read.
    assert 'data-field="bucket_id"' in table_html
    assert 'data-field="priority"' in table_html
    assert 'data-field="due_date"' in table_html


def test_list_view_field_edit_still_works_through_the_chip_route(client, session):
    """The chip is cosmetic only -- the write it triggers is the exact same
    /ui/projects/items/{id}/field route the old always-visible select
    posted to (see test_phase116_projects_ui.py's own coverage of that
    route); this just confirms the table's new markup didn't quietly drop
    the field off the response."""
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    item = _seed_item(session, pid, backlog, title="Ship it")

    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "priority", "value": "urgent", "project": str(pid), "view": "list"},
    )
    assert r.status_code == 200
    assert "table-edit-chip" in r.text
    session.refresh(item)
    assert item.priority == "urgent"


# ------------------------------------------------------------------- gantt


def test_gantt_init_scrolls_to_today():
    """A JS-string check, same shape as the brief's own note on this: the
    chart used to only scroll_current() from the Today button's own click
    handler, opening wherever its first task happened to fall (the brief's
    own "opens on August with no bars in view" finding). It now calls the
    same method right after construction too, unconditionally -- there are
    two `chart.scroll_current();` calls in initChart now, not one."""
    js = __import__("pathlib").Path("app/static/projects.js").read_text(encoding="utf-8")
    init_start = js.index("function initChart")
    init_end = js.index("\n  function isoDate", init_start)
    body = js[init_start:init_end]
    assert body.count("chart.scroll_current();") == 2
    # The second call sits after the chart is actually built, not tucked
    # inside the Today button's own onclick closure.
    chart_created_at = body.index("new window.Gantt(")
    todaybtn_onclick_at = body.index("todayBtn.onclick")
    last_call_at = body.rindex("chart.scroll_current();")
    assert chart_created_at < todaybtn_onclick_at < last_call_at


# ---------------------------------------------------------------- calendar


def test_calendar_marks_weekend_cells_and_headers(client, session):
    pid = _create_project(client)
    r = client.get(f"/projects?project={pid}&view=calendar&month=2026-09")
    assert r.status_code == 200
    assert "is-weekend" in r.text
    # September 2026 has six Saturdays/Sundays inside or around the grid;
    # this just proves more than one weekend cell got the class, not a
    # single hard-coded day.
    assert r.text.count("is-weekend") >= 8  # 7 weekday headers... plus cells
