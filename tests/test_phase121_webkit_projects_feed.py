"""Real-WebKit checks for slice 5C: the board drag, the gantt drag, the
Posts feed, and the calendar's own drag-to-reschedule.

Same reasoning as test_phase38_webkit_enter.py -- htmx swaps and server
routes are already covered on a TestClient, but only a real, OS-trusted
mouse (and, for the board, a real touch-enabled context) driving SortableJS
and Frappe Gantt's own drag machinery can catch a rewiring regression like
v1.32's pulse-swap bug, or prove the calendar's new keep_duration shift
actually reaches the server from a real drop rather than only from a
hand-built POST. Each check seeds its own project/items over the /ui/* and
/api/v1/* routes (never assuming ids), so this fixture only needs a live
server on a scratch DB -- no seeded project or post here.

Setup: cd tools/webkit && npm install && npx playwright install webkit
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_BOARD = _ROOT / "tools" / "webkit" / "check_board_drag.mjs"
_GANTT = _ROOT / "tools" / "webkit" / "check_gantt_drag.mjs"
_FEED = _ROOT / "tools" / "webkit" / "check_feed.mjs"
_CALENDAR = _ROOT / "tools" / "webkit" / "check_calendar_drag.mjs"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    """The app as a real HTTP server on a scratch DB -- no fake NAS (each
    check here talks to Projects/Posts, never Files), and no pre-seeded
    project or post: every check mints its own over the API so none of them
    can assume an id another check happened to create first."""
    port = _free_port()
    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:      # conn refused, timeout, URLError -- all of it
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _run(check: Path, base: str, timeout: int = 240) -> dict:
    result = subprocess.run(
        ["node", str(check), base],
        capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_board_drag_moves_cards_and_survives_a_pulse_swap(live_app: str) -> None:
    report = _run(_BOARD, live_app)

    # Desktop: a real mouse drag lands the card in Doing, both in the DOM
    # and in the server's own re-rendered fragment.
    assert report["desktop"]["domInDoing"] is True
    assert report["desktop"]["serverInDoing"] is True
    # done_at is unset while merely in Doing, then stamped the instant the
    # SAME card lands in Done.
    assert report["desktop"]["doneAtAfterDoing"] is None
    assert report["desktop"]["domInDone"] is True
    assert report["desktop"]["serverInDone"] is True
    assert report["desktop"]["doneAtAfterDone"] is not None

    # Phone-sized viewport: the same drag, proving the layout (column
    # widths, card sizing) and the move-item wiring hold up there too.
    assert report["phone"]["domInDoing"] is True
    assert report["phone"]["serverInDoing"] is True
    assert report["phone"]["domInDone"] is True
    assert report["phone"]["serverInDone"] is True
    assert report["phone"]["doneAtAfterDone"] is not None

    # A WIP limit of 1 on Doing, already holding one resident card: a second
    # card dragged in marks the column over its limit.
    assert report["wip"]["overWipClassPresent"] is True

    # The v1.32 bug: a pulse-triggered swap of #projects-body must not leave
    # the fresh board's cards undraggable.
    assert report["afterPulseSwap"]["domInDoing"] is True
    assert report["afterPulseSwap"]["serverInDoing"] is True


def test_the_gantt_bar_drags_resizes_and_keeps_its_mode_and_theme(live_app: str) -> None:
    report = _run(_GANTT, live_app)

    # Dragging the whole bar right posts to /dates and moves both ends,
    # preserving the original 4-day span.
    assert report["dragPosted"] is True
    assert report["afterBodyDrag"]["startMoved"] is True
    assert report["afterBodyDrag"]["durationPreserved"] is True

    # Resizing the right handle only moves the due date.
    assert report["afterRightHandleResize"]["dueChanged"] is True
    assert report["afterRightHandleResize"]["startUnchanged"] is True

    # Week/Month mode persists (a cookie) across a reload.
    assert report["modeAfterClick"] == "Week"
    assert report["modeAfterReload"] == "Week"

    # Dark theme actually reaches the chart's own SVG grid, not just the
    # page chrome around it.
    assert report["gridBackgroundIsNotWhite"] is True


def test_the_feed_composer_reactions_replies_and_thread_all_work(live_app: str) -> None:
    report = _run(_FEED, live_app)

    assert report["composer"]["cardAppeared"] is True
    assert report["composer"]["authorIsOwner"] is True
    assert report["composer"]["bodyPresent"] is True
    assert report["composer"]["mentionChipPresent"] is True
    # Slice 6D: the composer is the same WYSIWYG a note is now -- Ctrl+B and a
    # "[] " checklist line typed straight into the contenteditable prove the
    # SAME editor (makeEditor/AUTOFORMAT in notes.js) is underneath a post,
    # not a lookalike that merely accepts markdown as a textarea always did.
    assert report["composer"]["boldPresent"] is True
    assert report["composer"]["checklistPresent"] is True

    # Slice 9E: typing "@sco" opens the autocomplete popover with the seeded
    # "scout" actor as a match, and Enter picks it -- inserting "@scout " as
    # plain text that decorateMentions immediately turns into the same live
    # pill a hand-typed, already-closed mention gets (see notes.js's acPick).
    assert report["mentionAutocomplete"]["popoverOpened"] is True
    assert report["mentionAutocomplete"]["firstMatchIsScout"] is True
    assert report["mentionAutocomplete"]["popoverClosedAfterPick"] is True
    assert report["mentionAutocomplete"]["pillInsertedAfterPick"] is True

    assert report["reactOn"]["countText"] == "1"
    assert report["reactOn"]["isActive"] is True
    assert report["reactOff"]["countText"] == "0"
    assert report["reactOff"]["isActive"] is False

    assert report["reply"]["nestedInsideCard"] is True
    assert "1" in report["reply"]["replyCountLabel"]

    # Slice 16C: "when replying to something in a post, when you post it, it
    # loses all its formatting." Bold, a bullet list and a link, typed into
    # the reply box exactly the way the composer's own already-proven case
    # above types them, must round-trip the same way -- the hidden field
    # actually carries markdown, the stored body has it, and the rendered
    # card shows real <strong>/<li>/<a>, not literal asterisks and dashes.
    assert report["formattedReply"]["hiddenFieldWasMarkdown"] is True
    assert report["formattedReply"]["storedBody"] is not None
    assert "**Bold**" in report["formattedReply"]["storedBody"]
    assert "- item one" in report["formattedReply"]["storedBody"]
    assert "https://example.com" in report["formattedReply"]["storedBody"]
    assert report["formattedReply"]["renderedBoldPresent"] is True
    assert report["formattedReply"]["renderedListPresent"] is True
    assert report["formattedReply"]["renderedLinkPresent"] is True

    # The third small surface: edit-in-place on that same reply must neither
    # lose the formatting already there nor fail to add more of its own.
    assert report["editInPlace"]["hiddenKeptOriginalFormatting"] is True
    assert report["editInPlace"]["hiddenHasNewEdit"] is True
    assert report["editInPlace"]["storedKeptOriginalFormatting"] is True
    assert report["editInPlace"]["storedHasNewEdit"] is True

    assert report["thread"]["rendersRoot"] is True
    assert report["thread"]["rendersReply"] is True
    assert report["thread"]["backLinkPresent"] is True
    assert report["thread"]["backLinkWorks"] is True

    # Phone viewport: the composer and its submit button stay on screen with
    # a keyboard-sized viewport, and posting from there still works.
    assert report["phone"]["composerVisible"] is True
    assert report["phone"]["submitOnScreen"] is True
    assert report["phone"]["posted"] is True


def test_dragging_a_calendar_chip_reschedules_it_and_keeps_its_duration(live_app: str) -> None:
    report = _run(_CALENDAR, live_app)

    assert report["foundOnSourceDay"] is True
    assert report["foundTargetCell"] is True

    # The drop posts due_date (the day it landed on) plus keep_duration=1 --
    # the client never computes its own start_date shift; the server route
    # does that off the item's own prior dates (see ui_set_item_dates).
    assert "keep_duration=1" in report["dragPostBody"]
    assert "due_date=" in report["dragPostBody"]

    # Server state: due moved to the day the chip was dropped on, start
    # shifted by the same two days, the original 3-day span preserved.
    assert report["dueMovedToTarget"] is True
    assert report["startShiftedByTwoDays"] is True
    assert report["durationPreserved"] is True

    # DOM state agrees with the server: the chip actually moved cells.
    assert report["domChipNowOnTargetDay"] is True
    assert report["domChipGoneFromSourceDay"] is True
