"""Phase 0 gate: schema exists, health reports truthfully, seed is idempotent."""

from __future__ import annotations

from sqlalchemy import func, inspect, select

from app.bootstrap import seed
from app.models import KVSetting, Section

EXPECTED_TABLES = {
    "section", "kv_setting", "storm_snapshot", "weather_cache",
    "note", "note_asset", "post",
}

# The scouting model's tables. Dropped by migration v11 along with the three
# sections that used them; asserted absent so a stray model or a resurrected
# create_all can't quietly bring the whole pipeline back.
RETIRED_TABLES = {
    "category", "search_query", "agent_run", "listing", "listing_query",
    "price_point", "review_event", "term_signal",
    # And Daily Wrap's own four, retired by v17 -- its briefings are posts now.
    "wrap_track", "wrap_edition", "wrap_item", "wrap_feedback",
    "job_profile", "job_company", "job_posting", "job_match",
}


# ------------------------------------------------------------------ schema


def test_all_tables_created(client, db_engine):
    present = set(inspect(db_engine).get_table_names())
    assert EXPECTED_TABLES <= present, f"missing: {EXPECTED_TABLES - present}"


def test_retired_tables_are_gone(client, db_engine):
    present = set(inspect(db_engine).get_table_names())
    assert not (RETIRED_TABLES & present), f"still present: {RETIRED_TABLES & present}"


def test_sqlite_pragmas(client, db_engine):
    with db_engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


# ------------------------------------------------------------------ health


def test_health_ok(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db_ok"] is True
    assert body["counts"]["sections"] > 0


# -------------------------------------------------------------------- seed


def test_seed_created_expected_content(client, session):
    slugs = set(session.scalars(select(Section.slug)).all())
    assert {"overview", "weather", "posts", "notes", "settings"} <= slugs
    # API Docs is reached from Settings, not the sidebar.
    assert "api-docs" not in slugs
    # The retired sections must not come back on a later boot from a stale seed.
    assert not {"shopping", "realestate", "jobs", "marketplace", "trucks",
                "daily-wrap"} & slugs


def test_home_location_is_seeded_from_config(client, session):
    """Location is DB-resident, not a constant. Env only supplies first-boot
    values -- and this asserts that the seed COPIES them, not what they happen
    to be. It used to hard-code the coordinates, which made it a test of the
    default rather than of the seeding, and the default was somebody's house."""
    from app.config import settings

    assert session.get(KVSetting, "home_lat").value == settings.home_lat
    assert session.get(KVSetting, "home_lon").value == settings.home_lon
    assert session.get(KVSetting, "home_zip").value == settings.home_zip
    assert session.get(KVSetting, "default_radius_mi").value == settings.default_radius_mi


def test_seed_is_idempotent(client, session):
    """Boot happens on every container restart; a second seed must be a no-op."""
    before = session.scalar(select(func.count()).select_from(Section))
    counts = seed(session)
    assert counts == {"sections": 0, "settings": 0}
    assert session.scalar(select(func.count()).select_from(Section)) == before
