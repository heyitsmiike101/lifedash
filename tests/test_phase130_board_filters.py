"""Phase 130: Projects board -- filters, swimlanes, bulk move, and a quick
add that works from anywhere (BRIEF_9A_board_filters.md).

services/projects.py's board()/table() learned a `filters=` kwarg (slice
9A) so a pulse refresh honours whatever the filter bar currently shows, not
just a fresh page load; device.py's own lifedash_view cookie learned three
new keys (board_filters, board_group, board_density) alongside the existing
project_view/gantt_mode/posts_sort it already carried, on the same "explicit
choice wins, cookie is only the fallback" contract those already followed.
This module proves: filters actually filter (service level and through the
UI's own query params), the cookie remembers a filter set per project, the
swimlane markup groups cards into lanes with counts, a card dragged across a
priority/assignee lane fires the same /field route a drag always could, the
bulk route moves many cards at once and is refused for an r-only API key
(same shape every other Projects write route already enforces), quick add
creates a real item without opening the editor, the density cookie
persists, hidden tags still win over an active filter, and the speed
test's own `_NEEDS` map for /projects is untouched (only projects.js grew,
no new script tag)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import delete, select, text

from app.models import Bucket, Note, Project, ProjectItem
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import device as device_svc
from app.services import projects as projects_svc
from app.util import local_today


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    """The `session`-only tests below (test_filters_narrow_the_board_and_table
    and friends) never touch `client` directly, so if this module is the
    first thing pytest runs (e.g. an explicit `pytest tests/test_phase130*.py
    tests/test_phase116...` invocation, which is how BRIEF_9A's own run
    command lists it) the session-scoped `client` fixture -- the one that
    actually runs the app's lifespan and therefore create_all -- would never
    fire, and the very first `session.execute(delete(Project))` below dies
    with "no such table: project". Requesting it here, module-scoped but
    over the session-scoped fixture, forces that ordering regardless of
    which other test files have already run."""
    return None


@pytest.fixture(autouse=True)
def _empty_boards(session):
    """Same isolation rule test_phase116_projects_ui.py's own fixture
    documents -- one shared session-scoped database, so a fresh set of
    boards per test file keeps assertions from depending on what an earlier
    file left behind.

    Also cleans up the two API keys this module mints (see
    test_bulk_route_403s_an_r_only_api_key_but_owner_only_ui_is_unaffected and
    test_bulk_update_api_returns_updated_and_requested_counts below) --
    same reasoning as test_phase111_projects_api.py's own _clean_projects
    fixture. Leaving an api_key row behind (even a revoked-nothing, merely
    unused one) makes `require_scope`'s own `any_active_key` check true for
    every OTHER test that runs after this file in the same session-scoped
    client, which is a much louder bug than a stray row: entirely unrelated
    write routes (POST /api/v1/notes, tested nowhere near here) start
    demanding a bearer key nobody in those tests ever sends.
    """
    session.execute(delete(Project))
    session.execute(text("DELETE FROM api_key WHERE name IN ('reader-bulk', 'writer-bulk')"))
    session.execute(text("DELETE FROM actor WHERE handle IN ('reader-bulk', 'writer-bulk')"))
    session.commit()
    yield
    session.execute(delete(Project))
    session.execute(text("DELETE FROM api_key WHERE name IN ('reader-bulk', 'writer-bulk')"))
    session.execute(text("DELETE FROM actor WHERE handle IN ('reader-bulk', 'writer-bulk')"))
    session.commit()


def _cookie_value(client, name):
    """Read a cookie straight from the jar, decoded through http.cookies --
    same trick tests/test_phase117_gantt_calendar.py's own helper uses:
    `client.cookies.get(name)` answers mangled for a JSON value with `{`,
    `"` and `,` in it (every payload this module writes has all three),
    even right after a response that demonstrably set the cookie."""
    from http.cookies import SimpleCookie

    for cookie in client.cookies.jar:
        if cookie.name == name:
            jar = SimpleCookie()
            jar.load(f"{name}={cookie.value}")
            return jar[name].value
    return None


def _mkproject(session, name="Filters"):
    project = projects_svc.create_project(session, name=name)
    session.commit()
    return project


def _bucket(project, name):
    return next(b for b in project.buckets if b.name == name)


def _seed(session, project, bucket, **kwargs):
    item = projects_svc.create_item(session, project, bucket, **kwargs)
    session.commit()
    return item


# ------------------------------------------------------------- service level


def test_filters_narrow_the_board_and_table(session):
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    owner = actors_svc.get_or_create(session, "owner")
    high = _seed(session, project, backlog, title="Fix the roof", priority="high", assignee=owner)
    _seed(session, project, backlog, title="Paint the fence", priority="low")
    session.commit()

    board = projects_svc.board(session, project, filters={"priority": "high"})
    ids = {i["id"] for col in board for i in col["items"]}
    assert ids == {high.id}

    table = projects_svc.table(session, project, filters={"assignee": "owner"})
    assert {r["id"] for r in table} == {high.id}

    by_title = projects_svc.table(session, project, filters={"q": "roof"})
    assert {r["id"] for r in by_title} == {high.id}


def test_due_filter_buckets(session):
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    # table(filters={"due": ...}) buckets against local_today(), the app's
    # display-timezone clock -- not the test runner's date.today(), which
    # can already be tomorrow (UTC) while local_today() (Eastern) is not.
    today = local_today()
    overdue = _seed(session, project, backlog, title="Late", due_date=today - timedelta(days=2))
    soon = _seed(session, project, backlog, title="Soon", due_date=today + timedelta(days=1))
    dateless = _seed(session, project, backlog, title="Someday")
    session.commit()

    assert {r["id"] for r in projects_svc.table(session, project, filters={"due": "overdue"})} == {overdue.id}
    week = {r["id"] for r in projects_svc.table(session, project, filters={"due": "week"})}
    assert overdue.id in week and soon.id in week and dateless.id not in week
    assert {r["id"] for r in projects_svc.table(session, project, filters={"due": "none"})} == {dateless.id}


def test_hidden_tags_still_win_over_an_active_filter(session):
    """A filter narrows what's already visible -- it never resurrects
    something hidden_tags already dropped (see _visible's own docstring)."""
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    _seed(session, project, backlog, title="Secret high", priority="high", tags=["secret"])
    session.commit()

    rows = projects_svc.table(
        session, project, filters={"priority": "high"}, hidden_tags={"secret"},
    )
    assert rows == []


def test_bulk_update_moves_sets_priority_assigns_tags_and_archives(session):
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    doing = _bucket(project, "Doing")
    a = _seed(session, project, backlog, title="A")
    b = _seed(session, project, backlog, title="B")
    session.commit()

    touched = projects_svc.bulk_update(session, [a, b], "move", str(doing.id))
    assert touched == 2
    assert a.bucket_id == doing.id and b.bucket_id == doing.id

    projects_svc.bulk_update(session, [a, b], "priority", "urgent")
    assert a.priority == "urgent" and b.priority == "urgent"

    owner = actors_svc.get_or_create(session, "owner")
    projects_svc.bulk_update(session, [a, b], "assign", "owner")
    assert a.assignee_actor_id == owner.id and b.assignee_actor_id == owner.id

    projects_svc.bulk_update(session, [a, b], "tag", "urgent-fix")
    assert "urgent-fix" in a.note.tags and "urgent-fix" in b.note.tags

    projects_svc.bulk_update(session, [a, b], "archive", "")
    assert a.note.archived and b.note.archived


def test_bulk_update_skips_a_bad_value_instead_of_failing_the_batch(session):
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    a = _seed(session, project, backlog, title="A")
    session.commit()

    touched = projects_svc.bulk_update(session, [a], "move", "999999")
    assert touched == 0
    assert a.bucket_id == backlog.id  # untouched, not raised


# ----------------------------------------------------------------------- UI


def _create_project(client, name="UI Filters"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("project=")[1].split("&")[0])


def test_board_filter_query_params_drop_cards(client, session):
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    backlog = _bucket(project, "Backlog")
    _seed(session, project, backlog, title="Keep me", priority="high")
    _seed(session, project, backlog, title="Drop me", priority="low")

    r = client.get(f"/projects?project={project_id}&view=board&priority=high")
    assert "Keep me" in r.text
    assert "Drop me" not in r.text


def test_the_pulse_refresh_body_honours_the_active_filter(client, session):
    """A drag or an edit re-renders through _projects_response, not
    section_page -- filters have to survive that round-trip via the cookie,
    not just the page that set them (see ui.py's own _projects_response
    docstring)."""
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    backlog = _bucket(project, "Backlog")
    _seed(session, project, backlog, title="Keep me", priority="high")
    _seed(session, project, backlog, title="Drop me", priority="low")

    client.get(f"/projects?project={project_id}")  # mint the device name first
    client.get(f"/projects?project={project_id}&view=board&priority=high")
    r = client.get(f"/ui/projects/{project_id}/body?view=board")
    assert "Keep me" in r.text
    assert "Drop me" not in r.text


def test_the_filter_set_is_remembered_per_device_per_project(client, session):
    project_id = _create_project(client)
    # A device with no name cookie yet skips the filter write on THIS
    # response (see section_page's own "projects" branch comment) because
    # _render is busy minting one at the very same moment -- one plain visit
    # first is what every other per-device preference in this app needs
    # before its own explicit-choice write can land (see the module
    # docstring's "explicit wins, cookie is only the fallback" contract).
    client.get(f"/projects?project={project_id}")
    client.get(f"/projects?project={project_id}&view=board&priority=high&tag=&assignee=&due_status=&q=")
    cookie = _cookie_value(client, device_svc.COOKIE_NAME)
    assert cookie
    stored = device_svc.read(cookie)
    assert stored["board_filters"].get(str(project_id), {}).get("priority") == "high"

    # A second, filter-less navigation to a DIFFERENT board must not see it.
    other_id = _create_project(client, name="Untouched")
    r = client.get(f"/projects?project={other_id}&view=board")
    assert r.status_code == 200
    cookie2 = _cookie_value(client, device_svc.COOKIE_NAME)
    assert device_svc.read(cookie2)["board_filters"].get(str(other_id)) is None


def test_clear_link_empties_the_stored_filter(client, session):
    project_id = _create_project(client)
    client.get(f"/projects?project={project_id}")  # mint the device name first, see the test above
    client.get(f"/projects?project={project_id}&view=board&priority=high&tag=&assignee=&due_status=&q=")
    client.get(f"/projects?project={project_id}&view=board&priority=&tag=&assignee=&due_status=&q=")
    cookie = _cookie_value(client, device_svc.COOKIE_NAME)
    stored = device_svc.read(cookie) if cookie else device_svc.read(None)
    assert str(project_id) not in stored["board_filters"]


def test_group_by_priority_renders_a_lane_per_value_with_a_count(client, session):
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    backlog = _bucket(project, "Backlog")
    _seed(session, project, backlog, title="Urgent one", priority="urgent")
    _seed(session, project, backlog, title="Another urgent", priority="urgent")

    r = client.get(f"/projects?project={project_id}&view=board&group=priority")
    assert 'data-lane-key="urgent"' in r.text
    assert 'class="board-lane-count chip-badge">2<' in r.text


def test_group_by_tag_lane_is_marked_read_only(client, session):
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    backlog = _bucket(project, "Backlog")
    _seed(session, project, backlog, title="Tagged", tags=["roadmap"])

    r = client.get(f"/projects?project={project_id}&view=board&group=tag")
    assert 'data-lane-key="roadmap"' in r.text
    assert "data-lane-readonly" in r.text


def test_drag_across_a_priority_lane_still_posts_the_ordinary_move_route(client, session):
    """projects.js fires an extra /field call client-side before /move on a
    cross-lane drag -- this proves the server side of that contract (the
    /field route itself, already exercised by test_phase116) works the same
    whether or not swimlanes are on, and that /move alone still relocates a
    card regardless of the board's current group_by."""
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    backlog = _bucket(project, "Backlog")
    doing = _bucket(project, "Doing")
    item = _seed(session, project, backlog, title="Movable", priority="low")

    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "priority", "value": "urgent"},
    )
    assert r.status_code == 200
    r = client.post(
        f"/ui/projects/items/{item.id}/move",
        data={"bucket_id": doing.id, "project": project_id, "view": "board"},
    )
    assert r.status_code == 200
    session.refresh(item)
    assert item.priority == "urgent"
    assert item.bucket_id == doing.id


