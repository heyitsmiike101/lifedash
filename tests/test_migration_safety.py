"""run_migrations() snapshots before migrating and won't guess at a lost marker.

A pending migration on a real database gets a WAL-safe copy in
<data dir>/backups/ first (newest five kept); a database that already holds
data but has no usable schema_version refuses to boot instead of being
stamped current.
"""

from __future__ import annotations

import os
import sqlite3

import pytest
from sqlalchemy import create_engine, text

from app.migrations import versions
from app.migrations.versions import SCHEMA_VERSION, run_migrations


def _engine(tmp_path, name="app.db"):
    return create_engine(f"sqlite:///{tmp_path / name}")


def _old_db(tmp_path, version="34"):
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE list_board (id INTEGER PRIMARY KEY, name VARCHAR(120), "
            "kind VARCHAR(16), completed_action VARCHAR(16), color VARCHAR(16), "
            "position INTEGER, archived_at DATETIME, created_at DATETIME, "
            "updated_at DATETIME)"
        ))
        conn.execute(text("INSERT INTO list_board (name, kind, position) VALUES ('Keep me', 'todo', 0)"))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            f"VALUES ('schema_version', '{version}', CURRENT_TIMESTAMP)"
        ))
    return engine


def _snapshots(tmp_path):
    d = tmp_path / "backups"
    return sorted(os.listdir(d)) if d.is_dir() else []


def test_pending_migration_takes_a_snapshot_first(tmp_path):
    engine = _old_db(tmp_path)
    (tmp_path / "other.txt").write_text("untouched")

    assert run_migrations(engine) == SCHEMA_VERSION

    snaps = _snapshots(tmp_path)
    assert len(snaps) == 1
    assert snaps[0].startswith(f"pre-migration-v34-to-v{SCHEMA_VERSION}-")
    # The snapshot is the PRE-migration state: old version, no trashed_at column.
    snap = sqlite3.connect(tmp_path / "backups" / snaps[0])
    try:
        assert int(snap.execute(
            "SELECT value FROM kv_setting WHERE key='schema_version'"
        ).fetchone()[0]) == 34
        cols = [r[1] for r in snap.execute("PRAGMA table_info(list_board)")]
        assert "trashed_at" not in cols
        assert snap.execute("SELECT name FROM list_board").fetchone()[0] == "Keep me"
    finally:
        snap.close()
    assert (tmp_path / "other.txt").read_text() == "untouched"


def test_a_fresh_db_gets_no_snapshot(tmp_path):
    engine = _engine(tmp_path, "fresh.db")
    assert run_migrations(engine) == SCHEMA_VERSION
    assert _snapshots(tmp_path) == []


def test_an_up_to_date_db_gets_no_snapshot(tmp_path):
    engine = _engine(tmp_path, "cur.db")
    run_migrations(engine)
    assert run_migrations(engine) == SCHEMA_VERSION
    assert _snapshots(tmp_path) == []


def test_an_in_memory_db_is_skipped(tmp_path):
    engine = create_engine("sqlite://")
    assert versions._snapshot_before_migrating(engine, 1, SCHEMA_VERSION) is None


def test_only_the_newest_five_snapshots_are_kept(tmp_path):
    backups = tmp_path / "backups"
    backups.mkdir()
    for n in range(7):
        (backups / f"pre-migration-v1-to-v2-2020010{n}T000000000000Z.db").write_text("x")
    (backups / "my-own-backup.db").write_text("mine")
    engine = _old_db(tmp_path)

    run_migrations(engine)

    names = os.listdir(backups)
    mine = [n for n in names if n.startswith("pre-migration-v")]
    assert len(mine) == 5
    # Other files in the folder are never pruned, and the fresh snapshot survives.
    assert "my-own-backup.db" in names
    assert any(n.startswith("pre-migration-v34-") for n in mine)


def test_a_failed_snapshot_refuses_to_migrate(tmp_path):
    engine = _old_db(tmp_path)
    (tmp_path / "backups").write_text("a file where the directory should be")

    with pytest.raises(RuntimeError, match="without one"):
        run_migrations(engine)

    with engine.begin() as conn:
        v = conn.execute(text("SELECT value FROM kv_setting WHERE key='schema_version'")).scalar_one()
    assert int(v) == 34


# ------------------------------------------------------------- missing marker


def test_populated_db_without_a_marker_refuses_to_start(tmp_path):
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME)"
        ))
        conn.execute(text("CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT)"))
        conn.execute(text("INSERT INTO note (body) VALUES ('precious')"))

    with pytest.raises(RuntimeError, match="schema_version.*missing"):
        run_migrations(engine)

    with engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM kv_setting")).scalar_one() == 0
        # create_all never ran either: nothing was added to the damaged DB.
        tables = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert tables == {"kv_setting", "note"}


def test_populated_db_with_no_kv_table_at_all_refuses(tmp_path):
    engine = _engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT)"))
    with pytest.raises(RuntimeError, match="missing"):
        run_migrations(engine)


def test_an_unparsable_marker_refuses_rather_than_reading_as_zero(tmp_path):
    engine = _old_db(tmp_path, version="not-a-number")
    with pytest.raises(RuntimeError, match="unreadable"):
        run_migrations(engine)
    assert _snapshots(tmp_path) == []


def test_an_empty_db_still_bootstraps(tmp_path):
    engine = _engine(tmp_path, "empty.db")
    with engine.begin() as conn:
        conn.execute(text("SELECT 1"))
    assert run_migrations(engine) == SCHEMA_VERSION
