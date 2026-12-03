"""Slice 12F: drop follow/mute entirely, make People & agents real, and
give bookmark categories/bookmarks arrow based reordering. Three items the owner
logged in note #47, all decided with him.

Removal is the largest surface here -- every mute/follow route, cookie key,
template control and CSS rule from slice 9E is gone, not merely unused, so
the bulk of this module is proving there is nothing left to find rather than
proving one new thing works.

Slice 15A (v1.41) retired 12F's "an AI agent must have an API key" rule --
people and agents are the same thing now, and `kind` only decides the feed's
badge -- so the tests in section 2 that asserted that rule (the transition
guard, kind-decides-minting, the "no key" marker, the People/AI agents
assignee optgroups) were rewritten here to assert the new shape: a key is
minted iff the form asks for one, whichever kind is picked. See
tests/test_phase163_identity_model.py for the model itself.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey, Bookmark, BookmarkCategory, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import bookmarks as bookmarks_svc
from app.services import device as device_svc
from app.services import projects as projects_svc


@pytest.fixture(autouse=True)
def _clean(client, session):
    """Same convention every posts/actors-touching module in this suite uses
    -- `client` is session-scoped over one database, so a write here would
    otherwise bleed into another test's counts."""
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        session.execute(delete(Bookmark))
        session.execute(delete(BookmarkCategory))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()
        client.cookies.delete("lifedash_view")

    _reset()
    yield
    _reset()


def _actor(session, handle, kind="agent"):
    a = actors_svc.get_or_create(session, handle, display_name=handle.title(), kind=kind)
    session.commit()
    return a


def _post(session, *, body, author):
    from app.services import posts as posts_svc
    post, _ = posts_svc.create_post(session, body=body, author=author)
    session.commit()
    return post


# ================================================================== 1. follow/mute


def test_every_mute_and_follow_route_404s(client, session):
    scout = _actor(session, "scout")
    _post(session, body="scouting report", author=scout)

    for method, url in (
        ("post", f"/ui/posts/actors/{scout.handle}/mute"),
        ("post", f"/ui/posts/actors/{scout.handle}/follow"),
        ("post", "/ui/settings/actors/1/mute"),
        ("post", "/ui/settings/actors/1/follow"),
    ):
        r = getattr(client, method)(url, data={"on": "1"}, headers={"HX-Request": "true"})
        assert r.status_code == 404, (url, r.status_code)


def test_the_cookie_no_longer_serializes_mute_or_follow_keys():
    raw = device_svc.serialize(["weather"], ["personal"], "Harry")
    assert "muted_handles" not in raw
    assert "followed_handles" not in raw


def test_an_old_cookie_carrying_mute_and_follow_keys_still_reads_cleanly():
    """A browser that saved its cookie before this slice still has one on
    disk carrying `muted_handles`/`followed_handles` -- reading it must not
    blow up, and those keys simply vanish from the parsed view (the same
    "unknown keys are harmless" contract every other stale cookie field
    already gets, see device.py's own note)."""
    old_cookie = (
        '{"hidden_sections":[],"hidden_note_tags":[],"name":"Harry",'
        '"muted_handles":["scout"],"followed_handles":["helper"]}'
    )
    view = device_svc.read(old_cookie)
    assert "muted_handles" not in view
    assert "followed_handles" not in view
    assert view["name"] == "Harry"


def test_device_view_is_active_ignores_mute_and_follow():
    view = device_svc.read(
        '{"muted_handles": ["scout"], "followed_handles": ["helper"]}'
    )
    assert device_svc.is_active(view) is False


def test_post_card_has_no_mute_or_follow_controls(client, session):
    owner = actors_svc.owner(session) or _actor(session, "owner", kind="human")
    scout = _actor(session, "scout")
    _post(session, body="scouting report", author=scout)
    html = client.get("/posts").text
    assert "Mute" not in html
    assert "Follow" not in html
    assert "/mute" not in html
    assert "/follow" not in html


def test_the_feed_shows_every_author_including_ones_that_used_to_be_mutable(client, session):
    scout = _actor(session, "scout")
    other = _actor(session, "other")
    _post(session, body="scouting report", author=scout)
    _post(session, body="other report", author=other)
    html = client.get("/posts").text
    assert "scouting report" in html
    assert "other report" in html


def test_agents_panel_offers_no_mute_or_follow_buttons(client, session):
    _actor(session, "scout")
    html = client.get("/settings").text
    assert "Mute" not in html
    assert "Follow" not in html


def test_this_device_settings_panel_has_no_mute_or_follow_fields(client, session):
    html = client.get("/settings").text
    assert 'name="muted_handles"' not in html
    assert 'name="followed_handles"' not in html


