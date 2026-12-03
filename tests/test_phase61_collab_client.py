"""The client half of live co-editing.

test_phase60_collab_server.py already covers handle_sync and merge3 -- the
server's whole job. This file covers the other half: the browser has to join
a session, keep a cursor and a body moving on a ~1.2s cadence instead of
waiting for a debounced save, apply what comes back without throwing away
whatever was typed during the round trip, and paint two different kinds of
presence (a cursor floating in the note, a badge on the wall tile) from data
the server was already computing for a different reason.

Two kinds of tests, same split as phase60: source assertions for the things a
plain read of collab.js/notes.js/notes_sync.js can prove (the wiring exists,
the seam in notes.js's autosave is exactly two lines, the apply path never
calls back into the editor's own dirty-tracking), and one real-WebKit check,
two-then-three browser contexts against one server, for the thing only an
actual DOM and an actual round trip can prove: that two people typing in the
same note converge, and a third person just watching the wall sees it too.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_collab.mjs"
_CHECK_SUBBULLET = _ROOT / "tools" / "webkit" / "check_subbullet_race.mjs"
_CHECK_CARET = _ROOT / "tools" / "webkit" / "check_collab_caret.mjs"

_COLLAB_JS = (_ROOT / "app" / "static" / "collab.js").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_SYNC_JS = (_ROOT / "app" / "static" / "notes_sync.js").read_text(encoding="utf-8")
_SECTION_NOTES = (_ROOT / "app" / "templates" / "section_notes.html").read_text(encoding="utf-8")
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


def _uncommented(js: str) -> str:
    """The code, without the prose about it. Copied from test_phase49_paste.py
    rather than imported -- a helper this small earns its keep twice over
    more cheaply than a shared-test-utils module would."""
    out, i, n = [], 0, len(js)
    while i < n:
        two = js[i:i + 2]
        if two == "//":
            i = js.find("\n", i)
            if i == -1:
                break
        elif two == "/*":
            end = js.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(js[i])
            i += 1
    return "".join(out)


_COLLAB = _uncommented(_COLLAB_JS)


# --------------------------------------------------------------- collab.js


def test_identity_lives_in_local_storage():
    assert "localStorage.getItem(\"lifedash_device_id\")" in _COLLAB
    assert "localStorage.setItem(\"lifedash_device_id\"" in _COLLAB


def test_the_closing_sync_survives_the_tab_it_was_sent_from():
    """keepalive is what makes a fetch started as the page is going away
    actually finish sending -- without it the browser is free to cancel it
    the instant navigation begins."""
    start = _COLLAB.index("function leaveSession")
    body = _COLLAB[start:start + 1500]
    assert "buildPayload(true)" in body   # true: this IS the closing sync
    assert "keepalive: true" in body


def test_applying_canonical_never_marks_the_editor_dirty():
    """The whole point of applying a remote body separately from a local
    edit: ed.changed() is notes.js's own dirty-tracking hook (see
    makeEditor), and calling it here would tell notes.js's autosave a pull
    from the server was actually something typed, which is exactly the kind
    of feedback loop that turns a merge into an infinite one."""
    start = _COLLAB.index("function applyRemoteBody")
    end = _COLLAB.index("function buildPayload", start)
    body = _COLLAB[start:end]
    assert "changed(" not in body


def test_a_patched_body_gets_htmx_processed():
    """The rendered HTML can carry link-preview cards with hx-get on them --
    same reason notes.js's own applyPendingWall calls this for the wall."""
    start = _COLLAB.index("function applyRemoteBody")
    body = _COLLAB[start:start + 2200]
    assert "htmx.process" in body


def test_a_hidden_tab_sends_nothing():
    """Same rule as notes_sync.js's own poller, same reason: a phone in a
    pocket should not spend battery holding a 20s request open for a cursor
    nobody can see."""
    assert "document.hidden" in _COLLAB


