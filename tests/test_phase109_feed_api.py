"""Phase 109: Posts becomes a social feed.

Two halves. The first (v25_db) proves the migration actually runs against a
database shaped like the deployed one -- every other test in this module
runs against a fresh database, and run_migrations() stamps a fresh one at the
current version without executing a single migration (see
test_phase29_migration.py's own docstring for the same gap). The second is
the feed itself: replies, reactions, mentions fanning out to an inbox, and
the identity rule the whole thing depends on -- the author is always the
key's own actor, never a field the caller can set.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, delete, select, text

from app.config import settings
from app.migrations.versions import _v26_social_posts, run_migrations
from app.models import Actor, ApiKey, InboxItem, KVSetting, Mention, Post, Reaction, utcnow
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import posts as posts_svc

# --------------------------------------------------------------- migration
#
# The post/actor tables as they existed at v25 -- before author_id, parent_id,
# root_id, pinned, reply_count and actor.bio. Only the columns the migration
# touches have to be right.

V25_SCHEMA = """
CREATE TABLE section (
    id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, title VARCHAR(128),
    kind VARCHAR(32), template VARCHAR(128), icon VARCHAR(64),
    sort_order INTEGER, enabled BOOLEAN, pinnable BOOLEAN, config JSON,
    custom_title VARCHAR(128), hidden BOOLEAN
);
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE actor (
    id INTEGER PRIMARY KEY, handle VARCHAR(32) UNIQUE, display_name VARCHAR(120),
    kind VARCHAR(16), color VARCHAR(16), emoji VARCHAR(16),
    created_at DATETIME, last_seen_at DATETIME
);
CREATE TABLE post (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    source VARCHAR(64), source_url TEXT, external_id VARCHAR(191) UNIQUE,
    archived_at DATETIME, created_at DATETIME, updated_at DATETIME
);
"""


@pytest.fixture
def v25_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v25.db'}")
    with engine.begin() as conn:
        for statement in V25_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.execute(text(
            "INSERT INTO actor (handle, display_name, kind, created_at) "
            "VALUES ('owner', 'Owner', 'human', CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO post (title, body, tags, source, created_at, updated_at) VALUES "
            "('First', 'a legacy post', '[]', 'research-run', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),"
            "('Second', 'another one', '[]', 'research-run', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),"
            "('No source', 'nothing to backfill', '[]', NULL, "
            " CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) VALUES "
            "('schema_version', '25', CURRENT_TIMESTAMP)"
        ))
    return engine


def test_v26_backfills_one_actor_per_source_and_sets_author_id(v25_db):
    run_migrations(v25_db)
    with v25_db.begin() as conn:
        rows = conn.execute(text(
            "SELECT p.title, a.handle FROM post p JOIN actor a ON a.id = p.author_id "
            "WHERE p.source = 'research-run'"
        )).all()
        assert len(rows) == 2, "both daily-wrap posts should share ONE actor"
        assert {r[1] for r in rows} == {"research-run"}

        no_source_author = conn.execute(
            text("SELECT author_id FROM post WHERE title = 'No source'")
        ).scalar_one()
        assert no_source_author is None

        # The pre-existing "owner" actor is reused, not duplicated.
        assert conn.execute(
            text("SELECT COUNT(*) FROM actor WHERE handle = 'owner'")
        ).scalar_one() == 1


def test_v26_roots_keep_root_id_null(v25_db):
    """Migration v26 predates replies existing at all -- nothing it backfills
    is a reply, so every post's root_id stays NULL (see models.py::Post)."""
    run_migrations(v25_db)
    with v25_db.begin() as conn:
        assert conn.execute(text("SELECT root_id FROM post")).scalars().all() == [None, None, None]


def test_v26_run_directly_twice_does_not_duplicate_actors_or_rebackfill(v25_db):
    """The exact idempotency the brief asks for: run the migration function
    itself twice and nothing moves the second time."""
    with v25_db.begin() as conn:
        _v26_social_posts(conn)
        first_count = conn.execute(text("SELECT COUNT(*) FROM actor")).scalar_one()
        author_ids = conn.execute(text("SELECT id, author_id FROM post ORDER BY id")).all()

        _v26_social_posts(conn)
        second_count = conn.execute(text("SELECT COUNT(*) FROM actor")).scalar_one()
        author_ids_again = conn.execute(text("SELECT id, author_id FROM post ORDER BY id")).all()

    assert first_count == second_count
    assert author_ids == author_ids_again


