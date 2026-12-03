"""Static pins for seven Notes fixes: serialized autosave, Duplicate flushes,
conflict-aware close, no-edit close doesn't save, tile task view filters,
touch-visible tile actions, no Duplicate/template on project items."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "app/static/notes.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
MODAL = (ROOT / "app/templates/partials/note_editor_modal.html").read_text(encoding="utf-8")


def test_autosave_chains_behind_in_flight_write():
    assert "var saveBusy = false;" in JS
    assert "queuedSave = Promise.resolve(inFlight).then(runQueuedSave, runQueuedSave)" in JS
    assert "function writeNow()" in JS


def test_duplicate_waits_for_pending_save():
    i = JS.index("data-note-modal-duplicate]")
    block = JS[i:i + 900]
    assert "flush()" in block
    assert block.index("flush()") < block.index('"/duplicate"')


def test_close_paths_share_requestClose_with_conflict_confirm():
    assert 'window.confirm("Your unsaved changes will be lost. Close anyway?")' in JS
    assert "requestClose: requestClose" in JS
    assert JS.count("api.requestClose();") == 2
    i = JS.index("function requestClose()")
    body = JS[i:i + 600]
    assert "conflicted" in body and "if (timer) flush();" in body


def test_tile_task_toggle_sends_view_filters_and_skips_trash():
    i = JS.index("Ticking a to-do on a tile")
    block = JS[i:i + 2500]
    assert "addWallFilters(new URLSearchParams" in block
    assert 'input[name="archived"]' in block


def test_tile_actions_visible_without_hover():
    i = CSS.index("@media (hover: none)")
    block = CSS[i:i + 250]
    assert ".note-tile-actions { opacity: 1; }" in block
    assert "--note-id-opacity" in block


def test_duplicate_and_template_hidden_for_project_items():
    i = MODAL.index("data-note-modal-duplicate")
    guard = MODAL.rfind("{% if note.kind == 'note' %}", 0, i)
    end = MODAL.index("{% endif %}", MODAL.index("data-note-modal-template"))
    assert guard != -1 and guard < i < MODAL.index("data-note-modal-template") < end
