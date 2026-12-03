"""Phase 117: Projects' Gantt and Calendar views.

Slices 3A/3B (phases 111/116) built the model, service layer and the
Board/List views; services/projects.py's own gantt_rows()/calendar() already
shipped in 3B as data-ready stubs (see partials/projects_view_stub.html,
retired by this slice). This module proves the two remaining views per
BRIEF_3C_gantt_calendar.md: the Gantt JSON feed's shape, the date-drag write
route, the Gantt zoom mode persisting per device, and the Calendar's own
server-rendered month grid -- plus that the vendored chart library only ever
loads on Projects.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import delete

from app.models import Project
from app.services import projects as projects_svc
from app.util import local_today

# custom_class's "overdue" vs "" split (services/projects.py::_due_status)
# reads local_today() at REQUEST time, so any fixture whose expected class
# depends on being before/after "now" has to be computed inside the test
# body (not once at collection time, and not baked into a module constant)
# -- see fc48fd7's fix of the same drift on the home/due-label tests.


@pytest.fixture(autouse=True)
def _empty_boards(session):
    """Same reasoning as test_phase116_projects_ui.py's own fixture: the
    `client` fixture is session-scoped over one database, so a leftover
    board from another test file would make "42 cells, one item on its due
    date" depend on execution order."""
    session.execute(delete(Project))
    session.commit()
    yield


def _create_project(client, name="Launch"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("project=")[1].split("&")[0])


def _first_bucket_id(session, project_id):
    from sqlalchemy import select as _select

    from app.models import Bucket
    return session.scalars(
        _select(Bucket).where(Bucket.project_id == project_id).order_by(Bucket.position)
    ).first().id


def _seed_item(session, project_id, bucket_id, **kwargs):
    project = session.get(Project, project_id)
    from app.models import Bucket
    bucket = session.get(Bucket, bucket_id)
    item = projects_svc.create_item(session, project, bucket, **kwargs)
    session.commit()
    return item


# --------------------------------------------------------------- gantt.json


