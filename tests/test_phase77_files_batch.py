"""Multi-select with batch actions for the Files page.

Three routes learned to work on more than one path at once: `/ui/files/move`
(already handled drag-and-drop for one row; a batch drag now carries every
selected path), `/ui/files/delete` (same shape, reached from the "Move N
files to trash?" confirm), and `/ui/files/zip`, which streams a zip of the
selected FILES. It was built on local disk rather than in memory when this
file was written, for the same reasoning services/unzip.py's own temp-file
copy still uses; tests/test_phase80_files_fixes.py replaced that with a TRUE
stream straight through the response -- see ui.py's `_ZipStream` and
`_stream_zip_entries` -- but the correctness this file already proved (names,
bytes, refusals) didn't change underneath it, which is why these tests still
pass unmodified.

"Move/delete what CAN be moved/deleted" is the load-bearing rule for the two
write routes: a batch is not all-or-nothing, so most of this file is about
partial failure being reported per item rather than losing the whole request
over one bad path. A single `path` is a completely separate code branch in
both routes, kept byte-compatible with the pre-batch route on purpose --
tests/test_phase70_files_move.py already covers that branch and keeps
running unchanged; this file adds the batch one alongside it.
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import pytest

from app.models import KVSetting
from app.routers import ui as ui_router
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend

FILES_JS = Path("app/static/files.js").read_text()
FILES_ROW = Path("app/templates/partials/files_row.html").read_text()
FILES_PANE = Path("app/templates/partials/files_pane.html").read_text()
FILES_PROMPT = Path("app/templates/partials/files_prompt.html").read_text()

TRAVERSALS = ["../../etc/passwd", "..", "a/../../b", "\\\\evil\\share", "C:/Windows"]

_POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)


def _clear(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


@pytest.fixture
def fake_nas(client, session):
    backend = MemoryBackend({
        "Photos": DIR,
        "Photos/2026": DIR,
        "Photos/2026/beach.jpg": b"jpegbytes",
        "Docs": DIR,
        "Docs/report.pdf": b"%PDF-1.4",
        "Docs/notes.txt": b"just notes",
        "secret.txt": b"top secret",
    })
    files_svc.save_host(
        session, name="Test NAS", host="nas.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    nas.set_backend(backend, files_svc.load_config(session)[0])
    yield backend
    nas.set_backend(None)
    _clear(session)


@pytest.fixture
def two_nas(client, session):
    first = MemoryBackend({"Photos": DIR, "Photos/a.jpg": b"x"})
    second = MemoryBackend({"Backups": DIR, "Backups/db.sql": b"y"})
    files_svc.save_host(
        session, name="nas1", host="nas1.test", share="media",
        username="lifedash", password="hunter2",
    )
    files_svc.save_host(
        session, name="Attic", host="attic.test", share="cold",
        username="lifedash", password="hunter2",
    )
    session.commit()
    cfgs = files_svc.load_config(session)
    nas.set_backend(first, cfgs[0])
    nas.add_test_backend(second, cfgs[1])
    yield first, second
    nas.use_host(None)
    nas.set_backend(None)
    _clear(session)


# ================================================================ batch move


def test_batch_move_moves_everything_that_can_move(client, fake_nas):
    r = client.post(
        "/ui/files/move",
        data={"path": ["Docs/report.pdf", "Docs/notes.txt"], "dest": "Photos"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "photos/report.pdf" in fake_nas.paths()
    assert "photos/notes.txt" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()
    assert "docs/notes.txt" not in fake_nas.paths()


def test_batch_move_reports_a_partial_failure_and_still_moves_the_rest(client, fake_nas):
    # secret.txt already exists at the destination's root -- dropped there
    # first so the batch has exactly one collision to fail on.
    fake_nas.put("Photos/notes.txt", b"already here")
    r = client.post(
        "/ui/files/move",
        data={"path": ["Docs/report.pdf", "Docs/notes.txt"], "dest": "Photos"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    # The one that could move, did.
    assert "photos/report.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()
    # The one that collided is untouched on both ends.
    assert "docs/notes.txt" in fake_nas.paths()
    assert fake_nas.files["photos/notes.txt"] == b"already here"
    # And the failure is named, not swallowed into a generic count.
    assert "1 of 2" in r.text
    assert "notes.txt" in r.text
    assert "already exists" in r.text


def test_batch_move_refuses_a_traversal_in_one_item_but_still_moves_the_other(client, fake_nas):
    r = client.post(
        "/ui/files/move",
        data={"path": ["Docs/report.pdf", "../../etc/passwd"], "dest": "Photos"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "photos/report.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()
    assert "1 of 2" in r.text
    assert "not allowed" in r.text or "not accepted" in r.text or "isn't" in r.text


def test_batch_move_handles_an_unknown_host_as_an_inline_error_pane(client, two_nas):
    r = client.post(
        "/ui/files/move",
        data={"path": ["Photos/a.jpg", "Photos/a.jpg"], "dest": "", "host": "nope"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert 'id="files-pane"' in r.text
    assert "isn&#39;t one of the configured NAS hosts" in r.text or \
           "isn't one of the configured NAS hosts" in r.text


def test_single_path_move_is_still_byte_for_byte_the_old_route(client, fake_nas):
    """The exact assertions from test_phase70_files_move.py's single-path
    tests, re-run against the batched route to prove the `len(paths) == 1`
    branch is untouched."""
    r = client.post(
        "/ui/files/move",
        data={"path": "Docs/report.pdf", "dest": "Photos"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "photos/report.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()


def test_single_path_move_refusal_text_is_unwrapped(client, fake_nas):
    r = client.post(
        "/ui/files/move",
        data={"path": "Docs/report.pdf", "dest": "Nowhere"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "doesn&#39;t exist" in r.text or "doesn't exist" in r.text
    # The batch wrapper ("N of M items couldn't be moved") never appears --
    # a single path renders the plain str(exc), same as before batching.
    assert "couldn't be moved" not in r.text
    assert "docs/report.pdf" in fake_nas.paths()


# ============================================================== batch delete


def test_batch_delete_trashes_everything_that_can_be_trashed(client, fake_nas):
    r = client.post(
        "/ui/files/delete",
        data={"path": ["Docs/report.pdf", "Docs/notes.txt"]},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "docs/report.pdf" not in fake_nas.paths()
    assert "docs/notes.txt" not in fake_nas.paths()
    trashed = [p for p in fake_nas.paths() if p.startswith(nas.TRASH_DIR.lower() + "/")]
    assert len(trashed) == 2


def test_batch_delete_reports_a_partial_failure_and_still_trashes_the_rest(client, fake_nas):
    r = client.post(
        "/ui/files/delete",
        data={"path": ["Docs/report.pdf", "Docs/nope.pdf"]},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "docs/report.pdf" not in fake_nas.paths()
    trashed = [p for p in fake_nas.paths() if p.startswith(nas.TRASH_DIR.lower() + "/")]
    assert len(trashed) == 1
    assert "1 of 2" in r.text
    assert "nope.pdf" in r.text


def test_batch_delete_handles_an_unknown_host_as_an_inline_error_pane(client, two_nas):
    r = client.post(
        "/ui/files/delete",
        data={"path": ["Photos/a.jpg", "Photos/a.jpg"], "host": "nope"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert 'id="files-pane"' in r.text
    assert "isn&#39;t one of the configured NAS hosts" in r.text or \
           "isn't one of the configured NAS hosts" in r.text


def test_single_path_delete_is_unchanged(client, fake_nas):
    r = client.post(
        "/ui/files/delete", data={"path": "Docs/report.pdf"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "docs/report.pdf" not in fake_nas.paths()
    assert "couldn't be moved to trash" not in r.text


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_batch_delete_refuses_traversals_without_touching_the_nas(client, fake_nas, bad):
    before = dict(fake_nas.files)
    r = client.post(
        "/ui/files/delete", data={"path": ["Docs/report.pdf", bad]},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    # The good item in the batch is allowed to move even though its sibling
    # was refused -- only the traversal's OWN target must be untouched.
    for key, value in before.items():
        if key == "docs/report.pdf":
            continue
        assert fake_nas.files.get(key) == value


# ===================================================================== zip


def test_zip_of_two_files_from_different_subdirs_preserves_names_and_bytes(client, fake_nas):
    r = client.get(
        "/ui/files/zip",
        params=[("path", "Docs/report.pdf"), ("path", "Photos/2026/beach.jpg")],
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = set(zf.namelist())
        assert names == {"Docs/report.pdf", "Photos/2026/beach.jpg"}
        assert zf.read("Docs/report.pdf") == b"%PDF-1.4"
        assert zf.read("Photos/2026/beach.jpg") == b"jpegbytes"


def test_zip_refuses_when_the_selection_is_a_folder(client, fake_nas):
    """Decision: a folder in the selection is refused outright rather than
    expanded one level deep -- see ui_files_zip's own docstring for why."""
    r = client.get("/ui/files/zip", params=[("path", "Docs/report.pdf"), ("path", "Photos")])
    assert r.status_code == 422
    assert "folder" in r.text.lower()


