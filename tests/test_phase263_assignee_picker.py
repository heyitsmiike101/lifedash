"""The Projects assignee picker: type-to-autocomplete plus "Add <name>".

One shared component (static/assignee_picker.js) serves the card editor's
strip, the bulk bar's Assign and the card menu's Assign. Its server side is
GET/POST /ui/projects/people.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.models import Actor, ApiKey, Project, ProjectItem
from app.services import actors as actors_svc
from tests.test_phase116_projects_ui import (  # noqa: F401
    _create_project, _first_bucket_id, _seed_item,
)

_ROOT = Path(__file__).resolve().parent.parent
_JS = (_ROOT / "app" / "static" / "assignee_picker.js").read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    return client


@pytest.fixture(autouse=True)
def _people(session):
    session.execute(delete(Project))
    session.commit()
    existing = {a.display_name for a in session.scalars(select(Actor)).all()}
    for name in ("Hark", "Harriet Tubman", "Zed Zimmer"):
        if name not in existing:
            actors_svc.create_actor(session, display_name=name)
    session.commit()
    yield


def _names(client, q=""):
    return [p["name"] for p in client.get("/ui/projects/people", params={"q": q}).json()["people"]]


def _item_for(session, note_id):
    return session.scalar(select(ProjectItem).where(ProjectItem.note_id == note_id))


def test_autocomplete_is_a_case_insensitive_substring_match_on_display_name(client):
    assert {"Hark", "Harriet Tubman"} <= set(_names(client, "har"))
    assert "Zed Zimmer" not in _names(client, "HAR")
    assert _names(client, "zimm") == ["Zed Zimmer"]
    assert "Hark" in _names(client, "")                # blank lists everyone
    assert _names(client, "no-such-person-xyz") == []


def test_exact_flag_tells_the_picker_whether_to_offer_add(client):
    assert client.get("/ui/projects/people", params={"q": "hark"}).json()["exact"] is True
    assert client.get("/ui/projects/people", params={"q": "Har"}).json()["exact"] is False
    assert client.get("/ui/projects/people", params={"q": ""}).json()["exact"] is False


def test_empty_query_flag_is_not_a_422(client):
    assert client.get("/ui/projects/people?q=").status_code == 200
    assert client.get("/ui/projects/people").status_code == 200


def test_add_creates_a_person_with_no_api_key_and_a_suggested_handle(client, session):
    r = client.post("/ui/projects/people", data={"name": "  Nora Bell  "})
    assert r.status_code == 200
    assert r.json() == {"handle": "nora-bell", "name": "Nora Bell", "created": True}
    session.expire_all()
    actor = session.scalar(select(Actor).where(Actor.handle == "nora-bell"))
    assert actor is not None and actor.display_name == "Nora Bell"
    assert not session.scalars(select(ApiKey).where(ApiKey.actor_id == actor.id)).all()
    assert "Nora Bell" in _names(client, "nora")


def test_adding_an_existing_name_just_returns_that_person(client, session):
    count = len(session.scalars(select(Actor)).all())
    r = client.post("/ui/projects/people", data={"name": "hARK"})
    assert r.json() == {"handle": "hark", "name": "Hark", "created": False}
    session.expire_all()
    assert len(session.scalars(select(Actor)).all()) == count


def test_a_new_name_whose_handle_is_taken_gets_a_suffixed_handle(client, session):
    actors_svc.create_actor(session, display_name="Someone Else", handle="bo-peep")
    session.commit()
    body = client.post("/ui/projects/people", data={"name": "Bo Peep"}).json()
    assert body["created"] is True and body["handle"] == "bo-peep-2"


def test_a_blank_name_is_refused(client):
    assert client.post("/ui/projects/people", data={"name": "   "}).status_code == 400


def test_added_person_can_be_assigned_through_the_normal_field_route(client, session):
    pid = _create_project(client, "Assign flow")
    note_id = _seed_item(session, pid, _first_bucket_id(session, pid), title="Card")
    item_id = _item_for(session, note_id).id
    handle = client.post("/ui/projects/people", data={"name": "Quinn Ames"}).json()["handle"]
    r = client.post(f"/ui/projects/items/{item_id}/field", data={"field": "assignee", "value": handle})
    assert r.status_code == 200
    assert 'data-current-name="Quinn Ames"' in r.text
    session.expire_all()
    assert session.get(ProjectItem, item_id).assignee.display_name == "Quinn Ames"
    # clearing still works
    r = client.post(f"/ui/projects/items/{item_id}/field", data={"field": "assignee", "value": ""})
    assert 'data-current-name=""' in r.text


def test_bulk_assign_accepts_the_picked_handle(client, session):
    pid = _create_project(client, "Bulk assign")
    note_id = _seed_item(session, pid, _first_bucket_id(session, pid), title="Bulk card")
    item_id = _item_for(session, note_id).id
    handle = client.post("/ui/projects/people", data={"name": "Rafa Idris"}).json()["handle"]
    r = client.post("/ui/projects/items/bulk", data={
        "ids": str(item_id), "action": "assign", "value": handle, "project": str(pid), "view": "board",
    })
    assert r.status_code == 200
    session.expire_all()
    assert session.get(ProjectItem, item_id).assignee.handle == handle


def test_every_assign_surface_uses_the_one_component(client, session):
    pid = _create_project(client, "Surfaces")
    note_id = _seed_item(session, pid, _first_bucket_id(session, pid), title="Surf")
    board = client.get(f"/projects?project={pid}&view=board").text
    assert "/static/assignee_picker.js?v=" in board
    bar = board.split("data-bulk-bar", 1)[1].split("data-bulk-delete", 1)[0]
    assert "data-assignee-picker" in bar and 'data-bulk-action="assign"' not in bar
    editor = client.post(f"/ui/notes/{note_id}/editing").text
    strip = editor.split('id="item-strip"', 1)[1]
    assert "data-assignee-picker" in strip and "data-assign-item=" in strip
    assert '<option value="">Unassigned</option>' not in editor   # the old <select> is gone


def test_component_has_the_keyboard_and_add_behaviour():
    for needle in ('"ArrowDown"', '"ArrowUp"', '"Enter"', '"Escape"', "is-add", "stopPropagation",
                   '"combobox"', "/ui/projects/people", "mousedown"):
        assert needle in _JS, needle
    assert "<form" not in _JS and "submit()" not in _JS     # never a real form submit
