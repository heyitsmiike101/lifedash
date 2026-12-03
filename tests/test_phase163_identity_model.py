"""Phase 163: devices belong to people, one key per identity, and the UI
acts as whoever the device belongs to (slice 15A, v1.41).

Until this slice every UI write -- a post, a reply, a reaction, an inbox
read, the sidebar's unseen count -- was attributed to `owner` no matter which
phone or laptop it came from, because the UI has no key of its own and owner
was the only person the app knew. Now a device (its cookie `name`, which is
all a device IS here) can be assigned to an actor, and actors_svc.current()
answers that actor for anything that device does; an unassigned device still
acts as owner, exactly as before. Alongside it: an identity holds at most one
active API key (minting revokes, rotate_key is the regenerate button), the
handle is derived from the display name but an EXISTING handle never moves
(it keys every @mention and inbox row), `kind` survives only as the source
of the feed's AGENT badge, and emoji/bio are retained-but-unused columns.

The last test is the grep-style guard (same shape as
test_phase22_device_view.py's serialize_view sweep): nothing in app/ may
branch on `kind` except the badge and the one service that names it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.migrations.versions import _v32_one_key_per_actor
from app.models import Actor, ApiKey, DeviceAssignment, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import posts as posts_svc

_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean(client, session):
    """Same convention every posts/actors-touching module in this suite uses:
    `client` is session-scoped over one database, so posts, keys and device
    assignments made here would otherwise bleed into another test's counts.
    The cookie jar is cleared too -- a device name left in it would make
    the next test's "unassigned device" quietly assigned."""
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        session.execute(delete(DeviceAssignment))
        session.execute(delete(Actor).where(Actor.handle != "owner"))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()
        client.cookies.clear()

    _reset()
    yield
    _reset()


def _actor(session, display_name, *, is_agent=False):
    actor = actors_svc.create_actor(session, display_name=display_name, is_agent=is_agent)
    session.commit()
    return actor


def _as_device(client, name):
    """Names this client's device -- the exact cookie a browser carries after
    the sidebar footer's rename (services/device.py)."""
    client.cookies.set("lifedash_view", '{"name": "%s"}' % name)