def test_zip_refuses_a_selection_over_the_cap(client, fake_nas, monkeypatch):
    # The production cap (4GB) can't be exercised without a multi-gigabyte
    # fixture, so this shrinks it to something the small fake files already
    # exceed -- what is being tested is that the SUM is checked and the
    # refusal names whatever the cap happens to be, not the real number.
    monkeypatch.setattr(ui_router, "MAX_ZIP_SELECTION_BYTES", 4)
    r = client.get("/ui/files/zip", params=[("path", "Docs/report.pdf")])
    assert r.status_code == 422
    cap_gb = 4 // (1024 ** 3)
    assert f"larger than {cap_gb}GB" in r.text


def test_zip_refuses_an_empty_selection(client, fake_nas):
    r = client.get("/ui/files/zip")
    assert r.status_code == 422


def test_zip_refuses_a_missing_file(client, fake_nas):
    r = client.get("/ui/files/zip", params=[("path", "Docs/nope.pdf")])
    assert r.status_code == 404


def test_zip_handles_an_unknown_host_like_download_does(client, two_nas):
    """Unlike the write routes above, /ui/files/zip is a GET that streams a
    file -- same shape as /ui/files/download, which answers an unknown host
    with an HTTPException, not the inline error-pane convention every write
    route uses."""
    r = client.get("/ui/files/zip", params={"path": "Photos/a.jpg", "host": "nope"})
    assert r.status_code == 422
    assert "isn't one of the configured NAS hosts" in r.text


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_zip_refuses_a_traversal_path(client, fake_nas, bad):
    r = client.get("/ui/files/zip", params=[("path", bad)])
    assert r.status_code in (404, 422)


