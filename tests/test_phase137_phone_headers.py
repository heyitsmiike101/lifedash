"""Phase 137: phone headers -- Projects board and Files stop spending the
screen on controls (BRIEF_9H_phone_headers.md, release v1.36.0).

Three concrete complaints, all about a 375px screen:

1. Every page header should read as one row -- title left, "?" help button
   and at most one primary action right -- but Files' own filter box forced
   the "?" onto a THIRD row (title, filter, then "?" alone), and the
   Projects board had no "?" at all.
2. The board's own header ran wide enough that "+ Add" was shoved past the
   right edge of the viewport, growing the whole page a horizontal
   scrollbar to reach it -- Filter/Group by/Density ate three more rows
   below that before the first card ever came into view.
3. The Files toolbar's sort chips (Name/Modified/Size) wrapped or ran off
   the same way once "Recent"/"Select"/the view toggle/"..." didn't fit
   beside them.

The fix is CSS-only where a plain reorder was enough (Files' own "?", via
`order`) and a phone-only second rendering of the SAME server-side content
where a real collapse was needed (the board's "View options" sheet, the
Files "Sort ▾" menu, the switcher folded into the ⋮ menu) -- see
partials/projects_filter_bar.html, partials/files_pane.html and
partials/projects_body.html's own comments for why each one reuses a macro
rather than defining the choices twice.

This module checks the markup and CSS statically (fast, always runs) and,
where only a real laid-out browser can tell the truth, drives
tools/webkit/check_phone_headers.mjs (skipped when the WebKit harness isn't
installed, same as every other real-browser check in this repo).
"""

from __future__ import annotations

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
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import KVSetting, Project
from tests.fake_nas import DIR, MemoryBackend
from app.services import files as files_svc
from app.services import nas