def _ui_post(client, body):
    r = client.post("/ui/posts", data={"body": body, "title": "", "tags": "", "tag": "", "q": ""},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    return r


def _newest_post(session):
    session.expire_all()
    return session.scalar(select(Post).order_by(Post.id.desc()))


# ============================================================ who is acting


def test_an_unassigned_device_still_posts_as_owner(client, session):
    _as_device(client, "Hermione")
    _ui_post(client, "from a phone nobody has claimed")
    post = _newest_post(session)
    assert post.author.handle == "owner"


def test_a_device_with_no_name_at_all_posts_as_owner(client, session):
    client.cookies.clear()
    _ui_post(client, "from a cookie-less request")
    assert _newest_post(session).author.handle == "owner"


def test_assigning_a_device_makes_its_ui_posts_authored_by_that_actor(client, session):
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    session.commit()

    _as_device(client, "Hermione")
    r = _ui_post(client, "hello from Sam's phone")
    post = _newest_post(session)
    assert post.author_id == sam.id
    # And the card the wall renders says so, with the composer avatar
    # showing the current actor's initial rather than the owner's.
    assert "@sam" in r.text


def test_a_reply_and_a_reaction_from_an_assigned_device_are_that_actors(client, session):
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    owner = actors_svc.owner(session)
    root, _ = posts_svc.create_post(session, body="a root post by owner", author=owner)
    session.commit()

    _as_device(client, "Hermione")
    r = client.post(f"/ui/posts/{root.id}/reply", data={"body": "a reply from Sam"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    reply = session.scalar(select(Post).where(Post.parent_id == root.id))
    assert reply is not None and reply.author_id == sam.id

    r = client.post(f"/ui/posts/{root.id}/react", data={"value": "1"}, headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    reaction = session.scalar(select(Reaction).where(Reaction.post_id == root.id))
    assert reaction is not None and reaction.actor_id == sam.id


def test_an_api_write_is_still_the_keys_actor_not_the_device(client, session):
    """current() is a UI rule. An agent posting over the API is whoever its
    key is bound to, whatever cookie happens to ride along."""
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    scout = _actor(session, "Scout", is_agent=True)
    _, plaintext = api_keys_svc.create_key(session, name="k", actor=scout, scopes={"posts": "rw"})
    session.commit()

    _as_device(client, "Hermione")
    r = client.post("/api/v1/posts", json={"body": "from the api"},
                    headers={"Authorization": f"Bearer {plaintext}"})
    assert r.status_code == 201, r.text
    assert _newest_post(session).author_id == scout.id


def test_the_edit_and_delete_guards_follow_the_current_actor(client, session):
    """The 403 that used to say "only owner" is now "only the author": Sam's
    device can edit Sam's reply and cannot touch the owner's."""
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    owner = actors_svc.owner(session)
    root, _ = posts_svc.create_post(session, body="owner's root", author=owner)
    mine, _ = posts_svc.create_post(session, body="sam's reply", author=sam, parent=root)
    session.commit()

    _as_device(client, "Hermione")
    r = client.post(f"/ui/posts/{mine.id}/edit", data={"body": "sam's reply, edited"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    r = client.post(f"/ui/posts/{root.id}/edit", data={"body": "hijacked"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 403
    assert "only the author" in r.text


def test_reassigning_moves_the_device(client, session):
    sam = _actor(session, "Sam")
    alex = _actor(session, "Alex")
    actors_svc.assign_device(session, sam, "Hermione")
    actors_svc.assign_device(session, alex, "Hermione")
    session.commit()

    assert actors_svc.assignments(session) == {"Hermione": alex.id}
    assert actors_svc.devices_for(session, sam) == []
    assert actors_svc.devices_for(session, alex) == ["Hermione"]
    assert session.scalar(select(DeviceAssignment).where(DeviceAssignment.device_name == "Hermione")).actor_id == alex.id

    _as_device(client, "Hermione")
    _ui_post(client, "after the move")
    assert _newest_post(session).author_id == alex.id


def test_unassigning_falls_the_device_back_to_owner(client, session):
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    session.commit()
    actors_svc.unassign_device(session, "Hermione")
    session.commit()
    assert actors_svc.assignments(session) == {}

    _as_device(client, "Hermione")
    _ui_post(client, "unclaimed again")
    assert _newest_post(session).author.handle == "owner"


def test_deleting_the_actor_cascades_the_assignment_and_falls_back_to_owner(client, session):
    """models.py::DeviceAssignment's ON DELETE CASCADE, proven end to end:
    the row goes with the actor (app/db.py turns PRAGMA foreign_keys on),
    and the device is quietly owner's again rather than a 500 on a dangling
    actor_id."""
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    session.commit()

    r = client.post(f"/ui/settings/actors/{sam.id}/delete", headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    session.expire_all()
    assert session.scalar(select(DeviceAssignment).where(DeviceAssignment.device_name == "Hermione")) is None

    _as_device(client, "Hermione")
    _ui_post(client, "the phone of someone who no longer exists")
    assert _newest_post(session).author.handle == "owner"


def test_assign_device_refuses_a_blank_name(session):
    sam = _actor(session, "Sam")
    with pytest.raises(ValueError):
        actors_svc.assign_device(session, sam, "   ")


# ================================================================ the badge


def test_the_unseen_badge_counts_the_current_actors_inbox(client, session):
    """_badges is one of the thirteen sites that switched: Sam's device
    must see SAM's unseen mentions, not the owner's -- and the owner's device the owner's."""
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    scout = _actor(session, "Scout", is_agent=True)
    posts_svc.create_post(session, body="hey @sam look at this", author=scout)
    posts_svc.create_post(session, body="hey @owner look at this too", author=scout)
    posts_svc.create_post(session, body="and @owner again", author=scout)
    session.commit()

    _as_device(client, "Hermione")
    assert client.get("/ui/posts/pulse").json()["unseen"] == 1
    html = client.get("/notes").text
    assert re.search(r'id="sidebar-badge-posts"[^>]*>\s*1\s*<', html), html

    _as_device(client, "Ron")  # nobody's -- so owner's
    assert client.get("/ui/posts/pulse").json()["unseen"] == 2


def test_the_mentions_view_marks_the_current_actors_inbox_seen(client, session):
    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    scout = _actor(session, "Scout", is_agent=True)
    posts_svc.create_post(session, body="ping @sam", author=scout)
    posts_svc.create_post(session, body="ping @owner", author=scout)
    session.commit()

    _as_device(client, "Hermione")
    assert client.get("/posts?mentions=1").status_code == 200
    assert client.get("/ui/posts/pulse").json()["unseen"] == 0
    # the owner's own mention is still unread: Sam's device read Sam's inbox.
    _as_device(client, "Ron")
    assert client.get("/ui/posts/pulse").json()["unseen"] == 1


def test_notify_stays_keyed_to_owner_not_the_device(session, monkeypatch):
    """A push goes to ONE ntfy target, not to a device -- see the comment on
    _add_inbox_item_once in services/posts.py. Sam's mention makes an inbox
    row (the badge above proves that) but never a notification."""
    calls = []
    monkeypatch.setattr(posts_svc, "notify", lambda *a, **k: calls.append(k))
    _actor(session, "Sam")
    scout = _actor(session, "Scout", is_agent=True)
    posts_svc.create_post(session, body="ping @sam", author=scout)
    session.commit()
    assert calls == []
    posts_svc.create_post(session, body="ping @owner", author=scout)
    session.commit()
    assert len(calls) == 1


# ================================================================== keys


def test_creating_a_second_key_revokes_the_first_in_the_same_transaction(session):
    scout = _actor(session, "Scout", is_agent=True)
    first, _ = api_keys_svc.create_key(session, name="one", actor=scout, scopes={"posts": "rw"})
    second, _ = api_keys_svc.create_key(session, name="two", actor=scout, scopes={"posts": "rw"})
    # Not yet committed -- and the first is already revoked in this session.
    assert first.revoked_at is not None
    assert second.revoked_at is None
    session.commit()
    active = api_keys_svc.active_key_for(session, scout)
    assert active is not None and active.id == second.id


def test_rotate_key_returns_a_new_plaintext_and_revokes_the_old_prefix(client, session):
    scout = _actor(session, "Scout", is_agent=True)
    old, old_plain = api_keys_svc.create_key(session, name="scout key", actor=scout, scopes={"posts": "rw"})
    session.commit()
    old_prefix = old.prefix

    new, new_plain = api_keys_svc.rotate_key(session, scout, scopes={"posts": "rw"})
    session.commit()
    assert new_plain != old_plain and new_plain.startswith("ldk_")
    assert new.prefix != old_prefix
    assert new.name == "scout key"  # carried over
    revoked = session.scalar(select(ApiKey).where(ApiKey.prefix == old_prefix))
    assert revoked is not None and revoked.revoked_at is not None

    # The old secret is dead over the wire, the new one lives.
    r = client.get("/api/v1/posts", headers={"Authorization": f"Bearer {old_plain}"})
    assert r.status_code == 401
    r = client.get("/api/v1/posts", headers={"Authorization": f"Bearer {new_plain}"})
    assert r.status_code == 200


def test_a_rotation_clears_the_actors_older_revoked_keys(session):
    """Where "Delete all revoked" went: at most one dead key per actor
    lingers, and it goes on the next turnover."""
    scout = _actor(session, "Scout", is_agent=True)
    api_keys_svc.create_key(session, name="a", actor=scout, scopes={})
    api_keys_svc.create_key(session, name="b", actor=scout, scopes={})
    api_keys_svc.create_key(session, name="c", actor=scout, scopes={})
    session.commit()
    rows = session.scalars(select(ApiKey).where(ApiKey.actor_id == scout.id)).all()
    assert sorted(k.name for k in rows) == ["b", "c"]
    assert [k.name for k in rows if k.revoked_at is None] == ["c"]


def test_active_key_for_is_none_for_an_actor_with_only_revoked_keys(session):
    scout = _actor(session, "Scout", is_agent=True)
    key, _ = api_keys_svc.create_key(session, name="a", actor=scout, scopes={})
    api_keys_svc.revoke(session, key)
    session.commit()
    assert api_keys_svc.active_key_for(session, scout) is None


def test_the_key_route_regenerates_rather_than_adding(client, session):
    """The panel's Regenerate (slice 15B: `POST /ui/settings/api-keys` with
    the identity's handle and the chart) is one rotation, never a second
    active key."""
    scout = _actor(session, "Scout", is_agent=True)
    old, _ = api_keys_svc.create_key(session, name="scout key", actor=scout, scopes={"notes": "r"})
    session.commit()
    r = client.post("/ui/settings/api-keys", data={"actor_handle": "scout", "notes_r": "1"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    assert "only time you'll see this key" in r.text
    session.expire_all()
    active = [k for k in session.scalars(select(ApiKey).where(ApiKey.actor_id == scout.id)) if k.revoked_at is None]
    assert len(active) == 1 and active[0].id != old.id
    assert active[0].scopes["notes"] == "r"  # the chart said read, and only read


# ============================================================ migration v32


def _raw_key(session, actor, name, *, last_used_at=None):
    """An ApiKey row written PAST create_key()'s one-active rule, the way a
    pre-v1.41 install holds several -- the migration's input, not a
    service call."""
    import hashlib

    key = ApiKey(
        actor_id=actor.id, name=name, prefix="ldk_" + name[:8].ljust(8, "x"),
        key_hash=hashlib.sha256(f"{actor.id}:{name}".encode()).hexdigest(),
        scopes={}, last_used_at=last_used_at,
    )
    session.add(key)
    session.flush()
    return key


def test_v32_collapses_three_active_keys_to_the_most_recently_used(session, db_engine):
    from datetime import datetime, timezone

    scout = _actor(session, "Scout", is_agent=True)
    _raw_key(session, scout, "oldest")
    _raw_key(session, scout, "used-recently", last_used_at=datetime(2026, 9, 1, 12, tzinfo=timezone.utc))
    _raw_key(session, scout, "newest")
    session.commit()
    assert len([k for k in session.scalars(select(ApiKey).where(ApiKey.actor_id == scout.id)) if k.revoked_at is None]) == 3

    with db_engine.begin() as conn:
        _v32_one_key_per_actor(conn)
    session.expire_all()
    keys = {k.name: k for k in session.scalars(select(ApiKey).where(ApiKey.actor_id == scout.id))}
    assert keys["used-recently"].revoked_at is None
    assert keys["oldest"].revoked_at is not None
    assert keys["newest"].revoked_at is not None

    # Idempotent: a second run changes nothing.
    stamps = {name: k.revoked_at for name, k in keys.items()}
    with db_engine.begin() as conn:
        _v32_one_key_per_actor(conn)
    session.expire_all()
    keys = {k.name: k for k in session.scalars(select(ApiKey).where(ApiKey.actor_id == scout.id))}
    assert {name: k.revoked_at for name, k in keys.items()} == stamps


def test_v32_falls_back_to_the_newest_when_nothing_was_ever_used(session, db_engine):
    scout = _actor(session, "Scout", is_agent=True)
    _raw_key(session, scout, "first")
    _raw_key(session, scout, "second")
    session.commit()
    with db_engine.begin() as conn:
        _v32_one_key_per_actor(conn)
    session.expire_all()
    keys = {k.name: k for k in session.scalars(select(ApiKey).where(ApiKey.actor_id == scout.id))}
    assert keys["second"].revoked_at is None
    assert keys["first"].revoked_at is not None


# ================================================================ handles


def test_suggest_handle_derives_cleans_and_uniquifies(session):
    assert actors_svc.suggest_handle(session, "Research Scout") == "research-scout"
    assert actors_svc.suggest_handle(session, "Owner") == "owner-2"  # owner is seeded
    _actor(session, "Owner")  # takes owner-2
    assert actors_svc.suggest_handle(session, "Owner") == "owner-3"
    assert actors_svc.suggest_handle(session, "!!!") == "agent"
    long = actors_svc.suggest_handle(session, "x" * 40)
    assert len(long) <= 32


def test_create_actor_derives_the_handle_and_a_display_name_change_keeps_it(session):
    scout = _actor(session, "Scout")
    assert scout.handle == "scout"
    actors_svc.update_actor(session, scout, display_name="Research Scout")
    session.commit()
    session.refresh(scout)
    assert scout.display_name == "Research Scout"
    assert scout.handle == "scout"


def test_an_explicit_handle_edit_must_be_free_and_owners_is_locked(session):
    scout = _actor(session, "Scout")
    other = _actor(session, "Other")
    with pytest.raises(ValueError, match="already exists"):
        actors_svc.update_actor(session, scout, handle="other")
    actors_svc.update_actor(session, scout, handle="Scout Two")
    assert scout.handle == "scout-two"
    with pytest.raises(ValueError, match="owner"):
        actors_svc.update_actor(session, actors_svc.owner(session), handle="michael")
    assert other.handle == "other"


def test_the_ui_create_form_derives_a_handle_when_none_is_typed(client, session):
    r = client.post("/ui/settings/actors", data={"display_name": "Research Scout", "kind": "agent"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    actor = session.scalar(select(Actor).where(Actor.handle == "research-scout"))
    assert actor is not None and actor.kind == "agent"


def test_the_api_ignores_bio_and_emoji_and_accepts_is_agent(client, session):
    """`extra="ignore"` on ActorIn: an older script still sending the
    retired fields keeps working; nothing writes them."""
    r = client.post("/api/v1/actors", json={
        "handle": "oldscript", "display_name": "Old Script", "bio": "x", "emoji": "y", "is_agent": False,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "human" and body["is_agent"] is False
    assert "bio" not in body and "emoji" not in body
    actor = session.scalar(select(Actor).where(Actor.handle == "oldscript"))
    assert actor.bio is None and actor.emoji is None


def test_known_device_names_reports_what_the_install_has_seen(session):
    from app.models import Note, NoteRevision
    from app.services import notes as notes_svc

    sam = _actor(session, "Sam")
    actors_svc.assign_device(session, sam, "Hermione")
    note = notes_svc.create_note(session, body="a note")
    session.add(NoteRevision(note_id=note.id, body="a note", device="Dobby", source="ui"))
    session.commit()
    names = actors_svc.known_device_names(session)
    assert "Hermione" in names and "Dobby" in names
    session.execute(delete(NoteRevision).where(NoteRevision.device == "Dobby"))
    session.execute(delete(Note).where(Note.id == note.id))
    session.commit()


# =========================================================== the badge only


_ALLOWED_KIND_READERS = {
    # The badge itself.
    "app/templates/partials/post_card.html",
    # The one service that names the flag (is_agent) and the create/edit
    # validation of the value itself.
    "app/services/actors.py",
}


def test_nothing_but_the_badge_branches_on_actor_kind():
    """Decision 3 of slice 15A: `Actor.kind` survives ONLY as the source of
    the feed's AGENT badge. Python and templates under app/ are swept for a
    comparison against the literal agent/human values; anything outside the
    allow-list is a second reader that would let "agent" mean something
    again (the v1.39 "an agent must have a key" rule was exactly that).
    Section/note/link kinds have their own vocabularies and never compare
    against these two words, so the literal is what makes this precise."""
    pattern = re.compile(r"""kind\s*(?:==|!=|in\b|not\s+in\b)\s*[\(\[]?\s*['"](?:agent|human)['"]"""
                         r"""|['"](?:agent|human)['"]\s*(?:==|!=)\s*\w*\.?kind"""
                         r"""|(?:selectattr|rejectattr)\(\s*['"]kind['"]""")
    offenders = []
    for path in sorted((_ROOT / "app").rglob("*")):
        if path.suffix not in (".py", ".html") or not path.is_file():
            continue
        rel = path.relative_to(_ROOT).as_posix()
        if rel in _ALLOWED_KIND_READERS:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("{#"):
                continue
            if pattern.search(stripped):
                offenders.append(f"{rel}:{lineno}: {stripped}")
    assert not offenders, (
        "Actor.kind read outside the badge -- route it through actors_svc.is_agent "
        "or drop the branch:\n" + "\n".join(offenders)
    )