def test_a_following_query_param_is_simply_ignored_not_500ed(client, session):
    """`following` used to be a real filter flag threaded through half a
    dozen routes -- gone now, but an old bookmark/link carrying `?following=1`
    (or a stale htmx form still posting the field) must degrade quietly, the
    same as any other FastAPI route dropping an unrecognised query param."""
    r = client.get("/posts?following=1")
    assert r.status_code == 200


# ============================================================ 2. people & agents


def test_a_keyless_actor_can_be_flagged_as_an_agent(session):
    """12F's transition guard ("an agent needs at least one active API key")
    is gone (15A): the flag only decides the feed's badge, so flipping it
    on an actor with zero keys is an ordinary save, not a refusal."""
    from app.models import Actor

    actor = Actor(handle="freshbot", display_name="Freshbot", kind="human")
    session.add(actor)
    session.flush()
    actors_svc.update_actor(session, actor, is_agent=True)
    session.commit()
    session.refresh(actor)
    assert actor.kind == "agent"


def test_an_agent_keeps_saving_with_zero_keys(session):
    """A pre-existing keyless agent (this app's own history, or a fresh
    install's fixtures) must keep editing fine forever after."""
    legacy = _actor(session, "legacybot", kind="agent")
    actors_svc.update_actor(session, legacy, display_name="Legacy Bot", is_agent=True)
    session.commit()
    session.refresh(legacy)
    assert legacy.display_name == "Legacy Bot"
    assert legacy.kind == "agent"


