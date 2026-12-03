"""Slice 12H: the desktop board drag, and why it only LOOKED broken.

After slice 12C made the board full-height, `check_board_drag.mjs` started
reporting `desktop.domInDoing: false` -- a card dragged Backlog -> Doing
never left Backlog. The app was not at fault. SortableJS 1.15.7 mutes
`dragover` handling GLOBALLY for 30ms after any sibling-relative insert
(`_silent = true; setTimeout(_unsilent, 30)` at the end of its own
`_onDragOver`; `Ot=!0,setTimeout(Wt,30)` in the vendored minified build,
guarded by `if (_silent) return;` as that function's first statement). The
window exists so its insert animation can settle, and no hand ever notices
it -- a real pointer emits `dragover`s tens of milliseconds apart.

Playwright's `page.mouse.move(x, y, { steps: N })` is not a hand: it
dispatches all N intermediate moves back-to-back in one tick, ~10ms for the
whole sweep. 12C's taller columns moved the drop midpoint from just under
the source card down to y~525, so the sweep now passes BELOW the source
column's last card on its way there; that first `dragover` reorders the
card inside its own column, arms the 30ms mute, and every remaining move --
the entire journey into the destination column, and the drop -- is
swallowed. Measured on the failing sweep: six `dragover` events reached the
Doing list between 8ms and 15ms after that reorder and not one produced an
`onMove`, while the same drag paced at 25ms/step, and the same fast sweep
on a card that was already LAST in its column (no reorder, so no mute),
both landed correctly.

So the fix was to the check, not the board -- `mouseDrag` now drives like a
person. The assertions below are deliberately in two halves:

* the source-text half runs everywhere, Docker included, and pins the
  PROPERTY that made the helper fragile (paced moves, a pause longer than
  the mute, no instantaneous multi-step sweeps) so nobody quietly reverts
  it back into a green-looking lie;
* the real-WebKit half runs the check itself and asserts every leg,
  including the placement and swimlane cases this slice added -- and skips
  wherever the harness isn't installed, which is exactly why the Docker
  image never caught any of this.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_board_drag.mjs"
# The Dockerfile's test stage copies tools/webkit/*.mjs in for exactly this
# (see its own comment there); `""` rather than an exception keeps a
# checkout that somehow lacks the file skipping instead of erroring at
# collection time, the same way every other webkit-adjacent module here
# degrades.
_CHECK_SRC = _CHECK.read_text(encoding="utf-8") if _CHECK.is_file() else ""

pytestmark_source = pytest.mark.skipif(
    not _CHECK_SRC, reason="tools/webkit/check_board_drag.mjs not in this tree",
)

_webkit_installed = (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()

pytestmark_webkit = pytest.mark.skipif(
    not _webkit_installed,
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


# ------------------------------------------------- the helper's own contract


@pytestmark_source
def test_the_drag_helper_pauses_between_every_pointer_move():
    """`pacedMove` is the only way this file moves a dragging pointer, and
    it waits between moves rather than emitting them in one tick."""
    body = re.search(
        r"async function pacedMove\(page, fromX, fromY, toX, toY, steps\) \{(.*?)\n\}",
        _CHECK_SRC, re.S,
    )
    assert body, "pacedMove is gone -- the drag is back to unpaced sweeps"
    assert "page.mouse.move(" in body.group(1)
    assert "waitForTimeout(STEP_MS)" in body.group(1)


@pytestmark_source
def test_the_pause_between_moves_outlasts_sortables_own_30ms_mute():
    """30ms is not a round number picked for comfort: it is the literal
    `setTimeout(_unsilent, 30)` in the vendored SortableJS, during which
    every `dragover` this check produces is discarded unread. A STEP_MS at
    or under it puts the whole gesture back inside the window."""
    m = re.search(r"const STEP_MS = (\d+);", _CHECK_SRC)
    assert m, "STEP_MS is gone"
    assert int(m.group(1)) > 30, "STEP_MS must clear SortableJS's 30ms _silent window"

    vendored = (_ROOT / "app" / "static" / "vendor" / "sortable.min.js").read_text(encoding="utf-8")
    # The mute itself, so this test fails loudly if a SortableJS upgrade ever
    # changes the number the pacing above is calibrated against.
    assert re.search(r"setTimeout\(\w+,30\)", vendored), (
        "SortableJS's 30ms _silent window has moved -- re-measure STEP_MS"
    )


@pytestmark_source
def test_no_drag_in_this_check_sweeps_with_playwrights_steps_option():
    """`{ steps: N }` for N > 1 is the exact spelling that produced the
    false regression: N moves dispatched back-to-back with no delay and no
    animation frames between them. A single-step move is fine -- it is one
    coordinate change, which is all the phone-autoscroll jitter wants."""
    offenders = [
        m.group(0) for m in re.finditer(r"\{ steps: (\d+) \}", _CHECK_SRC)
        if int(m.group(1)) > 1
    ]
    assert not offenders, offenders


@pytestmark_source
def test_the_helper_jitters_before_letting_go():
    """A parked pointer emits no `dragover` at all in this build of WebKit
    (the phone-autoscroll pass found the same thing), so "hold still, then
    release" -- what a hand does, and the only way to guarantee the final
    position was actually evaluated -- has to be spelled as a one-pixel
    jitter, not a `waitForTimeout`."""
    body = re.search(r"async function settleAt\(page, x, y\) \{(.*?)\n\}", _CHECK_SRC, re.S)
    assert body, "settleAt is gone -- the drop no longer holds before releasing"
    assert "x + (i % 2)" in body.group(1)
    assert "await page.mouse.up();" in _CHECK_SRC


# ------------------------------------------------------------- the real drag


@pytestmark_webkit
def test_a_paced_desktop_drag_lands_in_every_column_shape_the_board_has(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # The leg that regressed: Backlog -> Doing at 1400, on a full-height
    # column. `doneAtAfterDoing` being None is what proves the card is in
    # Doing rather than having overshot into Done.
    assert report["desktop"]["domInDoing"] is True
    assert report["desktop"]["serverInDoing"] is True
    assert report["desktop"]["doneAtAfterDoing"] is None
    # ...and `doneAtAfterDoing` only MEANS that if the check actually read
    # done_at: it reports null both for "not done" and for "no API key was
    # minted, so nothing was asked". The second drag, Doing -> Done, stamps
    # done_at, so a non-null value here is the proof that the null above was
    # an answer rather than a shrug.
    assert report["desktop"]["doneAtAfterDone"] is not None

    # 1280, a column that already holds cards. Both placements, checked in
    # the DOM and in the server's own re-rendered fragment -- a drag that
    # lands visually and then re-renders somewhere else is the failure this
    # ordering catches.
    place = report["placement"]
    assert place["intoEmpty"] is True
    assert place["afterAbove"] == place["expectedAbove"]
    assert place["serverAfterAbove"] == place["expectedAbove"]
    assert place["afterBelow"] == place["expectedBelow"]
    assert place["serverAfterBelow"] == place["expectedBelow"]

    # Swimlanes on: the card crosses columns INSIDE its own lane and stays
    # there, and the other lane is left alone (projects.js only posts the
    # lane's own field when a drag actually crossed lanes).
    lanes = report["swimlanes"]
    assert lanes["domInDoing"] is True
    assert lanes["serverInDoing"] is True
    assert lanes["otherLaneUndisturbed"] is True

    # A WIP-limited column still tints, and a board re-rendered by a pulse
    # swap is still draggable -- both are drags too, and both were reporting
    # false for the same reason the desktop leg was.
    assert report["wip"]["overWipClassPresent"] is True
    assert report["afterPulseSwap"]["domInDoing"] is True
    assert report["afterPulseSwap"]["serverInDoing"] is True

    # Phone stays green: slice 10H's autoscroll finding is not something a
    # desktop-shaped fix is allowed to cost.
    assert report["phone"]["domInDoing"] is True
    assert report["phoneAutoscroll"]["scrollAdvanced"] is True
    assert report["phoneAutoscroll"]["domInDoing"] is True
