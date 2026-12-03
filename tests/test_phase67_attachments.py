"""Three attachment features, one closed vocabulary to respect throughout:
never a real form, never window.prompt/confirm/alert, never innerHTML on
bytes that came from outside a server render.

1. Right-click a text-like attachment chip in the editor for a small menu --
   Preview (through markdown.render() or an escaped <pre>) or Download.
   Editing is NOT a menu item (phase 92 removed it from here): it lives
   INSIDE the preview overlay itself, as an Edit affordance in the overlay's
   own header, swapping the same overlay to a highlighted editing surface in
   place -- see app/static/fileview.js, shared with /files. Saving still
   stores a NEW asset so the year-long immutable /media cache never serves
   stale bytes under an old URL.
2. Removing a chip gets a small popover anchored at the chip instead of the
   old bar stretched across the bottom of the panel.
3. A note with attachments gets a "download all as a zip" button.

Most of the server-side behavior is a plain pytest; the parts only a real DOM
can answer (does the preview overlay actually sit above the note modal, does
Escape close only the topmost thing open -- and, inside the overlay, back out
of Edit rather than close it -- does editing a file's text really round-trip
through Save) are proven in tools/webkit/check_attachments.mjs, modeled on
check_links.mjs and check_dark_only.mjs's live-WebKit wrapper.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_attachments.mjs"
_UI_PY = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_FILEVIEW_JS = (_ROOT / "app" / "static" / "fileview.js").read_text(encoding="utf-8")


def _upload(client, name, content, content_type="text/plain"):
    return client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(content), content_type)},
    )


def _filename_of(url: str) -> str:
    return url.rsplit("/", 1)[-1]


# =============================================================== preview


def test_preview_of_a_markdown_file_renders_through_the_renderer(client):
    body = b"# Heading\n\n<script>alert(1)</script>\n"
    url = _upload(client, "notes.md", body, "text/markdown").json()["url"]

    r = client.get(f"/ui/media/{_filename_of(url)}/preview")
    assert r.status_code == 200
    # A tag only markdown.render() would produce -- not something a plain
    # escaped <pre> fallback could have emitted for the same bytes.
    assert "<h2>Heading</h2>" in r.text
    # The <script> in the file arrives escaped, same as any other markdown
    # source this app renders -- never as a live tag.
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_preview_of_a_py_file_returns_escaped_pre_code(client):
    body = b'print("<script>not-a-tag</script>")\n'
    url = _upload(client, "script.py", body, "text/x-python").json()["url"]

    r = client.get(f"/ui/media/{_filename_of(url)}/preview")
    assert r.status_code == 200
    assert "<pre" in r.text and "<code" in r.text
    assert "&lt;script&gt;" in r.text
    assert "<script>not-a-tag</script>" not in r.text
    # Same class convention the renderer's own fenced code blocks use, which
    # is what lets the client's highlight pass find it.
    assert 'class="lang-py"' in r.text


def test_preview_of_an_image_404s(client):
    url = _upload(client, "shot.png", b"\x89PNG\r\n\x1a\n", "image/png").json()["url"]
    r = client.get(f"/ui/media/{_filename_of(url)}/preview")
    assert r.status_code == 404


def test_preview_of_an_unknown_asset_404s(client):
    assert client.get("/ui/media/does-not-exist.py/preview").status_code == 404


def test_an_oversize_file_gets_a_friendly_fragment_not_an_error(client):
    body = b"a" * (notes_svc.MAX_TEXT_EDIT_BYTES + 10)
    url = _upload(client, "big.log", body, "text/plain").json()["url"]

    r = client.get(f"/ui/media/{_filename_of(url)}/preview")
    assert r.status_code == 200
    assert "too large" in r.text.lower()


# ================================================================== edit


def test_editing_an_attachment_creates_a_new_asset_and_keeps_the_old_one(client, session):
    old_url = _upload(client, "config.cfg", b"a=1\n", "text/plain").json()["url"]
    old_name = _filename_of(old_url)

    r = client.post(f"/ui/media/{old_name}/edit", data={"content": "a=2\n"})
    assert r.status_code == 200
    new_url = r.json()["url"]
    assert new_url != old_url

    assert client.get(new_url).content == b"a=2\n"
    # The old file is untouched -- any other note still linking it must keep
    # seeing what it always saw, per /media's year-long immutable cache.
    assert notes_svc.asset_path(old_name) is not None
    assert client.get(old_url).content == b"a=1\n"


def test_editing_preserves_the_original_name_and_extension(client, session):
    from app.models import NoteAsset

    old_url = _upload(client, "deploy.ps1", b"Write-Host 1\n", "text/plain").json()["url"]
    new_url = client.post(
        f"/ui/media/{_filename_of(old_url)}/edit", data={"content": "Write-Host 2\n"}
    ).json()["url"]

    row = session.query(NoteAsset).filter_by(filename=_filename_of(new_url)).one()
    assert row.original_name == "deploy.ps1"
    assert new_url.endswith(".ps1")


def test_editing_a_non_text_extension_is_refused(client):
    url = _upload(client, "shot.png", b"\x89PNG\r\n\x1a\n", "image/png").json()["url"]
    r = client.post(f"/ui/media/{_filename_of(url)}/edit", data={"content": "nope"})
    assert 400 <= r.status_code < 500


def test_editing_an_oversize_body_is_refused(client):
    url = _upload(client, "big.txt", b"small", "text/plain").json()["url"]
    huge = "a" * (notes_svc.MAX_TEXT_EDIT_BYTES + 10)
    r = client.post(f"/ui/media/{_filename_of(url)}/edit", data={"content": huge})
    assert 400 <= r.status_code < 500


def test_editing_an_unknown_asset_404s(client):
    r = client.post("/ui/media/does-not-exist.py/edit", data={"content": "x"})
    assert r.status_code == 404


# ==================================================================== zip


def test_zip_of_a_note_contains_both_attachments_under_their_original_names(client, session):
    url_a = _upload(client, "one.txt", b"one", "text/plain").json()["url"]
    url_b = _upload(client, "two.txt", b"two", "text/plain").json()["url"]
    note = notes_svc.create_note(
        session, body=f"see [one.txt]({url_a}) and [two.txt]({url_b})"
    )
    session.commit()

    r = client.get(f"/ui/notes/{note.id}/files.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers.get("content-disposition", "")

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert names == {"one.txt", "two.txt"}
    assert zf.read("one.txt") == b"one"
    assert zf.read("two.txt") == b"two"


def test_zip_dedupes_colliding_original_names(client, session):
    url_a = _upload(client, "report.pdf", b"AAA", "application/pdf").json()["url"]
    url_b = _upload(client, "report.pdf", b"BBB", "application/pdf").json()["url"]
    note = notes_svc.create_note(
        session, body=f"[report.pdf]({url_a}) and another [report.pdf]({url_b})"
    )
    session.commit()

    r = client.get(f"/ui/notes/{note.id}/files.zip")
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert set(zf.namelist()) == {"report.pdf", "1-report.pdf"}


def test_zip_of_a_note_with_no_files_404s(client, session):
    note = notes_svc.create_note(session, body="nothing attached here")
    session.commit()
    r = client.get(f"/ui/notes/{note.id}/files.zip")
    assert r.status_code == 404
    assert "no files" in r.json()["detail"].lower()


def test_zip_of_a_missing_note_404s(client):
    assert client.get("/ui/notes/999999/files.zip").status_code == 404


def test_zip_excludes_a_removed_attachment(client, session):
    """A file the note used to reference and no longer does is in the
    90-day trash, not in an export of what the note currently has attached."""
    url_a = _upload(client, "kept.txt", b"kept", "text/plain").json()["url"]
    url_b = _upload(client, "gone.txt", b"gone", "text/plain").json()["url"]
    note = notes_svc.create_note(session, body=f"[kept.txt]({url_a}) [gone.txt]({url_b})")
    session.commit()
    notes_svc.update_note(session, note, body=f"[kept.txt]({url_a})")
    session.commit()

    r = client.get(f"/ui/notes/{note.id}/files.zip")
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert zf.namelist() == ["kept.txt"]


# ==================================================== registration order
#
# Same regression class test_phase24_urls.py exists for: section_page's bare
# /{slug} is registered LAST on purpose, and Starlette matches in
# registration order with no static-beats-dynamic precedence -- a literal
# route declared below it would be silently swallowed.


@pytest.mark.parametrize("decorator", [
    '@router.get("/ui/media/{filename}/preview")',
    '@router.post("/ui/media/{filename}/edit")',
    '@router.get("/ui/notes/{note_id}/files.zip")',
])
def test_new_routes_are_registered_before_the_bare_slug_route(decorator):
    assert decorator in _UI_PY
    assert _UI_PY.index(decorator) < _UI_PY.index("def section_page(")


# =============================================================== source


def _uncommented(js: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)


def test_confirm_removal_builds_an_anchored_popover_not_the_old_bar():
    start = _NOTES_JS.index("function confirmRemoval(ed, chip) {")
    end = _NOTES_JS.index("\n  // ------------------------------------------------ preview")
    region = _NOTES_JS[start:end]
    assert '"attach-pop"' in region
    assert "attach-confirm" not in region, "still building the old full-width bar"
    assert "Cancel" in region
    assert "Remove file" in region
    # Anchored at the chip's own rect, not inserted as in-flow content after
    # the editor the way the old bar was.
    assert "chip.getBoundingClientRect()" in region
    assert "ed.el.parentNode.insertBefore" not in region, "still using the old bar's placement"


def test_context_menu_exists_and_is_gated_on_the_extension_allowlist():
    assert 'ed.el.addEventListener("contextmenu"' in _NOTES_JS
    # Phase 92 moved TEXT_ATTACHMENT_EXT out of notes.js and into the shared
    # fileview.js (loaded by both this page and /files -- see that file's own
    # header); notes.js now only REFERENCES it off window.lifedash.
    assert "window.lifedash.TEXT_ATTACHMENT_EXT" in _NOTES_JS
    assert "TEXT_ATTACHMENT_EXT" in _FILEVIEW_JS
    # A sample from each end of the allowlist -- proof it is the real list,
    # not a stub.
    for ext in ("json", "py", "yaml", "bat"):
        assert re.search(r"\b" + ext + r":\s*1", _FILEVIEW_JS), f"{ext} missing from the allowlist"
    # Non-text extensions must NOT be offered the menu -- html/svg can't even
    # be uploaded (BLOCKED_UPLOAD_EXTENSIONS), so listing them would be an
    # allowlist entry with nothing that could ever match it.
    assert not re.search(r"\bhtml:\s*1", _FILEVIEW_JS)
    assert not re.search(r"\bsvg:\s*1", _FILEVIEW_JS)


def test_the_menu_offers_exactly_preview_and_download():
    """Phase 92: Edit is no longer a context-menu item -- editing lives INSIDE
    the preview overlay itself (an Edit affordance in its own header, see
    fileview.js). The menu right-clicking a chip opens shrinks to the two
    things that are still separate actions."""
    start = _NOTES_JS.index("function openAttachMenu(ed, chip, x, y) {")
    end = _NOTES_JS.index("function wireAttachmentMenu(ed)")
    region = _uncommented(_NOTES_JS[start:end])
    assert 'item("Preview"' in region
    assert 'item("Edit"' not in region
    assert 'item("Download"' in region


def test_no_window_prompt_or_native_dialogs_in_the_new_code():
    start = _NOTES_JS.index("function placeAttachPopover(")
    end = _NOTES_JS.index("\n  // ------------------------------------------------------------ inline tags")
    region = _uncommented(_NOTES_JS[start:end])
    for banned in ("window.prompt", "window.confirm", "window.alert", " confirm(", " alert("):
        assert banned not in region


def test_the_client_never_innerhtmls_the_raw_fetched_file_text():
    """The edit path is the one place raw, unrendered bytes reach the
    client -- textarea.value only, never innerHTML. (The preview path DOES
    use innerHTML, on purpose: that fragment came back already rendered and
    escaped by the server, the same contract /ui/notes/render makes with the
    editor -- see the route's own docstring.) Phase 92 moved this code from
    notes.js into the shared fileview.js."""
    start = _FILEVIEW_JS.index("fetch(opts.getRawUrl())")
    end = _FILEVIEW_JS.index(".catch(function () {", start)
    end = _FILEVIEW_JS.index("});", end) + len("});")
    region = _uncommented(_FILEVIEW_JS[start:end])
    assert "textarea.value = text;" in region
    assert "innerHTML" not in region


def test_the_viewer_and_popover_use_capture_phase_escape_listeners():
    """Both compete with the note modal's own document-level Escape listener,
    which is registered earlier (when the modal opens) -- a same-target
    bubble-phase listener added later would lose that race every time.
    Capture always runs first regardless of registration order."""
    assert 'document.addEventListener("keydown", onKey, true);' in _NOTES_JS
    assert _NOTES_JS.count('document.addEventListener("keydown", onKey, true);') >= 2


def test_modal_escape_guard_backs_off_for_both_new_overlays():
    # Phase 86 pulled the guard's condition out into its own
    # subOverlayOpen(panel) helper (shared by the ordinary full-open Escape
    # and split view's own full<->split conversion) -- see that function's
    # own comment for why it moved out of an inline `if`.
    guard = _NOTES_JS[_NOTES_JS.index("function subOverlayOpen(panel) {")
                       :_NOTES_JS.index("function attachFullChrome(")]
    assert '.querySelector(".attach-pop")' in guard
    assert '.querySelector(".file-viewer-backdrop")' in guard


# ---------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_attachments_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Feature 2: the popover, not the old bar; anchored, dismissible three
    # ways, and the real removal still works.
    assert report["popoverIsNotTheOldBar"] is True
    assert report["popoverNearChipNotPanelBottom"] is True
    assert report["popoverGoneAfterEscape"] is True
    assert report["modalStillOpenAfterPopoverEscape"] is True
    assert report["popoverGoneAfterOutsideClick"] is True
    assert report["chipGoneAfterRemove"] is True

    # Feature 1: the menu (Edit is gone from it, phase 92), the preview
    # overlay sitting above the modal, and Escape closing only the overlay.
    assert report["menuOffersPreviewDownload"] == ["Preview", "Download"]
    assert report["viewerAboveModal"] is True
    assert report["viewerShowsFileContent"] is True
    assert report["viewerShowsOriginalName"] is True
    assert report["viewerGoneAfterEscape"] is True
    assert report["modalStillOpenAfterViewerEscape"] is True

    # Edit + Save: the overlay's own Edit affordance, Escape backing out to
    # the rendered view instead of closing, and a real save round trip.
    assert report["textareaLoadedRealBytes"] is True
    assert report["escapeFromEditReturnsToView"] is True
    assert report["hrefChangedAfterSave"] is True
    assert report["newUrlServesEditedText"] is True
    assert report["oldUrlStillServesOriginal"] is True
    assert report["storedBodyHasNewHref"] is True

    # Feature 3: the zip button's own visibility wiring.
    assert report["zipButtonHiddenWithNoAttachment"] is True
    assert report["zipButtonVisibleWithAttachment"] is True
    assert report["zipRouteOk"] is True
    assert report["zipContentType"] == "application/zip"
