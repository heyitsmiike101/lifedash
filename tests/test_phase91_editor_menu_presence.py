"""Two owner asks, unrelated except for living in the same three files.

1. Right-click in the editor should offer the toolbar's own formatting
   commands, not just the browser's native menu. Source assertions here prove
   the shape: the SAME CMD table the toolbar dispatches through (never a
   second copy of it), the two existing right-click claims inside the body
   left alone (the attachment chip's own Preview/Edit/Download menu, and the
   document-level table-cell/link-preview menus further down notes.js), and
   the selection captured before the menu opens and restored before a command
   runs against it -- the same shape openLinkCard already uses for its own
   Add button, see notes.js's own comment on why: focusing something outside
   the editable body is what collapses/clears it.

2. The wall's "being edited" badge lagging a few seconds after a note closes.
   The diagnosis (see collab.js's own comment on leaveSession, and
   notes_sync.js's own on pulseNow): presence is already gone server-side by
   the time the closing sync resolves -- what was stale was notes_sync.js's
   own poller, which had no reason to ask again until its next tick. The fix
   is an immediate pulse fetch on close, chained before the wall refetch so
   that refetch's own badge repaint (see notes_sync.js's "a wall swap does
   not erase the badges" test in test_phase61) uses presence that already
   reflects the close, not the stale map it would otherwise fall back on for
   up to POLL_MS.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_SYNC_JS = (_ROOT / "app" / "static" / "notes_sync.js").read_text(encoding="utf-8")
_COLLAB_JS = (_ROOT / "app" / "static" / "collab.js").read_text(encoding="utf-8")
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_SECTION_NOTES = (_ROOT / "app" / "templates" / "section_notes.html").read_text(encoding="utf-8")


def _uncommented(js: str) -> str:
    """The code, without the prose about it. Copied from test_phase61's own
    helper (itself copied from test_phase49) -- small enough to earn its keep
    again rather than import."""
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


# notes.js and notes_sync.js are used RAW below, not stripped -- same choice
# test_phase61 makes for both (it only ever strips collab.js). notes.js's own
# regex literals (slashInfo's `/^\/(\S*)$/`, the URL patterns, ...) are not
# string-literal-aware to this naive a stripper, and a "/" inside one of them
# reads as a comment opener that swallows everything after it.
_NOTES = _NOTES_JS
_SYNC = _SYNC_JS
_COLLAB = _uncommented(_COLLAB_JS)


# ------------------------------------------------------- right-click menu


def test_the_menu_dispatches_through_the_shared_cmd_table():
    """runFormatCommand -- not a second switch on the command key -- is what
    both the toolbar's click handler and the context menu's item click call.
    Proves there is exactly one place that decides what a command key does."""
    assert "function runFormatCommand(ed, kind)" in _NOTES
    run_start = _NOTES.index("function runFormatCommand(ed, kind)")
    run_body = _NOTES[run_start:run_start + 500]
    assert "var fn = CMD[kind];" in run_body

    toolbar_start = _NOTES.index('var tool = e.target.closest("[data-md]");')
    toolbar_body = _NOTES[toolbar_start:toolbar_start + 300]
    assert "runFormatCommand(ed, tool.dataset.md)" in toolbar_body

    menu_start = _NOTES.index("function openFormatMenu")
    menu_body = _NOTES[menu_start:_NOTES.index("function wireFormatContextMenu")]
    assert "runFormatCommand(ed, entry.key)" in menu_body


def test_the_menu_offers_the_asked_for_commands_in_the_asked_for_groups():
    start = _NOTES.index("var FORMAT_MENU_ITEMS")
    end = _NOTES.index("];", start)
    body = _NOTES[start:end]
    for key in (
        "bold", "italic", "strike", "code", "h1", "h2", "h3", "text",
        "bullet", "number", "task", "quote", "codeblock",
    ):
        assert '"%s"' % key in body, key
    # Two separators: inline/block-type, block-type/list-and-quote-and-code.
    assert body.count("null,") == 2


def test_attachment_chips_keep_their_own_menu():
    """wireAttachmentMenu (the Preview/Edit/Download menu) is registered on
    the same element, ed.el -- the new handler has to recognise and ignore a
    click that lands on a.note-attachment rather than fight it for the
    event, on EVERY chip, not just the text-editable subset the attachment
    menu itself narrows to."""
    start = _NOTES.index("function wireFormatContextMenu")
    end = _NOTES.index("\n  }\n", start)
    body = _NOTES[start:end]
    assert 'e.target.closest("a.note-attachment")' in body


def test_the_menu_defers_to_the_document_level_table_and_link_menus():
    """A table cell and a link-preview card already claim contextmenu lower
    in this file, on `document` -- both reachable from inside the editable
    body. The new handler is bound on ed.el, an ANCESTOR of the actual
    target, so it runs first in the bubble phase; it has to recognise both
    and back off (no preventDefault, no menu) rather than beat them to it."""
    start = _NOTES.index("function wireFormatContextMenu")
    end = _NOTES.index("\n  }\n", start)
    body = _NOTES[start:end]
    assert 'e.target.closest("td, th")' in body
    assert 'e.target.closest("[data-link-url]")' in body


def test_the_menu_is_desktop_only():
    start = _NOTES.index("function wireFormatContextMenu")
    end = _NOTES.index("\n  }\n", start)
    body = _NOTES[start:end]
    assert "if (onPhone()) return;" in body


def test_the_selection_is_captured_before_the_menu_opens():
    """Same shape as openLinkCard's own `saved` (see notes.js's comment on
    it): read out of window.getSelection() at contextmenu time, while the
    body still has focus and the browser has not yet had a reason to move
    it anywhere else."""
    start = _NOTES.index("function wireFormatContextMenu")
    end = _NOTES.index("\n  }\n", start)
    body = _NOTES[start:end]
    assert "sel.getRangeAt(0).cloneRange()" in body
    assert "openFormatMenu(ed, saved, e.clientX, e.clientY)" in body


def test_the_selection_is_restored_before_the_command_runs():
    """The click that chooses a menu item moves focus to the button, off the
    editable body -- exactly what openLinkCard's own Add button has to undo
    (sel.removeAllRanges/addRange) before its command runs. Same restore,
    checked in the item's own click handler, ahead of runFormatCommand."""
    start = _NOTES.index("function openFormatMenu")
    end = _NOTES.index("function wireFormatContextMenu")
    body = _NOTES[start:end]
    click_start = body.index("b.addEventListener(\"click\"")
    click_body = body[click_start:body.index("runFormatCommand(ed, entry.key)", click_start) + 40]
    assert "sel.removeAllRanges()" in click_body
    assert "sel.addRange(saved)" in click_body