def test_the_overlay_never_enters_the_editable_body():
    """Cursor markers are appended to the PANEL, not bodyEl -- anything
    inside the contenteditable is something notes_serialize.js has to
    recognise, and a floating name label is not a block type any of the
    three files that own that vocabulary know about."""
    assert "panel.appendChild(cursorsEl)" in _COLLAB
    assert "bodyEl.appendChild" not in _COLLAB


# --------------------------------------------------- the pull/push channels
#
# TICK_MS and the single shared setInterval are gone -- see collab.py's
# handle_sync for the server half of why: a `wait: true` pull now PARKS at
# the server instead of a client-side timer deciding when to ask again. What
# replaces the old one-poller design is two independent channels, and the
# tests below are about the seams between them: the long-poll flag itself,
# the one-in-flight guards, the version-ordering guard that protects a pull
# from clobbering a push that landed while it was parked, and the caret
# channel that makes a remote cursor glide instead of jump.


def test_the_pull_asks_the_server_to_wait():
    start = _COLLAB.index("function pull()")
    end = _COLLAB.index("function onVisibilityChange", start)
    body = _COLLAB[start:end]
    assert "wait: !degraded" in body


def test_the_push_never_waits():
    """A pusher's own answer IS the news -- see collab.py's handle_sync
    docstring on why a body-bearing sync never parks. buildPayload() serves
    both the push channel and the closing flush, so `wait: false` there
    covers each of collab.js's OTHER outgoing syncs at once."""
    start = _COLLAB.index("function buildPayload")
    end = _COLLAB.index("function doPush", start)
    body = _COLLAB[start:end]
    assert "wait: false" in body


def test_only_one_pull_is_ever_in_flight():
    start = _COLLAB.index("function pull()")
    end = _COLLAB.index("function onVisibilityChange", start)
    body = _COLLAB[start:end]
    assert "sess.pullInFlight" in body
    assert "if (sess.left || sess.pullInFlight || document.hidden) return;" in body


def test_only_one_push_is_ever_in_flight():
    start = _COLLAB.index("function doPush()")
    end = _COLLAB.index("function onDirty", start)
    body = _COLLAB[start:end]
    assert "if (sess.pushInFlight) { sess.pushQueued = true; return; }" in body


def test_a_stale_pull_response_is_discarded_by_version_not_by_arrival_order():
    """The ordering hazard the two-channel design buys: a pull parked for up
    to WAIT_TIMEOUT_S can land after a push that happened while it waited.
    version, not a timestamp, is what decides which answer is newer -- see
    the long comment in pull() this test is reading past."""
    start = _COLLAB.index("function pull()")
    end = _COLLAB.index("function onVisibilityChange", start)
    body = _COLLAB[start:end]
    assert "if (data.version < sess.version)" in body
    assert "nextDelay = 0;" in body
    # Timestamps are explicitly rejected as the mechanism, in the comment
    # that explains the actual rule -- proves this was a deliberate choice,
    # not an accident of what happened to be lying around. Checked against
    # the COMMENTED source (_COLLAB_JS), not _COLLAB, which strips prose.
    start_raw = _COLLAB_JS.index("function pull()")
    end_raw = _COLLAB_JS.index("function onVisibilityChange", start_raw)
    assert "not a timestamp" in _COLLAB_JS[start_raw:end_raw]


def test_a_caret_move_gets_its_own_push_scoped_to_this_panel():
    start = _COLLAB.index("function onSelectionChange")
    end = _COLLAB.index("document.addEventListener(\"selectionchange\"", start)
    body = _COLLAB[start:end]
    assert "bodyEl.contains(sel.getRangeAt(0).startContainer)" in body
    assert "CARET_DEBOUNCE_MS" in body


def test_the_push_debounce_is_120ms():
    assert "var DEBOUNCE_MS = 120;" in _COLLAB


