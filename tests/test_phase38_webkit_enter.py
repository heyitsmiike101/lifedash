"""Real-WebKit checks for Enter inside a checklist.

Every other test of the editor runs on a DOM shim or greps the source, and the
browser checks during development run on Chromium. Neither can catch the bug
class that shipped twice in one day: WebKit -- the engine of every browser on
an iPhone -- decides what Enter does by consulting LAYOUT, so behavior that is
correct in Chrome simply is not there on a phone. A flex task <li> made iOS
split the text span instead of the item; an item still holding its checkbox
<input> never counts as empty, so a checklist could not be ended.

So this file presses real keys in real WebKit (Playwright's build) against a
real instance of the app on a scratch database. It skips anywhere that
harness is not installed -- the Docker test stage, CI, a fresh checkout -- and
runs on the dev Mac, which is where a WebKit regression would otherwise ride
along to the phone unseen. Setup:

    cd tools/webkit && npm install && npx playwright install webkit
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
_CHECK = _ROOT / "tools" / "webkit" / "check_enter.mjs"
_SLASH = _ROOT / "tools" / "webkit" / "check_slash.mjs"
_MOBILE = _ROOT / "tools" / "webkit" / "check_mobile.mjs"
# A real file to hand the upload check. Small, already in the repo, and an
# actual PNG -- the server decides image-vs-attachment from the bytes.
_IMAGE = _ROOT / "app" / "static" / "favicon-32.png"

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
    """The app as a real HTTP server on a scratch DB, seeded with one note."""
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

        seed = urllib.request.Request(
            base + "/api/v1/notes",
            data=json.dumps(
                {"title": "WebKit check", "body": "- [ ] first task\n- [ ] second task"}
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(seed, timeout=5)
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_enter_in_a_checklist_behaves_on_an_iphone_engine(live_app: str) -> None:
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Enter mid-checklist: a NEW to-do on its own row -- not a second column
    # glued into the first one, which is what WebKit's default made of it.
    assert report["split"] == "- [ ] first task\n- [ ] typed on webkit\n- [ ] second task"

    # Enter on an empty to-do: the list ends, and what is typed next is a
    # paragraph after it. WebKit's default could only ever append more rows.
    assert report["exit"].startswith(
        "- [ ] first task\n- [ ] typed on webkit\n- [ ] second task"
    )
    assert report["exit"].endswith("after the list")
    assert report["exit"].count("- [ ]") == 3

    # Phase 82: "Deleting a subbullet list item just pushes the second bullet
    # to be on the same line as the primary bullet and doesn't delete." The
    # old code ran exec("outdent") on an emptied sub-bullet, which on WebKit
    # did not remove the item when it had a following sibling -- it left a
    # stray, invalidly-nested <li> behind, sometimes with the markdown
    # coming out looking fine anyway (the leftover node is silently ignored
    # by serialize()). The li-count and li>li checks catch that even where
    # the markdown alone would not.
    assert report["subBulletDeleted"] == "- parent text\n  - child B"
    assert report["subBulletDeleteLiCount"] == 2
    assert report["subBulletDeleteNoDirectLiChild"] is True

    # The only child of a nested list: the whole sublist goes with it, and
    # the parent keeps its own text -- not the other half of the fossil,
    # where the PARENT's line went empty instead.
    assert report["subBulletOnlyChildCollapsed"] == "- parent text"
    assert report["subBulletOnlyChildLiCount"] == 1

    # The same gesture on a Tab-indented item -- execCommand's "sibling of
    # the <li>" nesting shape, not render()'s "child of the <li>" shape --
    # has to come out the same way.
    assert report["tabIndentedSubBulletDeleted"] == "- alpha\n- gamma"
    assert report["tabIndentedSubBulletLiCount"] == 2


def test_the_slash_menu_is_usable_on_an_iphone(live_app: str) -> None:
    """Run with iOS's key semantics, which the device profile does not give.

    On a phone every software-keyboard press arrives as key:"Unidentified",
    so the menu's Enter -- handled in keydown -- never fired: the dropdown
    appeared, Enter split the line underneath it, and the "/h1" stayed behind
    as literal text. Applying the menu belongs in beforeinput with the rest of
    the editing intents, and this is the check that says so.
    """
    result = subprocess.run(
        ["node", str(_SLASH), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["menuOpensOnNewLine"] is True
    assert report["newLine"] == "some data\n\n# My Header"

    # "/" at the start of a line you already wrote: the old test for opening
    # the menu was "this block is nothing but the query", which refused the
    # commonest case there is -- giving an existing line a heading.
    assert report["menuOpensBeforeText"] is True
    assert report["beforeText"] == "# already written line"

    # A "/" preceded by anything other than whitespace or the line's own
    # start is never a command -- a URL's own slashes and a fraction stay
    # literal text.
    assert report["urlOpensMenu"] is False
    assert report["fractionOpensMenu"] is False

    # Round 9: "slash commands don't work in the middle of a line of text."
    # "/" now opens the menu anywhere the preceding character is a space,
    # not only at a line's own start -- Notion-style, and still guarded
    # against "3/4" (see midWordGuardHolds below, and case 3's own guards
    # above for the start-of-line variant of the same rule).
    assert report["midLineOpensMenu"] is True
    # Anchored at the CARET (placeAttachPopover), not under the box -- the
    # menu's left edge has to land well to the right of the editable box's
    # own left edge, which is where a menu still pinned to its old position
    # would sit instead.
    pos = report["midLineMenuPosition"]
    assert pos is not None
    assert pos["menuLeft"] > pos["boxLeft"] + 30, pos
    # A BLOCK command (task) chosen mid-line converts the CURRENT block --
    # the same thing a toolbar click mid-line already does -- rather than
    # only touching text after the caret. The "/task" itself is consumed;
    # "Buy milk and" is what is left of the line.
    assert report["midLineChosen"] == "- [ ] Buy milk and"
    # "/" glued to a digit, mid-line, is still "3/4", never a command.
    assert report["midWordGuardHolds"] is False

    # Slice 9E: the @mention autocomplete popover has to survive the SAME
    # iOS quirk the "/" menu above does -- Enter reported as
    # keydown{key:"Unidentified"} means only the beforeinput branch can ever
    # apply a highlighted pick on a real phone.
    assert report["mentionMenuOpensOnPhone"] is True
    assert report["mentionPickedOnPhone"] == "seed\n\nhey @scout"
    assert report["mentionMenuClosedAfterPick"] is True


def test_a_note_behaves_at_phone_size(live_app: str) -> None:
    """The five things the owner reported about writing a note on his phone.

    All of them are about layout and gestures, which is exactly what a desktop
    browser cannot tell you the truth about -- the previous round of these
    (scroll chaining, two nested scrollers) looked perfect in Chrome while
    being unusable on the phone.
    """
    result = subprocess.run(
        ["node", str(_MOBILE), live_app, str(_IMAGE)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # One scroller, a frozen page behind it, a panel that fits the viewport.
    assert report["structure"]["scrollingBoxes"] == ["note-modal-scroll"]
    assert report["structure"]["pageFrozen"] is True
    assert report["structure"]["panelMatchesVisibleViewport"] is True

    # The chrome gets out of the way going down and comes back going up; the
    # formatting toolbar is there the whole time.
    assert report["atTop"]["head"] is True
    assert report["scrolledDown"]["head"] is False
    assert report["scrolledDown"]["title"] is False
    # A nudge back up leaves it away -- bringing it back on any upward
    # movement is what read as popping under a thumb.
    assert report["nudgedUp"]["head"] is False
    # Only reaching the top actually brings it back.
    assert report["scrolledBackUp"]["head"] is True
    for phase in ("atTop", "scrolledDown", "nudgedUp", "scrolledBackUp", "pastTheEnd"):
        assert report[phase]["toolbar"] is True, phase
        # Phase 102: "close should still be visible" while the header is
        # scrolled away -- the toolbar's own Close, pinned to the strip's
        # right end, has to be on screen AND actually hittable (not merely
        # present) at every one of these phases, not just while atTop.
        assert report[phase]["toolbarClose"] is True, phase
        # And the wall behind never moved, not even scrolling past the end.
        assert report[phase]["wallScrollY"] == 0, phase

    # Phase 102: "let's make formatting on the phone one line and left right
    # scrollable." One line -- flex-wrap gone, so the toolbar's own height
    # stays a single row's worth instead of the two-plus rows wrapping used
    # to give it. Scrollable -- the button strip's content genuinely runs
    # wider than what is on screen at 375px, and the toolbar's own Close
    # sits outside that scroller so scrolling the buttons can never carry
    # it away with them.
    scroll = report["toolbarScroll"]
    assert scroll["oneLine"] is True, scroll
    assert scroll["scrollWidth"] > scroll["clientWidth"], scroll
    assert scroll["closeOnScreen"] is True, scroll
    assert scroll["closeOutsideScroller"] is True, scroll

    # Clicking the toolbar's Close reaches the same single close path the
    # header's does: the modal actually goes away, and the edit that was
    # still inside the 800ms autosave debounce when it was clicked still
    # made it to the server (flush-before-leave), not dropped on the floor.
    assert report["toolbarClose"]["modalGone"] is True
    assert "typed via toolbar close" in report["toolbarClose"]["savedBody"]

    # Tags: their own full-width row, above the row you type in.
    assert report["tags"]["count"] == 3
    assert report["tags"]["aboveTheInput"] is True
    assert report["tags"]["fullWidth"] is True
    # Re-pinned in phase 81: since v1.18 the foot holds three controls
    # (Duplicate, the reminder chip, Delete) and the phone layout gives the
    # entry box a full row with the controls packed below it -- see the
    # media block by .note-modal-foot in app.css. The old pin ("input shares
    # its row with Delete") described a two-item row that no longer exists.
    assert report["tags"]["inputOwnsItsRow"] is True
    # Re-pinned again in phase 84: Save as template is a fourth control, and
    # long enough a label that it and Remind/Duplicate/Delete no longer fit
    # one 375px row together. Delete wraps onto its own row below the other
    # three instead (see check_mobile.mjs's own comment) -- still pinned to
    # the right by the same margin-left:auto phase 81 added, just with a full
    # row of space around it now rather than less.
    assert report["tags"]["controlsShareOneRow"] is True
    assert report["tags"]["deleteWrapsToItsOwnRow"] is True

    # Strikethrough: lit while it is on, dark the moment it is off.
    assert report["struck"] == {"lit": True, "md": "~~alpha~~ bravo charlie"}
    assert report["unstruck"] == {"lit": False, "md": "alpha bravo charlie"}

    # A photo lands where the caret was, with somewhere to carry on writing.
    assert report["photo"]["landedMidNote"] is True, report["photo"]["markdown"]
    assert report["photo"]["canTypeUnderIt"] is True

    # A long post says it is cut off and opens; a short one is left alone.
    clipped = {c["title"]: c for c in report["postsClipped"]}
    assert clipped["A long briefing"]["clipped"] is True
    assert clipped["A long briefing"]["button"] == "Show more"
    assert clipped["A short one"]["clipped"] is False
    assert clipped["A short one"]["button"] is None

    # Slice 9G: the composer's own toolbar -- no Close button (it has no
    # modal to exit), every real button reachable at 375px with no
    # horizontal page scroll, wrapped onto more than one row rather than
    # the truncated single scrolling line the bug report showed.
    ct = report["composerToolbar"]
    assert ct["buttonCount"] >= 14, ct   # B/I/S, H1-3, paragraph, lists, quote/code/link/img/attach
    assert ct["noCloseButton"] is True, ct
    assert ct["allWithinViewport"] is True, ct
    assert ct["pageDoesNotScrollSideways"] is True, ct
    assert ct["wrapsToMoreThanOneRow"] is True, ct

    opened = {c["title"]: c for c in report["postsOpened"]}
    assert opened["A long briefing"]["clipped"] is False
    assert opened["A long briefing"]["button"] == "Show less"
    assert opened["A long briefing"]["height"] > clipped["A long briefing"]["height"]