def test_the_menu_is_wired_into_the_editor():
    assert "wireFormatContextMenu(ed);" in _NOTES


def test_the_menu_reuses_the_ctx_menu_component():
    start = _NOTES.index("function openFormatMenu")
    body = _NOTES[start:start + 1600]
    assert 'menu.className = "ctx-menu";' in body
    assert 'document.body.appendChild(menu);' in body


def test_the_menu_has_a_separator_style():
    assert ".ctx-sep" in _APP_CSS


# --------------------------------------------------- immediate pulse on close


def test_pulse_now_is_exposed_for_collab_to_call():
    assert "window.lifedashNotes.pulseNow = poll;" in _SYNC
    # poll() has to actually hand back a promise for anyone chaining on it --
    # a bare `fetch(...)` statement with no `return` would make pulseNow()
    # resolve before the request even lands.
    poll_start = _SYNC.index("function poll()")
    poll_body = _SYNC[poll_start:poll_start + 200]
    assert "return fetch(" in poll_body or "return Promise.resolve();" in poll_body


def test_leave_session_pulses_before_refreshing_the_wall():
    """Sequenced, not fired alongside each other: the wall refetch's own
    htmx:afterSettle repaints the editing badges from whatever
    notes_sync.js's lastEditing currently holds (see test_phase61's own "a
    wall swap does not erase the badges"), so the pulse has to land FIRST or
    that repaint uses the stale map for another whole poll interval -- the
    exact lag being fixed."""
    start = _COLLAB.index("function leaveSession")
    end = _COLLAB.index("panel.addEventListener(\"lifedash:modal-gone\"", start)
    body = _COLLAB[start:end]
    pulse_at = body.index("window.lifedashNotes.pulseNow()")
    wall_at = body.index("window.lifedashNotes.refreshWall();")
    assert pulse_at < wall_at
    # And actually sequenced (awaited), not just textually earlier.
    assert "Promise.resolve(pulse).then(function ()" in body


def test_load_order_still_has_notes_sync_before_collab():
    """pulseNow only exists once notes_sync.js has run -- collab.js reading
    window.lifedashNotes.pulseNow before that would silently no-op."""
    order = [
        _SECTION_NOTES.index(name)
        for name in ("notes.js", "notes_sync.js", "collab.js")
    ]
    assert order == sorted(order)
