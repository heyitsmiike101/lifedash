"""The owner is configured, not hardcoded: LIFEDASH_OWNER_NAME seeds it on a
fresh install and migration 38 recovers it on an existing one."""

from __future__ import annotations

import json

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.bootstrap import seed
from app.config import settings
from app.migrations.versions import _v38_owner_handle
from app.models import Actor, Base, KVSetting
from app.services import actors as actors_svc


def _engine():
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    return eng


def test_fresh_bootstrap_seeds_the_owner_from_the_env_name(monkeypatch):
    monkeypatch.setattr(settings, "owner_name", "Alex Doe")
    with Session(_engine()) as s:
        seed(s)
        seed(s)  # idempotent
        owner = actors_svc.owner(s)
        assert owner is not None
        assert owner.display_name == "Alex Doe"
        assert owner.handle == "alex-doe"
        assert owner.kind == "human"
        assert s.get(KVSetting, "owner_handle").value == "alex-doe"
        assert actors_svc.owner_handle(s) == "alex-doe"
        assert len(s.query(Actor).filter(Actor.kind == "human").all()) == 1


def test_default_owner_name(monkeypatch):
    monkeypatch.setattr(settings, "owner_name", "Owner")
    with Session(_engine()) as s:
        seed(s)
        assert actors_svc.owner_handle(s) == "owner"


def test_migration_picks_the_lowest_id_human_actor():
    eng = _engine()
    with eng.begin() as conn:
        for i, (handle, kind) in enumerate([("bot", "agent"), ("pat", "human"), ("sam", "human")], 1):
            conn.execute(
                text("INSERT INTO actor (id, handle, display_name, kind, created_at) "
                     "VALUES (:i, :h, :h, :k, CURRENT_TIMESTAMP)"),
                {"i": i, "h": handle, "k": kind},
            )
        _v38_owner_handle(conn)
        _v38_owner_handle(conn)  # idempotent
        val = conn.execute(text("SELECT value FROM kv_setting WHERE key='owner_handle'")).scalar_one()
    assert json.loads(val) == "pat"
    with Session(eng) as s:
        seed(s)  # after the migration: keeps the existing owner, adds nothing
        assert actors_svc.owner_handle(s) == "pat"
        assert s.query(Actor).filter(Actor.kind == "human").count() == 2
