"""Phase 116: the Projects UI -- section, project list, kanban board, table
view, and the item editor strip.

Slice 3A (phase 111) built the model and service layer: a project item IS a
Note (kind="item") plus a ProjectItem row (see app/services/projects.py's
own module docstring). This module proves the UI wired on top of that in
slice 3B behaves per BRIEF_3B_projects_ui.md -- the section renders, a board
comes with three seeded columns, "+ Add"/move/field writes work the way the
Notes wall's own equivalents do, an item stays off /notes the same way a
template stays off it, and every reader that extends hidden-tags to Notes
(search, the badge, the homepage card) extends it to Projects too.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import delete, select

from app.models import Bucket, Note, Project, ProjectItem
from app.services import projects as projects_svc


@pytest.fixture(autouse=True)
def _empty_boards(session):
    """The `client` fixture is session-scoped over one database (see
    conftest.py) -- every board from every other test file would otherwise
    still be sitting there, so a "three default columns" or "one project on
    the switcher" assertion would depend on execution order. Deleting Project
    cascades Bucket/ProjectItem at the DB level (models.py's own
    ondelete=CASCADE); it does NOT delete the underlying Note rows (a Note
    has no FK back to Project -- see services/projects.py's delete_project()
    docstring for exactly this), which is fine here since nothing in this
    file asserts a global note count."""
    session.execute(delete(Project))
    session.commit()
    yield


def _create_project(client, name="Launch"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    location = r.headers["location"]
    return int(location.split("project=")[1].split("&")[0])


def _add_item(client, project_id, bucket_id):
    """Exercises the real "+ Add" route (/ui/notes/start's kind=item branch)
    -- always an empty card, exactly like "Start a note"; see
    ui_start_note in ui.py. Tests that need a specific title/tags/due date
    use _seed_item below instead, straight through the service layer, the
    same way test_phase23_posts.py seeds through the API rather than the UI
    when the UI isn't what's under test."""
    data = {"kind": "item", "project_id": str(project_id), "bucket_id": str(bucket_id)}
    r = client.post("/ui/notes/start", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    location = r.headers["location"]
    assert location.startswith(f"/projects?project={project_id}&item=")
    return int(location.split("item=")[1])


def _seed_item(session, project_id, bucket_id, *, title=None, tags=None, due_date=None, priority="none"):
    project = session.get(Project, project_id)
    bucket = session.get(Bucket, bucket_id)
    item = projects_svc.create_item(
        session, project, bucket, title=title, tags=tags, due_date=due_date, priority=priority,
    )
    session.commit()
    return item.note_id


def _first_bucket_id(session, project_id, name=None):
    stmt = select(Bucket).where(Bucket.project_id == project_id)
    if name:
        stmt = stmt.where(Bucket.name == name)
    stmt = stmt.order_by(Bucket.position)
    return session.scalars(stmt).first().id


# --------------------------------------------------------------- section


def test_projects_section_is_seeded(client):
    r = client.get("/projects")
    assert r.status_code == 200
    assert "Projects" in r.text


def test_new_project_gets_three_default_buckets(client, session):
    pid = _create_project(client)
    r = client.get(f"/projects?project={pid}")
    assert r.status_code == 200
    for name in ("Backlog", "Doing", "Done"):
        assert name in r.text
    buckets = session.scalars(select(Bucket).where(Bucket.project_id == pid)).all()
    assert len(buckets) == 3
    assert any(b.is_done for b in buckets)


def test_project_list_shows_a_created_project(client):
    _create_project(client, name="Kitchen remodel")
    r = client.get("/projects")
    assert "Kitchen remodel" in r.text


# ------------------------------------------------------------------ items


def test_add_creates_an_item_note_that_never_appears_on_notes(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid, "Backlog")
    note_id = _add_item(client, pid, bucket_id)

    note = session.get(Note, note_id)
    assert note is not None
    assert note.kind == "item"

    wall = client.get("/notes").text
    assert f"note-{note_id}" not in wall

    # But it does open on the board it was created on.
    r = client.get(f"/projects?project={pid}&item={note_id}")
    assert r.status_code == 200
    assert 'id="item-strip"' in r.text


def test_notes_deep_link_to_an_item_redirects_to_projects(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid, "Backlog")
    note_id = _add_item(client, pid, bucket_id)

    r = client.get(f"/notes?note={note_id}", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == f"/projects?project={pid}&item={note_id}"


def test_move_reorders_and_flags_over_wip(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    doing = _first_bucket_id(session, pid, "Doing")
    client.post(f"/ui/projects/buckets/{doing}/wip", data={"limit": "1", "view": "board"})

    # _add_item returns the ITEM'S NOTE id (that's what "+ Add"'s own
    # redirect names -- see ui_start_note) -- the move route below takes the
    # ProjectItem's own id instead (same id a board card's own
    # data-item-id carries, see partials/projects_board.html), so each has
    # to be looked up separately.
    note_a = _add_item(client, pid, backlog)
    note_b = _add_item(client, pid, backlog)
    item_a = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_a)).one()
    item_b = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_b)).one()

    r1 = client.post(
        f"/ui/projects/items/{item_a.id}/move",
        data={"bucket_id": str(doing), "before_id": "", "project": str(pid), "view": "board"},
    )
    assert r1.status_code == 200
    assert "is-over-wip" not in r1.text  # exactly at the limit, not over it

    r2 = client.post(
        f"/ui/projects/items/{item_b.id}/move",
        data={"bucket_id": str(doing), "before_id": "", "project": str(pid), "view": "board"},
    )
    assert "is-over-wip" in r2.text

    session.refresh(item_a)
    assert item_a.bucket_id == doing
    assert item_a.done_at is None  # Doing is not the Done column


def test_moving_into_the_done_column_stamps_done_at(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    done = _first_bucket_id(session, pid, "Done")
    note_id = _add_item(client, pid, backlog)
    item = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_id)).one()

    client.post(
        f"/ui/projects/items/{item.id}/move",
        data={"bucket_id": str(done), "before_id": "", "project": str(pid), "view": "board"},
    )
    session.refresh(item)
    assert item.done_at is not None


# ------------------------------------------------------------------- field


def test_field_route_sets_priority_and_due_without_bumping_note_updated_at(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _add_item(client, pid, backlog)
    item = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_id)).one()
    note_before = session.get(Note, note_id)
    updated_before = note_before.updated_at

    r = client.post(f"/ui/projects/items/{item.id}/field", data={"field": "priority", "value": "high"})
    assert r.status_code == 200
    assert 'id="item-strip"' in r.text

    r2 = client.post(f"/ui/projects/items/{item.id}/field", data={"field": "due_date", "value": "2099-01-01"})
    assert r2.status_code == 200

    session.refresh(item)
    assert item.priority == "high"
    assert item.due_date.isoformat() == "2099-01-01"

    note_after = session.get(Note, note_id)
    session.refresh(note_after)
    assert note_after.updated_at == updated_before, "a project-only field must not touch the note's own updated_at"


def test_field_route_from_the_table_re_renders_the_whole_board(client, session):
    """Unlike the editor strip's own bare POST, a table row's edit carries
    `project`/`view` -- see ui_set_item_field's own docstring for why that's
    the switch between the two response shapes."""
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _seed_item(session, pid, backlog, title="Ship it")
    item = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_id)).one()

    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "priority", "value": "urgent", "project": str(pid), "view": "list"},
    )
    assert r.status_code == 200
    assert 'id="projects-body"' in r.text
    assert "Ship it" in r.text


# -------------------------------------------------------------------- list


def test_list_view_sorts_by_title(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _seed_item(session, pid, backlog, title="Zebra")
    _seed_item(session, pid, backlog, title="Apple")

    r = client.get(f"/projects?project={pid}&view=list&sort=title&dir=asc")
    assert r.status_code == 200
    assert r.text.index("Apple") < r.text.index("Zebra")


# ------------------------------------------------------------------- pulse


def test_pulse_shape(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _add_item(client, pid, backlog)

    r = client.get(f"/ui/projects/{pid}/pulse")
    assert r.status_code == 200
    data = r.json()
    assert set(("count", "latest_id", "latest_updated_at")) <= set(data.keys())
    assert data["count"] >= 1


# ------------------------------------------------------------------- badge


def test_badge_counts_overdue_items(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _seed_item(session, pid, backlog, due_date=date(2000, 1, 1))
    item = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_id)).one()

    # The sidebar's own nav_list.html reads badges.get(slug, 0); _badges() in
    # ui.py is what fills it in -- confirm it agrees there is an overdue item.
    from app.routers.ui import _badges
    badges = _badges(session)
    assert badges.get("projects", 0) >= 1
    overdue = projects_svc.overdue(session)
    assert any(i["id"] == item.id for i in overdue)


# --------------------------------------------------------------- homepage


def test_homepage_projects_card_lists_due_items(client, session):
    from datetime import timedelta

    pid = _create_project(client, name="Due Soon Board")
    backlog = _first_bucket_id(session, pid, "Backlog")
    soon = date.today() + timedelta(days=2)
    _seed_item(session, pid, backlog, title="Renew passport", due_date=soon)

    # The homepage feed lists the PROJECT (a card is not a feed row of its
    # own; it counts as opening its project), with its open-item count.
    r = client.get("/ui/home/feed")
    assert r.status_code == 200
    assert "Due Soon Board" in r.text
    assert "open item" in r.text


# ------------------------------------------------------------------- search


def test_search_all_json_includes_items_and_projects(client, session):
    pid = _create_project(client, name="Unique Search Board")
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _seed_item(session, pid, backlog, title="Findable Card Xyzzy")

    r = client.get("/ui/search", params={"q": "Xyzzy", "kind": "all", "format": "json"})
    assert r.status_code == 200
    rows = r.json()
    assert any(row["kind"] == "item" and row["id"] == note_id for row in rows)

    r2 = client.get("/ui/search", params={"q": "Unique Search Board", "kind": "all", "format": "json"})
    rows2 = r2.json()
    assert any(row["kind"] == "project" and row["id"] == pid for row in rows2)


def test_search_items_json_matches_the_notes_link_picker_shape(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _seed_item(session, pid, backlog, title="Card For Picker")

    r = client.get("/ui/search", params={"q": "Card For Picker", "kind": "items", "format": "json"})
    assert r.status_code == 200
    assert {"id": note_id, "title": "Card For Picker"} in r.json()


# -------------------------------------------------------------- hidden tags


def _hide_tag(client, tag):
    client.post(
        "/ui/settings/device",
        data={"hidden_sections": [], "hidden_note_tags": tag, "device_name": ""},
        follow_redirects=False,
    )


def _clear_device_cookie(client):
    client.cookies.clear()


def test_hidden_tag_hides_a_card_everywhere(client, session):
    from datetime import timedelta

    pid = _create_project(client, name="Hidden Tag Board")
    backlog = _first_bucket_id(session, pid, "Backlog")
    soon = date.today() + timedelta(days=2)
    note_id = _seed_item(
        session, pid, backlog, title="Secret Card Wobble", tags=["personal"], due_date=soon,
    )

    # A positive control first: with nothing hidden, the card shows up
    # everywhere -- otherwise a broken template that never rendered the
    # title at all would make every "not in" assertion below pass for the
    # wrong reason.
    assert "Secret Card Wobble" in client.get(f"/projects?project={pid}&view=board").text
    assert "Secret Card Wobble" in client.get(f"/projects?project={pid}&view=list").text
    search_before = client.get(
        "/ui/search", params={"q": "Secret Card Wobble", "kind": "all", "format": "json"}
    ).json()
    assert any(row["id"] == note_id for row in search_before)

    try:
        _hide_tag(client, "personal")

        board = client.get(f"/projects?project={pid}&view=board").text
        assert "Secret Card Wobble" not in board

        table = client.get(f"/projects?project={pid}&view=list").text
        assert "Secret Card Wobble" not in table

        search = client.get(
            "/ui/search", params={"q": "Secret Card Wobble", "kind": "all", "format": "json"}
        ).json()
        assert not any(row["id"] == note_id for row in search)

        # The homepage feed never lists a card by title, hidden tag or not.
        assert "Secret Card Wobble" not in client.get("/ui/home/feed").text
    finally:
        _clear_device_cookie(client)


def test_hidden_tag_drops_an_overdue_card_from_the_badge(session):
    """Same courtesy as the board/list/search/home test above, applied to
    the sidebar badge -- see _badges() in ui.py."""
    from app.routers.ui import _badges

    project = projects_svc.create_project(session, name="Badge Hide Board")
    bucket = session.scalars(
        select(Bucket).where(Bucket.project_id == project.id).order_by(Bucket.position)
    ).first()
    projects_svc.create_item(
        session, project, bucket, title="Overdue Hidden Thing",
        tags=["personal"], due_date=date(2000, 1, 1),
    )
    session.commit()

    visible = _badges(session, [])
    hidden = _badges(session, ["personal"])
    assert visible.get("projects", 0) >= 1
    assert hidden.get("projects", 0) < visible.get("projects", 0)