def test_gantt_json_shapes_dated_items_as_tasks(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    # Both dates land safely in the future -- the "" custom_class assertion
    # below requires the item not be overdue against local_today(), so a
    # calendar-pinned date would eventually pass and flip that assertion.
    # local_today() is called HERE, inside the test, not at collection time,
    # so it reflects whatever clock the item and the assertion are both
    # judged against.
    start = local_today() + timedelta(days=30)
    due = start + timedelta(days=4)
    item = _seed_item(
        session, pid, bucket_id, title="Ship it",
        start_date=start, due_date=due,
    )

    r = client.get(f"/ui/projects/{pid}/gantt.json")
    assert r.status_code == 200
    body = r.json()
    assert len(body["tasks"]) == 1
    task = body["tasks"][0]
    assert task["id"] == str(item.id)
    assert task["name"] == "Ship it"
    assert task["start"] == start.isoformat()
    assert task["end"] == due.isoformat()
    assert task["progress"] == 0
    assert task["dependencies"] == ""
    assert task["custom_class"] == ""
    assert task["priority"] == "none"
    assert task["bucket"] == "Backlog"
    assert body["unscheduled"] == []
    assert "today" in body


def test_an_item_with_one_date_gets_a_one_day_bar(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    _seed_item(session, pid, bucket_id, title="Deadline only", due_date=date(2026, 9, 10))

    body = client.get(f"/ui/projects/{pid}/gantt.json").json()
    task = body["tasks"][0]
    assert task["start"] == task["end"] == "2026-09-10"


def test_an_undated_item_is_unscheduled_not_a_task(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Someday")

    body = client.get(f"/ui/projects/{pid}/gantt.json").json()
    assert body["tasks"] == []
    assert [u["id"] for u in body["unscheduled"]] == [item.id]


def test_a_dependency_shows_up_as_a_comma_string(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    blocker = _seed_item(session, pid, bucket_id, title="First", start_date=date(2026, 9, 1), due_date=date(2026, 9, 2))
    blocked = _seed_item(session, pid, bucket_id, title="Second", start_date=date(2026, 9, 3), due_date=date(2026, 9, 4))
    projects_svc.add_dependency(session, blocker, blocked)
    session.commit()

    body = client.get(f"/ui/projects/{pid}/gantt.json").json()
    by_id = {t["id"]: t for t in body["tasks"]}
    assert by_id[str(blocked.id)]["dependencies"] == str(blocker.id)
    assert by_id[str(blocker.id)]["dependencies"] == ""


@pytest.mark.parametrize("milestone,due_offset_days,expected", [
    # A real-calendar past date is safe forever here -- it can only get
    # further overdue as the clock advances. Given as a day count too, for
    # symmetry with the other two rows and to keep the seeded value entirely
    # inside the test body (see below).
    (False, -2000, "overdue"),
    # The milestone branch short-circuits before the overdue check in
    # gantt_rows(), so this one is clock-agnostic too -- kept relative
    # anyway for symmetry with the case right below it.
    (True, 90, "milestone"),
    # This one DOES need to float: "" requires the item not be overdue.
    (False, 90, ""),
])
def test_custom_class_reflects_item_state(client, session, milestone, due_offset_days, expected):
    # local_today() is read HERE (inside the test), not baked into the
    # parametrize table at collection time, so the seeded due date and the
    # app's own overdue judgement are always computed against the same
    # clock -- see the module docstring note above.
    due = local_today() + timedelta(days=due_offset_days)
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    _seed_item(
        session, pid, bucket_id, title="X", milestone=milestone,
        start_date=due, due_date=due,
    )

    body = client.get(f"/ui/projects/{pid}/gantt.json").json()
    assert body["tasks"][0]["custom_class"] == expected


def test_a_done_item_gets_the_done_class(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Finished", start_date=date(2026, 9, 1), due_date=date(2026, 9, 2))
    from app.models import utcnow
    item.done_at = utcnow()
    session.commit()

    body = client.get(f"/ui/projects/{pid}/gantt.json").json()
    assert body["tasks"][0]["custom_class"] == "done"


def test_gantt_json_excludes_a_hidden_tagged_item(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    _seed_item(
        session, pid, bucket_id, title="Secret", tags=["personal"],
        start_date=date(2026, 9, 1), due_date=date(2026, 9, 2),
    )
    client.post("/ui/settings/device", data={"hidden_note_tags": "personal"}, follow_redirects=False)

    body = client.get(f"/ui/projects/{pid}/gantt.json").json()
    assert body["tasks"] == []

    # Clean up this device's hidden tags so later tests in the suite (which
    # share the session-scoped client) aren't hiding anything unexpected.
    client.post("/ui/settings/device", data={"hidden_note_tags": ""}, follow_redirects=False)


# --------------------------------------------------------------- item dates


def test_dragging_a_bar_stamps_both_dates(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Movable")

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={"start_date": "2026-09-10", "due_date": "2026-09-12"},
    )
    assert r.status_code == 200
    assert r.json()["start_date"] == "2026-09-10"
    assert r.json()["due_date"] == "2026-09-12"

    session.refresh(item)
    assert item.start_date == date(2026, 9, 10)
    assert item.due_date == date(2026, 9, 12)


def test_start_after_due_is_rejected(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Backwards")

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={"start_date": "2026-09-12", "due_date": "2026-09-10"},
    )
    assert r.status_code == 422


def test_a_malformed_date_is_rejected(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Bad date")

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={"start_date": "not-a-date", "due_date": ""},
    )
    assert r.status_code == 422


def test_keep_duration_shifts_start_to_match_the_new_due_date(client, session):
    """The Calendar's own drag-to-reschedule (slice 5C) sends only due_date
    plus keep_duration=1 -- projects.js's calendar Sortable group -- and the
    matching start_date shift has to happen HERE, server-side, off the
    item's OWN prior start/due, not be trusted from the client: two chips
    dragged back to back would otherwise need to see each other's write to
    shift correctly, which only the server can actually guarantee."""
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(
        session, pid, bucket_id, title="Reschedule me",
        start_date=date(2026, 9, 10), due_date=date(2026, 9, 12),
    )

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={"due_date": "2026-09-20", "keep_duration": "1"},
    )
    assert r.status_code == 200
    assert r.json()["due_date"] == "2026-09-20"
    # The 2-day span (10th -> 12th) is preserved: start shifts by the same
    # 8 days the due date just moved, landing on the 18th, not merely
    # "some date before the 20th".
    assert r.json()["start_date"] == "2026-09-18"

    session.refresh(item)
    assert item.start_date == date(2026, 9, 18)
    assert item.due_date == date(2026, 9, 20)


def test_keep_duration_with_no_prior_dates_just_sets_due(client, session):
    """Nothing to preserve a span FROM -- an item with no start/due yet (the
    Unscheduled tray's own kind of card) dragged onto a calendar cell just
    gets that one due_date, same as leaving keep_duration off entirely."""
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Freshly scheduled")

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={"due_date": "2026-09-20", "keep_duration": "1"},
    )
    assert r.status_code == 200
    assert r.json()["due_date"] == "2026-09-20"
    assert r.json()["start_date"] is None


def test_keep_duration_is_ignored_when_start_date_is_also_sent(client, session):
    """The Unscheduled tray's own Schedule button sends BOTH dates plainly
    (see projects_gantt.html) -- keep_duration is a calendar-drag-only
    shape, and an explicit start_date always wins over it rather than the
    two silently fighting over which one sets start_date."""
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(
        session, pid, bucket_id, title="Explicit both",
        start_date=date(2026, 9, 1), due_date=date(2026, 9, 3),
    )

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={"start_date": "2026-09-05", "due_date": "2026-09-20", "keep_duration": "1"},
    )
    assert r.status_code == 200
    assert r.json()["start_date"] == "2026-09-05"
    assert r.json()["due_date"] == "2026-09-20"


def test_scheduling_from_the_unscheduled_tray_re_renders_the_board(client, session):
    """The Schedule button (partials/projects_gantt.html) carries `project`
    and `view` -- unlike the chart's own drag, which wants bare JSON back
    (see the two tests above) -- so it gets the whole board fragment instead,
    the same switch ui_set_item_field already makes on `project`."""
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    item = _seed_item(session, pid, bucket_id, title="Tray item")

    r = client.post(
        f"/ui/projects/items/{item.id}/dates",
        data={
            "start_date": "2026-09-04", "due_date": "2026-09-07",
            "project": str(pid), "view": "gantt",
        },
    )
    assert r.status_code == 200
    assert "projects-body" in r.text
    assert "text/html" in r.headers["content-type"]


# ---------------------------------------------------------------- dependencies


def test_adding_a_dependency_from_the_gantt_header_re_renders_the_board(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    a = _seed_item(session, pid, bucket_id, title="A")
    b = _seed_item(session, pid, bucket_id, title="B")

    r = client.post(
        f"/ui/projects/items/{b.id}/deps",
        data={"blocker_id": a.id, "project": pid, "view": "gantt"},
    )
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]

    deps = projects_svc.dependencies_of(session, b)
    assert [d.from_item_id for d in deps["blocked_by"]] == [a.id]


def test_a_cycle_is_a_409(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    a = _seed_item(session, pid, bucket_id, title="A")
    b = _seed_item(session, pid, bucket_id, title="B")
    projects_svc.add_dependency(session, a, b)
    session.commit()

    r = client.post(f"/ui/projects/items/{a.id}/deps", data={"blocker_id": b.id})
    assert r.status_code == 409


def test_removing_a_dependency_via_the_gantt_header(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    a = _seed_item(session, pid, bucket_id, title="A")
    b = _seed_item(session, pid, bucket_id, title="B")
    projects_svc.add_dependency(session, a, b)
    session.commit()

    r = client.post(
        f"/ui/projects/items/{b.id}/deps/{a.id}/delete",
        data={"project": pid, "view": "gantt"},
    )
    assert r.status_code == 200
    deps = projects_svc.dependencies_of(session, b)
    assert deps["blocked_by"] == []


# ------------------------------------------------------------- gantt mode


def test_view_mode_cookie_persists_and_defaults_to_day():
    from app.services import device as device_svc

    assert device_svc.read(None)["gantt_mode"] == "Day"
    raw = device_svc.serialize([], [], "", "board", "Week")
    assert device_svc.read(raw)["gantt_mode"] == "Week"
    # An unrecognised value degrades to the default rather than being trusted --
    # same "nothing from the cookie is trusted for shape" rule every other
    # field in this module follows.
    assert device_svc.read('{"gantt_mode": "Decade"}')["gantt_mode"] == "Day"


def _cookie_value(client, name):
    """Read a cookie straight from the jar, decoded through http.cookies --
    same reasoning (and same trick) as tests/test_phase62_device_default_name.py's
    own helper: `client.cookies.get(name)` answers empty (or, for a JSON value
    with `{`, `"` and `,` in it, mangled) even right after a response that
    demonstrably set the cookie."""
    from http.cookies import SimpleCookie

    for cookie in client.cookies.jar:
        if cookie.name == name:
            jar = SimpleCookie()
            jar.load(f"{name}={cookie.value}")
            return jar[name].value
    return None


def test_setting_gantt_mode_writes_the_cookie(client):
    r = client.post("/ui/projects/gantt-mode", data={"mode": "Week"})
    assert r.status_code == 204
    from app.services import device as device_svc
    assert device_svc.read(_cookie_value(client, "lifedash_view"))["gantt_mode"] == "Week"

    # Reset for later tests in this session-scoped client.
    client.post("/ui/projects/gantt-mode", data={"mode": "Day"})


def test_the_gantt_view_renders_the_saved_mode_as_active(client, session):
    pid = _create_project(client)
    client.post("/ui/projects/gantt-mode", data={"mode": "Month"})
    r = client.get(f"/projects?project={pid}&view=gantt")
    assert r.status_code == 200
    assert 'data-mode="Month"' in r.text
    assert "is-active" in r.text
    client.post("/ui/projects/gantt-mode", data={"mode": "Day"})


# ------------------------------------------------------------------ calendar


def test_calendar_grid_always_has_42_cells(client, session):
    pid = _create_project(client)
    r = client.get(f"/projects?project={pid}&view=calendar&month=2026-09")
    assert r.status_code == 200
    assert r.text.count("calendar-cell") >= 42


def test_calendar_places_an_item_on_its_due_date(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    _seed_item(session, pid, bucket_id, title="Board demo", due_date=date(2026, 9, 15))

    data = projects_svc.calendar(session, session.get(Project, pid), 2026, 9)
    assert "2026-09-15" in data
    assert data["2026-09-15"][0]["title"] == "Board demo"


def test_a_dateless_milestone_shows_on_its_start_date(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    _seed_item(
        session, pid, bucket_id, title="Launch day", milestone=True,
        start_date=date(2026, 9, 20),
    )
    data = projects_svc.calendar(session, session.get(Project, pid), 2026, 9)
    assert data["2026-09-20"][0]["title"] == "Launch day"


def test_prev_and_next_links_carry_the_right_months(client, session):
    pid = _create_project(client)
    r = client.get(f"/projects?project={pid}&view=calendar&month=2026-01")
    assert "month=2025-12" in r.text
    assert "month=2026-02" in r.text

    # December wraps the year forward too.
    r = client.get(f"/projects?project={pid}&view=calendar&month=2026-12")
    assert "month=2026-11" in r.text
    assert "month=2027-01" in r.text


def test_more_than_three_items_on_a_day_shows_a_plus_n_more_link(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    for i in range(4):
        _seed_item(session, pid, bucket_id, title=f"Item {i}", due_date=date(2026, 9, 18))

    r = client.get(f"/projects?project={pid}&view=calendar&month=2026-09")
    assert "+1 more" in r.text
    assert f"due=2026-09-18" in r.text


def test_three_items_on_a_day_shows_no_more_link(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    for i in range(3):
        _seed_item(session, pid, bucket_id, title=f"Item {i}", due_date=date(2026, 9, 19))

    r = client.get(f"/projects?project={pid}&view=calendar&month=2026-09")
    assert "due=2026-09-19" not in r.text


def test_due_query_filters_the_list_view(client, session):
    pid = _create_project(client)
    bucket_id = _first_bucket_id(session, pid)
    _seed_item(session, pid, bucket_id, title="On the day", due_date=date(2026, 9, 18))
    _seed_item(session, pid, bucket_id, title="Different day", due_date=date(2026, 9, 19))

    r = client.get(f"/projects?project={pid}&view=list&due=2026-09-18")
    assert "On the day" in r.text
    assert "Different day" not in r.text


# --------------------------------------------------------------- asset gate


def test_gantt_view_loads_frappe_gantt_with_a_version(client, session):
    pid = _create_project(client)
    r = client.get(f"/projects?project={pid}&view=gantt")
    assert "/static/vendor/frappe-gantt.umd.js?v=" in r.text
    assert "/static/vendor/frappe-gantt.css?v=" in r.text


def test_posts_does_not_load_frappe_gantt(client):
    r = client.get("/posts")
    assert "frappe-gantt" not in r.text