def test_a_hidden_tab_re_arms_the_pull_when_it_comes_back():
    start = _COLLAB.index("function onVisibilityChange")
    body = _COLLAB[start:start + 300]
    assert "document.hidden" in body
    assert "armPull(0)" in body


def test_the_watchdog_only_re_arms_a_truly_idle_pull():
    start = _COLLAB.index("sess.watchdog = setInterval")
    body = _COLLAB[start:start + 400]
    assert "WATCHDOG_MS" in body
    assert "!sess.pullInFlight && !sess.pullTimer" in body


# -------------------------------------------------------------- notes.js


def test_flush_delegates_to_collab_once_joined():
    start = _NOTES_JS.index("function flush()")
    body = _NOTES_JS[start:start + 800]
    assert 'panel.dataset.collab === "1"' in body
    assert "lifedash:collab-dirty" in body


def test_the_old_poller_stands_down_once_collab_owns_the_note():
    start = _NOTES_JS.index("function onRemoteChange()")
    body = _NOTES_JS[start:start + 400]
    assert 'panel.dataset.collab === "1"' in body


def test_the_conflict_bar_answers_to_collab_too():
    """lost_base is collab's own version of the same question the stale-save
    409 already asks -- one bar, reused, not a second one."""
    assert 'addEventListener("lifedash:collab-conflict", showConflict)' in _NOTES_JS


# ---------------------------------------------------------- notes_sync.js


def test_the_wall_paints_who_is_editing():
    assert "data.editing" in _SYNC_JS
    assert "note-live" in _SYNC_JS


def test_a_wall_swap_does_not_erase_the_badges():
    """Every write re-renders #notes-wall from scratch, server-side, with no
    idea who is looking at what -- repainting on htmx:afterSettle is what
    keeps a refresh from being the thing that makes a badge vanish until the
    next poll happens to notice it is still true."""
    start = _SYNC_JS.index('addEventListener("htmx:afterSettle"', _SYNC_JS.index("function poll()"))
    body = _SYNC_JS[start:start + 300]
    assert "paintEditing(lastEditing)" in body


# ------------------------------------------------------------- wiring


def test_the_notes_page_loads_collab_versioned():
    assert '/static/collab.js?v={{ static_version }}' in _SECTION_NOTES


def test_collab_loads_after_notes_js():
    order = [
        _SECTION_NOTES.index(name)
        for name in ("notes.js", "notes_sync.js", "collab.js")
    ]
    assert order == sorted(order)


def test_the_css_has_its_own_classes():
    for cls in (".collab-cursors", ".collab-cursor-bar", ".collab-cursor-name",
                ".collab-others", ".note-live"):
        assert cls in _APP_CSS, cls


