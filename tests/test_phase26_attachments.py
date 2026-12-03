"""Anything can be dropped on a note, not just an image.

Two rules carry the whole feature. A filename that came from outside never
decides a path on disk -- the stored name is always random. And anything a
browser would EXECUTE from this app's own origin is refused at upload, because
/media serves from the same origin as the dashboard and there is no login in
front of it.
"""

from __future__ import annotations

import io

import pytest

from app.services import notes as notes_svc


def _upload(client, name, content=b"hello", content_type="application/octet-stream", rel=""):
    data = {"relative_path": rel} if rel else {}
    return client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(content), content_type)},
        data=data,
    )


# ------------------------------------------------------------------ extensions


def test_an_image_extension_comes_from_its_content_type_not_its_name():
    """A .jpg named file that is actually a PNG is stored as .png. The name is
    the one thing an attacker fully controls; the content type is allowlisted."""
    assert notes_svc.upload_extension("image/png", "photo.jpg") == ".png"


def test_a_non_image_falls_back_to_its_own_suffix():
    assert notes_svc.upload_extension("application/pdf", "report.PDF") == ".pdf"
    assert notes_svc.upload_extension("application/zip", "backup.tar.gz") == ".gz"


def test_an_unusable_suffix_becomes_bin():
    """No suffix, or one that doesn't look like a plain extension, still can't
    put an arbitrary string on disk."""
    assert notes_svc.upload_extension("application/octet-stream", "noextension") == ".bin"
    assert notes_svc.upload_extension("application/octet-stream", "a.this-is-not-an-ext") == ".bin"


@pytest.mark.parametrize("name", ["evil.html", "x.htm", "drawing.svg", "doc.xhtml", "f.xml"])
def test_active_content_is_refused(name):
    """These are documents that can carry script, and /media serves from this
    app's own origin with no login in front of it."""
    with pytest.raises(ValueError, match="can't be attached"):
        notes_svc.upload_extension("application/octet-stream", name)


def test_the_upload_route_refuses_active_content(client):
    r = _upload(client, "evil.html", b"<script>alert(1)</script>", "text/html")
    assert r.status_code == 422
    assert "attached" in r.json()["detail"]


# ---------------------------------------------------------------------- route


def test_a_pdf_comes_back_as_a_link_not_an_image(client):
    r = _upload(client, "report.pdf", b"%PDF-1.4", "application/pdf")
    assert r.status_code == 200
    body = r.json()
    assert body["is_image"] is False
    assert body["markdown"] == f"[report.pdf]({body['url']})"


def test_an_image_still_comes_back_as_an_image(client):
    r = _upload(client, "shot.png", b"\x89PNG\r\n\x1a\n", "image/png")
    body = r.json()
    assert body["is_image"] is True
    assert body["markdown"].startswith("![")


def test_the_stored_filename_is_never_the_uploaded_one(client):
    """Two phone screenshots are both IMG_0001, and a name from outside has no
    business choosing a path."""
    url = _upload(client, "../../etc/passwd", b"x", "application/octet-stream").json()["url"]
    assert "passwd" not in url
    assert ".." not in url


def test_a_dropped_folders_path_becomes_the_label(client):
    """So a dropped tree still reads like one after it lands. Display text
    only -- it never touches the filesystem."""
    body = _upload(client, "IMG_0001.jpg", b"x", "image/jpeg", rel="trip/day1/IMG_0001.jpg").json()
    assert body["label"] == "trip/day1/IMG_0001.jpg"
    assert "trip" not in body["url"]


def test_brackets_in_a_filename_do_not_break_the_markdown_link(client):
    """A "]" would close the link early and leave the rest of the name loose
    in the paragraph."""
    body = _upload(client, "report [final].pdf", b"x", "application/pdf").json()
    assert body["markdown"].count("](") == 1
    assert body["markdown"].endswith(f"]({body['url']})")