def test_the_app_boots_against_the_migrated_database(v25_db):
    """The end of the exercise: migrate, then let a real session read it."""
    run_migrations(v25_db)
    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=v25_db)
    with Session() as session:
        post = session.scalar(select(Post).where(Post.title == "First"))
        assert post.author is not None
        assert post.author.handle == "research-run"
        assert post.root_id is None
        assert post.reply_count == 0
        assert post.pinned is False


# ------------------------------------------------------------------- the API


def _key_for(session, handle, *, scopes=None, kind="agent"):
    """A ready-to-use (Actor, plaintext key) pair with `scopes` on `posts`
    (default full rw) -- the direct-service equivalent of driving
    /ui/settings/api-keys the way test_phase108_api_keys.py's own
    `_create_key` does, but without a form round trip for tests that just
    need an authenticated actor to act as."""
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title(), kind=kind)
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{handle}-key", actor=actor,
        scopes=scopes if scopes is not None else {"posts": "rw"},
    )
    # create_key() flips BOTH read- and write-enforcement ON the moment the
    # api_key table is otherwise empty (see its own is_first_key check) --
    # _clean_feed empties that table before every test, so the FIRST
    # _key_for() call in a test would otherwise make every unauthenticated
    # GET (and, since Phase 120, every unauthenticated write -- and unlike
    # reads, that one does NOT turn itself back off just because the key
    # this call made gets cleaned up) later in that same test or a LATER
    # module 401. These tests are about identity and fan-out, not
    # read/write-gating (test_phase108_api_keys.py already owns that), so
    # both stay off here.
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _auth(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _clean_feed(session):
    """Session-scoped `client`, so every write here would otherwise bleed
    into the next test (and into test_phase23_posts.py / test_phase108's own
    assertions, which count rows). Cleaned at both ends, same convention
    test_phase108_api_keys.py's own `_clean_keys` uses for the same reason."""
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        session.execute(delete(Actor).where(Actor.handle != "owner"))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()

    _reset()
    yield
    _reset()


# --------------------------------------------------------- reply threading


def test_a_reply_carries_the_roots_id_and_bumps_its_reply_count(client, session):
    _, akey = _key_for(session, "scout")
    _, hkey = _key_for(session, "helper")

    root = client.post("/api/v1/posts", json={"body": "root post"}, headers=_auth(akey)).json()
    reply = client.post(
        "/api/v1/posts", json={"body": "a reply", "parent_id": root["id"]}, headers=_auth(hkey),
    ).json()

    assert reply["parent_id"] == root["id"]
    assert reply["root_id"] == root["id"]
    assert root["root_id"] is None

    refreshed_root = client.get(f"/api/v1/posts/{root['id']}").json()
    assert refreshed_root["reply_count"] == 1

    conversation = [p["id"] for p in client.get(f"/api/v1/posts/{root['id']}/thread").json()]
    assert conversation == [root["id"], reply["id"]]


def test_roots_only_keeps_replies_off_the_main_feed(client, session):
    _, akey = _key_for(session, "scout2")
    root = client.post("/api/v1/posts", json={"body": "root"}, headers=_auth(akey)).json()
    client.post("/api/v1/posts", json={"body": "reply", "parent_id": root["id"]}, headers=_auth(akey))

    ids = [p["id"] for p in client.get("/api/v1/posts").json()]
    assert ids == [root["id"]]
    assert len(client.get("/api/v1/posts?roots_only=false").json()) == 2


# ------------------------------------------------------------------ reactions


def test_reactions_toggle_off_and_replace(client, session):
    _, akey = _key_for(session, "author1")
    _, rkey = _key_for(session, "reactor1")

    pid = client.post("/api/v1/posts", json={"body": "react to me"}, headers=_auth(akey)).json()["id"]

    r = client.post(f"/api/v1/posts/{pid}/reactions", json={"value": 1}, headers=_auth(rkey))
    assert r.status_code == 201
    assert r.json()["reactions"] == {"up": 1, "down": 0}

    # The same value again removes it.
    r = client.post(f"/api/v1/posts/{pid}/reactions", json={"value": 1}, headers=_auth(rkey))
    assert r.json()["reactions"] == {"up": 0, "down": 0}

    # A different value replaces it, never stacking with an old one.
    client.post(f"/api/v1/posts/{pid}/reactions", json={"value": 1}, headers=_auth(rkey))
    r = client.post(f"/api/v1/posts/{pid}/reactions", json={"value": -1}, headers=_auth(rkey))
    assert r.json()["reactions"] == {"up": 0, "down": 1}

    r = client.delete(f"/api/v1/posts/{pid}/reactions", headers=_auth(rkey))
    assert r.json()["reactions"] == {"up": 0, "down": 0}


def test_reacting_to_your_own_post_never_notifies_you(client, session):
    """react()'s own inbox item is skipped when actor == post author -- see
    services/posts.py::_add_inbox_item_once's self-check."""
    _, akey = _key_for(session, "selfreactor")
    pid = client.post("/api/v1/posts", json={"body": "my own post"}, headers=_auth(akey)).json()["id"]
    client.post(f"/api/v1/posts/{pid}/reactions", json={"value": 1}, headers=_auth(akey))

    assert client.get("/api/v1/inbox", headers=_auth(akey)).json() == []


# ------------------------------------------------------------------- mentions


def test_mentions_resolve_to_actors_fan_out_to_the_inbox_and_never_self_mention(client, session):
    author, akey = _key_for(session, "writer1")
    target, tkey = _key_for(session, "target1")

    post = client.post(
        "/api/v1/posts",
        json={"body": f"hey @{target.handle} and @{author.handle}, check this out"},
        headers=_auth(akey),
    ).json()

    mention_actor_ids = {
        m.actor_id for m in session.scalars(select(Mention).where(Mention.post_id == post["id"]))
    }
    assert mention_actor_ids == {target.id}, "the author must never mention themselves"

    inbox = client.get("/api/v1/inbox", headers=_auth(tkey)).json()
    assert len(inbox) == 1
    assert inbox[0]["kind"] == "mention"
    assert inbox[0]["post"]["id"] == post["id"]
    assert inbox[0]["from_actor"]["handle"] == author.handle


def test_resaving_an_unchanged_body_never_duplicates_the_inbox_item(client, session):
    author, akey = _key_for(session, "writer2")
    target, tkey = _key_for(session, "target2")

    post = client.post(
        "/api/v1/posts", json={"body": f"hey @{target.handle}"}, headers=_auth(akey),
    ).json()
    client.patch(f"/api/v1/posts/{post['id']}", json={"body": post["body"]}, headers=_auth(akey))

    assert len(client.get("/api/v1/inbox", headers=_auth(tkey)).json()) == 1


def test_removing_a_mention_from_the_body_removes_the_mention_row(client, session):
    author, akey = _key_for(session, "writer3")
    target, _ = _key_for(session, "target3")

    post = client.post(
        "/api/v1/posts", json={"body": f"hey @{target.handle}"}, headers=_auth(akey),
    ).json()
    client.patch(f"/api/v1/posts/{post['id']}", json={"body": "nothing to see here now"}, headers=_auth(akey))

    assert session.scalars(select(Mention).where(Mention.post_id == post["id"])).all() == []


def test_inbox_shows_owners_reply(client, session):
    author, akey = _key_for(session, "reporter1")
    owner_actor = actors_svc.owner(session)
    _, mkey = api_keys_svc.create_key(
        session, name="owner-key", actor=owner_actor, scopes={"posts": "rw"},
    )
    session.commit()

    root = client.post("/api/v1/posts", json={"body": "status update"}, headers=_auth(akey)).json()
    client.post(
        "/api/v1/posts", json={"body": "nice work", "parent_id": root["id"]}, headers=_auth(mkey),
    )

    inbox = client.get("/api/v1/inbox", headers=_auth(akey)).json()
    assert any(
        i["kind"] == "reply" and i["from_actor"]["handle"] == "owner" for i in inbox
    ), inbox


def test_mark_seen_marks_only_this_actors_unseen_items(client, session):
    author, akey = _key_for(session, "reporter2")
    target, tkey = _key_for(session, "target4")
    client.post("/api/v1/posts", json={"body": f"hi @{target.handle}"}, headers=_auth(akey))

    assert len(client.get("/api/v1/inbox?unseen=1", headers=_auth(tkey)).json()) == 1

    r = client.post("/api/v1/inbox/seen", json={}, headers=_auth(tkey))
    assert r.status_code == 200
    assert r.json()["marked_seen"] == 1

    assert client.get("/api/v1/inbox?unseen=1", headers=_auth(tkey)).json() == []
    # Seen items still show up unfiltered.
    assert len(client.get("/api/v1/inbox", headers=_auth(tkey)).json()) == 1

    # A second call finds nothing left to mark.
    r = client.post("/api/v1/inbox/seen", json={}, headers=_auth(tkey))
    assert r.json()["marked_seen"] == 0


def test_unseen_count_respects_hidden_tags(session):
    author = actors_svc.get_or_create(session, "hider-author")
    target = actors_svc.get_or_create(session, "hider-target")
    posts_svc.create_post(session, body=f"hey @{target.handle} #secret", author=author)
    session.commit()

    assert posts_svc.unseen_count(session, target) == 1
    assert posts_svc.unseen_count(session, target, hidden_tags=["secret"]) == 0


# -------------------------------------------------------------------- identity


def test_author_is_always_the_keys_own_actor_never_the_source_field(client, session):
    """The whole point of a scoped, actor-bound key: a key for actor A cannot
    post as B, even by naming B in `source`."""
    actor_a, key_a = _key_for(session, "actor-a")
    r = client.post(
        "/api/v1/posts", json={"body": "pretending", "source": "actor-b"}, headers=_auth(key_a),
    )
    assert r.status_code == 201
    assert r.json()["author"]["handle"] == "actor-a"
    assert r.json()["source"] == "actor-b", "the display chip still honours source"


def test_legacy_token_posts_still_work_and_get_a_source_derived_author(client, monkeypatch):
    monkeypatch.setattr(settings, "api_token", "legacy-secret-109")
    r = client.post(
        "/api/v1/posts", json={"body": "via legacy token", "source": "legacy-runner"},
        headers={"Authorization": "Bearer legacy-secret-109"},
    )
    assert r.status_code == 201
    assert r.json()["author"]["handle"] == "legacy-runner"


def test_a_read_only_key_gets_403_on_post(client, session):
    _, key = _key_for(session, "reader-only1", scopes={"posts": "r"})
    r = client.post("/api/v1/posts", json={"body": "nope"}, headers=_auth(key))
    assert r.status_code == 403
    assert r.json()["detail"] == "key lacks posts:w"


def test_posting_an_author_field_is_a_422_not_a_silent_ignore(client, session):
    _, key = _key_for(session, "author-field-tester")
    r = client.post(
        "/api/v1/posts", json={"body": "nice try", "author": "owner"}, headers=_auth(key),
    )
    assert r.status_code == 422


# --------------------------------------------------------------------- notify


def _set_kv(session, key, value):
    row = session.get(KVSetting, key)
    if row is None:
        session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value


def test_mentioning_owner_pushes_a_notification(client, session, monkeypatch):
    from app.services import notify as notify_svc

    calls = []
    monkeypatch.setattr(
        notify_svc, "send_ntfy",
        lambda target, title, body, click_url=None: calls.append((title, click_url)) or (True, None),
    )
    _set_kv(session, "notify_enabled", True)
    _set_kv(session, "notify_target", "http://ntfy.example.lan/lifedash")
    session.commit()
    try:
        _, akey = _key_for(session, "notifier1")
        r = client.post(
            "/api/v1/posts", json={"body": "ping @owner please look"}, headers=_auth(akey),
        )
        assert r.status_code == 201
        assert calls, "notify() was never invoked for an @owner mention"
        title, click_url = calls[0]
        assert title == "@notifier1 mentioned you"
        assert click_url == f"/posts?post={r.json()['id']}"
    finally:
        _set_kv(session, "notify_enabled", False)
        session.commit()


# -------------------------------------------------------------------- excerpt


def test_excerpt_strips_markdown_and_escapes_but_keeps_the_words(client, session):
    """"Escaping both ways": text that WAS backslash-escaped and text that
    was never touched both come out as the same plain, readable words --
    plain_text() is for a search snippet, not HTML, so nothing is re-escaped
    into entities either."""
    _, akey = _key_for(session, "excerpter1")
    client.post(
        "/api/v1/posts",
        json={"body": "This has \\*escaped\\* stars and **real bold** text."},
        headers=_auth(akey),
    )
    excerpt = client.get("/api/v1/posts").json()[0]["excerpt"]
    assert "\\" not in excerpt, "the escape backslash itself must never leak into a snippet"
    assert "*" not in excerpt, "markdown emphasis markers are stripped either way"
    assert "escaped stars" in excerpt
    assert "real bold text" in excerpt