# ------------------------------------------------------------ in a browser


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_two_devices_editing_the_same_note(live_app: str) -> None:  # noqa: F811
    """Two real browser contexts, then a third, against one server -- the
    same shape check_sync.mjs already proved out, run at collab's own faster
    cadence instead of the wall poller's."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # No exception reached either page the whole time.
    assert report["pageErrors"] == []

    # Two paragraphs apart, both edits land everywhere -- on both live
    # editors and in the database underneath them.
    disjoint = report["disjoint"]
    assert disjoint["bodyHasBoth"] is True
    assert disjoint["bodyBHasBoth"] is True
    assert disjoint["storedHasBoth"] is True

    # The number the whole redesign is about: how long from B's last
    # keystroke to A's DOM showing it (check_collab.mjs polls for this every
    # 100ms, capped at 2.5s -- see its own comment on why). -1 means it never
    # converged inside that cap, which is a hang, not just a slow number.
    # 2000ms is a generous CI margin over the ~200-400ms this design targets;
    # notes.js's own untouched 800ms autosave debounce (schedule/flush,
    # outside collab.js's scope) already eats a third of that budget before
    # collab.js even sees the keystroke.
    latency_ms = disjoint["latencyMs"]
    assert latency_ms >= 0, "convergence did not happen within the 2.5s cap"
    assert latency_ms < 2000, f"measured {latency_ms}ms"
    print(f"disjoint convergence latency: {latency_ms}ms")

    # Each sees the OTHER's cursor, labelled with the other's name, and
    # neither sees a label for itself -- the server already excludes self,
    # and this is that promise proven end to end.
    assert report["cursors"] == {"aSeesB": True, "bSeesA": True, "aSeesSelf": False}

    # The one case merge3 does not try to reconcile -- the same line, typed
    # into by both at once. The only promise is that both sides land on the
    # SAME body in the end, not whose words those are.
    assert report["contest"]["converged"] is True, json.dumps(report["contest"])

    # An external write (an agent's PATCH) reaches both open editors.
    assert report["external"] == {"bodyA": True, "bodyB": True, "stored": True}

    # A closes. B's picture of A's cursor clears, and B's own session keeps
    # working -- closing one tab must not wedge the other's.
    assert report["afterClose"]["cursorCountOnB"] == 0
    assert report["afterClose"]["stillWorks"] is True

    # A third context that never opens the note still sees, from the wall
    # alone, that B has it open.
    assert report["wallBadge"]["hasB"] is True

    # The owner's actual complaint: how long the "being edited" badge lingers
    # after a close. A's own wall (behind the modal it just closed) has to
    # clear almost at once -- collab.js's leaveSession now asks
    # notes_sync.js's pulseNow() for fresh presence the moment its closing
    # sync resolves, rather than leaving that tab's own poller to notice on
    # its own next 10s tick. -1 means it never cleared inside the 3s cap.
    self_clear_ms = report["presenceClear"]["selfClearMs"]
    assert self_clear_ms >= 0, "A's own wall badge never cleared within the 3s cap"
    assert self_clear_ms < 2000, f"measured {self_clear_ms}ms"
    print(f"self-view presence clear latency: {self_clear_ms}ms")

    # C never opened the note, so its only source of truth is its own next
    # pulse tick -- up to notes_sync.js's own POLL_MS (10s). That gap is left
    # alone on purpose (see collab.js's own comment on leaveSession and this
    # module's docstring on why); reported honestly rather than asserted
    # tight, with the 8s CURSOR_TTL fallback as the only real ceiling.
    cross_device_clear_ms = report["presenceClear"]["crossDeviceClearMs"]
    assert cross_device_clear_ms >= 0, "C's wall badge never cleared within the 11s cap"
    print(f"cross-device presence clear latency: {cross_device_clear_ms}ms")

    # Round 9: "the editing line with the colours floats above the notes
    # sometimes." A remote cursor pointing at a paragraph scrolled out of
    # view used to compute a top/left with no floor or ceiling -- see
    # collab.js's paintCursors -- so it rendered outside the PANEL entirely
    # (over the backdrop, or the wall behind it) instead of clamped
    # somewhere honest inside the note that is scrolled to look empty
    # there. Verified stash-red: removing the clamp lines in paintCursors
    # reproduces exactly this (barBottom far past panelBottom) against this
    # same script.
    assert report["overlayBounds"]["withinPanelVertically"] is True, report["overlayBounds"]
    assert report["overlayBounds"]["withinPanelHorizontally"] is True, report["overlayBounds"]
    assert report["overlayBoundsUnderScroll"]["allWithinPanel"] is True, (
        report["overlayBoundsUnderScroll"]
    )
    # Closing the panel has to take the overlay with it -- leaveSession's own
    # cursorsEl.remove() on lifedash:modal-gone, not a bar an emptied panel
    # can no longer account for left loose in the document.
    assert report["overlayGoneAfterClose"] is True


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
@pytest.mark.parametrize("engine", ["webkit", "chromium"])
def test_a_subbullet_survives_the_joins_own_round_trip(live_app: str, engine: str) -> None:  # noqa: F811
    """The owner's report, verbatim: "Subbullets sometimes dont work. If you
    make a subbullet, it pops back up to the main bullet and remove the
    subbullet."

    Every note open fires collab.js's own join -- a pull whose base_version
    (0) never matches the server's, so it always gets the canonical body
    back and runs it through a render-and-patch (see the "join" comment at
    the bottom of collab.js). The ordinary, common gesture that used to race
    it: press Enter, press Tab to indent the new item BEFORE typing its
    text, then start typing. If the join's round trip landed in that gap, it
    used to evict the still-empty <li> the caret was in and drop the caret
    back into the PARENT item by character offset -- the subbullet vanished
    and the next keystroke landed in the wrong line, with no further edit of
    anyone's to blame it on.

    check_subbullet_race.mjs drives that exact gesture with a real 250ms
    gap between the Tab and the first keystroke -- comfortably inside the
    window a page load's own network jitter can produce, and exactly the
    window that reproduced the bug before the fix (see this test's own
    stash-verified red run in the task that added it). The root cause was
    notes_serialize.js's serializeList emitting a spurious blank line for an
    all-empty shape-B sibling sublist (fixed by filtering it the same way
    the shape-A nested[] path already did), plus a defense-in-depth guard in
    collab.js's applyRemoteBody that now skips the render-and-patch outright
    when the incoming body is byte-identical to what this device already
    believes is canonical.
    """
    result = subprocess.run(
        ["node", str(_CHECK_SUBBULLET), live_app, engine, "250"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["serializeFinal"] == "- outer\n  - inner", report
    assert report["storedFinal"] == "- outer\n  - inner", report
    assert "<ul>" in report["domFinal"] and "<li>inner</li>" in report["domFinal"], report


# ------------------------------------------- patchBody: markdown, not outerHTML


def test_patch_compares_blocks_by_markdown_not_outerhtml():
    start = _COLLAB.index("function patchBody")
    end = _COLLAB.index("function buildPayload", start)
    body = _COLLAB[start:end]
    assert "outerHTML" not in body
    assert "blockMarkdown" in body
    assert "TYPING_QUIET_MS" in _COLLAB and "sess.lastInputAt" in _COLLAB


def test_caret_walks_skip_editor_chrome():
    assert "isChrome(" in _COLLAB
    for fn in ("function textSpan", "function offsetWithinBlock", "function resolveCaretPosition"):
        s = _COLLAB.index(fn)
        assert "isChrome" in _COLLAB[s:s + 1500], fn


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
@pytest.mark.parametrize("engine", ["webkit", "chromium"])
def test_a_remote_edit_elsewhere_leaves_the_typing_block_and_caret_alone(live_app: str, engine: str) -> None:  # noqa: F811
    """Two browsers on one note: A types at the end of the last block (whose
    DOM carries an editor-only artefact that does not change its markdown)
    while B edits a different block -- first in place, then by adding a
    paragraph. A's caret block must stay the very same DOM node with the
    caret at the end of what A typed, and B's change must appear in A."""
    result = subprocess.run(
        ["node", str(_CHECK_CARET), live_app, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    r = json.loads(result.stdout)
    assert not r["pageErrors"], r
    assert r["case1Converged"], r
    c1 = r["case1Caret"]
    assert c1 and c1["block"] == 3 and c1["sameNode"], r
    assert c1["text"] == "delta123456" and c1["offset"] == len("delta123456"), r
    assert r["case2Converged"], r
    c2 = r["case2Caret"]
    assert c2 and c2["block"] == 4 and c2["sameNode"], r
    assert c2["text"] == "delta123456789" and c2["offset"] == len("delta123456789"), r
    assert r["case2Texts"][:3] == ["alpha REMOTE", "inserted", "bravo"], r
    assert "alpha REMOTE\n\ninserted\n\nbravo\n\ncharlie\n\ndelta123456789" == r["stored"], r