def test_an_empty_upload_is_refused(client):
    assert _upload(client, "empty.pdf", b"", "application/pdf").status_code == 422


# ------------------------------------------------------------------ rendering


def test_a_media_link_renders_as_an_attachment_chip():
    from app.services.markdown import render

    out = render("here [report.pdf](/media/abc12345.pdf) it is")
    assert 'class="note-attachment"' in out
    assert "download" in out


def test_an_external_link_is_still_an_ordinary_link():
    from app.services.markdown import render

    out = render("[docs](https://example.com)")
    assert "note-attachment" not in out
    assert 'target="_blank"' in out


def test_a_media_image_is_still_an_image_not_a_chip():
    from app.services.markdown import render

    out = render("![](/media/abc12345.png)")
    assert "<img" in out
    assert "note-attachment" not in out


# ----------------------------------------------------------------- attaching


def test_dropping_on_a_tile_appends_to_that_note(client):
    """The read-only tile has no editor, so the only sensible destination is
    the end of the note."""
    note_id = client.post(
        "/api/v1/notes", json={"body": "original text"}
    ).json()["id"]

    r = client.post(
        f"/ui/notes/{note_id}/attach",
        data={"markdown": "[report.pdf](/media/abc12345.pdf)"},
    )
    assert r.status_code == 200

    body = client.get(f"/api/v1/notes?q=original").json()[0]["body"]
    assert body.startswith("original text")
    assert "[report.pdf](/media/abc12345.pdf)" in body


def test_the_attached_chip_renders_on_the_wall(client):
    """End to end: upload -> attach -> the tile shows a download chip."""
    note_id = client.post("/api/v1/notes", json={"body": "a note with a file"}).json()["id"]
    url = _upload(client, "report.pdf", b"%PDF-1.4", "application/pdf").json()["url"]
    client.post(f"/ui/notes/{note_id}/attach", data={"markdown": f"[report.pdf]({url})"})

    html = client.get("/notes").text
    assert 'class="note-attachment"' in html
    assert "report.pdf" in html


def test_attaching_nothing_is_a_no_op(client):
    note_id = client.post("/api/v1/notes", json={"body": "untouched"}).json()["id"]
    r = client.post(f"/ui/notes/{note_id}/attach", data={"markdown": "   "})
    assert r.status_code == 200
    assert "untouched" in r.text


def test_attaching_to_an_unknown_note_404s(client):
    r = client.post("/ui/notes/9999/attach", data={"markdown": "[a](/media/x.pdf)"})
    assert r.status_code == 404


# ============================================================ removing a file


def test_removing_an_attachment_bins_the_file_too(client, session):
    """"Give the option to remove a file from a note" is worth nothing if the
    bytes stay: the link goes and the upload sits on the volume forever with
    nothing pointing at it."""
    from app.models import NoteAsset
    from app.services import notes as notes_svc

    url = _upload(client, "report.pdf", b"%PDF-1.4", "application/pdf").json()["url"]
    filename = url.rsplit("/", 1)[-1]
    note = notes_svc.create_note(session, body=f"see [report.pdf]({url})")
    session.commit()

    assert notes_svc.asset_path(filename) is not None

    notes_svc.update_note(session, note, body="see")
    session.commit()

    # The ROW survives, marked trashed -- the archive has to show WHAT was
    # deleted, and the original filename only exists on the row.
    row = session.query(NoteAsset).filter_by(filename=filename).one()
    assert row.trashed_at is not None
    assert row.original_name == "report.pdf"
    assert notes_svc.asset_path(filename) is None, "still in the live media dir"
    import os
    assert filename in os.listdir(notes_svc.trash_dir())


def test_an_attachment_still_referenced_is_never_binned(client, session):
    """Editing the words around a link must not take the file with it."""
    from app.services import notes as notes_svc

    url = _upload(client, "keep.pdf", b"%PDF-1.4", "application/pdf").json()["url"]
    note = notes_svc.create_note(session, body=f"before [keep.pdf]({url})")
    session.commit()

    notes_svc.update_note(session, note, body=f"after, still [keep.pdf]({url})")
    session.commit()

    assert notes_svc.asset_path(url.rsplit("/", 1)[-1]) is not None


