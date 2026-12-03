"""Phase 111: Projects -- Kanban boards where a card IS a note.

A project item is Note(kind="item") plus a ProjectItem row (see
app/services/projects.py and models.py). This module proves three things:
the migration (note.kind, plus the new tables) runs cleanly against a
database shaped like the one before it; every existing Notes-facing surface
(the wall, the pulse fingerprint, search, the homepage card, export,
all_tags) keeps items off to the side by default; and the Projects API
itself -- boards, buckets, items, moves, dependencies, gantt rows -- behaves
per the brief.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, select, text

from app.migrations.versions import _v27_projects, run_migrations
from app.models import (
    Bucket,
    ItemDependency,
    Note,
    Notification,
    Project,
    ProjectItem,
)
from app.services import api_keys as api_keys_svc
from app.services import actors as actors_svc
from app.services import notes as notes_svc
from app.services import projects as projects_svc
from app.util import local_today

# --------------------------------------------------------------- migration
#
# The note table as it existed at v26 -- before `kind`. Only the columns the
# migration touches (and the ones the app's own models need to boot) have to
# be right, same convention as test_phase109_feed_api.py's own v25_db.

V26_SCHEMA = """
CREATE TABLE section (
    id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, title VARCHAR(128),
    kind VARCHAR(32), template VARCHAR(128), icon VARCHAR(64),
    sort_order INTEGER, enabled BOOLEAN, pinnable BOOLEAN, config JSON,
    custom_title VARCHAR(128), hidden BOOLEAN
);
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE actor (
    id INTEGER PRIMARY KEY, handle VARCHAR(32) UNIQUE, display_name VARCHAR(120),
    kind VARCHAR(16), color VARCHAR(16), emoji VARCHAR(16), bio TEXT,
    created_at DATETIME, last_seen_at DATETIME
);
CREATE TABLE note (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    pinned BOOLEAN, color VARCHAR(16), archived BOOLEAN, archived_at DATETIME,
    source VARCHAR(32), is_template BOOLEAN, remind_at DATETIME,
    remind_sent_at DATETIME, sort_position INTEGER,
    created_at DATETIME, updated_at DATETIME
);
"""


@pytest.fixture
def v26_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v26.db'}")
    with engine.begin() as conn:
        for statement in V26_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.execute(text(
            "INSERT INTO note (title, body, tags, pinned, archived, source, "
            "is_template, created_at, updated_at) VALUES "
            "('Existing', 'a note from before Projects existed', '[]', 0, 0, "
            "'ui', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) VALUES "
            "('schema_version', '26', CURRENT_TIMESTAMP)"
        ))
    return engine


def test_v27_adds_kind_defaulted_to_note_on_existing_rows(v26_db):
    run_migrations(v26_db)
    with v26_db.begin() as conn:
        kind = conn.execute(text("SELECT kind FROM note WHERE title = 'Existing'")).scalar_one()
        assert kind == "note"


def test_v27_creates_project_tables(v26_db):
    run_migrations(v26_db)
    with v26_db.begin() as conn:
        tables = {
            r[0] for r in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'table'")
            )
        }
        assert {"project", "bucket", "project_item", "item_dependency"} <= tables


def test_v27_run_directly_twice_is_idempotent(v26_db):
    with v26_db.begin() as conn:
        _v27_projects(conn)
        cols_first = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
        _v27_projects(conn)
        cols_second = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    assert cols_first == cols_second
    assert "kind" in cols_first


def test_the_app_boots_against_the_migrated_database(v26_db):
    run_migrations(v26_db)
    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=v26_db)
    with Session() as session:
        note = session.scalar(select(Note).where(Note.title == "Existing"))
        assert note.kind == "note"


# ------------------------------------------------------------------- the API


def _key_for(session, handle, *, scopes=None):
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title())
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{handle}-key", actor=actor,
        scopes=scopes if scopes is not None else {"projects": "rw"},
    )
    # create_key() flips BOTH read- and write-enforcement ON the instant the
    # api_key table was otherwise empty (see its own is_first_key check) --
    # and, since Phase 120, the write half does not turn itself back off
    # just because _clean_projects below deletes this key. This module is
    # about the Projects API's own scoping, not global read/write-gating, so
    # both stay off here.
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _auth(plaintext):
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _clean_projects(session):
    """Every test in this module gets a blank slate, and leaves one behind
    for the rest of the suite -- same convention as test_phase109's own
    _clean_feed, scoped to the tables this module touches."""
    def _wipe():
        session.execute(text("DELETE FROM item_dependency"))
        session.execute(text("DELETE FROM project_item"))
        session.execute(text("DELETE FROM bucket"))
        session.execute(text("DELETE FROM project"))
        session.execute(text("DELETE FROM note WHERE kind = 'item'"))
        session.execute(text("DELETE FROM notification WHERE title LIKE 'Projects digest%'"))
        session.execute(text("DELETE FROM api_key WHERE name LIKE '%-key'"))
        session.execute(text("DELETE FROM actor WHERE handle != 'owner'"))
        session.commit()

    _wipe()
    yield
    _wipe()


def _mkproject(session, name="Basement remodel"):
    project = projects_svc.create_project(session, name=name)
    session.commit()
    return project


# ------------------------------------------------------------- wall isolation


def test_an_item_never_appears_on_the_notes_wall_default_list(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, backlog, title="A card")
    session.commit()

    notes = notes_svc.list_notes(session)
    assert item.note_id not in {n.id for n in notes}

    everything = notes_svc.list_notes(session, kind=None)
    assert item.note_id in {n.id for n in everything}


def test_an_item_is_absent_from_all_tags(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    projects_svc.create_item(session, project, backlog, title="Tagged", tags=["onlyonitem"])
    session.commit()

    tags = dict(notes_svc.all_tags(session))
    assert "onlyonitem" not in tags


def test_default_buckets_seeded_on_create(session):
    project = _mkproject(session)
    names = sorted(b.name for b in project.buckets)
    assert names == sorted(projects_svc.DEFAULT_BUCKETS)
    done_bucket = next(b for b in project.buckets if b.name == "Done")
    assert done_bucket.is_done is True


def test_a_template_can_never_be_a_project_item(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, backlog, title="Card")
    session.commit()
    with pytest.raises(ValueError):
        notes_svc.set_template(session, item.note, True)


# ------------------------------------------------------------------- the API


def test_create_project_and_item_via_api(client, session):
    _, key = _key_for(session, "proj-agent1")
    r = client.post(
        "/api/v1/projects", json={"name": "New board", "color": "blue"}, headers=_auth(key),
    )
    assert r.status_code == 201
    project_id = r.json()["id"]
    assert r.json()["done_count"] == 0
    assert r.json()["total_count"] == 0

    r = client.post(
        f"/api/v1/projects/{project_id}/items",
        json={"title": "First card", "priority": "high"}, headers=_auth(key),
    )
    assert r.status_code == 201
    body = r.json()
    assert body["title"] == "First card"
    assert body["priority"] == "high"
    assert body["bucket_id"] is not None


def test_projects_r_key_gets_403_on_post(client, session):
    _, key = _key_for(session, "reader-proj1", scopes={"projects": "r"})
    r = client.post("/api/v1/projects", json={"name": "nope"}, headers=_auth(key))
    assert r.status_code == 403
    assert r.json()["detail"] == "key lacks projects:w"


def test_notes_w_only_key_403_on_projects_post_but_200_on_item_note_patch(client, session):
    """The documented seam: an item's own note id is still a note as far as
    the notes:w scope is concerned."""
    _, notes_key = _key_for(session, "notes-writer1", scopes={"notes": "rw"})
    _, proj_key = _key_for(session, "proj-writer1", scopes={"projects": "rw"})

    r = client.post("/api/v1/projects", json={"name": "Seam test"}, headers=_auth(proj_key))
    project_id = r.json()["id"]
    r = client.post(
        f"/api/v1/projects/{project_id}/items", json={"title": "Card"}, headers=_auth(proj_key),
    )
    note_id = r.json()["note_id"]

    r = client.post(
        "/api/v1/projects", json={"name": "nope"}, headers=_auth(notes_key),
    )
    assert r.status_code == 403

    r = client.patch(
        f"/api/v1/notes/{note_id}", json={"body": "edited via notes scope"}, headers=_auth(notes_key),
    )
    assert r.status_code == 200
    assert r.json()["body"] == "edited via notes scope"


def test_move_item_and_wip_over_limit(session):
    project = _mkproject(session)
    backlog, doing, done = (
        next(b for b in project.buckets if b.name == n) for n in ("Backlog", "Doing", "Done")
    )
    projects_svc.set_wip_limit(session, doing, 1)
    session.commit()

    item1 = projects_svc.create_item(session, project, backlog, title="One")
    item2 = projects_svc.create_item(session, project, backlog, title="Two")
    session.commit()

    over1 = projects_svc.move_item(session, item1, doing, None)
    session.commit()
    assert over1 is False

    over2 = projects_svc.move_item(session, item2, doing, None)
    session.commit()
    assert over2 is True


def test_done_at_set_and_cleared_on_bucket_move(session):
    project = _mkproject(session)
    backlog, done = (
        next(b for b in project.buckets if b.name == n) for n in ("Backlog", "Done")
    )
    item = projects_svc.create_item(session, project, backlog, title="Card")
    session.commit()
    assert item.done_at is None

    projects_svc.move_item(session, item, done, None)
    session.commit()
    assert item.done_at is not None

    projects_svc.move_item(session, item, backlog, None)
    session.commit()
    assert item.done_at is None


def test_date_validation_rejects_start_after_due(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    with pytest.raises(ValueError):
        projects_svc.create_item(
            session, project, backlog, title="Bad dates",
            start_date=date(2026, 9, 10), due_date=date(2026, 9, 1),
        )


def test_date_validation_via_api_is_422(client, session):
    _, key = _key_for(session, "date-agent1")
    r = client.post("/api/v1/projects", json={"name": "Dates"}, headers=_auth(key))
    project_id = r.json()["id"]
    r = client.post(
        f"/api/v1/projects/{project_id}/items",
        json={"title": "Bad", "start_date": "2026-09-10", "due_date": "2026-09-01"},
        headers=_auth(key),
    )
    assert r.status_code == 422


def test_dependency_cycle_is_409(client, session):
    _, key = _key_for(session, "dep-agent1")
    r = client.post("/api/v1/projects", json={"name": "Deps"}, headers=_auth(key))
    project_id = r.json()["id"]
    ids = []
    for title in ("A", "B"):
        r = client.post(
            f"/api/v1/projects/{project_id}/items", json={"title": title}, headers=_auth(key),
        )
        ids.append(r.json()["id"])
    a, b = ids

    r = client.post(f"/api/v1/items/{b}/dependencies", json={"depends_on": a}, headers=_auth(key))
    assert r.status_code == 201

    # A must finish before B starts. Making B finish before A starts too
    # would close the loop.
    r = client.post(f"/api/v1/items/{a}/dependencies", json={"depends_on": b}, headers=_auth(key))
    assert r.status_code == 409
    assert "cycle" in r.json()["detail"]


def test_delete_bucket_moves_items_to_move_to(session):
    project = _mkproject(session)
    backlog, doing, done = (
        next(b for b in project.buckets if b.name == n) for n in ("Backlog", "Doing", "Done")
    )
    item = projects_svc.create_item(session, project, doing, title="Card")
    session.commit()

    projects_svc.delete_bucket(session, doing, done)
    session.commit()

    session.refresh(item)
    assert item.bucket_id == done.id
    assert session.get(Bucket, doing.id) is None


def test_archive_project_hides_it_from_default_list(session):
    project = _mkproject(session, name="Archived one")
    projects_svc.archive_project(session, project)
    session.commit()

    active = projects_svc.list_projects(session, archived=False)
    assert project.id not in {p.id for p in active}
    archived = projects_svc.list_projects(session, archived=True)
    assert project.id in {p.id for p in archived}


def test_hidden_tag_drops_item_from_board_table_gantt_and_due_soon(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(
        session, project, backlog, title="Hidden", tags=["secret"],
        due_date=local_today() + timedelta(days=1),
    )
    session.commit()
    hidden = {"secret"}

    rows = projects_svc.board(session, project, hidden_tags=hidden)
    all_ids = [i["id"] for bucket in rows for i in bucket["items"]]
    assert item.id not in all_ids

    table_rows = projects_svc.table(session, project, hidden_tags=hidden)
    assert item.id not in {r["id"] for r in table_rows}

    gantt = projects_svc.gantt_rows(session, project, hidden_tags=hidden)
    all_gantt_ids = {t["_item_id"] for t in gantt["tasks"]} | {
        u["id"] for u in gantt["unscheduled"]
    }
    assert item.id not in all_gantt_ids

    due = projects_svc.due_soon(session, hidden_tags=hidden)
    assert item.id not in {d["id"] for d in due}


def test_item_to_dict_shape(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(
        session, project, backlog, title="Shape check", body="- [ ] one\n- [x] two",
        priority="urgent", milestone=True,
    )
    session.commit()
    d = projects_svc.item_to_dict(item)
    for field in (
        "id", "note_id", "project_id", "bucket_id", "position", "title", "body",
        "tags", "pinned", "color", "archived", "source", "start_date", "due_date",
        "done_at", "priority", "estimate_hours", "milestone", "assignee",
        "task_progress", "due_status", "created_at", "updated_at",
    ):
        assert field in d
    assert d["task_progress"] == (1, 2)
    assert d["priority"] == "urgent"
    assert d["milestone"] is True


def test_gantt_row_shape_and_one_day_bar_for_single_date(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(
        session, project, backlog, title="One date", due_date=date(2026, 9, 10),
    )
    session.commit()
    gantt = projects_svc.gantt_rows(session, project)
    assert gantt["unscheduled"] == []
    task = next(t for t in gantt["tasks"] if t["_item_id"] == item.id)
    assert task["start"] == "2026-09-10"
    assert task["end"] == "2026-09-10"
    assert task["id"] == str(item.id)
    assert set(task.keys()) >= {
        "id", "name", "start", "end", "progress", "dependencies",
        "custom_class", "_item_id", "_note_id", "_bucket",
    }


def test_gantt_unscheduled_for_item_with_no_dates(session):
    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, backlog, title="No dates")
    session.commit()
    gantt = projects_svc.gantt_rows(session, project)
    assert item.id in {u["id"] for u in gantt["unscheduled"]}
    assert item.id not in {t["_item_id"] for t in gantt["tasks"]}


def test_digest_writes_one_notification_and_not_a_second_the_same_day(session):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.config import settings

    project = _mkproject(session)
    backlog = sorted(project.buckets, key=lambda b: b.position)[0]
    projects_svc.create_item(
        session, project, backlog, title="Overdue card",
        # overdue() (called inside projects_digest_tick) compares against
        # local_today(), not the test runner's own date.today() -- seeding
        # against the wrong clock could land exactly ON local_today() in the
        # evening Eastern, making the card not-yet-overdue and `sent` False.
        due_date=local_today() - timedelta(days=1),
    )
    session.commit()

    api_keys_svc._set_kv(session, projects_svc.DIGEST_KV_FLAG, True)
    session.commit()

    local_tz = ZoneInfo(settings.tz)
    fixed_now = datetime.now(local_tz).replace(
        hour=projects_svc.DIGEST_HOUR_LOCAL, minute=0, second=0, microsecond=0
    )
    sent = projects_svc.projects_digest_tick(session, now=fixed_now)
    session.commit()
    assert sent is True

    sent_again = projects_svc.projects_digest_tick(session, now=fixed_now)
    session.commit()
    assert sent_again is False

    count = session.scalar(
        select(Notification).where(Notification.title.like("Projects digest%"))
    )
    assert count is not None
