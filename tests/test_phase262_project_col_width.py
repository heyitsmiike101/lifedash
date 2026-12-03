"""Board column width is a saved project setting (migration v37).

It used to be a per-device localStorage value picked from the Board filter
bar. Now it is `project.col_width`, edited in the project menu, rendered onto
#projects-body by the server, and exposed on the REST/MCP project fields.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, delete, text

from app.migrations.versions import SCHEMA_VERSION, _v37_project_col_width
from app.models import ApiKey, Project
from app.services import api_keys as api_keys_svc
from tests.test_phase116_projects_ui import _create_project  # noqa: F401


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    return client


@pytest.fixture(autouse=True)
def _open_api(session):
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    yield


def test_migration_adds_the_column_with_a_normal_default_and_is_repeatable(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE project (id INTEGER PRIMARY KEY, name VARCHAR(120))"))
        conn.execute(text("INSERT INTO project (name) VALUES ('Old board')"))
        _v37_project_col_width(conn)
        _v37_project_col_width(conn)  # idempotent
        assert conn.execute(text("SELECT col_width FROM project")).scalar() == "normal"
    assert SCHEMA_VERSION >= 37


def test_new_project_defaults_to_normal_on_the_board(client, session):
    pid = _create_project(client, "Width default")
    assert session.get(Project, pid).col_width == "normal"
    html = client.get(f"/projects?project={pid}&view=board").text
    assert 'data-board-col-width="normal"' in html


def test_the_control_lives_in_the_project_menu_not_the_filter_bar(client):
    pid = _create_project(client, "Width home")
    html = client.get(f"/projects?project={pid}&view=board").text
    menu = html.split('class="project-menu-form"', 1)[1].split("</form>", 1)[0]
    assert 'name="col_width"' in menu
    bar = html.split('class="board-filter-bar"', 1)[1].split("board-col-indicator", 1)[0]
    assert "col_width" not in bar and "Column width" not in bar


def test_saving_it_is_stored_and_rendered_for_every_device(client, session):
    pid = _create_project(client, "Width save")
    r = client.post(f"/ui/projects/{pid}/edit", data={"col_width": "xwide", "view": "board"})
    assert r.status_code == 200
    assert 'data-board-col-width="xwide"' in r.text            # the swapped body
    session.expire_all()
    assert session.get(Project, pid).col_width == "xwide"
    # a different device (fresh request, no cookies/localStorage) sees it too
    fresh = client.get(f"/projects?project={pid}&view=list").text
    assert 'data-board-col-width="xwide"' in fresh
    # saving the menu's other fields without col_width leaves it alone
    client.post(f"/ui/projects/{pid}/edit", data={"name": "Renamed", "view": "board"})
    session.expire_all()
    assert session.get(Project, pid).col_width == "xwide"


def test_a_bad_width_is_refused(client, session):
    pid = _create_project(client, "Width bad")
    r = client.post(f"/ui/projects/{pid}/edit", data={"col_width": "huge", "view": "board"})
    assert r.status_code == 400
    session.expire_all()
    assert session.get(Project, pid).col_width == "normal"


def test_the_pulse_moves_when_the_setting_changes(client):
    pid = _create_project(client, "Width pulse")
    before = client.get(f"/ui/projects/{pid}/pulse").json()
    assert before["board_updated_at"]
    client.post(f"/ui/projects/{pid}/edit", data={"col_width": "wide", "view": "board"})
    after = client.get(f"/ui/projects/{pid}/pulse").json()
    assert after["board_updated_at"] != before["board_updated_at"]


def test_rest_api_reads_and_patches_col_width(client):
    pid = _create_project(client, "Width api")
    assert client.get(f"/api/v1/projects/{pid}").json()["col_width"] == "normal"
    r = client.patch(f"/api/v1/projects/{pid}", json={"col_width": "narrow"})
    assert r.status_code == 200 and r.json()["col_width"] == "narrow"
    assert client.patch(f"/api/v1/projects/{pid}", json={"col_width": "huge"}).status_code == 422
    assert client.get(f"/api/v1/projects/{pid}").json()["col_width"] == "narrow"


def test_the_schema_documents_the_field(client):
    # llms.txt / api-docs are generated from the schemas, so the field shows up.
    assert "col_width" in client.get("/openapi.json").text
