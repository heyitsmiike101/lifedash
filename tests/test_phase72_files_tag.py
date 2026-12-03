"""The `files` tag: machine-managed, reserved, never something to assert.

Design: after ANY write to a note, `files` is in its tags if and only if the
body links at least one /media/ attachment (notes_svc.assets_in() is the one
authoritative check for that). Both directions are automatic, and the tag
cannot be lied about -- hand-adding it to a note with nothing attached (via
the API, a PATCH, or typing "#files" inline) gets stripped right back out on
the same save. See notes_svc.reconcile_files_tag() for the rule itself and
its docstring for the full list of write paths that funnel through it.

Covers, at the route/service level: API create + PATCH, the attach route
(POST /ui/notes/{id}/attach), and the collab sync persist path. The
migration that backfills existing rows gets its own section at the bottom,
against a hand-built pre-migration database in the style of
tests/test_phase29_migration.py.
"""

from __future__ import annotations

import io
import json

import pytest
from sqlalchemy import create_engine, text

from app.migrations.versions import SCHEMA_VERSION, run_migrations
from app.services import notes as notes_svc

# ------------------------------------------------------------------ helpers


def _upload(client, name="attach1234.txt", content=b"hello", content_type="text/plain"):
    r = client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(content), content_type)},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _create(client, **kw):
    r = client.post("/api/v1/notes", json=kw)
    assert r.status_code == 201, r.text
    return r.json()


