"""Two small features added to the open note editor:

1. An image lightbox. Clicking an inline image inside the open editor used to
   do nothing useful -- this opens a viewer overlay above the note modal,
   modeled directly on the attachment preview overlay tests/test_phase67
   already covers: same "topmost wins" Escape race (a capture-phase listener
   on the overlay itself, plus a mention in the modal's own onEscape guard as
   the second line of defense), same "never inside the editable surface"
   rule for where the overlay lives. Several images in one note step through
   with arrow keys or on-screen chevrons, in document order.

2. Duplicate. A quiet button beside Delete that POSTs
   /ui/notes/{id}/duplicate and follows the app's usual HX-Redirect pattern
   to the copy's own /notes?note= URL, which opens it in the editor
   server-side (section_page's existing `note` query param).

Most of the server-side behavior is a plain pytest; the parts only a real DOM
can answer (does the overlay actually sit above the note modal, does Escape
close only the topmost thing open, does clicking Duplicate really land on a
new note) are proven in tools/webkit/check_lightbox.mjs, modeled on
check_attachments.mjs's live-WebKit wrapper.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_lightbox.mjs"
_UI_PY = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


def _uncommented(js: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)


def _upload(client, name, content, content_type="text/plain"):
    return client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(content), content_type)},
    )


# ==================================================================== route


def test_duplicate_of_a_real_note_redirects_to_the_copy(client, session):
    note = notes_svc.create_note(
        session, body="original body", title="Original", tags=["kept"], color="blue",
    )
    session.commit()

    r = client.post(
        f"/ui/notes/{note.id}/duplicate", headers={"HX-Request": "true"},
    )
    assert r.status_code == 204
    redirect = r.headers["HX-Redirect"]
    assert redirect.startswith("/notes?note=")
    new_id = int(redirect.rsplit("=", 1)[-1])
    assert new_id != note.id

    copy = client.get(f"/api/v1/notes/{new_id}").json()
    assert copy["body"] == "original body"
    assert copy["tags"] == ["kept"]
    assert copy["color"] == "blue"
    assert copy["title"] == "Copy of Original"
    assert copy["pinned"] is False


def test_duplicate_of_an_untitled_note_says_copy_of_untitled(client, session):
    note = notes_svc.create_note(session, body="no title here")
    session.commit()

    r = client.post(
        f"/ui/notes/{note.id}/duplicate", headers={"HX-Request": "true"},
    )
    new_id = int(r.headers["HX-Redirect"].rsplit("=", 1)[-1])
    assert client.get(f"/api/v1/notes/{new_id}").json()["title"] == "Copy of untitled"


def test_duplicate_of_a_pinned_note_is_not_pinned(client, session):
    note = notes_svc.create_note(session, body="pin me", pinned=True)
    session.commit()

    r = client.post(
        f"/ui/notes/{note.id}/duplicate", headers={"HX-Request": "true"},
    )
    new_id = int(r.headers["HX-Redirect"].rsplit("=", 1)[-1])
    assert client.get(f"/api/v1/notes/{new_id}").json()["pinned"] is False


def test_duplicate_of_an_attachment_bearing_note_keeps_the_files_tag(client, session):
    up = _upload(client, "kept.txt", b"kept", "text/plain").json()
    note = notes_svc.create_note(session, body=f"see [{up['label']}]({up['url']})")
    session.commit()
    assert "files" in note.tags   # sanity: the original already carries it

    r = client.post(
        f"/ui/notes/{note.id}/duplicate", headers={"HX-Request": "true"},
    )
    new_id = int(r.headers["HX-Redirect"].rsplit("=", 1)[-1])
    copy = client.get(f"/api/v1/notes/{new_id}").json()
    assert "files" in copy["tags"]
    assert up["url"] in copy["body"]


def test_duplicate_without_hx_request_gets_a_plain_redirect(client, session):
    note = notes_svc.create_note(session, body="plain redirect")
    session.commit()
    r = client.post(f"/ui/notes/{note.id}/duplicate", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/notes?note=")


def test_duplicate_of_a_missing_note_404s(client):
    assert client.post("/ui/notes/999999/duplicate").status_code == 404


# ==================================================== registration order
#
# Same regression class test_phase24_urls.py and test_phase67's own version
# exist for: section_page's bare /{slug} is registered LAST on purpose, and
# Starlette matches in registration order with no static-beats-dynamic
# precedence -- a literal route declared below it would be silently
# swallowed.


def test_duplicate_route_is_registered_before_the_bare_slug_route():
    decorator = '@router.post("/ui/notes/{note_id}/duplicate")'
    assert decorator in _UI_PY
    assert _UI_PY.index(decorator) < _UI_PY.index("def section_page(")


# =============================================================== source


def test_lightbox_click_handler_is_scoped_to_the_editor_and_preventdefaults():
    start = _NOTES_JS.index("function wireImageLightbox(ed) {")
    end = _NOTES_JS.index("\n  // ------------------------------------------------------------ inline tags")
    region = _uncommented(_NOTES_JS[start:end])
    assert 'ed.el.addEventListener("click"' in region
    assert 'e.target.closest("img")' in region
    assert "ed.el.contains(img)" in region
    assert "e.preventDefault();" in region


def test_lightbox_overlay_is_appended_to_document_body_not_the_editor():
    start = _NOTES_JS.index("function openLightbox(images, index) {")
    end = _NOTES_JS.index("function wireImageLightbox(ed)")
    region = _uncommented(_NOTES_JS[start:end])
    assert "document.body.appendChild(backdrop);" in region
    assert "ed.el.appendChild" not in region
    assert "ed.root.appendChild" not in region


def test_lightbox_uses_a_capture_phase_escape_listener():
    """Competes with the note modal's own document-level Escape listener,
    which is registered earlier (when the modal opens) -- a same-target
    bubble-phase listener added later would lose that race every time.
    Capture always runs first regardless of registration order. Mirrors
    confirmRemoval and buildFileViewer, which test_phase67 covers the same
    way for their own overlays."""
    start = _NOTES_JS.index("function openLightbox(images, index) {")
    end = _NOTES_JS.index("function wireImageLightbox(ed)")
    region = _NOTES_JS[start:end]
    assert 'document.addEventListener("keydown", onKey, true);' in region


def test_modal_escape_guard_backs_off_for_the_lightbox_too():
    """Phase 86 pulled the guard's condition out into its own
    subOverlayOpen(panel) helper (shared by both the ordinary full-open
    Escape and split view's own full<->split conversion), so this now reads
    that function's body rather than an inline `if` -- the guard itself is
    unchanged, just named."""
    guard = _NOTES_JS[_NOTES_JS.index("function subOverlayOpen(panel) {")
                       :_NOTES_JS.index("function attachFullChrome(")]
    assert '.querySelector(".lightbox-backdrop")' in guard
    # The two overlays this guard already knew about are still here too --
    # this is an addition, not a replacement.
    assert '.querySelector(".attach-pop")' in guard
    assert '.querySelector(".file-viewer-backdrop")' in guard


def test_lightbox_image_src_is_assigned_via_the_src_property():
    start = _NOTES_JS.index("function paintLightbox(images, index) {")
    end = _NOTES_JS.index("function openLightbox(images, index)")
    region = _uncommented(_NOTES_JS[start:end])
    assert '.querySelector(".lightbox-img").src = img.src;' in region
    assert "setAttribute(\"src\"" not in region


def test_lightbox_caption_uses_textcontent_not_innerhtml():
    start = _NOTES_JS.index("function paintLightbox(images, index) {")
    end = _NOTES_JS.index("function openLightbox(images, index)")
    region = _uncommented(_NOTES_JS[start:end])
    assert "caption.textContent = img.alt" in region
    assert "innerHTML" not in region


def test_wireimagelightbox_is_wired_into_makeeditor():
    assert "wireImageLightbox(ed);" in _NOTES_JS


def test_duplicate_button_disables_itself_before_the_request_goes_out():
    start = _NOTES_JS.index('var dupButton = panel.querySelector("[data-note-modal-duplicate]");')
    end = _NOTES_JS.index("// Delete, from inside the note.")
    region = _NOTES_JS[start:end]
    disable_at = region.index("dupButton.disabled = true;")
    # Slice 6D's doc adapter: wirePanel builds this URL through docUrl(panel,
    # ...) now rather than concatenating "/ui/notes/" + noteId itself (see
    # notes.js's own docUrl/docBase) -- same endpoint, different call shape.
    fetch_at = region.index('fetch(docUrl(panel, "/duplicate")')
    assert disable_at < fetch_at, "must disable before the request goes out, not after"


# ---------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_lightbox_and_duplicate_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Phase 82: the same drag-to-close bug as the note modal's own backdrop,
    # on the lightbox's. A gesture that starts on the frame and ends on the
    # backdrop must not close it; a plain click on the backdrop still does.
    assert report["lightboxStaysOpenAfterDragToBackdrop"] is True
    assert report["lightboxClosesOnRealBackdropClick"] is True
