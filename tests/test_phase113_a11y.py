"""Accessibility pass (slice 1B): a focus trap in the open note modal, a live
region for toasts, visible focus rings, and aria-labels on the icon-only
buttons that had none.

Most of this is checkable from rendered HTML with plain pytest -- the aria
attributes either are or are not on the markup. The one thing that genuinely
needs a browser is whether Tab actually stays inside the modal and whether
closing it returns focus to the opener; that's tools/webkit/check_a11y.mjs,
following the same skip-if-absent shape as check_palette.mjs and
check_start_note.mjs.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_a11y.mjs"
_APP_JS = (_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")


# ------------------------------------------------------------------ markup


def test_the_open_note_modal_is_a_focus_trap_container(client):
    r = client.post("/api/v1/notes", json={"title": "a11y", "body": "x"})
    note_id = r.json()["id"]
    html = client.get(f"/notes?note={note_id}").text
    assert "data-focus-trap" in html
    assert "data-note-modal" in html
    client.delete(f"/api/v1/notes/{note_id}")


def test_toast_root_is_a_polite_live_region(client):
    html = client.get("/notes").text
    assert 'id="toast-root"' in html
    assert 'aria-live="polite"' in html


def test_note_tile_action_buttons_carry_aria_labels(client):
    """Pin/Edit/Delete on a note tile were title-only before this slice -- a
    title attribute is a tooltip, not something most screen readers treat as
    the button's name."""
    r = client.post("/api/v1/notes", json={"title": "a11y tile", "body": "x"})
    note_id = r.json()["id"]
    html = client.get("/notes").text
    # This note's own tile markup, not just that SOME button somewhere on the
    # page has an aria-label.
    idx = html.find(f'id="note-{note_id}"')
    assert idx != -1
    tile_html = html[idx: idx + 4000]
    assert tile_html.count("aria-label=") >= 3   # pin, edit, delete
    client.delete(f"/api/v1/notes/{note_id}")


def test_archived_note_tile_restore_button_carries_an_aria_label(client):
    r = client.post("/api/v1/notes", json={"title": "a11y archived", "body": "x"})
    note_id = r.json()["id"]
    client.post(f"/ui/notes/{note_id}/delete")   # archive_note(), see notes.py
    html = client.get("/notes?archived=1").text
    idx = html.find(f'id="note-{note_id}"')
    assert idx != -1
    tile_html = html[idx: idx + 2000]
    assert 'aria-label="Restore"' in tile_html
    client.delete(f"/api/v1/notes/{note_id}")


def test_the_toolbar_icon_buttons_have_labels_too():
    fields_html = (_ROOT / "app" / "templates" / "partials" / "note_fields.html").read_text()
    for data_md in ("text", "bullet", "task", "quote", "codeblock"):
        idx = fields_html.find(f'data-md="{data_md}"')
        assert idx != -1
        snippet = fields_html[idx: idx + 200]
        assert "aria-label=" in snippet, f"data-md={data_md} has no aria-label"


def test_focus_visible_rings_are_defined_on_the_shared_surfaces():
    css = (_ROOT / "app" / "static" / "app.css").read_text()
    for selector in (".btn:focus-visible", ".chip:focus-visible",
                      ".nav-link:focus-visible", ".note-tile:focus-visible"):
        assert selector in css, f"missing {selector}"


def test_the_focus_trap_is_generic_and_lives_in_app_js_not_notes_js():
    """This slice's own instructions were to keep clear of notes.js
    internals -- the trap has to be implemented as something that reacts to
    any [data-focus-trap] container appearing, not a notes.js-specific
    hook."""
    assert "data-focus-trap" in _APP_JS
    assert "MutationObserver" in _APP_JS


# ---------------------------------------------------------------- real WebKit


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_tab_cycles_inside_the_open_modal_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["focusLandedInsideModalOnOpen"] is True
    assert report["tabNeverLeftTheModal"] is True
    assert report["shiftTabFromFirstWrappedToLast"] is True
    assert report["focusReturnedToOpenerOnClose"] is True
