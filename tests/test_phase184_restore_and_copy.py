"""Phase 184: two findings from AUDIT_FINDINGS_e.md's flows-only pass.

1. [P2] Notes -> Revisions -> Restore was reported as showing the PRE-restore
   body for ~1-1.5s after the redirect before "self-correcting". Chasing it
   down in a real browser (see tools/webkit/check_restore.mjs's own long
   comment) found the STORED data was never wrong -- restore's own route
   (ui.py::ui_note_history_restore) commits the restored body through a
   plain update_note() write before it even answers, so the database is
   correct the instant the fetch resolves. What was actually stale is a
   DOCUMENT: the redirect target is loaded by a real top-level navigation
   (`window.location.href = redirect`), and until that navigation's own
   response lands, the OLD document -- the one the history overlay was
   opened on top of -- is still fully live in the tab, complete with its
   never-reset data-note-editor-ready="1" and (before this slice) an
   editable body still showing the pre-restore content. A check (or a
   person) reading that element during the gap is reading a document that
   is about to be thrown away, not the reopened editor at all; the "self-
   correction" was just the pending navigation finally completing.

   The one genuine risk in that gap -- a person escaping out of the history
   overlay and typing into the doomed old editor before the navigation
   lands -- is closed in notes.js: the restore click handler now freezes
   that note's own editor body (contenteditable=false, blurred) the instant
   Restore is clicked, so nothing typed during the gap goes anywhere, and
   the reopened editor the redirect lands on is a brand-new document that
   was never touched by any of this.

2. [P3] The note Delete popover's copy ("It stays in the archive for a
   while, then goes for good.") blurred the same archived/shelved
   distinction CLAUDE.md calls out by name -- a note that's deleted goes to
   TRASH (Note.archived), never the user-facing Archive (Note.shelved,
   `?shelf=1`, never expires). The wall and the tiles already say "Trash";
   the popover now does too, and names the real purge window
   (ARCHIVE_RETENTION_DAYS in services/notes.py, currently 30 days) instead
   of the vague "for a while".
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.notes import ARCHIVE_RETENTION_DAYS
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_restore.mjs"
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


# ------------------------------------------------------------- P3: the copy


def test_delete_popover_says_trash_not_archive():
    """The note Delete confirmation's own text -- 'Delete this note?' is the
    unique anchor for it, since confirmRemoval's ATTACHMENT-removal popover
    (a different feature, its own retention story) sits right above it in
    the same file and is not what this finding is about."""
    marker = _NOTES_JS.index("Delete this ' + noun + '?")
    # Just the one popover's own <div class="attach-pop-note">...</div>, not
    # the whole file -- the surrounding popover markup is a few lines below
    # the name.
    window = _NOTES_JS[marker:marker + 400]
    assert "archive" not in window.lower()
    assert "Trash" in window


def test_delete_popover_names_the_real_purge_window():
    marker = _NOTES_JS.index("Delete this ' + noun + '?")
    window = _NOTES_JS[marker:marker + 400]
    assert f"{ARCHIVE_RETENTION_DAYS} days" in window
    # Sanity: the constant this asserts against is still the 30 days both
    # this popover and DEPLOY-facing docs assume -- if that ever changes,
    # this test (not a hand-typed "30") is what forces the copy to move
    # with it.
    assert ARCHIVE_RETENTION_DAYS == 30


# ------------------------------------------------------- P2: the real browser

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_restore_never_shows_the_discarded_revision_once_the_editor_reopens(
    live_app: str,  # noqa: F811
) -> None:
    """Drives check_restore.mjs, which artificially stalls the restore
    redirect's own GET (well past the audit's observed ~1-1.5s) and proves,
    under that widened gap: the old editor is frozen and untypable even
    after escaping the history overlay that would otherwise cover it, the
    reopened editor shows the restored body from the very first paint with
    no waiting required, and a character typed immediately after saves as
    exactly restored-body-plus-that-character with nothing from the
    discarded revision ever reaching storage."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr

    import json
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["historyOverlayGoneBeforeNavigation"] is True
    assert report["oldEditorFrozenDuringStall"] is True
    assert report["frozenBodyUnchangedByTypeAttempt"] is True
    assert report["restoredBodyCorrectFromFirstPaint"] is True
    assert report["storedBodyIsRestoredPlusTheNewCharacter"] is True
    # The remaining visual-flash P3 (see AUDIT_FINDINGS_round2_f.md) is fixed
    # in slice 18D and asserted in tests/test_phase185_polish_more_restore_
    # projects_queries.py, which reruns this same script -- kept out of this
    # module so phase184's own scope (the redirect race + the copy fix)
    # doesn't have to grow every time a later slice extends check_restore.mjs
    # further.
