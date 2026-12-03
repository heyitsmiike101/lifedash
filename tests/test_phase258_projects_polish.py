"""Phase 258: Projects polish -- instant card opens (no double-click hold), an
empty-column hint, Undo after a bulk Delete (the "restore" verb), selection
cleared on a project/view switch, and bulk select in the List view.

Mostly static pins on the JS/CSS/templates (the real-browser behaviour lives in
tools/webkit) plus a real route test for the restore verb.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.models import Note, Project, ProjectItem
from app.services import projects as projects_svc
from tests.test_phase116_projects_ui import (  # noqa: F401
    _create_project, _first_bucket_id, _seed_item,
)

_ROOT = Path(__file__).resolve().parent.parent
_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_TPL = _ROOT / "app" / "templates" / "partials"
_HELP = (_ROOT / "app" / "templates" / "help" / "_using_projects.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    """Same ordering guard test_phase130's own fixture documents: build the
    schema (via the session-scoped `client`) before `session` is touched."""
    return client


@pytest.fixture(autouse=True)
def _empty_boards(session):
    session.execute(delete(Project))
    session.commit()
    yield


# ------------------------------------------------- 1. cards open instantly


def test_no_click_hold_or_double_click_rename_remains():
    assert "DBLCLICK_MS" not in _JS and "holdTimer" not in _JS
    section = _JS[_JS.index("Notion-style rename"):_JS.index("refresh on editor close")]
    assert '"dblclick", function' not in section and "setTimeout" not in section
    # rename stays on the pencil and F2
    assert "data-title-edit-btn" in section and '"F2"' in section
    assert "double-click a card" not in _HELP and "F2" in _HELP


# --------------------------------------------------- 2. empty column hint


def test_empty_board_list_renders_truly_empty_and_has_the_hint(client, session):
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert re.search(r'<div class="board-list" data-sortable data-bucket-id="\d+"></div>', html)
    assert '.board-list:empty::before' in _CSS and 'content: "No cards"' in _CSS


def test_a_list_with_cards_still_renders_them(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _seed_item(session, pid, backlog, title="Only card")
    html = client.get(f"/projects?project={pid}&view=board").text
    assert "Only card" in html


# ------------------------------------------------- 3. undo after bulk Delete


def test_restore_verb_is_known_and_brings_items_out_of_trash(client, session):
    assert "restore" in projects_svc.BULK_ACTIONS
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _seed_item(session, pid, backlog, title="Doomed")
    item = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_id)).one()
    data = {"ids": str(item.id), "project": str(pid), "view": "board", "value": ""}

    r = client.post("/ui/projects/items/bulk", data={**data, "action": "archive"})
    assert r.status_code == 200 and "Doomed" not in r.text
    session.expire_all()
    assert session.get(Note, note_id).archived is True

    r = client.post("/ui/projects/items/bulk", data={**data, "action": "restore"})
    assert r.status_code == 200 and "Doomed" in r.text
    session.expire_all()
    note = session.get(Note, note_id)
    assert note.archived is False and note.archived_at is None


def test_bulk_route_still_refuses_an_unknown_verb(client, session):
    pid = _create_project(client)
    r = client.post("/ui/projects/items/bulk", data={"ids": "1", "action": "explode", "project": str(pid)})
    assert r.status_code == 400


def test_delete_offers_an_undo_toast():
    assert "offerUndo" in _JS and '"restore"' in _JS
    assert "UNDO_MS = 6000" in _JS and '"Deleted "' in _JS and 'label: "Undo"' in _JS
    assert "Undo" in _HELP


# ------------------------------------------ 4. selection clears on a switch


def test_selection_clears_when_the_project_or_view_changes():
    assert "function syncBodyKey" in _JS and "bodyKey" in _JS
    body = (_TPL / "projects_body.html").read_text(encoding="utf-8")
    assert 'data-project-id="{{ project.id }}" data-view="{{ view }}"' in body


def test_projects_body_carries_project_and_view_for_every_view(client, session):
    pid = _create_project(client)
    for view in ("board", "list"):
        html = client.get(f"/projects?project={pid}&view={view}").text
        assert f'data-project-id="{pid}" data-view="{view}"' in html


# ------------------------------------------------------ 5. list-view select


def test_list_rows_carry_a_select_checkbox_and_the_shared_bar(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _seed_item(session, pid, backlog, title="Row one")
    html = client.get(f"/projects?project={pid}&view=list").text
    assert 'class="row-select-checkbox"' in html and "data-select-item=" in html
    assert "data-bulk-bar" in html and "data-bulk-delete" in html
    board = client.get(f"/projects?project={pid}&view=board").text
    assert "data-bulk-bar" in board and "data-bulk-delete" in board
    # one shared partial, not two copies
    assert (_TPL / "projects_bulk_bar.html").is_file()
    assert "data-bulk-bar" not in (_TPL / "projects_board.html").read_text(encoding="utf-8").replace(
        "projects_bulk_bar", "")


def test_list_checkbox_wiring_never_cancels_the_checkbox_click():
    sel = _JS.split("multi-select", 1)[1].split("quick add", 1)[0]
    assert ".row-select-checkbox" in sel and 'closest(".row-select")' in sel
    # preventDefault is only ever applied when the target is NOT the input
    assert 'classList.contains("row-select-checkbox"))) e.preventDefault()' in sel
    assert ".projects-table tr[data-item-id]" in sel
    assert ".row-select" in _CSS


def test_trashing_through_update_note_stamps_archived_at():
    """The Trash purge selects on archived_at; update_note(archived=True) --
    the path the bulk Delete and API PATCH take -- must stamp it."""
    from app.db import SessionLocal
    from app.services import notes as notes_svc

    with SessionLocal() as s:
        note = notes_svc.create_note(s, body="trash me")
        s.flush()
        notes_svc.update_note(s, note, archived=True)
        assert note.archived_at is not None
        notes_svc.update_note(s, note, archived=False)
        assert note.archived_at is None
        s.rollback()