def test_trashed_uploads_are_purged_after_their_grace_period(client, session):
    from app.services import notes as notes_svc

    url = _upload(client, "doomed.pdf", b"%PDF-1.4", "application/pdf").json()["url"]
    note = notes_svc.create_note(session, body=f"[doomed.pdf]({url})")
    session.commit()
    notes_svc.update_note(session, note, body="")
    session.commit()

    assert notes_svc.purge_trashed_assets(session, days=0) >= 1


def test_a_removed_file_appears_in_the_archive(client, session):
    """A file deleted from a note that was NOT itself deleted had nowhere to
    appear -- it looked permanently gone the moment it was removed."""
    from app.services import notes as notes_svc

    url = _upload(client, "budget.xlsx", b"x", "application/octet-stream").json()["url"]
    note = notes_svc.create_note(session, body=f"[budget.xlsx]({url})")
    session.commit()
    notes_svc.update_note(session, note, body="")
    session.commit()

    html = client.get("/notes?archived=1").text
    assert "Removed files" in html
    assert "budget.xlsx" in html, "the ORIGINAL name, not the random one on disk"


def test_the_archive_can_be_emptied_on_demand(client, session):
    from app.services import notes as notes_svc

    url = _upload(client, "gone.pdf", b"x", "application/pdf").json()["url"]
    note = notes_svc.create_note(session, body=f"[gone.pdf]({url})")
    session.commit()
    notes_svc.update_note(session, note, body="")
    session.commit()
    assert notes_svc.trashed_assets(session)

    client.post("/ui/notes/archive/empty")
    session.expire_all()
    assert notes_svc.trashed_assets(session) == []


def test_the_retention_period_is_configurable_and_defaults_to_90(client, session):
    from app.models import KVSetting
    from app.services import notes as notes_svc

    assert notes_svc.retention_days(session) == 90

    session.merge(KVSetting(key="archive_days", value=14))
    session.commit()
    assert notes_svc.retention_days(session) == 14

    # Zero would purge on the way in, which is a delete button in an archive's
    # clothing; a century is not an archive either.
    session.merge(KVSetting(key="archive_days", value=0))
    session.commit()
    assert notes_svc.retention_days(session) == 1
    session.merge(KVSetting(key="archive_days", value=90))
    session.commit()


def test_a_removed_file_is_still_downloadable_from_the_archive(client, session):
    """An archive you cannot retrieve from is just a slower delete. Found by
    clicking the link: it 404'd, because the file had moved to the trash and
    only the live media directory was being searched."""
    from app.services import notes as notes_svc

    url = _upload(client, "recoverable.pdf", b"%PDF-1.4", "application/pdf").json()["url"]
    note = notes_svc.create_note(session, body=f"[recoverable.pdf]({url})")
    session.commit()
    assert client.get(url).status_code == 200

    notes_svc.update_note(session, note, body="")
    session.commit()

    assert client.get(url).status_code == 200, "gone from the archive too"
    assert client.get(url).content == b"%PDF-1.4"


def test_a_trashed_file_is_not_treated_as_live(client, session):
    """asset_path must keep answering None for a trashed upload, or "is this
    still attached" quietly becomes "does this still exist" everywhere."""
    from app.services import notes as notes_svc

    url = _upload(client, "moved.pdf", b"x", "application/pdf").json()["url"]
    name = url.rsplit("/", 1)[-1]
    note = notes_svc.create_note(session, body=f"[moved.pdf]({url})")
    session.commit()
    notes_svc.update_note(session, note, body="")
    session.commit()

    assert notes_svc.asset_path(name) is None
    assert notes_svc.trashed_asset_path(name) is not None
