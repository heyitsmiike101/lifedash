"""Phase 146: notification's own column drift, and the 500 it caused.

`notification` shipped in the v1.2.0 baseline and was never touched by an
ALTER since -- every migration in this file adds a NEW table's columns or a
DIFFERENT existing table's, but nothing ever ran against `notification`
itself even as the model grew fields under it. A host whose `notification`
table predates one of those fields carries the gap silently until something
tries to INSERT a row using it: notify()'s own write happens in the same
transaction as whatever triggered it (a post, in practice), so a missing
column there took the whole request down. notify() is only called for an
actor named `owner` (see services/posts.py::_add_inbox_item_once), so the
failure looked like "mentioning owner breaks posts" -- mentioning anyone else
never touched notify() at all.

Two things fix it: migration v30 backfills whatever columns a drifted table
is still missing (first half of this file), and notify()'s own INSERT is now
isolated in a SAVEPOINT so a *future* drift like this can never again take a
caller's transaction down with it (second half, exercised end-to-end through
the real posts API).
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, select, text

from app.migrations.versions import _v30_notification_columns
from app.models import ApiKey, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc

# ----------------------------------------------------------------- migration
#
# notification as it shipped in the v1.2.0 baseline (see app/models.py's
# git history at c498388): channel/target/title/body/created_at, plus a
# listing_id FK that later got dropped along with the listing table (v11) --
# irrelevant to this migration, so left out here the same way other phaseNN
# fixtures only carry the columns their own migration touches.

V1_2_NOTIFICATION_SCHEMA = """
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE notification (
    id INTEGER PRIMARY KEY, channel VARCHAR(32), target TEXT, title TEXT,
    body TEXT, created_at DATETIME
);
"""

MODEL_COLUMNS = {
    "id", "channel", "target", "title", "body", "status", "reason",
    "attempts", "error", "created_at", "sent_at",
}


@pytest.fixture
def v1_2_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v1_2.db'}")
    with engine.begin() as conn:
        for statement in V1_2_NOTIFICATION_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.execute(text(
            "INSERT INTO notification (channel, target, title, body, created_at) "
            "VALUES ('ntfy', 'http://ntfy.example/x', 'old alert', 'body text', "
            "CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) VALUES "
            "('schema_version', '1', CURRENT_TIMESTAMP)"
        ))
    return engine


def _columns(engine, table):
    return {c["name"] for c in inspect(engine).get_columns(table)}


def test_the_migration_adds_every_missing_column(v1_2_db):
    with v1_2_db.begin() as conn:
        _v30_notification_columns(conn)
    assert MODEL_COLUMNS <= _columns(v1_2_db, "notification")


def test_a_row_using_every_column_inserts_cleanly_afterwards(v1_2_db):
    with v1_2_db.begin() as conn:
        _v30_notification_columns(conn)
        conn.execute(text(
            "INSERT INTO notification "
            "(channel, target, title, body, status, reason, attempts, error, "
            "created_at, sent_at) "
            "VALUES ('ntfy', 't', 'new alert', 'b', 'failed', 'boom', 1, "
            "'connection refused', CURRENT_TIMESTAMP, NULL)"
        ))
    with v1_2_db.begin() as conn:
        row = conn.execute(text(
            "SELECT status, reason, attempts, error FROM notification "
            "WHERE title = 'new alert'"
        )).one()
    assert row.status == "failed"
    assert row.reason == "boom"
    assert row.attempts == 1
    assert row.error == "connection refused"


def test_the_old_row_survives_with_sensible_defaults(v1_2_db):
    """The migration is additive -- a row written before it existed must
    still be readable after, with the new columns filled from the model's
    own defaults rather than left to error out as NULL where NOT NULL was
    intended."""
    with v1_2_db.begin() as conn:
        _v30_notification_columns(conn)
    with v1_2_db.begin() as conn:
        row = conn.execute(text(
            "SELECT title, status, attempts FROM notification WHERE title = 'old alert'"
        )).one()
    assert row.title == "old alert"
    assert row.status == "pending"
    assert row.attempts == 0


def test_it_is_idempotent_against_a_drifted_table(v1_2_db):
    with v1_2_db.begin() as conn:
        _v30_notification_columns(conn)
    before = _columns(v1_2_db, "notification")
    with v1_2_db.begin() as conn:
        _v30_notification_columns(conn)  # a second run must not error or duplicate
    assert _columns(v1_2_db, "notification") == before


def test_it_is_a_no_op_against_a_current_table(tmp_path):
    """A fresh install's `notification` comes from create_all() with every
    model column already present -- the migration must still be safe to run
    over it (run_migrations() always runs the whole chain in version order)."""
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    from app.models import Base
    Base.metadata.create_all(engine)
    before = _columns(engine, "notification")
    with engine.begin() as conn:
        _v30_notification_columns(conn)
    assert _columns(engine, "notification") == before


# --------------------------------------------------------- the 500, for real
#
# The regression that matters isn't the migration in isolation -- it's that a
# post mentioning @owner must never 500 again, even against a `notification`
# table that's still missing a column (an install that hasn't restarted since
# upgrading, or some other future drift the migration doesn't yet know
# about). This proves the SAVEPOINT isolation in services/notify.py, not the
# migration, by drifting the *live* test database's own table and going
# through the real API.


def _key_for(session, handle):
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title(), kind="agent")
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{handle}-key", actor=actor, scopes={"posts": "rw"},
    )
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _auth(plaintext):
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _clean(session, client):
    """`client` isn't used directly, but requesting it forces the session-scoped
    TestClient (and the real migrate+seed that creates every table this fixture
    deletes from) into existence before the very first test in this module runs
    -- including the migration-only tests above, which never ask for `client`
    themselves and would otherwise hit "no such table" the first time this
    autouse fixture's own DELETEs run against the as-yet-untouched shared DB."""
    from sqlalchemy import delete

    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        session.execute(delete(actors_svc.Actor).where(actors_svc.Actor.handle != "owner"))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()

    _reset()
    yield
    _reset()


