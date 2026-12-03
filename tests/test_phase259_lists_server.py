"""Phase 259: server-side Lists bug fixes (toggle_check no-op, trashed boards
read-only, pulse fingerprint, drop bands, shopping switch, promote children,
stale move_to, nesting rules, archive vs trash, LIKE escaping)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.models import ListBoard, ListItem
from app.services import lists as svc


@pytest.fixture(autouse=True)
def _clean_lists(client, session):
    def _wipe():
        session.execute(text("DELETE FROM list_item"))
        session.execute(text("DELETE FROM list_section"))
        session.execute(text("DELETE FROM list_board"))
        session.execute(text("DELETE FROM list_category_override"))
        session.execute(text("DELETE FROM list_vocab_term"))
        session.commit()

    _wipe()
    yield
    _wipe()


def _board(session, kind="todo", **kw):
    b = svc.create_board(session, name="p259", kind=kind)
    for k, v in kw.items():
        setattr(b, k, v)
    session.commit()
    return b


# 1
def test_check_twice_keeps_original_position(session):
    b = _board(session)
    a = svc.add_item(session, b, name="a")
    svc.add_item(session, b, name="c")
    orig = a.position
    svc.toggle_check(session, a, True)
    parked = a.position
    svc.toggle_check(session, a, True)
    assert a.position == parked and a.position_before_check == orig
    svc.toggle_check(session, a, False)
    assert a.position < svc._CHECKED_BAND
    pos = a.position
    svc.toggle_check(session, a, False)  # no-op
    assert a.position == pos


# 2
def test_trashed_board_redirects_and_refuses_writes(client, session):
    b = _board(session)
    it = svc.add_item(session, b, name="x")
    sec = svc.create_section(session, b, name="S")
    svc.trash_board(session, b)
    session.commit()
    r = client.get(f"/lists?board={b.id}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/lists?trashed=1"
    for url, data in [
        (f"/ui/lists/{b.id}/items", {"name": "n"}),
        (f"/ui/lists/{b.id}/rename", {"name": "n"}),
        (f"/ui/lists/{b.id}/settings", {"color": "red"}),
        (f"/ui/lists/{b.id}/sections", {"name": "n"}),
        (f"/ui/lists/items/{it.id}/check", {"checked": "1"}),
        (f"/ui/lists/items/{it.id}/rename", {"name": "n"}),
        (f"/ui/lists/items/{it.id}/move", {}),
        (f"/ui/lists/items/{it.id}/delete", {}),
        (f"/ui/lists/sections/{sec.id}/rename", {"name": "n"}),
        (f"/ui/lists/sections/{sec.id}/delete", {}),
    ]:
        assert client.post(url, data=data).status_code == 409, url
    r = client.post(f"/ui/lists/{b.id}/untrash", follow_redirects=False)
    assert r.status_code in (200, 303)
    session.expire_all()
    assert session.get(ListBoard, b.id).trashed_at is None


def test_trashed_board_forget_still_works(client, session):
    b = _board(session)
    svc.trash_board(session, b)
    session.commit()
    r = client.post(f"/ui/lists/{b.id}/forget", follow_redirects=False)
    assert r.status_code in (200, 303)


def test_trashed_board_api_writes_refused(client, session):
    b = _board(session)
    it = svc.add_item(session, b, name="x")
    svc.trash_board(session, b)
    session.commit()
    assert client.post(f"/api/v1/lists/{b.id}/items", json={"name": "n"}).status_code == 409
    assert client.patch(f"/api/v1/list-items/{it.id}", json={"name": "n"}).status_code == 409
    assert client.patch(f"/api/v1/lists/{b.id}", json={"name": "n"}).status_code == 409
    assert client.patch(f"/api/v1/lists/{b.id}", json={"trashed": False}).status_code == 200


# 3
def test_pulse_changes_on_section_and_board_edits(client, session):
    b = _board(session)

    def pulse():
        return client.get(f"/ui/lists/{b.id}/pulse").json()

    p0 = pulse()
    assert "board_updated_at" in p0 and "sections" in p0
    sec = svc.create_section(session, b, name="S")
    session.commit()
    p1 = pulse()
    assert p1 != p0
    svc.rename_section(session, sec, "T")
    session.commit()
    p2 = pulse()
    assert p2["board_updated_at"] != p1["board_updated_at"]
    svc.update_settings(session, b, color="red")
    session.commit()
    p3 = pulse()
    assert p3["board_updated_at"] != p2["board_updated_at"]
    svc.delete_section(session, sec)
    session.commit()
    assert pulse() != p3


def test_delete_section_bumps_moved_items(session):
    b = _board(session)
    sec = svc.create_section(session, b, name="S")
    it = svc.add_item(session, b, name="x", section_id=sec.id)
    session.commit()
    old = it.updated_at
    svc.delete_section(session, sec)
    assert it.section_id is None and it.updated_at > old


# 4
def test_drop_above_first_checked_stays_in_own_band(client, session):
    b = _board(session)
    a = svc.add_item(session, b, name="a")
    c = svc.add_item(session, b, name="c")
    d = svc.add_item(session, b, name="d")
    svc.toggle_check(session, d, True)
    session.commit()
    r = client.post(f"/ui/lists/items/{a.id}/move", data={"before_id": str(d.id)})
    assert r.status_code == 200
    session.expire_all()
    assert session.get(ListItem, a.id).position < svc._CHECKED_BAND
    r = client.post(f"/ui/lists/items/{d.id}/move", data={"before_id": str(c.id)})
    assert r.status_code == 200
    session.expire_all()
    assert session.get(ListItem, d.id).position >= svc._CHECKED_BAND


# 5
def test_switch_to_shopping_infers_categories(session):
    b = _board(session)
    it = svc.add_item(session, b, name="milk")
    assert not it.category
    svc.update_settings(session, b, kind="shopping")
    assert it.category == svc.infer_category(session, "milk")
    assert it.category != "General"


# 6
def test_remove_mode_promotes_children(session):
    b = _board(session, completed_action="remove")
    p = svc.add_item(session, b, name="p")
    after = svc.add_item(session, b, name="after")
    k1 = svc.add_item(session, b, name="k1", parent_id=p.id)
    k2 = svc.add_item(session, b, name="k2", parent_id=p.id)
    session.commit()
    ids = [k1.id, k2.id]
    assert svc.toggle_check(session, p, True) is None
    session.commit()
    session.expire_all()
    kids = [session.get(ListItem, i) for i in ids]
    assert all(k is not None and k.parent_id is None for k in kids)
    assert kids[0].position < kids[1].position < session.get(ListItem, after.id).position


def test_delete_item_promotes_children(client, session):
    b = _board(session)
    p = svc.add_item(session, b, name="p")
    k = svc.add_item(session, b, name="k", parent_id=p.id)
    session.commit()
    kid, pid = k.id, p.id
    assert client.post(f"/ui/lists/items/{pid}/delete").status_code == 200
    session.expire_all()
    assert session.get(ListItem, pid) is None
    assert session.get(ListItem, kid).parent_id is None


# 7
def test_delete_section_stale_move_to_is_422(client, session):
    b = _board(session)
    sec = svc.create_section(session, b, name="S")
    session.commit()
    r = client.post(f"/ui/lists/sections/{sec.id}/delete", data={"move_to": "999999"})
    assert r.status_code == 422


# 8
def test_nesting_rules(session):
    b = _board(session)
    p = svc.add_item(session, b, name="p")
    svc.add_item(session, b, name="k", parent_id=p.id)
    q = svc.add_item(session, b, name="q")
    with pytest.raises(ValueError):
        svc.move_item(session, p, position=1, parent_id=q.id)
    s = _board(session, kind="shopping")
    m = svc.add_item(session, s, name="milk")
    e = svc.add_item(session, s, name="eggs")
    with pytest.raises(ValueError):
        svc.add_item(session, s, name="x", parent_id=m.id)
    with pytest.raises(ValueError):
        svc.move_item(session, e, position=1, parent_id=m.id)


# 9
def test_archive_trashed_board_clears_trash(session):
    b = _board(session)
    svc.trash_board(session, b)
    svc.archive_board(session, b)
    assert b.archived_at is not None and b.trashed_at is None


# 10
def test_suggest_escapes_like_wildcards(session):
    b = _board(session)
    svc.add_item(session, b, name="100% juice")
    svc.add_item(session, b, name="a_b")
    svc.add_item(session, b, name="axb")
    session.commit()
    assert svc.suggest(session, "todo", "%") == []
    assert svc.suggest(session, "todo", "a_") == ["a_b"]
    assert svc.suggest(session, "todo", "100%") == ["100% juice"]