_ROOT = Path(__file__).resolve().parent.parent
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_PROJECTS_BODY = (_ROOT / "app" / "templates" / "partials" / "projects_body.html").read_text(encoding="utf-8")
_FILTER_BAR = (_ROOT / "app" / "templates" / "partials" / "projects_filter_bar.html").read_text(encoding="utf-8")
_FILES_PANE = (_ROOT / "app" / "templates" / "partials" / "files_pane.html").read_text(encoding="utf-8")
_SETTINGS = (_ROOT / "app" / "templates" / "settings.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    """Forces the session-scoped `client` fixture (the one that actually
    runs the app's lifespan and therefore create_all) to fire before the
    session-only fixtures below ever touch the database -- same reasoning,
    same shape as test_phase130_board_filters.py's own fixture of this name.
    Matters most when this module (or a single test in it) runs on its own,
    e.g. `pytest tests/test_phase137_phone_headers.py::test_x`."""
    return None


@pytest.fixture(autouse=True)
def _empty_boards(session):
    """Same isolation rule every other Projects test module in this repo
    follows (see test_phase123_projects_polish.py's own fixture of the same
    name) -- a board left over from another file would make "exactly one
    Backlog card" depend on execution order."""
    session.execute(delete(Project))
    session.commit()
    yield


def _create_project(client, name="Phone Headers"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("project=")[1].split("&")[0])


@pytest.fixture
def fake_nas(client, session):
    """Same fixture test_phase80_files_fixes.py defines -- the Files
    toolbar (and therefore its own Sort chips/menu) only renders once a NAS
    is configured; the empty "No NAS set up yet" state has neither."""
    backend = MemoryBackend({"Docs": DIR, "Docs/report.pdf": b"%PDF-1.4"})
    files_svc.save_host(
        session, name="Test NAS", host="nas.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    nas.set_backend(backend, files_svc.load_config(session)[0])
    yield backend
    nas.set_backend(None)
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


# ============================================================== markup: board


def test_the_board_now_carries_its_own_help_button(client):
    """Board never had one at all before this slice -- every other section
    header does (section_*.html), and the phone WebKit check below needs
    one to find on the SAME row as the title."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert 'data-help-open' in html
    assert 'hx-get="/ui/help/projects"' in html
    # Still exactly one h1 -- the grid's own plain "Projects" title stays
    # off a board page (test_phase123's own gate), this slice doesn't touch
    # that contract.
    assert html.count("<h1") == 1


def test_the_project_head_break_exists_and_is_off_by_default(client):
    """Zero-content, zero-height, `display: none` outside the phone media
    query -- see projects_body.html's own comment on why a flex-wrapped
    header needs an explicit line break rather than trusting flex-wrap's own
    judgement of where to break."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert '<span class="project-head-break" aria-hidden="true"></span>' in html
    assert re.search(r"\.project-head-break\s*\{\s*display:\s*none;\s*\}", _CSS)


def test_the_switcher_rows_are_duplicated_into_the_project_menu_for_phones(client):
    """Below 700px .project-switcher-menu itself hides (app.css) and these
    rows -- same href, same active project -- stand in for it behind the ⋮
    instead, so "switch board" never actually disappears on a phone."""
    a = _create_project(client, name="Alpha Phone")
    _create_project(client, name="Bravo Phone")
    html = client.get(f"/projects?project={a}&view=board").text
    assert 'class="project-menu-switcher"' in html
    # Both the always-there switcher panel AND the phone-only copy inside
    # the ⋮ menu name the other board -- this checks the copy exists, not
    # that there's only one (there are deliberately two).
    menu_at = html.index('class="project-menu-switcher"')
    menu_close = html.index("</div>", html.index('class="project-menu-form"'))
    assert "Bravo Phone" in html[menu_at:menu_close]


def test_desktop_menu_sits_next_to_the_switcher_not_after_add(client):
    """Item 5 of the brief: 'the board's ⋮ sits next to the switcher, not
    orphaned after + Add.' Checked as DOM order (desktop makes no layout
    change to reorder these visually, so DOM order IS visual order there)."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    switcher_at = html.index('class="project-switcher-menu"')
    menu_at = html.index('class="project-menu"')
    add_at = html.index('class="quick-add-popover"')
    assert switcher_at < menu_at < add_at


# ------------------------------------------------------- markup: view options


def test_view_options_sheet_exists_with_the_three_groups(client):
    """Filter, Group by and Density collapse into one phone-only sheet --
    see projects_filter_bar.html's own filter_sections()/group_and_density()
    macros, called once for the desktop trio and once again in here."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert 'class="view-options-sheet"' in html
    assert "View options" in html
    sheet_at = html.index('class="view-options-sheet"')
    sheet_close = html.index("</details>", sheet_at)
    sheet_html = html[sheet_at:sheet_close]
    assert "board-filter-label\">Filter<" in sheet_html
    assert 'aria-label="Group by"' in sheet_html
    assert 'aria-label="Card density"' in sheet_html


def test_active_filter_chips_stay_outside_the_view_options_sheet(client):
    """Narrowed-down state has to be visible without opening anything, so
    the chip row renders inline before the sheet, not inside it."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=board&priority=high").text
    active_at = html.index('class="board-filter-active"')
    sheet_at = html.index('class="view-options-sheet"')
    assert active_at < sheet_at


def test_view_options_sheet_is_list_only_free_of_group_and_density(client):
    """List has no board lanes or card density to offer -- group_and_density()
    is a no-op there, same guard the original inline markup carried."""
    pid = _create_project(client)
    html = client.get(f"/projects?project={pid}&view=list").text
    sheet_at = html.index('class="view-options-sheet"')
    sheet_close = html.index("</details>", sheet_at)
    sheet_html = html[sheet_at:sheet_close]
    assert 'aria-label="Group by"' not in sheet_html
    assert 'aria-label="Card density"' not in sheet_html


def test_view_options_css_hides_the_desktop_trio_and_shows_the_sheet(client):
    # The block may open with a comment (it does since the column indicator
    # joined this row), so find it by the rule it must contain rather than
    # by its first line.
    m = re.search(r"@media \(max-width: 700px\) \{(?:(?!\n\}\n).)*?\.board-filter-bar", _CSS, re.S)
    assert m, "no 700px media block styling .board-filter-bar"
    media = _CSS[m.start():]
    block = media[:media.index("\n}\n")]
    assert ".board-filter" in block
    assert re.search(r"\.view-options-sheet\s*\{\s*display:\s*block", block)
    assert re.search(r"\.view-options-sheet\s*\{\s*display:\s*none", _CSS)


# ============================================================== markup: files


def test_files_search_wraps_onto_its_own_row_and_never_pushes_help_down(client):
    """`order`, not just flex-basis -- see app.css's own comment by
    .page-header .files-search for why flex-basis alone still let "?" wrap
    onto a third row."""
    assert re.search(
        r"\.page-header \.files-search\s*\{\s*flex-basis:\s*100%;\s*order:\s*1;\s*\}",
        _CSS,
    )


def test_files_sort_menu_markup_exists(client, fake_nas):
    """The phone-only 'Sort ▾' menu -- same sort_chip_links() macro as the
    desktop chips (see files_pane.html's own comment), so the two can never
    show a different active key. Needs a configured NAS: the toolbar (and
    everything in it) doesn't exist in the "No NAS set up yet" empty state."""
    r = client.get("/files")
    html = r.text
    assert 'class="files-sort-menu"' in html
    assert "files-sort-menu-btn" in html
    assert 'class="files-sort-menu-panel"' in html
    # Both the desktop row and the phone menu carry the same sort links --
    # the Name chip's href appears twice (once per rendering of the macro).
    assert html.count('data-sort-key="name"') == 2


def test_files_tools_scrolls_instead_of_wrapping_on_a_phone():
    media = _CSS[_CSS.index("@media (max-width: 899px) {"):]
    block = media[:media.index("\n@media (max-width: 480px)")]
    assert "flex-wrap: nowrap; overflow-x: auto" in block.replace("\n", " ").replace("  ", " ") \
        or re.search(r"\.files-tools\s*\{[^}]*flex-wrap:\s*nowrap;[^}]*overflow-x:\s*auto", block)
    assert ".files-sort-chips { display: none; }" in block
    assert ".files-sort-menu { display: inline-flex; flex: none; }" in block


# ============================================================ markup: settings


def test_settings_device_tag_fields_go_full_width_on_a_phone():
    assert "#settings-tab-device .tag-input { width: 100%; flex: 1 1 auto; }" in _CSS


# ================================================================= real webkit
#
# Same reasoning as every other *_webkit_*.py module: layout and real bounding
# boxes are meaningless on a TestClient. Skips cleanly wherever the harness
# (Playwright's WebKit build) isn't installed.

_CHECK = _ROOT / "tools" / "webkit" / "check_phone_headers.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    """The app as a real HTTP server on a scratch DB -- same shape as
    test_phase38_webkit_enter.py's own fixture of the same name (module-
    scoped fixtures don't cross test files, so this is a fresh instance)."""
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-phone-headers") / "check.db")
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


def test_every_header_is_one_row_at_phone_size(live_app, tmp_path):
    """Screenshots land in a pytest tmp_path for this automated run -- the
    ones the brief wants for review (after_phone_headers_*.png) are produced
    by running this same script by hand against the shared scratchpad's own
    shots/ directory as the second argument."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app, str(tmp_path)],
        capture_output=True, text=True, timeout=240,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for name, entry in report["pages"].items():
        assert entry["helpBox"] is not None, f"{name}: no '?' help button found"
        assert entry["sameRow"] is True, f"{name}: '?' is not on the h1's own row -- {entry}"
        assert entry["noHorizontalOverflow"] is True, f"{name}: page grew a horizontal scrollbar -- {entry['overflow']}"

    # The board's own extra leg: the first card visible within 260px of the
    # top of a 375x812 phone.
    assert report["pages"]["board"]["firstCardTop"] is not None
    assert report["pages"]["board"]["firstCardTop"] < 260, report["pages"]["board"]

    assert report["desktopMenuNextToSwitcher"] is True

    for key in ("boardScreenshot375", "filesScreenshot375", "settingsDeviceScreenshot375", "boardScreenshot1280"):
        assert Path(report[key]).is_file(), key


# ======================================================= phase18/phase50 gate
#
# No real <form method="post"> was added (the two new duplicate blocks --
# the phone sort menu, the view options sheet -- reuse the SAME macros as
# their desktop counterparts, GET forms and all), and no new /static file or
# page needs a tests/test_phase50_speed.py `_NEEDS` entry. These re-run the
# two gates against the pages this slice actually touched rather than
# asserting the two modules themselves are unchanged (they own their own
# assertions already) -- this just confirms this slice didn't quietly add
# something they'd have caught.


def test_no_new_insecure_form_on_the_pages_this_slice_touched(client):
    pid = _create_project(client)
    for html in (
        client.get(f"/projects?project={pid}&view=board").text,
        client.get(f"/projects?project={pid}&view=list").text,
        client.get("/files").text,
        client.get("/settings").text,
    ):
        for m in re.finditer(r"<form\b[^>]*>", html):
            tag = m.group(0)
            if 'method="post"' in tag or "method='post'" in tag:
                pytest.fail(f"insecure real POST form: {tag}")


def test_projects_and_files_speed_needs_maps_are_unchanged(client):
    """No new /static file, so tests/test_phase50_speed.py's own `_NEEDS`
    map needed no edit for either page -- re-confirmed here rather than
    asserting that module's own internals."""
    pid = _create_project(client)
    board_html = client.get(f"/projects?project={pid}&view=board").text
    assert board_html.count('<script src="/static/projects') == 1

    files_html = client.get("/files").text
    assert files_html.count('<script src="/static/files') == 1
