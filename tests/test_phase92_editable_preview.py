"""Phase 92: file editing moves INSIDE the formatted preview.

Two things changed from phase 67/80:

1. Notes attachments -- the right-click menu shrinks to Preview and Download
   (Edit is gone from it); the preview overlay itself grows an Edit
   affordance in its own header that swaps the SAME overlay to a highlighted,
   editable surface in place. That overlay -- the DOM, the overlay-textarea
   highlighting trick, the Escape/Cancel state machine -- moved out of
   notes.js into a new shared file, app/static/fileview.js, so /files can
   open the identical thing for a NAS text file. See fileview.js's own header
   for why that is one file rather than two.

2. The Files page gets the same viewer for NAS text files: a context-menu
   Preview item (files.js), GET /ui/files/preview for the rendered fragment
   (same shape as /ui/media/{filename}/preview -- same allowlist, same size
   cap, markdown through the same renderer), and POST /ui/files/preview to
   save. Unlike /ui/media's edit route, the NAS save writes IN PLACE: nothing
   about a NAS path is served with an immutable cache the way /media is, so
   there is no reason to mint a new name the way the notes route has to.

Most of what only a real DOM can prove (the edit swap happening in place, an
Edit-state Escape returning to the view instead of closing, a save round
trip) is covered by tools/webkit/check_attachments.mjs (run from
tests/test_phase67_attachments.py) and tools/webkit/check_files_ui.mjs's new
8th leg (run from tests/test_phase80_files_fixes.py). This file is the
route-level and source-level half.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from app.services import notes as notes_svc
from tests.fake_nas import DIR, MemoryBackend

_ROOT = Path(__file__).resolve().parent.parent
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_FILES_JS = (_ROOT / "app" / "static" / "files.js").read_text(encoding="utf-8")
_FILEVIEW_JS = (_ROOT / "app" / "static" / "fileview.js").read_text(encoding="utf-8")
_UI_PY = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
_SECTION_NOTES = (_ROOT / "app" / "templates" / "section_notes.html").read_text(encoding="utf-8")
_SECTION_FILES = (_ROOT / "app" / "templates" / "section_files.html").read_text(encoding="utf-8")


def _clear(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


@pytest.fixture
def fake_nas(client, session):
    backend = MemoryBackend({
        "Docs": DIR,
        "Docs/notes.txt": b"line one\nline two\n",
        "Docs/readme.md": b"# Title\n\n<script>alert(1)</script>\n",
        "Docs/photo.png": b"\x89PNG\r\n\x1a\n",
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
def readonly_nas(client, session):
    backend = MemoryBackend(
        {"Docs": DIR, "Docs/notes.txt": b"line one\n"}, read_only=True,
    )
    files_svc.save_host(
        session, name="Locked NAS", host="locked.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    nas.set_backend(backend, files_svc.load_config(session)[0])
    yield backend
    nas.set_backend(None)
    _clear(session)


# ===================================================== notes: menu contract


def _uncommented(js: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)


def test_the_attachment_menu_no_longer_offers_edit():
    start = _NOTES_JS.index("function openAttachMenu(ed, chip, x, y) {")
    end = _NOTES_JS.index("function wireAttachmentMenu(ed)")
    region = _uncommented(_NOTES_JS[start:end])
    assert 'item("Preview"' in region
    assert 'item("Download"' in region
    assert 'item("Edit"' not in region


def test_the_overlay_carries_its_own_edit_affordance():
    """Edit didn't disappear -- it moved into the overlay's own header."""
    assert "data-file-edit" in _FILEVIEW_JS
    assert "data-file-save" in _FILEVIEW_JS
    assert "data-file-cancel" in _FILEVIEW_JS


def test_escape_in_edit_state_cancels_rather_than_closes():
    start = _FILEVIEW_JS.index("function onKey(e) {")
    end = _FILEVIEW_JS.index("backdrop._onKey = onKey;")
    region = _uncommented(_FILEVIEW_JS[start:end])
    assert 'state.mode === "edit"' in region
    assert "cancelEdit(state)" in region
    assert "closeFileViewer()" in region


def test_the_allowlist_lives_in_one_shared_file_now():
    """One JS copy (fileview.js), loaded by both /notes and /files -- not a
    third copy in files.js, and no longer inline in notes.js."""
    assert "window.lifedash.TEXT_ATTACHMENT_EXT = {" in _FILEVIEW_JS
    assert "TEXT_ATTACHMENT_EXT = {" not in _NOTES_JS
    assert "TEXT_ATTACHMENT_EXT = {" not in _FILES_JS
    assert "window.lifedash.TEXT_ATTACHMENT_EXT" in _NOTES_JS
    assert "window.lifedash.TEXT_ATTACHMENT_EXT" in _FILES_JS


# ============================================================ notes: fragment


def test_notes_preview_fragment_contract_is_unchanged(client):
    """fileview.js's showView innerHTMLs whatever this route returns --
    proving the route is still exactly as trusted a fragment as before is
    what keeps that innerHTML safe."""
    import io

    body = b"# Heading\n\n<script>alert(1)</script>\n"
    up = client.post(
        "/ui/notes/upload",
        files={"file": ("notes.md", io.BytesIO(body), "text/markdown")},
    ).json()
    filename = up["url"].rsplit("/", 1)[-1]

    r = client.get(f"/ui/media/{filename}/preview")
    assert r.status_code == 200
    assert "<h2>Heading</h2>" in r.text
    assert "<script>alert(1)</script>" not in r.text


# ======================================================== files.js: menu


def test_the_files_context_menu_offers_preview_for_a_text_extension():
    start = _FILES_JS.index("function openMenu(entry, x, y) {")
    end = _FILES_JS.index("function placeMenu(")
    region = _uncommented(_FILES_JS[start:end])
    assert 'addItem(m, "Preview"' in region
    assert "window.lifedash.TEXT_ATTACHMENT_EXT" in region


def test_files_js_shares_the_overlay_not_a_reimplementation():
    assert "window.lifedashFileView.open(" in _FILES_JS
    # No second highlighting or overlay-textarea implementation in files.js.
    assert "file-viewer-backdrop" not in _FILES_JS


# ==================================================== NAS preview: GET route


def test_nas_preview_renders_markdown_through_the_renderer(client, fake_nas):
    r = client.get("/ui/files/preview", params={"path": "Docs/readme.md", "host": ""})
    assert r.status_code == 200
    assert "<h2>Title</h2>" in r.text
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_nas_preview_of_a_plain_text_file_is_escaped_pre_code(client, fake_nas):
    r = client.get("/ui/files/preview", params={"path": "Docs/notes.txt", "host": ""})
    assert r.status_code == 200
    assert "<pre" in r.text and "<code" in r.text
    assert 'class="lang-txt"' in r.text
    assert "line one" in r.text and "line two" in r.text


def test_nas_preview_of_a_non_text_extension_404s(client, fake_nas):
    r = client.get("/ui/files/preview", params={"path": "Docs/photo.png", "host": ""})
    assert r.status_code == 404


def test_nas_preview_of_a_missing_file_404s(client, fake_nas):
    r = client.get("/ui/files/preview", params={"path": "Docs/nope.txt", "host": ""})
    assert r.status_code == 404


def test_nas_preview_refuses_an_unconfigured_nas(client, session):
    r = client.get("/ui/files/preview", params={"path": "a.txt"})
    assert r.status_code == 404


@pytest.mark.parametrize("bad", ["../../etc/passwd", "..", "a/../../b", "\\\\evil\\share"])
def test_nas_preview_refuses_a_traversal(client, fake_nas, bad):
    fake_nas.calls.clear()
    r = client.get("/ui/files/preview", params={"path": bad, "host": ""})
    assert r.status_code in (404, 422)
    assert not any(bad in path for _op, path in fake_nas.calls), fake_nas.calls


def test_nas_preview_of_an_oversize_file_is_a_friendly_fragment(client, fake_nas):
    fake_nas.put("Docs/big.log", b"a" * (notes_svc.MAX_TEXT_EDIT_BYTES + 10))
    r = client.get("/ui/files/preview", params={"path": "Docs/big.log", "host": ""})
    assert r.status_code == 200
    assert "too large" in r.text.lower()


# =================================================== NAS preview: POST route


def test_nas_save_writes_in_place_and_a_reopened_preview_shows_it(client, fake_nas):
    r = client.post(
        "/ui/files/preview",
        data={"path": "Docs/notes.txt", "host": "", "content": "changed\n"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert r.json() == {"ok": True}

    # Same path -- nothing minted a new name the way /ui/media's edit route
    # has to (there is no immutable cache on a NAS path to dodge).
    reread = client.get("/ui/files/preview", params={"path": "Docs/notes.txt", "host": ""})
    assert "changed" in reread.text


def test_nas_save_refuses_a_non_text_extension(client, fake_nas):
    r = client.post(
        "/ui/files/preview",
        data={"path": "Docs/photo.png", "host": "", "content": "nope"},
        headers={"HX-Request": "true"},
    )
    assert 400 <= r.status_code < 500


def test_nas_save_refuses_an_oversize_body(client, fake_nas):
    huge = "a" * (notes_svc.MAX_TEXT_EDIT_BYTES + 10)
    r = client.post(
        "/ui/files/preview",
        data={"path": "Docs/notes.txt", "host": "", "content": huge},
        headers={"HX-Request": "true"},
    )
    assert 400 <= r.status_code < 500


def test_nas_save_404s_on_a_missing_file(client, fake_nas):
    r = client.post(
        "/ui/files/preview",
        data={"path": "Docs/nope.txt", "host": "", "content": "x"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 404


def test_nas_save_is_refused_on_a_read_only_share(client, readonly_nas):
    r = client.post(
        "/ui/files/preview",
        data={"path": "Docs/notes.txt", "host": "", "content": "x"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 403
    # MemoryBackend(read_only=True) raises PermissionError(EACCES), which
    # nas._translate maps to NasDenied ("this login can read here but not
    # change anything") -- NasReadOnly's own wording is for the NTSTATUS a
    # real write-protected share answers with, a different word for the same
    # refusal. The route's except clause catches both the same way (see its
    # own comment), so only the status code is asserted here.
    assert "change" in r.json()["detail"].lower() or "read-only" in r.json()["detail"].lower()


@pytest.mark.parametrize("bad", ["../../etc/passwd", "..", "a/../../b"])
def test_nas_save_refuses_a_traversal(client, fake_nas, bad):
    before = dict(fake_nas.files)
    r = client.post(
        "/ui/files/preview",
        data={"path": bad, "host": "", "content": "x"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code in (404, 422)
    assert fake_nas.files == before, "a traversal changed something on the NAS"


def test_nas_save_cross_origin_write_is_refused(client, fake_nas):
    """The same guard every other files write route goes through -- see
    ui.py's _files_guard."""
    r = client.post(
        "/ui/files/preview",
        data={"path": "Docs/notes.txt", "host": "", "content": "x"},
    )
    assert r.status_code == 403


# ============================================== registration order (routine)


@pytest.mark.parametrize("decorator", [
    '@router.get("/ui/files/preview")',
    '@router.post("/ui/files/preview")',
])
def test_new_files_routes_are_registered_before_the_bare_slug_route(decorator):
    assert decorator in _UI_PY
    assert _UI_PY.index(decorator) < _UI_PY.index("def section_page(")


# ===================================================== script pairing (honest)


def test_both_pages_load_the_shared_viewer_and_its_highlighter():
    assert "/static/fileview.js" in _SECTION_NOTES
    assert "/static/fileview.js" in _SECTION_FILES
    assert "/static/highlight.js" in _SECTION_FILES


def test_fileview_loads_before_the_page_script_that_opens_it():
    for section in (_SECTION_NOTES, _SECTION_FILES):
        order = re.findall(r'/static/([a-z_]+\.js)\?', section)
        opener = "notes.js" if "notes.js" in order else "files.js"
        assert order.index("fileview.js") < order.index(opener)