# ============================================================ client wiring


def test_rows_carry_a_selection_checkbox():
    assert "data-file-select" in FILES_ROW


def test_files_js_drag_payload_can_carry_the_whole_selection():
    assert "MOVE_BATCH_PREFIX" in FILES_JS
    assert "selectedOrder" in FILES_JS
    # The batch payload is built from the live selection at dragstart time.
    assert "JSON.stringify(batch)" in FILES_JS


def test_files_js_wires_the_batch_actions():
    assert "data-files-select-toggle" in FILES_JS
    assert "data-files-batch-zip" in FILES_JS
    assert "data-files-batch-delete" in FILES_JS
    assert "data-files-batch-delete-submit" in FILES_JS
    assert "/ui/files/zip" in FILES_JS


def test_no_window_confirm_anywhere_in_the_files_ui():
    assert "window.confirm" not in FILES_JS
    assert "window.confirm" not in FILES_PANE
    assert "window.confirm" not in FILES_PROMPT


def test_the_batch_confirm_prompt_has_the_move_to_trash_wording():
    assert "Move {{ count }}" in FILES_PROMPT
    assert "to trash?" in FILES_PROMPT


def test_no_page_content_here_submits_a_real_form():
    """The Files page isn't in test_phase18's own sweep (it needs a
    configured NAS to render anything), so this file's own templates get the
    same check directly."""
    for name, text in (("files_pane.html", FILES_PANE), ("files_row.html", FILES_ROW),
                        ("files_prompt.html", FILES_PROMPT)):
        assert not _POST_FORM.search(text), f"{name} has a navigating form"
