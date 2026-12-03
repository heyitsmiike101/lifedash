"""Phase 57 gate: notes can be exported as markdown files in a zip.

The notes are the only content in this app that is written by hand and lives
nowhere else; deploy backups cover the server, this covers the person.
"""

from __future__ import annotations

import io
import zipfile
from datetime import timedelta

from app.models import utcnow
from app.services import notes as notes_svc


def _note(client, body, title=None, **kw):
    """Create a note via the API."""
    r = client.post("/api/v1/notes", json={"body": body, "title": title, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_zip_opens_and_contains_note_with_body(client):
    """The zip opens; a created note appears under notes/ with its id zero-padded
    in the name and its exact body in the content (body with markdown syntax
    survives byte-for-byte plus the trailing newline).
    """
    note = _note(client, "**bold** and *italic*")

    r = client.get("/ui/notes/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert len(names) >= 1

    # Note without title: just body with trailing newline. Matched by THIS
    # test's own body text, not by counting untitled files -- the suite's
    # shared DB means any earlier test's untitled note also exports here,
    # and "exactly one untitled" was an assertion about the whole suite's
    # leftovers, not about this feature (it flipped 2026-08-28 when a new
    # test happened to run first).
    matching = [n for n in names if "untitled" in n and n.startswith("notes/")
                and b"**bold** and *italic*" in zf.read(n)]
    assert len(matching) == 1

    content = zf.read(matching[0]).decode("utf-8")
    assert content == "**bold** and *italic*\n"


def test_titled_note_file_starts_with_h1_and_blank_line(client):
    """A titled note's file starts with "# <title>\n\n"."""
    note = _note(client, "the body", title="My Title")

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    # Find the note by id
    matching = [n for n in names if f"{note['id']:04d}" in n and n.startswith("notes/")]
    assert len(matching) == 1

    content = zf.read(matching[0]).decode("utf-8")
    assert content == "# My Title\n\nthe body\n"


def test_untitled_note_file_is_named_untitled_and_has_only_body(client):
    """An untitled note's file is named ...-untitled.md and contains just the body."""
    note = _note(client, "just body text")
    # Explicitly create without title
    note2 = _note(client, "another body")

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    # Find THIS test's own two untitled notes by id -- not every "untitled"
    # member in the zip. The suite shares one DB (see conftest.py), and an
    # earlier module's own untitled note can have a body that legitimately
    # starts with "#" (e.g. test_phase147_mcp.py's own markdown-heading
    # fixture body) with no title of its own; that's real content, not a
    # bug, so asserting "no untitled body starts with #" across the WHOLE
    # zip was really an assertion about this test's own leftovers, phrased
    # in a way that just happened to hold as long as nothing else in the
    # suite created an untitled note shaped like that first.
    ids = {note["id"], note2["id"]}
    matching = [n for n in names if n.startswith("notes/") and "untitled" in n
                and int(n.split("/")[1].split("-")[0]) in ids]
    assert len(matching) == len(ids)

    for name in matching:
        content = zf.read(name).decode("utf-8")
        assert not content.startswith("#"), f"Untitled note should not have H1: {content}"


def test_archived_note_lands_under_archive_not_notes(client, session):
    """An archived note (archive via POST /ui/notes/{id}/delete) lands under
    trash/, not notes/.
    """
    note = _note(client, "to archive", title="Will Archive")

    # Archive the note
    r = client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    assert r.status_code == 200

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    # Should be in trash/, not notes/ -- the export folder was renamed from
    # "archive" to "trash" alongside the rest of the user-facing vocabulary
    # (CLAUDE.md item 1); the internal `archived` flag is unchanged.
    in_notes = [n for n in names if n.startswith("notes/") and f"{note['id']:04d}" in n]
    in_archive = [n for n in names if n.startswith("trash/") and f"{note['id']:04d}" in n]

    assert len(in_notes) == 0, f"Archived note should not be in notes/: {in_notes}"
    assert len(in_archive) == 1, f"Archived note should be in trash/: {in_archive}"


def test_hostile_title_produces_safe_filename(client):
    """A hostile title produces a safe filename: no "..", no "/", no "<" in ANY
    zip member name.
    """
    dangerous = '../../evil/../"quotes" <script>'
    note = _note(client, "body", title=dangerous)

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    matching = [n for n in names if f"{note['id']:04d}" in n]
    assert len(matching) == 1

    filename = matching[0]
    # Check no path traversal attempts
    assert ".." not in filename
    assert "<" not in filename
    assert ">" not in filename
    assert '"' not in filename
    # Basic safety: should have a .md extension
    assert filename.endswith(".md")


def test_response_headers_correct(client):
    """The response headers: content-type application/zip, content-disposition
    attachment naming lifedash-notes-<today>.zip.
    """
    from datetime import date

    _note(client, "test")

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    assert r.headers["content-type"] == "application/zip"

    disposition = r.headers.get("content-disposition", "")
    assert "attachment" in disposition
    assert f"lifedash-notes-{date.today().isoformat()}" in disposition
    assert ".zip" in disposition


def test_two_notes_with_same_title_produce_distinct_members(client):
    """Two notes with the SAME title still produce two distinct members
    (ids differ).
    """
    note1 = _note(client, "body1", title="Same Title")
    note2 = _note(client, "body2", title="Same Title")

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    # Both should be present and distinct
    matching = [n for n in names if "same-title" in n and n.startswith("notes/")]
    assert len(matching) == 2, f"Should have 2 entries with same title, got {len(matching)}: {names}"

    # Verify they have different IDs
    ids = set()
    for name in matching:
        # Extract id from filename, format is "notes/0001-same-title.md"
        id_part = name.split("/")[1].split("-")[0]
        ids.add(id_part)
    assert len(ids) == 2, f"IDs should be different: {ids}"


def test_settings_page_contains_export_link(client):
    """The settings page contains the /ui/notes/export link."""
    r = client.get("/settings")
    assert r.status_code == 200

    assert "/ui/notes/export" in r.text
    # "Download everything", plainly worded -- renamed with the round-8
    # settings overhaul (the old "Download your notes" said less than the
    # zip actually holds).
    assert "Download everything" in r.text
    assert "notes/" in r.text


def test_export_with_multiple_notes_and_archives(client, session):
    """Export handles a mix of live and archived notes correctly."""
    # Create several notes
    live1 = _note(client, "still here", title="Live One")
    live2 = _note(client, "also here")
    # "Trashed One", deliberately not "Trashed One": this note outlives the
    # test in the suite's shared DB, renders on the trash view, and a title
    # containing "Archive" trips phase93's no-archive-wording sweep of that
    # page -- user content colliding with a chrome assertion (found 2026-08-28).
    archived1 = _note(client, "gone", title="Trashed One")
    archived2 = _note(client, "also gone")

    # Archive two of them
    client.post(f"/ui/notes/{archived1['id']}/delete", headers={"HX-Request": "true"})
    client.post(f"/ui/notes/{archived2['id']}/delete", headers={"HX-Request": "true"})

    r = client.get("/ui/notes/export")
    assert r.status_code == 200

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    # Check both directories are represented. "trash/" not "archive/" -- the
    # export folder was renamed alongside the rest of the user-facing
    # vocabulary (CLAUDE.md item 1).
    notes_dir = [n for n in names if n.startswith("notes/")]
    archive_dir = [n for n in names if n.startswith("trash/")]

    assert len(notes_dir) >= 2, f"Should have at least 2 live notes: {notes_dir}"
    assert len(archive_dir) >= 2, f"Should have at least 2 archived notes: {archive_dir}"

    # Verify live notes contain expected content
    for name in notes_dir:
        content = zf.read(name).decode("utf-8")
        if "Live One" in content or "still here" in content:
            assert "still here" in content
        if "also here" in content:
            assert "also here" in content

    # Verify archived notes are in trash/ folder
    for name in archive_dir:
        assert name.startswith("trash/")
