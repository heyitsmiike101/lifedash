"""Two owner requests, filed separately but sharing one uploader underneath.

1. "Max upload file size should be 1000GB (AKA no max size)" -- raise
   MAX_ATTACHMENT_BYTES and say so in Settings, pulled from the same
   constants that actually enforce it.
2. "A cancel button on the upload status" (filed under both Notes and Files,
   because the two pages share one progress-row helper, static/uploads.js).

Part 1's real risk isn't the number, it's what reading a file to enforce it
used to cost: `await file.read()` on an unbounded body is a guaranteed OOM.
The attachment upload route now streams instead -- see
store_upload_stream() -- and that is exercised here with actual bytes, not
just asserted from a distance.
"""

from __future__ import annotations

import io
import os
import re
from pathlib import Path

from app.services import notes as notes_svc

_ROOT = Path(__file__).resolve().parent.parent
_NOTES_PY = (_ROOT / "app" / "services" / "notes.py").read_text(encoding="utf-8")
_UI_PY = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
_UPLOADS_JS = (_ROOT / "app" / "static" / "uploads.js").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_FILES_JS = (_ROOT / "app" / "static" / "files.js").read_text(encoding="utf-8")


def _upload(client, name, content, content_type="text/plain"):
    return client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(content), content_type)},
    )


# ============================================================== the cap


def test_max_attachment_bytes_is_1000gb():
    assert notes_svc.MAX_ATTACHMENT_BYTES == 1000 * 1024**3


def test_max_image_bytes_is_unchanged_at_12mb():
    """Not touched by this change -- inline photos are capped for page
    weight, not transfer, and that reasoning doesn't change with the
    attachment cap."""
    assert notes_svc.MAX_UPLOAD_BYTES == 12 * 1024 * 1024


def test_settings_page_states_both_limits_from_context(client):
    r = client.get("/settings")
    assert r.status_code == 200
    assert "1000GB" in r.text
    assert "12MB" in r.text


# ========================================================== streaming


def _region(source: str, start_marker: str, end_marker: str) -> str:
    start = source.index(start_marker)
    end = source.index(end_marker, start)
    return source[start:end]


_STREAM_REGION = _region(
    _NOTES_PY, "async def store_upload_stream(", "\n# Uploads get the same 30-day grace"
)


def test_store_upload_stream_reads_in_chunks_not_the_whole_body():
    assert "await upload.read(ATTACHMENT_CHUNK_BYTES)" in _STREAM_REGION
    # No whole-body read of the UPLOAD anywhere in the streaming path -- a
    # bare `upload.read()` with no size argument is exactly the OOM this
    # function exists to avoid. (The docstring quotes `file.read()` in prose
    # to explain what the OLD, buffered path does -- that's not a call.)
    assert not re.search(r"await upload\.read\(\)", _STREAM_REGION)
    assert "while True" in _STREAM_REGION


def test_store_upload_stream_enforces_the_cap_mid_loop():
    assert "written > cap" in _STREAM_REGION
    assert "UploadTooLarge" in _STREAM_REGION


def test_the_attachment_route_branch_does_not_buffer_the_whole_file():
    """The route reads content-type first and only calls the buffered,
    fully-read store_upload() for an IMAGE. Everything else goes through
    store_upload_stream()."""
    route = _region(_UI_PY, 'async def ui_upload_note_image(', "\n@router.post(\"/ui/notes/{note_id}/attach\")")
    assert "notes_svc.store_upload_stream(" in route
    assert "if notes_svc.is_image(content_type):" in route
    # The buffered read is scoped to the image branch, not the whole function.
    image_branch = _region(route, "if notes_svc.is_image(content_type):", "else:")
    assert "await file.read()" in image_branch