@pytest.fixture
def notification_missing_error_column(db_engine):
    """Drops `error` off the live test database's `notification` table for
    the duration of one test, and puts it back after -- the concrete drift
    the bug report reproduced (renaming the table and recreating it without
    that column made @owner 500 while @scout still 201'd)."""
    with db_engine.begin() as conn:
        conn.execute(text("ALTER TABLE notification DROP COLUMN error"))
    try:
        yield
    finally:
        with db_engine.begin() as conn:
            conn.execute(text("ALTER TABLE notification ADD COLUMN error TEXT"))


def test_mentioning_owner_no_longer_500s_over_a_drifted_notification_table(
    client, session, notification_missing_error_column, monkeypatch,
):
    from app.services import notify as notify_svc

    monkeypatch.setattr(
        notify_svc, "send_ntfy",
        lambda target, title, body, click_url=None: (True, None),
    )

    def _set_kv(key, value):
        from app.models import KVSetting, utcnow
        row = session.get(KVSetting, key)
        if row is None:
            session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
        else:
            row.value = value

    _set_kv("notify_enabled", True)
    _set_kv("notify_target", "http://ntfy.example.lan/lifedash")
    session.commit()
    try:
        _, akey = _key_for(session, "notifier146")
        r = client.post(
            "/api/v1/posts", json={"body": "ping @owner please look"}, headers=_auth(akey),
        )
        assert r.status_code == 201, r.text
        assert session.scalar(select(Post).where(Post.id == r.json()["id"])) is not None
    finally:
        # Same convention test_phase109_feed_api.py's own mention test uses --
        # notify_enabled is global kv_setting, not test-scoped, and left True
        # here it would turn every OTHER module's notify() calls live too.
        _set_kv("notify_enabled", False)
        session.commit()


def test_mentioning_an_agent_still_201s_over_the_same_drifted_table(
    client, session, notification_missing_error_column,
):
    """The control: agent mentions never call notify() at all (only `owner`
    does, see _add_inbox_item_once), so this always passed -- kept here so a
    future change to that gate is caught by the same module."""
    _, akey = _key_for(session, "notifier146b")
    _, other = _key_for(session, "scout146")
    r = client.post(
        "/api/v1/posts", json={"body": "ping @scout146 please look"}, headers=_auth(akey),
    )
    assert r.status_code == 201, r.text