def _patch(client, note_id, **kw):
    r = client.patch(f"/api/v1/notes/{note_id}", json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def _get(client, note_id):
    r = client.get(f"/api/v1/notes/{note_id}")
    assert r.status_code == 200
    return r.json()


def _sync(client, note_id, device_id, **kwargs):
    payload = {
        "device_id": device_id, "name": kwargs.pop("name", device_id),
        "base_version": kwargs.pop("base_version", 0),
        "body": kwargs.pop("body", None),
        "caret": kwargs.pop("caret", None),
        "closing": kwargs.pop("closing", False),
    }
    payload.update(kwargs)
    return client.post(f"/ui/notes/{note_id}/collab/sync", json=payload)


# --------------------------------------------------------------- reconcile_files_tag


def test_reconcile_is_a_pure_function_over_body_and_tags():
    """Direct unit coverage of the rule function itself, isolated from any
    route or DB."""
    assert notes_svc.reconcile_files_tag("nothing attached", []) == []
    assert notes_svc.reconcile_files_tag("nothing attached", ["files"]) == []
    assert notes_svc.reconcile_files_tag("see /media/attach1234.txt", []) == ["files"]
    # Already present, has attachments: no duplicate.
    assert notes_svc.reconcile_files_tag(
        "see /media/attach1234.txt", ["files"]
    ) == ["files"]
    # Other tags survive, in place, files appended.
    assert notes_svc.reconcile_files_tag(
        "see /media/attach1234.txt", ["alpha", "beta"]
    ) == ["alpha", "beta", "files"]


# --------------------------------------------------------------- create / update


def test_a_note_created_with_an_attachment_link_gets_the_files_tag(client):
    asset = _upload(client)
    note = _create(client, body=f"see {asset['markdown']}")
    assert "files" in note["tags"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_editing_the_body_to_drop_the_link_removes_the_tag(client):
    asset = _upload(client)
    note = _create(client, body=f"see {asset['markdown']}")
    assert "files" in note["tags"]

    got = _patch(client, note["id"], body="no attachment here any more")
    assert "files" not in got["tags"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_hand_patching_the_files_tag_onto_a_plain_note_is_stripped(client):
    note = _create(client, body="an ordinary note")
    assert "files" not in note["tags"]

    got = _patch(client, note["id"], tags=["files"])
    assert "files" not in got["tags"], (
        "the files tag is reserved -- asserting it by hand on a note with "
        "nothing attached must not stick"
    )
    client.delete(f"/api/v1/notes/{note['id']}")


def test_inline_hash_files_without_an_attachment_is_stripped(client):
    note = _create(client, body="typed #files here but attached nothing")
    assert "files" not in note["tags"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_files_tag_appears_exactly_once_even_if_asserted_every_way_at_once(client):
    asset = _upload(client)
    note = _create(
        client, body=f"{asset['markdown']} #files", tags=["files"],
    )
    assert note["tags"].count("files") == 1
    client.delete(f"/api/v1/notes/{note['id']}")


def test_other_tags_survive_untouched_and_in_order(client):
    asset = _upload(client)
    note = _create(client, body=f"#alpha #beta {asset['markdown']}")
    tags = note["tags"]
    assert "alpha" in tags and "beta" in tags and "files" in tags
    assert tags.index("alpha") < tags.index("beta")

    # Attachment goes away: alpha/beta keep their relative order, only files
    # is affected.
    got = _patch(client, note["id"], body="#alpha #beta plain now")
    tags2 = got["tags"]
    assert tags2.index("alpha") < tags2.index("beta")
    assert "files" not in tags2
    client.delete(f"/api/v1/notes/{note['id']}")


# --------------------------------------------------------------------- attach


def test_the_attach_route_leaves_the_note_tagged_files(client):
    note = _create(client, body="a note waiting for a file")
    assert "files" not in note["tags"]

    asset = _upload(client, name="dropped1234.bin", content_type="application/octet-stream")
    r = client.post(
        f"/ui/notes/{note['id']}/attach",
        data={"markdown": asset["markdown"]},
    )
    assert r.status_code == 200

    got = _get(client, note["id"])
    assert "files" in got["tags"]
    client.delete(f"/api/v1/notes/{note['id']}")


# --------------------------------------------------------------------- collab


def test_collab_merge_landing_an_attachment_link_gains_the_files_tag(client):
    note = _create(client, body="hello")
    nid = note["id"]

    join = _sync(client, nid, "devA", base_version=0)
    assert join.status_code == 200
    version = join.json()["version"]

    pushed = _sync(
        client, nid, "devA", base_version=version,
        body="hello\n\nsee /media/mergedasset1.txt",
    )
    assert pushed.status_code == 200

    got = _get(client, nid)
    assert "files" in got["tags"]
    client.delete(f"/api/v1/notes/{nid}")


def test_collab_merge_dropping_the_last_link_loses_the_files_tag(client):
    note = _create(client, body="hello")
    nid = note["id"]

    join = _sync(client, nid, "devA", base_version=0)
    v1 = join.json()["version"]

    with_link = _sync(
        client, nid, "devA", base_version=v1,
        body="hello\n\nsee /media/mergedasset1.txt",
    )
    v2 = with_link.json()["version"]
    assert "files" in _get(client, nid)["tags"]

    without_link = _sync(client, nid, "devA", base_version=v2, body="hello")
    assert without_link.status_code == 200

    got = _get(client, nid)
    assert "files" not in got["tags"]
    client.delete(f"/api/v1/notes/{nid}")


# ------------------------------------------------------------------- migration


V18_SCHEMA = """
CREATE TABLE note (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    pinned BOOLEAN, color VARCHAR(16), archived BOOLEAN, archived_at DATETIME,
    source VARCHAR(32), created_at DATETIME, updated_at DATETIME
);
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
"""


@pytest.fixture
def v18_db(tmp_path):
    """A database that looks like the deployed one did right before this
    migration existed: two notes whose `files` tag is wrong in each
    direction."""
    engine = create_engine(f"sqlite:///{tmp_path / 'v18.db'}")
    with engine.begin() as conn:
        for statement in V18_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.execute(text(
            "INSERT INTO note (id, title, body, tags, pinned, archived, source) VALUES "
            "(1, 'Has a file', 'a scan is here: /media/oldasset99.pdf', '[]', 0, 0, 'ui'),"
            "(2, 'Plain but hand-tagged', 'nothing attached', '[\"files\"]', 0, 0, 'ui')"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) VALUES "
            "('schema_version', '18', CURRENT_TIMESTAMP)"
        ))
    return engine


def _tags_of(engine, note_id):
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT tags FROM note WHERE id = :i"), {"i": note_id}
        ).scalar()
    return json.loads(row) if isinstance(row, str) else row


def test_migration_adds_the_tag_where_its_owed_and_strips_it_where_its_not(v18_db):
    assert run_migrations(v18_db) == SCHEMA_VERSION
    assert "files" in _tags_of(v18_db, 1)
    assert "files" not in _tags_of(v18_db, 2)


def test_migration_is_idempotent(v18_db):
    run_migrations(v18_db)
    before = _tags_of(v18_db, 1), _tags_of(v18_db, 2)
    assert run_migrations(v18_db) == SCHEMA_VERSION
    assert (_tags_of(v18_db, 1), _tags_of(v18_db, 2)) == before