def test_creating_an_ai_agent_with_a_key_shows_it_once(client, session):
    """The form's Create key mints a key on the way to creating the
    identity (`action=create_key`, slice 15B) -- for an agent exactly as
    for a person (15A retired "an AI agent always gets one")."""
    r = client.post(
        "/ui/settings/actors",
        data={
            "handle": "helper", "display_name": "Helper Agent", "kind": "agent",
            "action": "create_key", "posts_r": "1", "posts_w": "1",
        },
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    assert "only time you'll see this key" in r.text
    assert "ldk_" in r.text

    actor = session.scalar(select(actors_svc.Actor).where(actors_svc.Actor.handle == "helper"))
    assert actor is not None
    assert actor.kind == "agent"
    keys = [k for k in api_keys_svc.list_keys(session) if k.actor_id == actor.id]
    assert len(keys) == 1
    assert keys[0].revoked_at is None


def test_creating_an_ai_agent_without_asking_for_a_key_mints_none(client, session):
    """The other half of the retired rule: an agent created with a plain
    Save (no Create key) is an agent with no key, same as a person would
    be -- the badge is the only thing "agent" still means."""
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "blankbot", "display_name": "Blank Bot", "kind": "agent"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    assert "only time you'll see this key" not in r.text
    actor = session.scalar(select(actors_svc.Actor).where(actors_svc.Actor.handle == "blankbot"))
    assert actor is not None and actor.kind == "agent"
    assert not any(k.actor_id == actor.id for k in api_keys_svc.list_keys(session))


def test_a_key_asked_for_without_any_scope_is_still_minted(client, session):
    """No scope checkbox ticked is still a valid submission -- the actor
    holds an (unprivileged) key; scoping it usefully afterwards is a
    separate, later decision."""
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "scopeless", "display_name": "Scopeless", "kind": "agent", "action": "create_key"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    actor = session.scalar(select(actors_svc.Actor).where(actors_svc.Actor.handle == "scopeless"))
    assert actor is not None
    assert any(k.actor_id == actor.id for k in api_keys_svc.list_keys(session))


def test_a_duplicate_handle_is_refused(client, session):
    _actor(session, "dupe")
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "dupe", "display_name": "Dupe Two", "kind": "human"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 409


def test_a_person_can_be_created_with_no_key(client, session):
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "roomie", "display_name": "Roomie", "kind": "human"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    assert "only time you'll see this key" not in r.text
    actor = session.scalar(select(actors_svc.Actor).where(actors_svc.Actor.handle == "roomie"))
    assert actor is not None
    assert actor.kind == "human"
    assert not any(k.actor_id == actor.id for k in api_keys_svc.list_keys(session))


def test_a_person_can_also_be_created_with_a_key(client, session):
    r = client.post(
        "/ui/settings/actors",
        data={
            "handle": "keyedperson", "display_name": "Keyed Person", "kind": "human",
            "action": "create_key", "notes_r": "1",
        },
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    assert "only time you'll see this key" in r.text
    actor = session.scalar(select(actors_svc.Actor).where(actors_svc.Actor.handle == "keyedperson"))
    assert actor is not None and actor.kind == "human"
    assert any(k.actor_id == actor.id for k in api_keys_svc.list_keys(session))


def test_minting_a_key_for_a_keyless_agent_is_one_click(client, session):
    """The form's Create key on an existing identity (slice 15B: the panel's
    own key route, keyed by handle) -- the row then shows the prefix, and
    there is no "no key" marker to clear because there never is one."""
    legacy = _actor(session, "catchup", kind="agent")
    r = client.post(
        "/ui/settings/api-keys", data={"actor_handle": "catchup", "posts_r": "1"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    assert "only time you'll see this key" in r.text
    assert any(k.actor_id == legacy.id and k.revoked_at is None for k in api_keys_svc.list_keys(session))
    assert "agent-no-key" not in r.text


def test_assignee_dropdown_is_one_flat_list_and_shows_handles(client, session):
    """One list, no People/AI agents optgroups (15A): `kind` decides the
    feed's badge and nothing else, and the optgroup split was a second
    reader of it. The handle still shows next to a display name it differs
    from, which is the part that told two same-named actors apart."""
    person = _actor(session, "ownerfriend", kind="human")
    actors_svc.update_actor(session, person, display_name="Owner Friend")
    agent = _actor(session, "helperbot", kind="agent")
    actors_svc.update_actor(session, agent, display_name="Helper")
    session.commit()

    project = projects_svc.create_project(session, name="Test Board")
    bucket = project.buckets[0]
    item = projects_svc.create_item(session, project, bucket, title="A card")
    session.commit()

    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "priority", "value": "none"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    html = r.text
    assert "<optgroup" not in html
    # The strip's assignee is now the autocomplete picker (assignee_picker.js);
    # its one flat list comes from /ui/projects/people, handle included.
    assert "data-assignee-picker" in html
    people = client.get("/ui/projects/people", params={"q": "helper"}).json()["people"]
    assert {"handle": "helperbot", "name": "Helper", "color": None} in people
    flat = {p["handle"] for p in client.get("/ui/projects/people").json()["people"]}
    assert {"ownerfriend", "helperbot"} <= flat


# ============================================================ 3. bookmark order


def _save_bookmarks(client, categories):
    r = client.post(
        "/ui/bookmarks/save", json=categories, headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    return r.text


def test_category_order_survives_a_save_in_a_new_order(client, session):
    _save_bookmarks(client, [
        {"id": None, "name": "First", "bookmarks": [{"id": None, "name": "a", "url": "https://a.example"}]},
        {"id": None, "name": "Second", "bookmarks": [{"id": None, "name": "b", "url": "https://b.example"}]},
    ])
    grouped = bookmarks_svc.list_grouped(session)
    names = [c["name"] for c in grouped]
    assert names.index("First") < names.index("Second")

    ids = {c["name"]: c["id"] for c in grouped}
    _save_bookmarks(client, [
        {"id": ids["Second"], "name": "Second", "bookmarks": []},
        {"id": ids["First"], "name": "First", "bookmarks": []},
    ])
    grouped = bookmarks_svc.list_grouped(session)
    names = [c["name"] for c in grouped]
    assert names.index("Second") < names.index("First")


def test_the_editor_marks_move_buttons_disabled_at_either_end(client, session):
    html = _save_bookmarks(client, [
        {"id": None, "name": "Alpha", "bookmarks": []},
        {"id": None, "name": "Beta", "bookmarks": []},
        {"id": None, "name": "Gamma", "bookmarks": []},
    ])
    # Alpha (first) can't move up, Gamma (last) can't move down -- Beta, in
    # the middle, gets both arrows enabled.
    assert re.search(r'aria-label="Move Alpha up"\s+disabled', html)
    assert re.search(r'aria-label="Move Gamma down"\s+disabled', html)
    assert not re.search(r'aria-label="Move Alpha down"\s+disabled', html)
    assert not re.search(r'aria-label="Move Gamma up"\s+disabled', html)
    assert not re.search(r'aria-label="Move Beta up"\s+disabled', html)
    assert not re.search(r'aria-label="Move Beta down"\s+disabled', html)


def test_bookmark_row_move_buttons_are_also_named_for_a11y(client, session):
    html = _save_bookmarks(client, [
        {"id": None, "name": "Cat", "bookmarks": [
            {"id": None, "name": "One", "url": "https://one.example"},
            {"id": None, "name": "Two", "url": "https://two.example"},
        ]},
    ])
    assert 'aria-label="Move One up"' in html
    assert 'aria-label="Move Two down"' in html


def test_dragging_still_works_alongside_the_new_arrows(client, session):
    """The arrows are additive -- drag handles are still in the markup."""
    html = _save_bookmarks(client, [
        {"id": None, "name": "Solo", "bookmarks": [{"id": None, "name": "x", "url": "https://x.example"}]},
    ])
    assert "data-bm-cat-handle" in html
    assert "data-bm-row-handle" in html
    assert "data-bm-cat-move" in html
    assert "data-bm-row-move" in html
