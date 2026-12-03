"""The demo-data loader (tools/demo_seed.py) fills a fresh database with invented data.

Run in a subprocess against its own temp database: the loader imports the app's engine at
import time, and the test session's database must stay untouched.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent

if not (_ROOT / "tools" / "demo_seed.py").exists():
    pytest.skip("tools/demo_seed.py is not in this environment", allow_module_level=True)


def _run(db: Path, *args: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ, "LIFEDASH_DB_PATH": str(db), "LIFEDASH_OWNER_NAME": "Alex Rivera",
        "PYTHONUTF8": "1",
    }
    return subprocess.run(
        [sys.executable, "-m", "tools.demo_seed", *args], cwd=_ROOT, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )


def _count(db: Path, sql: str) -> int:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def test_demo_seed_fills_a_fresh_database_and_refuses_a_second_run(tmp_path):
    db = tmp_path / "demo.db"
    first = _run(db)
    assert first.returncode == 0, first.stderr

    assert _count(db, "select count(*) from note where kind='note'") >= 14
    assert _count(db, "select count(*) from note where kind='note' and pinned=1") >= 1
    assert _count(db, "select count(distinct color) from note where color is not null") >= 5
    assert _count(db, "select count(*) from post where parent_id is null") >= 6
    assert _count(db, "select count(*) from post where parent_id is not null") >= 4
    assert _count(db, "select count(*) from reaction") >= 5
    assert _count(db, "select count(*) from project") == 2
    assert _count(db, "select count(*) from project_item") >= 15
    assert _count(db, "select count(*) from item_dependency") >= 3
    assert _count(db, "select count(*) from list_board") == 2
    assert _count(db, "select count(*) from list_item") >= 25
    assert _count(db, "select count(*) from bookmark") >= 13
    assert _count(db, "select count(*) from bookmark where info is not null") == 1
    assert _count(db, "select count(*) from bookmark_category") == 4
    assert _count(db, "select count(*) from recent_open") >= 8
    assert _count(db, "select count(*) from actor where kind='agent'") == 2
    assert _count(db, "select count(*) from actor where display_name='Alex Rivera'") == 1
    assert _count(db, "select count(*) from kv_setting where key='home_label' and value='\"Wilmington, NC\"'") == 1

    second = _run(db)
    assert second.returncode != 0
    assert "already has" in (second.stderr + second.stdout)
    assert _count(db, "select count(*) from note where kind='note'") == 14
    # --force is the explicit way past the refusal.
    assert _run(db, "--force").returncode == 0
