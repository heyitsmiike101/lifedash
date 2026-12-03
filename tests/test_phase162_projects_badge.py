"""Phase 162: the Projects rail's overdue badge had the exact same staleness
bug Posts' own unseen badge had before slice 14B (note #47) -- `_badges()` in
ui.py only ever runs on a full page render, so the number sat frozen while a
board was open: finish an overdue card, push its due date out, delete it, and
the rail didn't move until the next navigation.

Same fix, same shape: the board's own body response (`_projects_response`,
covering both a write's own re-render and the pulse GET pulse.js's apply()
refetches) now carries the sidebar's Projects badge as an `hx-swap-oob` tail,
built from `projects_svc.overdue()` -- the SAME global, hidden-tags-aware
call `_badges()` itself makes, so a full render and an OOB swap can never
disagree.

This module does NOT chase the two staleness gaps the slice's own brief
calls out as deliberately left alone: a card crossing into "overdue" purely
because midnight passed, and a write on some OTHER board than the one open
in this tab. Both are documented in _projects_response's own docstring
instead of "fixed" with a timer.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from sqlalchemy import delete, select

from app.models import Bucket, Project, ProjectItem
from app.services import projects as projects_svc


@pytest.fixture(autouse=True)
def _empty_boards(session):
    """Same convention test_phase116_projects_ui.py's own `_empty_boards`
    uses -- the `client` fixture is session-scoped, so a board left behind by
    another test file would otherwise pollute this file's own overdue count."""
    session.execute(delete(Project))
    session.commit()
    yield
    session.execute(delete(Project))
    session.commit()


def _create_project(client, name="Badge Board"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    location = r.headers["location"]
    return int(location.split("project=")[1].split("&")[0])


def _bucket_id(session, project_id, name):
    return session.scalars(
        select(Bucket).where(Bucket.project_id == project_id, Bucket.name == name)
    ).one().id


def _seed_overdue_item(session, project_id, bucket_id, *, title="Overdue Card", tags=None):
    project = session.get(Project, project_id)
    bucket = session.get(Bucket, bucket_id)
    item = projects_svc.create_item(
        session, project, bucket, title=title, tags=tags, due_date=date(2000, 1, 1),
    )
    session.commit()
    return item


def _badge_span(html):
    match = re.search(
        r'<span id="sidebar-badge-projects" hx-swap-oob="true"[^>]*>([^<]*)</span>', html,
    )
    assert match is not None, html
    return match.group(0), match.group(1).strip()


# ---------------------------------------------------------------- the count


def test_the_board_body_carries_the_badge_oob_with_the_global_overdue_count(client, session):
    pid = _create_project(client)
    backlog = _bucket_id(session, pid, "Backlog")
    _seed_overdue_item(session, pid, backlog)

    # A second board's own overdue card, to prove the count is GLOBAL --
    # across every board, not scoped to the one open here -- the same
    # contract _badges()/projects_svc.overdue() already keep.
    pid2 = _create_project(client, name="Second Board")
    backlog2 = _bucket_id(session, pid2, "Backlog")
    _seed_overdue_item(session, pid2, backlog2, title="Other Board's Overdue Card")

    body = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
    span, count = _badge_span(body)
    assert count == "2"
    assert 'class="badge"' in span


def test_the_badge_is_absent_not_zero_when_nothing_is_overdue(client, session):
    pid = _create_project(client)
    body = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
    span, count = _badge_span(body)
    assert count == ""
    assert 'class="badge badge-empty"' in span


def test_a_hidden_tagged_overdue_item_does_not_count(client, session):
    pid = _create_project(client)
    backlog = _bucket_id(session, pid, "Backlog")
    _seed_overdue_item(session, pid, backlog, tags=["private"])

    client.cookies.set(
        "lifedash_view",
        '{"hidden_sections": [], "hidden_note_tags": ["private"]}',
    )
    try:
        body = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
        span, count = _badge_span(body)
        assert count == ""
        assert 'class="badge badge-empty"' in span
    finally:
        client.cookies.clear()


# --------------------------------------------------------- the badge, live


def test_completing_an_overdue_item_moves_the_number_in_the_next_board_response(client, session):
    pid = _create_project(client)
    backlog = _bucket_id(session, pid, "Backlog")
    done_bucket = _bucket_id(session, pid, "Done")
    item = _seed_overdue_item(session, pid, backlog)

    before = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
    assert _badge_span(before)[1] == "1"

    # Dragging the card into the Done column stamps done_at (move_item, see
    # services/projects.py), which drops it out of overdue() -- the same
    # write projects.js's own Sortable onEnd posts here.
    r = client.post(
        f"/ui/projects/items/{item.id}/move",
        data={"bucket_id": done_bucket, "project": pid, "view": "board"},
    )
    assert r.status_code == 200
    assert _badge_span(r.text)[1] == ""


def test_rescheduling_an_overdue_item_moves_the_number_in_the_next_board_response(client, session):
    pid = _create_project(client)
    backlog = _bucket_id(session, pid, "Backlog")
    item = _seed_overdue_item(session, pid, backlog)

    before = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
    assert _badge_span(before)[1] == "1"

    future = (date.today() + timedelta(days=7)).isoformat()
    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "due_date", "value": future, "project": pid, "view": "list"},
    )
    assert r.status_code == 200
    assert _badge_span(r.text)[1] == ""


def test_deleting_an_overdue_item_moves_the_number_on_the_next_pulse_refetch(client, session):
    """Unlike move/field, ui_delete_item is a full-page redirect (same as
    archiving a project) -- it never runs through _projects_response itself.
    The card's still gone from the board the redirect lands back on, so the
    very next re-render (here, pulse.js's own GET) is where the count moves;
    confirming that keeps this test honest about which route actually carries
    the OOB tail rather than asserting one that doesn't."""
    pid = _create_project(client)
    backlog = _bucket_id(session, pid, "Backlog")
    item = _seed_overdue_item(session, pid, backlog)

    before = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
    assert _badge_span(before)[1] == "1"

    r = client.post(
        f"/ui/projects/items/{item.id}/delete", headers={"HX-Request": "true"},
    )
    assert r.status_code == 204
    assert r.headers["HX-Redirect"] == f"/projects?project={pid}"

    after = client.get(f"/ui/projects/{pid}/body?view=board", headers={"HX-Request": "true"}).text
    assert _badge_span(after)[1] == ""


# ------------------------------------------------------- the grid has no pulse


def test_the_grid_has_no_pulse_host_so_the_badge_cannot_move_there(client, session):
    """projects_body.html's own comment: `data-pulse-*` only appears once a
    project is open -- the grid has nothing moving fast enough to poll for.
    Confirms that stays true: the grid's own #projects-body carries no
    data-pulse-url, so nothing on /projects (no project open) can ever
    refresh this badge short of a full page navigation. This is the same
    "not fully live" fact the brief asks to be stated, not fixed."""
    pid = _create_project(client)
    backlog = _bucket_id(session, pid, "Backlog")
    _seed_overdue_item(session, pid, backlog)

    grid = client.get("/projects").text
    assert 'id="projects-body"' in grid
    assert "data-pulse-url" not in grid
