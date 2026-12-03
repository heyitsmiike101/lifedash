"""Phase 80: the batch of Files bugs the owner hit using the features phase77 and
phase73 shipped -- reported after actually clicking around, not found by the
route-level suite, because nothing in that suite touches a DOM.

Two shapes of fix live here:

- Three are markup/CSS/JS-only (checkboxes that never visibly checked, drag
  that a mousedown-adjacent bug could have broken, the Recent button's text
  sitting off-centre, the NAS picker and shortcut pins on separate rows, the
  filter box moving up next to the title) -- covered by source assertions
  here and, for real interaction, by tools/webkit/check_files_ui.mjs in a
  genuine browser (this file's `test_files_ui_end_to_end_in_a_real_browser`
  runs it, the same shape as tests/test_phase38_webkit_enter.py's checks).

- One is a real behavior change: `/ui/files/zip` no longer builds the whole
  archive as a temp file before sending a byte of it. `_ZipStream` and
  `_stream_zip_entries` in app/routers/ui.py make zipfile.ZipFile write to a
  stream it can't seek, which is what lets it stream straight into the
  response -- see that module's own docstrings for the mechanism. The tests
  below read the StreamingResponse's body incrementally (`client.stream`),
  not just `client.get(...).content`, specifically so a regression back to
  "build it all, then send it" would still pass a test that only checked the
  final bytes were correct.

The checkbox and drag root causes, found by driving the real page rather than
guessing from the source:

- Checkboxes: the select-mode capture-phase click listener in files.js called
  `e.preventDefault()` unconditionally, including when the click landed
  directly on the checkbox. Per the HTML spec a checkbox's OWN click toggles
  `checked` in a "pre-click activation" step that runs before ANY listener,
  including that one -- and if the click ends up defaultPrevented (which it
  always was here), that toggle is silently UNDONE once every listener has
  run, AFTER this file's own `setEntrySelected` had already set `checked`
  itself. Confirmed with a live WebKit page: dispatching the click with
  `preventDefault()` left `.checked` back at its pre-click value every time;
  without it (leaving `stopPropagation()` alone to keep the row's own
  hx-get/href from ever seeing the click), it stuck. The row's OWN class
  (`is-selected`) and the batch bar's count were never wrong -- only the
  glyph was, which is exactly why "the checkboxes don't check" was the whole
  bug report: the selection underneath genuinely worked.

- Dragging: extensive live testing (real WebKit, real mouse-driven gestures
  via Playwright -- mousedown, several intermediate moves past the browser's
  own drag-initiation threshold, mouseup, not a synthetic `new DragEvent(...)`
  dispatch) found single-row drag, batch drag (2 selected, dragged from a
  selected row), a drag started directly on the visible checkbox, and grid
  view all completing the move successfully on the UNMODIFIED v1.18 drag
  code -- before any fix in this file was applied. No mousedown/pointerdown
  listener exists anywhere in files.js that could suppress drag initiation
  (grepped for both), and moveTargetEl/isInternalDrag/the dragstart handler's
  element targets are unchanged from v1.16. This is recorded as a
  CONTRADICTION with the bug report rather than papered over with an
  unreproduced "fix": check_files_ui.mjs's drag legs exist to catch a real
  regression here going forward, using genuine mouse-driven Playwright
  drags for exactly that reason.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from app.models import KVSetting
from app.routers import ui as ui_router
from app.services import files as files_svc
from app.services import nas
from app.services import unzip as unzip_svc
from app.templating import templates
from tests.fake_nas import DIR, MemoryBackend

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_files_ui.mjs"

FILES_JS = Path("app/static/files.js").read_text()
FILES_PANE = Path("app/templates/partials/files_pane.html").read_text()
SECTION_FILES = Path("app/templates/section_files.html").read_text()
APP_CSS = Path("app/static/app.css").read_text()
NAS_MEMORY_SRC = Path("app/services/nas_memory.py").read_text()
MAIN_SRC = Path("app/main.py").read_text()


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
        "Docs/report.pdf": b"%PDF-1.4",
        "Photos": DIR,
        "Photos/2026": DIR,
        "Photos/2026/beach.jpg": b"jpegbytes",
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


# ============================================================ streaming zip


def test_zip_streams_two_files_and_unzips_correctly(client, fake_nas):
    """Reads the response BODY incrementally, not `.content` -- a regression
    back to building the whole archive before sending anything would still
    pass a test that only inspected the final bytes."""
    with client.stream(
        "GET", "/ui/files/zip",
        params=[("path", "Docs/report.pdf"), ("path", "Photos/2026/beach.jpg")],
    ) as r:
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/zip"
        # No Content-Length: the archive's exact size isn't known until the
        # last byte of it has been produced (see ui_files_zip's docstring).
        assert "content-length" not in {k.lower() for k in r.headers}
        chunks = list(r.iter_bytes())

    body = b"".join(chunks)
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.testzip() is None
        assert set(zf.namelist()) == {"Docs/report.pdf", "Photos/2026/beach.jpg"}
        assert zf.read("Docs/report.pdf") == b"%PDF-1.4"
        assert zf.read("Photos/2026/beach.jpg") == b"jpegbytes"


def test_stream_zip_entries_generator_yields_more_than_once(client, fake_nas):
    """The property `test_zip_streams_two_files...` can't pin down: an
    in-process ASGI test client can coalesce a real server's multiple `send`
    events into what looks like one chunk by the time a test reads it back,
    so THIS calls the generator directly and drives it with next() -- proof
    that _stream_zip_entries produces its output incrementally rather than
    building the whole archive before yielding anything, independent of
    whatever any HTTP layer does with that afterwards."""
    entries = [nas.stat("Docs/report.pdf"), nas.stat("Photos/2026/beach.jpg")]
    gen = ui_router._stream_zip_entries(entries)
    first = next(gen)
    assert isinstance(first, bytes) and first
    rest = list(gen)
    assert len(rest) >= 1, "only one yield total -- the whole archive was built before the first one"
    body = first + b"".join(rest)
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.testzip() is None
        assert set(zf.namelist()) == {"Docs/report.pdf", "Photos/2026/beach.jpg"}


def test_zip_still_refuses_a_folder_in_the_selection(client, fake_nas):
    r = client.get("/ui/files/zip", params=[("path", "Docs/report.pdf"), ("path", "Photos")])
    assert r.status_code == 422
    assert "folder" in r.text.lower()


def test_zip_writes_nothing_to_the_temp_dir(client, fake_nas):
    """The whole point of streaming: nothing ends up on this app's own disk,
    where the old temp-file build (and the 4GB cap protecting it) lived."""
    tmp_dir = unzip_svc.temp_dir()
    before = set(os.listdir(tmp_dir))

    r = client.get(
        "/ui/files/zip",
        params=[("path", "Docs/report.pdf"), ("path", "Photos/2026/beach.jpg")],
    )
    assert r.status_code == 200
    zipfile.ZipFile(io.BytesIO(r.content))  # still a valid archive

    after = set(os.listdir(tmp_dir))
    assert after == before, f"the zip route left something behind: {after - before}"


def test_max_zip_selection_bytes_is_a_formality_not_a_practical_cap(client, fake_nas):
    """The old cap (4GB) existed to protect a temp file on a small container
    disk. Streaming removed the temp file, so the cap became the same kind
    of formality MAX_NAS_UPLOAD_BYTES's sibling number always was -- big
    enough that a real selection never hits it."""
    assert ui_router.MAX_ZIP_SELECTION_BYTES == 1000 * 1024 * 1024 * 1024
    old_cap = 4 * 1024 * 1024 * 1024
    assert ui_router.MAX_ZIP_SELECTION_BYTES > old_cap * 100


def test_the_old_temp_file_build_is_gone_from_the_source():
    ui_src = Path("app/routers/ui.py").read_text()
    assert "tempfile.mkstemp" not in ui_src
    assert "_unlink_quietly" not in ui_src
    assert "class _ZipStream" in ui_src
    assert "_stream_zip_entries" in ui_src


# ================================================================ checkboxes


def test_the_select_mode_click_handler_spares_the_checkbox_from_preventdefault():
    """The actual bug: preventDefault() on a click whose target IS the
    checkbox cancels the checkbox's own default action, and a canceled
    checkbox click reverts `checked` back to what it was before the click --
    AFTER setEntrySelected() already set it. See this file's own module
    docstring for how that was confirmed live."""
    handler = re.search(
        r"root\.addEventListener\(\"click\", function \(e\) \{\s*"
        r"if \(!selectMode\) return;.*?\}, true\);",
        FILES_JS, re.DOTALL,
    )
    assert handler, "the select-mode capture-phase click listener has moved or is gone"
    body = handler.group(0)
    assert 'e.target.matches("[data-file-select]")' in body
    # preventDefault must be conditional now, not unconditional.
    assert re.search(r"if \(!onCheckbox\) e\.preventDefault\(\);", body)
    # stopPropagation still has to run for every click in select mode, or a
    # checkbox click would fall through to the row's own hx-get/href.
    assert "e.stopPropagation();" in body


def test_checkbox_relies_on_the_browser_not_a_forced_assignment_for_its_own_click():
    """setEntrySelected still sets `.checked` explicitly for the rows a
    shift-range or a context-menu Select touches programmatically (nothing
    clicked those checkboxes, so there's no native activation to fight) --
    this only pins down that the fix didn't remove that."""
    assert re.search(r"var box = entry\.querySelector\(\"\[data-file-select\]\"\);\s*"
                      r"if \(box\) box\.checked = on;", FILES_JS)


# ============================================================ context menu


def test_context_menu_has_a_select_item():
    assert re.search(r'addItem\(m,\s*"Select",\s*function\s*\(\)\s*\{', FILES_JS)
    # It has to be able to turn select mode on by itself -- right-click is
    # often the FIRST thing that starts a selection, not a follow-up to
    # pressing the Select button.
    select_block = re.search(
        r'addItem\(m,\s*"Select",.*?\}\);', FILES_JS, re.DOTALL,
    )
    assert select_block
    assert "setSelectMode(true)" in select_block.group(0)
    assert "setEntrySelected(entry, true)" in select_block.group(0)


# ================================================================== dragging


def test_no_mousedown_or_pointerdown_listener_exists_to_break_drag_initiation():
    """The one candidate that COULD suppress a real drag before it starts --
    ruled out by grep, and by the live testing this file's module docstring
    describes."""
    assert "mousedown" not in FILES_JS
    assert "pointerdown" not in FILES_JS


def test_drag_handlers_still_target_root_not_something_narrower():
    for kind in ("dragstart", "dragover", "dragleave", "dragend", "drop"):
        assert re.search(r'root\.addEventListener\("%s"' % kind, FILES_JS), kind


# ============================================================ Recent button


def test_recent_is_a_chip_not_a_generic_btn():
    """A plain .btn is a flex ITEM of .files-tools (which centers its
    children as boxes) but not a flex CONTAINER itself, and unlike a real
    <button> a plain <a> gets no free vertical centering of its OWN text --
    it top-aligns in the same fixed-height box instead. .files-sort-chip
    already centers its own content for this exact reason (`display: flex;
    align-items: center`); wearing that class is what actually fixes the
    sit, confirmed against the live computed layout (glyph top offset went
    from flush-with-the-box-top to matching its siblings' 8px inset)."""
    m = re.search(r'<a class="([^"]+)" data-files-recent', FILES_PANE)
    assert m, "the Recent link markup moved or lost its own class attribute"
    assert "files-sort-chip" in m.group(1).split()
    assert "btn" not in m.group(1).split()


# ==================================================== shares + shortcuts row


def test_shares_and_shortcuts_are_one_wrapping_row():
    assert ".files-toprow" in FILES_PANE
    row = re.search(
        r'<div class="files-toprow">(.*?)\n\{% endif %\}', FILES_PANE, re.DOTALL,
    )
    assert row, "files-toprow wrapper not found or not closed the expected way"
    inner = row.group(1)
    assert '<div class="files-shares"' in inner
    assert '<div class="files-shortcuts">' in inner
    # The row itself, and each group inside it, is a flex-wrap container --
    # that's what lets a whole group drop to a second line rather than
    # overflowing off the side of the screen.
    assert re.search(r"\.files-toprow\s*\{[^}]*display:\s*flex;[^}]*flex-wrap:\s*wrap;", APP_CSS)


# ========================================================== search relocated


def test_the_filter_lives_in_the_page_header_not_the_files_bar():
    assert "data-files-filter" in SECTION_FILES
    assert "data-files-count" in SECTION_FILES
    # And it's OUT of the swapped pane -- files_pane.html's own .files-bar,
    # which used to hold it, no longer does.
    bar = re.search(r'<div class="files-bar">(.*?)</div>\s*\n\n', FILES_PANE, re.DOTALL)
    assert bar, "files-bar block not found where expected"
    assert "data-files-filter" not in bar.group(1)


def test_filter_wiring_binds_at_document_level_not_root():
    """root (#files-root) never contains the filter box any more -- a
    listener still attached to root for it would simply never fire."""
    assert 'document.addEventListener("input", function (e) {\n    if (!e.target.matches("[data-files-filter]"))' in FILES_JS
    assert 'document.querySelector("[data-files-filter]")' in FILES_JS
    assert 'document.querySelector("[data-files-count]")' in FILES_JS


def test_the_afterswap_handler_reapplies_the_filter_instead_of_clearing_it():
    """The filter box survives a #files-pane swap now (it's outside the
    swapped element), so the OLD `filterTerm = ""` reset would leave text
    sitting in the box while the new pane quietly stopped honoring it."""
    handler = re.search(
        r'document\.body\.addEventListener\("htmx:afterSwap", function \(e\) \{\s*'
        r'if \(!e\.detail.*?filters?.*?\n.*?applyFilter\(\);\s*\n\s*\}\);',
        FILES_JS, re.DOTALL,
    )
    assert handler, "the files-pane afterSwap handler has moved or changed shape"
    body = handler.group(0)
    assert 'filterTerm = "";' not in body
    assert "applyFilter();" in body


# ============================================== other files-only pages still work


def test_notes_page_has_no_files_search_markup(client):
    """This block is files-page-only -- a leak into another section's
    page-header would be a much stranger bug than the one being fixed."""
    html = client.get("/notes").text
    assert "data-files-filter" not in html
    assert "files-toprow" not in html


# ==================================================== the fake-NAS test seam


def test_fake_nas_is_wired_only_behind_the_env_flag_and_logs_loudly():
    assert 'os.environ.get("LIFEDASH_FAKE_NAS") == "1"' in MAIN_SRC
    # The import has to be INSIDE that branch -- importing nas_memory at
    # module load time would mean the mere presence of the module (which,
    # being source code, always exists) could wire a fake NAS with nothing
    # gating it.
    branch = re.search(
        r'if os\.environ\.get\("LIFEDASH_FAKE_NAS"\) == "1":\n(.*?)\n\n',
        MAIN_SRC, re.DOTALL,
    )
    assert branch
    assert "from app.services.nas_memory import install_fake_nas" in branch.group(1)
    assert "log.warning(" in branch.group(1)


def test_nas_memory_module_is_not_imported_anywhere_at_module_level():
    """Every OTHER importer of app.services.nas_memory must reach it lazily,
    or a fake NAS could end up wired without LIFEDASH_FAKE_NAS ever being
    set."""
    for py in Path("app").rglob("*.py"):
        if py.name == "nas_memory.py":
            continue
        text = py.read_text()
        for line in text.splitlines():
            # Column 0, deliberately -- an INDENTED import (inside the `if
            # LIFEDASH_FAKE_NAS` branch, exactly where app/main.py's own
            # lazy import lives) is the whole point and must not trip this.
            if line.startswith(("import app.services.nas_memory",
                                 "from app.services.nas_memory",
                                 "from app.services import nas_memory")):
                pytest.fail(f"{py}: module-level import of nas_memory ({line.strip()!r})")


def test_install_fake_nas_goes_through_the_same_front_door_settings_does():
    """apply_config() must not clobber the injected backend -- it works
    because install_fake_nas saves a host through files_svc.save_host and
    hands nas.set_backend the SAME config files_svc.load_config would read
    back, so the next request's apply_config() sees a value-equal NasConfig
    and no-ops (nas.configure's whole reason for comparing by value)."""
    assert "files_svc.save_host(" in NAS_MEMORY_SRC
    assert "files_svc.load_config(session)" in NAS_MEMORY_SRC
    assert "nas.set_backend(backend, cfg)" in NAS_MEMORY_SRC


# ======================================================= real-browser check


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_webkit_missing = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
# A decorator on the one test that needs it, deliberately NOT a module-level
# `pytestmark` -- this file is mostly route-level and source assertions that
# have nothing to do with node or Playwright, and a module-wide skip would
# silently stop running every one of them on a machine without the webkit
# harness installed.


@pytest.fixture(scope="module")
def live_app_fake_nas(tmp_path_factory):
    """The app as a real HTTP server, LIFEDASH_FAKE_NAS=1, on a scratch DB --
    the one way anything in this repo can drive the Files page from a real
    browser without a real SMB share on the LAN. See
    app/services/nas_memory.py's own docstring for why this is the only
    caller of install_fake_nas."""
    port = _free_port()
    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit_files") / "check.db")
    env["LIFEDASH_FAKE_NAS"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/files", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@_webkit_missing
def test_files_ui_end_to_end_in_a_real_browser(live_app_fake_nas: str) -> None:
    """BACKLOG (found while fixing the Windows `files_row.html` strftime bug
    that used to take this whole fixture down before a single check ran --
    see app/templating.py's `file_date`): once the fixture actually comes up
    on Windows, legs 3-4 (mouseDrag in check_files_ui.mjs -- mousedown,
    several stepped moves past the promotion threshold, mouseup) never
    produce a native `dragstart` from files.js's `draggable="true"` rows on
    Windows WebKit, though the identical gesture works in the Linux/Docker
    image this suite normally runs in. Same root cause as the notes wall's
    reorder drag (tests/test_phase88_reorder.py) and out of scope for the
    same reason -- this check drives one continuous flow where legs 5-8
    assume legs 3-4 actually moved files into Inbox, so a failed drag desyncs
    every assertion after it rather than leaving the rest of the report
    usable. Skipped wholesale on win32 rather than reporting a cascade of
    unrelated-looking failures; re-enable once the Files page's DnD gets the
    same treatment item 4 of this slice deferred for the notes wall."""
    if sys.platform == "win32":
        pytest.skip(
            "native HTML5 drag does not fire from Playwright's synthetic "
            "mouse events on Windows WebKit -- see this test's docstring"
        )
    result = subprocess.run(
        ["node", str(_CHECK), live_app_fake_nas],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # 1. checkboxes
    assert report["twoCheckboxesVisiblyChecked"] is True
    assert report["batchBarSaysTwoSelected"] is True
    assert report["stillOnRootAfterCheckboxClicks"] is True

    # 2. right-click -> Select
    assert report["contextMenuHasSelectItem"] is True
    assert report["rightClickSelectEnteredSelectMode"] is True
    assert report["rightClickSelectSelectedTheClickedRow"] is True

    # 3. drag-and-drop, single row
    assert report["readmeAtRootBeforeDrag"] is True
    assert report["readmeGoneFromRootAfterDrag"] is True
    assert report["readmeNowInsideInbox"] is True

    # 4. drag-and-drop, batch (selection rides along)
    assert report["batchDragMovedBothSelectedPaths"] is True
    assert report["photosGoneFromRootAfterBatchDrag"] is True
    assert report["reportsGoneFromRootAfterBatchDrag"] is True

    # 5. zip link presence
    assert report["zipButtonVisibleForOneSelection"] is True

    # 6. sort chip click
    assert report["sortChipReordersRows"] is True
    assert report["sortChipMarksItselfActive"] is True

    # 7. Recent / Back
    assert report["recentOpened"] is True
    assert report["backReturnedToBrowse"] is True

    # 8. preview + edit (phase 92): Preview in the menu, no Edit item, the
    # overlay's own Edit affordance, and a save that lands IN PLACE.
    assert report["contextMenuHasPreviewNotEdit"] is True
    assert report["nasPreviewShowsContent"] is True
    assert report["nasSaveReturnedToView"] is True
    assert report["nasReopenShowsSavedContent"] is True

    # 9. slice 9D: grid view thumbnails
    assert report["gridImageRowHasImgThumb"] is True
    assert report["gridSecondImageRowHasImgThumb"] is True
    assert report["gridDoesNotThumbnailNonImages"] is True

    # 10. slice 9D: breadcrumb click
    assert report["breadcrumbShowsInboxAndPhotos"] is True
    assert report["breadcrumbClickNavigatedToInbox"] is True


def test_files_row_renders_a_single_digit_day_on_any_platform():
    """`entry.modified.strftime('%b %-d, %Y')` used to sit directly in this
    template. `%-d` is glibc's no-zero-pad extension -- Linux (Docker) accepts
    it, Windows raises `ValueError: Invalid format string`, which took every
    `/files` request down with a 500 on the one platform this app is actually
    developed on. The fix routes through `file_date` (app/templating.py),
    which goes through app.util.strftime instead of the native method.

    A single-digit day is the case that actually exercises `%-d` -- "Sep 12"
    renders identically whether or not the dash is honoured, so the entry
    below is dated the 5th on purpose, not the 12th `nas_memory.py` defaults
    to elsewhere in this suite.
    """
    entry = nas.NasEntry(
        name="report.pdf", rel_path="report.pdf", is_dir=False, size=1234,
        modified=datetime(2026, 9, 5, 12, 0, 0),
    )
    html = templates.get_template("partials/files_row.html").render(
        entry=entry, host_q="",
    )
    assert "Sep 5, 2026" in html


def test_files_recent_row_renders_a_single_digit_day_on_any_platform():
    """Same bug, same fix, the other template that had its own inline
    `.strftime('%b %-d, %Y')` call (files_recent.html)."""
    entry = nas.NasEntry(
        name="report.pdf", rel_path="Docs/report.pdf", is_dir=False, size=1234,
        modified=datetime(2026, 9, 5, 12, 0, 0),
    )
    html = templates.get_template("partials/files_recent.html").render(
        configured=True, path="", host=None, error=None, truncated=False,
        examined=1, crumbs=[{"label": "Home"}],
        rows=[{"entry": entry, "parent": "Docs", "parent_label": "Docs"}],
    )
    assert "Sep 5, 2026" in html