def test_bulk_move_route_moves_every_selected_card(client, session):
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    backlog = _bucket(project, "Backlog")
    doing = _bucket(project, "Doing")
    a = _seed(session, project, backlog, title="A")
    b = _seed(session, project, backlog, title="B")

    r = client.post(
        "/ui/projects/items/bulk",
        data={"ids": f"{a.id},{b.id}", "action": "move", "value": str(doing.id),
              "project": project_id, "view": "board"},
    )
    assert r.status_code == 200
    session.refresh(a)
    session.refresh(b)
    assert a.bucket_id == doing.id and b.bucket_id == doing.id


def test_bulk_route_403s_an_r_only_api_key_but_owner_only_ui_is_unaffected(client, session):
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    item = _seed(session, project, backlog, title="A")

    _, key = api_keys_svc.create_key(
        session, name="reader-bulk", actor=actors_svc.get_or_create(session, "reader-bulk"),
        scopes={"projects": "r"},
    )
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()

    r = client.post(
        f"/api/v1/projects/{project.id}/items/bulk",
        json={"ids": [item.id], "action": "archive"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 403

    # The plain UI route (no API key at all -- this app is LAN-only, no
    # login) is a completely different door and is untouched by that.
    r = client.post(
        "/ui/projects/items/bulk",
        data={"ids": str(item.id), "action": "archive", "value": "",
              "project": project.id, "view": "board"},
    )
    assert r.status_code == 200
    session.refresh(item)
    assert item.note.archived


def test_bulk_update_api_returns_updated_and_requested_counts(client, session):
    project = _mkproject(session)
    backlog = _bucket(project, "Backlog")
    a = _seed(session, project, backlog, title="A")

    _, key = api_keys_svc.create_key(
        session, name="writer-bulk", actor=actors_svc.get_or_create(session, "writer-bulk"),
        scopes={"projects": "rw"},
    )
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()

    r = client.post(
        f"/api/v1/projects/{project.id}/items/bulk",
        json={"ids": [a.id, 999999], "action": "priority", "value": "urgent"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body == {"updated": 1, "requested": 2}


def test_quick_add_creates_an_item_in_the_right_bucket_without_opening_the_editor(client, session):
    project_id = _create_project(client)
    project = session.get(Project, project_id)
    doing = _bucket(project, "Doing")

    r = client.post(
        f"/ui/projects/{project_id}/quick-add",
        data={"title": "Straight onto the board", "bucket_id": str(doing.id), "view": "board"},
    )
    assert r.status_code == 200
    assert "Straight onto the board" in r.text

    item = session.scalar(
        select(ProjectItem).join(ProjectItem.note).where(Note.title == "Straight onto the board")
    )
    assert item is not None
    assert item.bucket_id == doing.id


def test_density_cookie_persists_across_requests(client, session):
    project_id = _create_project(client)
    r = client.post("/ui/projects/density", data={"density": "compact"})
    assert r.status_code == 204
    cookie = _cookie_value(client, device_svc.COOKIE_NAME)
    assert device_svc.read(cookie)["board_density"] == "compact"

    r = client.get(f"/projects?project={project_id}&view=board")
    assert 'class="board-view is-compact"' in r.text


def test_device_read_and_serialize_round_trip_the_three_new_keys():
    payload = device_svc.serialize(
        [], [], "Harry", "board", "Day", "new",
        {"3": {"priority": "high", "q": "roof"}}, "assignee", "compact",
    )
    parsed = device_svc.read(payload)
    assert parsed["board_filters"] == {"3": {"priority": "high", "q": "roof"}}
    assert parsed["board_group"] == "assignee"
    assert parsed["board_density"] == "compact"


def test_a_malformed_board_filters_cookie_degrades_to_empty():
    junk = json.dumps({"board_filters": "not-a-dict", "board_group": "bogus", "board_density": 42})
    parsed = device_svc.read(junk)
    assert parsed["board_filters"] == {}
    assert parsed["board_group"] == "none"
    assert parsed["board_density"] == "comfortable"


def test_projects_speed_needs_map_is_unchanged(client):
    """The brief says extend projects.js only -- no new script tag, so
    tests/test_phase50_speed.py's own _NEEDS map for /projects needed no
    edit. This just re-confirms the page still loads exactly what that map
    expects and nothing calling itself a new file."""
    html = client.get("/projects").text
    assert "/static/projects.js" in html
    assert html.count("<script src=\"/static/projects") == 1


# ------------------------------------------------------------- real webkit
#
# Same reasoning as tests/test_phase121_webkit_projects_feed.py's own module
# docstring: server-side filtering and the lane markup are already proven
# above on a TestClient, but only a real, OS-trusted browser can prove the
# hover-revealed checkbox actually selects a card with nothing to click
# through on a TestClient, that the floating bulk bar's own "Move to" panel
# drives the real /field + /move wiring, and that the board still looks
# right at both a desktop and a phone width.

import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_FILTERS_CHECK = _ROOT / "tools" / "webkit" / "check_board_filters.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    """The app as a real HTTP server on a scratch DB -- same shape as
    test_phase121's own fixture of the same name, a separate instance here
    since module-scoped fixtures don't cross test files."""
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    import os

    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-filters") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_filter_lanes_and_bulk_move_in_a_real_browser(live_app, tmp_path):
    """Screenshots land in a pytest tmp_path for this automated run -- the
    two the brief wants for review (`after_board_filters_1280.png` /
    `_375.png`) are produced by running this same script by hand with the
    shared scratchpad's own shots/ directory as its second argument."""
    result = subprocess.run(
        ["node", str(_FILTERS_CHECK), live_app, str(tmp_path)],
        capture_output=True, text=True, timeout=240,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["filter"]["keepVisible"] is True
    assert report["filter"]["anotherKeepVisible"] is True
    assert report["filter"]["dropHidden"] is True
    assert report["filter"]["clearChipPresent"] is True

    assert report["lanes"]["urgentLanePresent"] is True
    assert "2" in report["lanes"]["urgentLaneCount"]
    assert report["lanes"]["lowLanePresent"] is True

    assert report["bulk"]["barVisibleAfterSelect"] is True
    assert report["bulk"]["bothMovedDom"] is True
    assert report["bulk"]["dropStillInBacklog"] is True
    assert report["bulk"]["barHiddenAfterMove"] is True

    assert Path(report["desktopScreenshot"]).is_file()
    assert Path(report["mobileScreenshot"]).is_file()
