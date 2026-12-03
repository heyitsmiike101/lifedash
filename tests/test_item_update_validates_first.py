"""A project-item update that fails validation must not touch the filesystem.

update_note() moves an attachment whose link just left the body into the media
trash (an os.replace). A DB rollback can't undo that, so update_item() has to
validate every field before it calls update_note -- otherwise a rejected PATCH
leaves a still-referenced file sitting in the trash.
"""

from __future__ import annotations

import io
import os
from datetime import date

import pytest

from app.models import NoteAsset
from app.services import notes as notes_svc
from app.services import projects as projects_svc


def _upload(client, name="report.pdf"):
    r = client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(b"%PDF-1.4"), "application/pdf")},
    )
    assert r.status_code == 200
    return r.json()["url"]


def _item_with_attachment(client, session):
    url = _upload(client)
    filename = url.rsplit("/", 1)[-1]
    project = projects_svc.create_project(session, name="Validate first")
    bucket = project.buckets[0]
    body = f"see [report.pdf]({url})"
    item = projects_svc.create_item(session, project, bucket, title="Card", body=body)
    session.commit()
    assert notes_svc.asset_path(filename) is not None
    return item, filename, body


def test_a_rejected_date_range_leaves_the_attachment_in_place(client, session):
    item, filename, body = _item_with_attachment(client, session)

    with pytest.raises(ValueError, match="start_date"):
        projects_svc.update_item(
            session, item,
            body="see", start_date=date(2030, 2, 1), due_date=date(2030, 1, 1),
        )
    session.rollback()

    assert notes_svc.asset_path(filename) is not None, "file left the live media dir"
    assert filename not in os.listdir(notes_svc.trash_dir())
    row = session.query(NoteAsset).filter_by(filename=filename).one()
    assert row.trashed_at is None
    session.refresh(item.note)
    assert item.note.body == body


def test_a_foreign_bucket_leaves_the_attachment_in_place(client, session):
    item, filename, body = _item_with_attachment(client, session)
    other = projects_svc.create_project(session, name="Somewhere else")
    foreign = other.buckets[0]
    session.commit()

    with pytest.raises(ValueError, match="bucket"):
        projects_svc.update_item(session, item, body="see", bucket_id=foreign.id)
    session.rollback()

    assert notes_svc.asset_path(filename) is not None
    assert filename not in os.listdir(notes_svc.trash_dir())


def test_a_valid_update_still_bins_the_removed_attachment(client, session):
    item, filename, _ = _item_with_attachment(client, session)
    projects_svc.update_item(session, item, body="see", start_date=date(2030, 1, 1))
    session.commit()
    assert notes_svc.asset_path(filename) is None
    assert filename in os.listdir(notes_svc.trash_dir())