def test_an_oversize_attachment_is_refused_413_with_no_partial_file_left(client):
    media_before = set(os.listdir(notes_svc.media_dir()))
    original_cap = notes_svc.MAX_ATTACHMENT_BYTES
    notes_svc.MAX_ATTACHMENT_BYTES = 1024  # a few KB, well under the body below
    try:
        body = b"x" * (64 * 1024)
        r = _upload(client, "toobig.bin", body, "application/octet-stream")
    finally:
        notes_svc.MAX_ATTACHMENT_BYTES = original_cap
    assert r.status_code == 413

    media_after = set(os.listdir(notes_svc.media_dir()))
    # Nothing new on disk -- neither the final random name (upload was
    # refused) nor a leftover .tmp-* (cleaned up on the way out).
    assert media_after == media_before


def test_a_multi_mb_attachment_round_trips_byte_identical(client):
    body = os.urandom(3 * 1024 * 1024)
    r = _upload(client, "chunk-test.bin", body, "application/octet-stream")
    assert r.status_code == 200
    data = r.json()
    assert data["size"] == len(body)
    fetched = client.get(data["url"])
    assert fetched.status_code == 200
    assert fetched.content == body


def test_a_small_image_still_goes_through_the_buffered_path(client):
    """Unchanged behaviour -- proof the branch didn't break the common case."""
    body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 2000
    r = _upload(client, "shot.png", body, "image/png")
    assert r.status_code == 200
    data = r.json()
    assert data["is_image"] is True
    assert client.get(data["url"]).content == body


# ================================================================= cancel


def test_uploads_js_gives_every_row_a_cancel_button():
    assert '"upload-cancel"' in _UPLOADS_JS
    assert "row.appendChild(cancelBtn)" in _UPLOADS_JS


def test_uploads_js_aborts_the_real_xhr_on_cancel():
    assert "if (xhr) xhr.abort();" in _UPLOADS_JS


def test_uploads_js_onabort_resolves_cancelled_not_failed():
    onabort = _region(_UPLOADS_JS, "xhr.onabort = function () {", "};")
    assert "cancelled: true" in onabort
    # A cancel is not a failure -- the aborted branch must not call fail(),
    # which would linger the row and show a message nobody asked for.
    assert "handle.fail" not in onabort


def test_uploads_js_send_checks_the_queued_cancel_flag_before_opening_the_xhr():
    send_fn = _region(_UPLOADS_JS, "function send(", "return { start: start, send: send };")
    assert "handle._cancelled" in send_fn
    # The check happens before `new XMLHttpRequest()` is ever constructed.
    assert send_fn.index("_cancelled()") < send_fn.index("new XMLHttpRequest()")


def test_notes_js_upload_call_sites_skip_the_toast_on_cancel():
    upload_one = _region(_NOTES_JS, "function uploadOne(ed, file, relativePath, handle) {", "\n  // Kept as its own name")
    assert "err.cancelled" in upload_one

    tile_region = _region(
        _NOTES_JS,
        "return window.lifedashNotes.postUpload(item.file, item.path)",
        "}, Promise.resolve()).then(function () { return markdown.join",
    )
    assert "err.cancelled" in tile_region


def test_notes_js_post_upload_tags_the_rejection_as_cancelled():
    post_upload = _region(_NOTES_JS, "function postUpload(file, relativePath, handle) {", "\n  function nodeForUpload")
    assert "err.cancelled = !!result.cancelled;" in post_upload


def test_files_js_queue_treats_cancelled_as_silent_and_keeps_going():
    next_fn = _region(_FILES_JS, "function next() {", "// Two at a time.")
    assert "!result.cancelled" in next_fn
    # Still recurses regardless of the outcome -- a cancelled file doesn't
    # stop the queue.
    assert "return next();" in next_fn


def test_files_js_final_refresh_is_unconditional():
    """Promise.all(lanes) drives the post-queue refresh regardless of how any
    individual file resolved -- cancelled, failed, or done."""
    tail = _region(_FILES_JS, "Promise.all(lanes).then(function () {", "  }\n})();")
    assert "htmx.ajax" in tail
