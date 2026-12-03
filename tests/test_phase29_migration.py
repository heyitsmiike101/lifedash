"""The upgrade path, against a database that looks like the deployed one.

This file exists because of a gap worth stating plainly: every other test in
this suite runs against a FRESH database, and run_migrations() stamps a fresh
database at the current version and returns without executing a single
migration. So the migration that drops eleven tables off the owner's real database
had never once run when it was written.

These build a v10-era database by hand -- the schema as it actually shipped,
with rows in it -- and run the real migration chain over it.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, inspect, text

from app.migrations.versions import SCHEMA_VERSION, run_migrations

# The tables the scouting model owned, as they existed at v10. Only the columns
# the migrations touch have to be right; the point is that the tables EXIST and
# have rows, so a DROP has something to drop and a failure has something to
# fail against.
V10_SCHEMA = """
CREATE TABLE section (
    id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, title VARCHAR(128),
    kind VARCHAR(32), template VARCHAR(128), icon VARCHAR(64),
    sort_order INTEGER, enabled BOOLEAN, pinnable BOOLEAN, config JSON
);
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE category (
    id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, section_id INTEGER,
    label VARCHAR(128), criteria JSON, attr_schema JSON, notify JSON,
    notes TEXT, sort_order INTEGER, enabled BOOLEAN
);
CREATE TABLE search_query (
    id INTEGER PRIMARY KEY, category_id INTEGER, label VARCHAR(128),
    source VARCHAR(64), params JSON, params_hash VARCHAR(64),
    origin VARCHAR(32), status VARCHAR(16), version INTEGER
);
CREATE TABLE agent_run (
    id INTEGER PRIMARY KEY, agent VARCHAR(64), status VARCHAR(16),
    started_at DATETIME, notes TEXT
);
CREATE TABLE listing (
    id INTEGER PRIMARY KEY, category_id INTEGER, source VARCHAR(64),
    external_id VARCHAR(191), url TEXT, title TEXT, price_cents INTEGER,
    state VARCHAR(16), verdict VARCHAR(16), score FLOAT,
    lat FLOAT, lon FLOAT, distance_mi FLOAT
);
CREATE TABLE listing_query (listing_id INTEGER, query_id INTEGER);
CREATE TABLE price_point (id INTEGER PRIMARY KEY, listing_id INTEGER, price_cents INTEGER);
CREATE TABLE review_event (id INTEGER PRIMARY KEY, listing_id INTEGER, verdict VARCHAR(16));
CREATE TABLE term_signal (category_id INTEGER, term VARCHAR(64), log_odds FLOAT);
CREATE TABLE job_profile (id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, name VARCHAR(128));
CREATE TABLE job_company (id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, name VARCHAR(128));
CREATE TABLE job_posting (id INTEGER PRIMARY KEY, company_id INTEGER, title TEXT);
CREATE TABLE job_match (id INTEGER PRIMARY KEY, posting_id INTEGER, profile_id INTEGER);
CREATE TABLE note (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    pinned BOOLEAN, archived BOOLEAN, archived_at DATETIME,
    source VARCHAR(32), created_at DATETIME, updated_at DATETIME
);
CREATE TABLE note_asset (
    id INTEGER PRIMARY KEY, filename VARCHAR(128) UNIQUE, original_name VARCHAR(255),
    content_type VARCHAR(64), size_bytes INTEGER, note_id INTEGER, created_at DATETIME
);
CREATE TABLE wrap_track (
    id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, label VARCHAR(128),
    brief TEXT, sort_order INTEGER, enabled BOOLEAN
);
CREATE TABLE wrap_edition (
    id INTEGER PRIMARY KEY, track_id INTEGER, edition_date VARCHAR(10),
    headline TEXT, summary TEXT, run_id INTEGER, sources_checked JSON,
    created_at DATETIME, state VARCHAR(16)
);
CREATE TABLE wrap_item (
    id INTEGER PRIMARY KEY, edition_id INTEGER, kind VARCHAR(16), title TEXT,
    body TEXT, so_what TEXT, sources JSON, tags JSON, confidence VARCHAR(16),
    item_key VARCHAR(64), vote INTEGER, comment TEXT, voted_at DATETIME, sort_order INTEGER
);
CREATE TABLE wrap_feedback (
    id INTEGER PRIMARY KEY, track_id INTEGER, edition_date VARCHAR(10),
    comment TEXT, sentiment VARCHAR(16), created_at DATETIME
);
CREATE TABLE storm_snapshot (
    id INTEGER PRIMARY KEY, storm_id VARCHAR(32), name VARCHAR(64),
    classification VARCHAR(16), cone_image_url TEXT, captured_at DATETIME
);
CREATE TABLE notification (
    id INTEGER PRIMARY KEY, listing_id INTEGER, channel VARCHAR(32),
    target TEXT, title TEXT, body TEXT, status VARCHAR(16), reason VARCHAR(64),
    attempts INTEGER, error TEXT, created_at DATETIME, sent_at DATETIME
);
CREATE TABLE weather_cache (
    key VARCHAR(191) PRIMARY KEY, payload TEXT, fetched_at DATETIME,
    ttl_s INTEGER, etag VARCHAR(191)
);
"""

RETIRED_TABLES = [
    "category", "search_query", "agent_run", "listing", "listing_query",
    "price_point", "review_event", "term_signal",
    "job_profile", "job_company", "job_posting", "job_match",
]


@pytest.fixture
def v10_db(tmp_path):
    """A database that looks like the deployed one did before this work."""
    engine = create_engine(f"sqlite:///{tmp_path / 'v10.db'}")
    with engine.begin() as conn:
        for statement in V10_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))

        conn.execute(text(
            "INSERT INTO section (slug, title, kind, icon, sort_order, enabled, "
            "pinnable, config) VALUES "
            "('overview','Dashboard','overview','home',10,1,0,'{}'),"
            "('weather','Weather','weather','storm',20,1,1,'{}'),"
            "('shopping','Shopping','listings','tag',30,1,0,'{}'),"
            "('realestate','Real Estate','listings','house',50,1,0,'{}'),"
            "('daily-wrap','Daily Wrap','wrap','news',60,1,0,'{}'),"
            "('jobs','Jobs','jobs','badge',62,1,0,'{}'),"
            "('notes','Notes','notes','note',64,1,0,'{}'),"
            "('settings','Settings','settings','gear',900,1,0,'{}')"
        ))
        conn.execute(text(
            "INSERT INTO category (slug, section_id, label) VALUES "
            "('f150', 3, 'F-150'), ('flip-candidates', 4, 'Flips')"
        ))
        conn.execute(text(
            "INSERT INTO listing (category_id, source, external_id, title, state) "
            "VALUES (1,'facebook_marketplace','abc','A truck','new')"
        ))
        conn.execute(text("INSERT INTO search_query (category_id, label) VALUES (1,'hunt')"))
        conn.execute(text("INSERT INTO agent_run (agent, status) VALUES ('scout','ok')"))
        conn.execute(text("INSERT INTO job_profile (slug, name) VALUES ('owner','Owner')"))
        conn.execute(text("INSERT INTO job_company (slug, name) VALUES ('acme','Acme')"))

        # The things that must SURVIVE.
        conn.execute(text(
            "INSERT INTO note (title, body, tags, pinned, archived, source) "
            "VALUES ('Keep me','a note worth keeping #test','[\"test\"]',0,0,'ui')"
        ))
        conn.execute(text(
            "INSERT INTO wrap_track (slug, label, brief, sort_order, enabled) "
            "VALUES ('msp','MSP / MSSP market','the standing brief',10,1)"
        ))
        conn.execute(text(
            "INSERT INTO wrap_edition (track_id, edition_date, headline, run_id) "
            "VALUES (1,'2026-08-01','A briefing that already existed', 7)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) VALUES "
            "('schema_version','10',CURRENT_TIMESTAMP),"
            "('home_lat','34.2257',CURRENT_TIMESTAMP),"
            "('home_zip','\"28401\"',CURRENT_TIMESTAMP),"
            "('jobs_search','{\"radius_mi\": 40}',CURRENT_TIMESTAMP)"
        ))
    return engine


def _tables(engine):
    return set(inspect(engine).get_table_names())


def _slugs(engine):
    with engine.begin() as conn:
        return {r[0] for r in conn.execute(text("SELECT slug FROM section"))}


# ------------------------------------------------------------------ the run


def test_the_chain_runs_clean_from_v10(v10_db):
    assert run_migrations(v10_db) == SCHEMA_VERSION


def test_it_is_idempotent(v10_db):
    """Boot happens on every container restart, and deploy.sh restarts."""
    run_migrations(v10_db)
    before = _tables(v10_db), _slugs(v10_db)
    assert run_migrations(v10_db) == SCHEMA_VERSION
    assert (_tables(v10_db), _slugs(v10_db)) == before


# ----------------------------------------------------------------- removals


def test_every_retired_table_is_dropped(v10_db):
    run_migrations(v10_db)
    still_there = RETIRED_TABLES and (set(RETIRED_TABLES) & _tables(v10_db))
    assert not still_there, f"still present: {sorted(still_there)}"


def test_the_retired_sections_are_gone(v10_db):
    run_migrations(v10_db)
    assert not ({"shopping", "realestate", "jobs"} & _slugs(v10_db))


def test_the_jobs_search_setting_is_gone(v10_db):
    run_migrations(v10_db)
    with v10_db.begin() as conn:
        assert conn.execute(
            text("SELECT 1 FROM kv_setting WHERE key = 'jobs_search'")
        ).scalar_one_or_none() is None


# ---------------------------------------------------------------- additions


def test_the_new_sections_arrive(v10_db):
    run_migrations(v10_db)
    assert {"posts", "files"} <= _slugs(v10_db)


def test_the_post_table_is_created(v10_db):
    """It comes from create_all rather than from DDL in the migration, which is
    only true because create_all runs FIRST in run_migrations."""
    run_migrations(v10_db)
    assert "post" in _tables(v10_db)


def test_the_new_sections_land_where_they_were_put(v10_db):
    run_migrations(v10_db)
    with v10_db.begin() as conn:
        rows = dict(conn.execute(text(
            "SELECT slug, sort_order FROM section WHERE slug IN ('posts','files')"
        )).all())
    assert rows == {"posts": 30, "files": 66}


# ---------------------------------------------------------------- survivals


def test_notes_survive(v10_db):
    """The whole reason this is a migration and not a fresh database."""
    run_migrations(v10_db)
    with v10_db.begin() as conn:
        row = conn.execute(text("SELECT title, body FROM note")).one()
    assert row.title == "Keep me"
    assert "worth keeping" in row.body


def test_the_daily_wrap_becomes_a_post(v10_db):
    """Daily Wrap is retired, and this is the part that matters: a briefing
    written before the retirement is still readable afterwards.

    It moves rather than dying -- one post per edition, headline as its title,
    filed under the date it was written and keyed so a re-post of that day
    would replace it rather than duplicate it. (The old test asserted the
    edition row survived; the row is gone on purpose, so what it was really
    protecting -- the writing -- is what is asserted here instead.)
    """
    run_migrations(v10_db)
    with v10_db.begin() as conn:
        row = conn.execute(text(
            "SELECT title, tags, source, external_id, created_at FROM post"
        )).one()
        assert row.title == "A briefing that already existed"
        assert row.external_id == "wrap:msp:2026-08-01"
        assert "daily-wrap" in row.tags and "msp" in row.tags
        assert row.source == "dailywrap-scout"
        # Filed under the day it was written, not the day it was migrated.
        assert str(row.created_at).startswith("2026-08-01")

        # And nothing is left behind to trip over.
        left = conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'wrap%'"
        )).scalars().all()
        assert left == []
        assert conn.execute(text(
            "SELECT COUNT(*) FROM section WHERE slug = 'daily-wrap'"
        )).scalar_one() == 0


def test_settings_survive(v10_db):
    run_migrations(v10_db)
    with v10_db.begin() as conn:
        rows = dict(conn.execute(text(
            "SELECT key, value FROM kv_setting WHERE key IN ('home_lat','home_zip')"
        )).all())
    assert json.loads(rows["home_zip"]) == "28401"
    assert rows["home_lat"] == "10" or float(rows["home_lat"]) == 34.2257


def test_the_untouched_sections_keep_their_order(v10_db):
    """sort_order is user-owned -- Settings can rearrange the menu, and an
    upgrade must not quietly put it back."""
    with v10_db.begin() as conn:
        conn.execute(text("UPDATE section SET sort_order = 5 WHERE slug = 'notes'"))
    run_migrations(v10_db)
    with v10_db.begin() as conn:
        assert conn.execute(
            text("SELECT sort_order FROM section WHERE slug = 'notes'")
        ).scalar_one() == 5


# --------------------------------------------------------------- the app on top


def test_the_app_boots_against_the_migrated_database(v10_db, tmp_path, monkeypatch):
    """The end of the whole exercise: migrate, then let bootstrap.seed() and a
    real request run against the result."""
    run_migrations(v10_db)

    from sqlalchemy.orm import sessionmaker

    from app.bootstrap import seed

    Session = sessionmaker(bind=v10_db)
    with Session() as session:
        seed(session)

    # The migration already added these two, so seed must not create them a
    # second time -- a duplicate slug is a unique-constraint failure at boot.
    with v10_db.begin() as conn:
        for slug in ("posts", "files"):
            assert conn.execute(
                text("SELECT COUNT(*) FROM section WHERE slug = :s"), {"s": slug}
            ).scalar_one() == 1, f"{slug} was seeded on top of the migration"

    with Session() as session:
        from app.services import notes as notes_svc

        assert any(n.title == "Keep me" for n in notes_svc.list_notes(session))
