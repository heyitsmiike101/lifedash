"""Slice 16D: three things the owner asked for in his own words.

1. "Agent -- delete is unavailable." The live host refused to delete an
   identity with posts (`disabled title="Has 31 posts"`). the owner's decision:
   deleting an identity keeps its posts, credited to the name it had.
   `_identity_delete_reason`/`ui_delete_actor` now refuse only an ACTIVE
   key -- posts are never a reason -- and `actors_svc.delete_actor` snapshots
   `Post.source` to the actor's display name and nulls `author_id` on every
   post/reply it authored before deleting the row.

2. "Colours should follow the same selection as other colour pickers such
   as notes and projects." The identity form's colour control used to be a
   radio circle next to every dot (`<label class="agent-color-choice">`);
   it now renders the SAME swatch-button markup the note editor and the
   projects composer already share (12C/15C made those two identical).

3. "On weather it says 'using cached version'. It should update to 'click
   to refresh' when it's ready. The cache and the click to refresh should
   say when the cache is from." Landed here as a badge that named the
   fetched-ago time and became a click-to-refresh button past its TTL; 17D
   (tests/test_phase177_weather_badge.py) took it further -- the button in
   EVERY state, a page reload that actually clears it, and a click that
   refreshes the storm cards too, not just the timestamp -- and moved this
   module's weather tests there with it, so the two `cache_badge_info`/
   `force_refresh_current_storms` docstrings don't have two separate test
   modules disagreeing about what "done" looks like.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete, select

from app.models import (
    Actor,
    ApiKey,
    DeviceAssignment,
    InboxItem,
    Mention,
    Post,
    Reaction,
    WeatherCache,
    utcnow,
)
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import device as device_svc

MARK = "p171"


@pytest.fixture(autouse=True)
def _clean(session):
    """Same reset convention every actors/api-keys-touching module uses
    (test_phase164's own docstring explains why): keys and both enforcement
    toggles reset, plus this module's own actors/devices/cache rows, so a
    later test's starting point is real."""
    def scrub():
        session.execute(delete(ApiKey))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.execute(delete(DeviceAssignment).where(DeviceAssignment.device_name.like(f"%{MARK}%")))
        session.execute(delete(WeatherCache).where(WeatherCache.key.like(f"{MARK}%")))
        for a in session.scalars(select(Actor).where(Actor.handle.like(f"{MARK}%"))).all():
            session.execute(delete(InboxItem).where(InboxItem.actor_id == a.id))
            session.execute(delete(Mention).where(Mention.actor_id == a.id))
            session.execute(delete(Reaction).where(Reaction.actor_id == a.id))
            session.execute(delete(Post).where(Post.author_id == a.id))
            session.delete(a)
        # A deleted actor's own posts survive it (that's the point of this
        # slice) with author_id NULLed -- the loop above can no longer find
        # them by author_id, so this sweeps by the body/source marks every
        # post in this module carries instead, or they'd leak into every
        # other module's post-feed assertions.
        session.execute(delete(Post).where(Post.body.like(f"%{MARK}%")))
        session.execute(delete(Post).where(Post.source.like(f"%{MARK}%")))
        session.commit()
    scrub()
    yield
    scrub()


def _hx(client, method, url, **kw):
    kw.setdefault("headers", {})["HX-Request"] = "true"
    return getattr(client, method)(url, follow_redirects=False, **kw)


def _actor(session, handle):
    return session.scalar(select(Actor).where(Actor.handle == handle))


# ------------------------------------------------------------- 1. delete


def test_deleting_an_actor_with_posts_keeps_them_under_its_name(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Fable", handle=f"{MARK}-fable")
    root = Post(body=f"{MARK} root post", author_id=actor.id)
    session.add(root)
    session.flush()
    reply = Post(body=f"{MARK} a reply", author_id=actor.id, parent_id=root.id, root_id=root.id)
    session.add(reply)
    actors_svc.assign_device(session, actor, f"{MARK}-phone")
    session.commit()
    root_id, reply_id = root.id, reply.id

    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 200, r.text

    session.expunge_all()
    # The delete went through the app's own session; this one still holds
    # the pre-delete instance in its identity map and would raise
    # ObjectDeletedError trying to refresh it. Drop it and ask the DB.
    session.expire_all()
    assert session.get(Actor, actor.id) is None
    for post in (session.get(Post, root_id), session.get(Post, reply_id)):
        assert post is not None, "the post itself must survive the actor"
        assert post.author_id is None
        assert post.source == f"{MARK} Fable"
    # The feed still names it, with the plain (source-based) avatar --
    # post_card.html falls back to `source` the moment `author` is None.
    feed_html = client.get("/posts").text
    assert f"{MARK} Fable" in feed_html
    assert f'id="post-{root_id}"' in feed_html
    # The device it owned falls back to owner -- same cascade 15A pinned.
    assert session.scalar(
        select(DeviceAssignment).where(DeviceAssignment.device_name == f"{MARK}-phone")
    ) is None


def test_deleting_an_actor_with_posts_and_no_key_is_never_refused(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Poster", handle=f"{MARK}-poster")
    session.add(Post(body="keeps me", author_id=actor.id))
    session.commit()
    html = client.get("/settings").text
    btn = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html).group(0)
    assert "disabled" not in btn


def test_an_active_key_is_the_only_delete_refusal_left(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Keyed", handle=f"{MARK}-keyed")
    session.add(Post(body="also keeps me", author_id=actor.id))
    session.commit()
    api_keys_svc.create_key(session, name="k", actor=actor, scopes={})
    session.commit()
    html = client.get("/settings").text
    btn = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html).group(0)
    assert "disabled" in btn and "active API key" in btn
    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 400
    assert session.get(Actor, actor.id) is not None


def test_the_confirm_step_names_what_it_keeps(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Confirmed", handle=f"{MARK}-confirmed")
    session.add(Post(body="one", author_id=actor.id))
    session.commit()
    html = client.get("/settings").text
    row = html[html.index(f'data-identity-row="{actor.id}"'):]
    go = row[row.index('data-arm-go="identity-delete-'):]
    assert "Keeps its 1 post" in go
    assert f"{MARK} Confirmed" in go[: go.index("</button>")]


def test_owner_still_cannot_be_deleted(client, session):
    owner = actors_svc.owner(session)
    assert _hx(client, "post", f"/ui/settings/actors/{owner.id}/delete").status_code == 403


# --------------------------------------------------------- 2. colour picker


def test_identity_form_has_no_radio_colour_picker(client):
    html = client.get("/ui/settings/actors/form").text
    picker = html[html.index("agent-color-field") : html.index("</form>", html.index("agent-color-field"))]
    assert 'type="radio"' not in picker
    assert "agent-color-choice" not in picker


def test_identity_form_uses_the_same_swatch_buttons_as_notes_and_projects(client):
    html = client.get("/ui/settings/actors/form").text
    assert 'data-identity-color-pick' in html
    picker = html[html.index('data-identity-color-pick'):]
    picker = picker[: picker.index("</span>", picker.index("</span>") + 1) + len("</span>")]
    buttons = re.findall(r'<button type="button" class="note-color-dot[^>]*>', picker)
    assert len(buttons) >= 2  # "no colour" plus every NOTE_COLORS entry
    for button in buttons:
        assert "data-identity-color=" in button
        assert 'aria-pressed="true"' in button or 'aria-pressed="false"' in button
    # A hidden input carries the chosen value over the real Save submit,
    # same shape the projects composer's own picker uses.
    assert 'data-identity-color-input' in html


def test_identity_form_marks_no_colour_as_the_default_for_a_new_identity(client):
    html = client.get("/ui/settings/actors/form").text
    none_button = re.search(r'<button type="button" class="note-color-dot is-none[^>]*>', html)
    assert none_button and "is-on" in none_button.group(0)
    assert 'aria-pressed="true"' in none_button.group(0)


def test_identity_form_marks_an_existing_actors_colour_as_pressed(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Teal", handle=f"{MARK}-teal", color="teal")
    session.commit()
    html = client.get(f"/ui/settings/actors/{actor.id}/form").text
    teal_button = re.search(r'<button type="button" class="note-color-dot note-color-teal[^>]*>', html)
    assert teal_button and "is-on" in teal_button.group(0)
    assert 'aria-pressed="true"' in teal_button.group(0)
    assert re.search(r'<input type="hidden" name="color" value="teal"[^>]*data-identity-color-input>', html)
