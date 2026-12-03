"""BRIEF_12C_projects_colour_height.md's two bugs the owner logged in note #47:

1. The "New project" composer's colour picker was a radio button sitting
   next to every dot (`<label class="agent-color-choice"><input
   type="radio" ...>`), unlike the note editor's own swatch-button picker.
   The owner: "you should just choose a color the same as the notes."
2. `.board-col` pinned its own height to `calc(100vh - 260px)` -- a guess at
   how much chrome (header, filters, active-filter chips, the phone control
   row) sits above the board, wrong whenever that header grew taller than
   260px, which clipped the last column instead of scrolling it -- worst of
   all with an item editor open on top of an already-overflowing board.

Same split every phase in this suite uses: server-side/CSS-text assertions
here need no browser, and the real-WebKit half (does the last column's own
bottom edge actually land inside the viewport, does clicking a swatch
actually select it) is skipped wherever tools/webkit isn't installed.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_PROJECTS_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")
_BODY_PARTIAL = (_ROOT / "app" / "templates" / "partials" / "projects_body.html").read_text(encoding="utf-8")
_LAYOUT_CHECK = _ROOT / "tools" / "webkit" / "check_board_layout.mjs"

_webkit_installed = (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()


# -------------------------------------------------------- 1. colour picker


def _compose_form():
    start = _BODY_PARTIAL.index('class="project-compose"')
    end = _BODY_PARTIAL.index("</form>", start)
    return _BODY_PARTIAL[start:end]


def test_compose_colour_picker_has_no_radio_inputs():
    form = _compose_form()
    assert "input type=\"radio\"" not in form
    assert "agent-color-choice" not in form


def test_compose_colour_picker_renders_swatch_buttons_with_aria_pressed_and_data_value():
    form = _compose_form()
    buttons = re.findall(r'<button type="button" class="note-color-dot[^>]*>', form)
    # "no colour" plus every NOTE_COLORS entry.
    assert len(buttons) >= 2
    for button in buttons:
        assert "data-project-color=" in button
        assert 'aria-pressed="true"' in button or 'aria-pressed="false"' in button


def test_compose_colour_picker_marks_no_colour_as_the_current_default():
    form = _compose_form()
    none_button = re.search(r'<button type="button" class="note-color-dot is-none[^>]*>', form)
    assert none_button and "is-on" in none_button.group(0)
    assert 'aria-pressed="true"' in none_button.group(0)


def test_compose_colour_picker_carries_a_hidden_color_field_for_the_htmx_post():
    form = _compose_form()
    assert '<input type="hidden" name="color"' in form
    assert "data-project-color-input" in form


def test_projects_js_wires_the_swatch_click_to_the_hidden_input_and_aria_state():
    assert "data-project-color-pick" in _PROJECTS_JS
    assert "data-project-color-input" in _PROJECTS_JS
    assert "aria-pressed" in _PROJECTS_JS
    assert "is-on" in _PROJECTS_JS


def test_posting_a_colour_still_saves_it(client):
    resp = client.post(
        "/ui/projects", data={"name": "colour swatch project", "color": "teal"},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    project_id = int(resp.headers["location"].split("project=")[1].split("&")[0])
    try:
        row = client.get(f"/api/v1/projects/{project_id}").json()
        assert row["color"] == "teal"
    finally:
        client.delete(f"/api/v1/projects/{project_id}")


# ------------------------------------------------------------ 2. board height


def test_board_col_no_longer_pins_a_calc_viewport_height():
    col_rule = re.search(r"\.board-col \{[^}]*\}", _APP_CSS)
    assert col_rule, "no base .board-col rule found"
    assert "calc(100vh" not in col_rule.group(0)
    assert "max-height" not in col_rule.group(0)


def test_phone_board_col_rule_is_untouched():
    # The parallel phone-layout slice owns this block -- this slice must not
    # have added or removed anything inside it.
    start = _APP_CSS.index("@media (max-width: 700px)", _APP_CSS.index(".board-col-strip {"))
    marker = "/* Columns snap one-at-a-time"
    assert marker in _APP_CSS[start:start + 4000]
    block = _APP_CSS[start:start + 4000]
    assert ".board-col {" in block
    col_rule = re.search(r"\n  \.board-col \{[^}]*\}", block)
    assert col_rule and "calc(100vw - 52px)" in col_rule.group(0)


def test_the_new_layout_rules_are_scoped_above_the_phone_breakpoint():
    assert "@media (min-width: 701px)" in _APP_CSS
    block_start = _APP_CSS.index("@media (min-width: 701px)")
    block = _APP_CSS[block_start:block_start + 2500]
    assert ":has(" in block
    assert "flex: 1" in block
    assert "min-height: 0" in block


def test_board_view_flex_chain_reaches_board_col_strip_and_board_list():
    block_start = _APP_CSS.index("@media (min-width: 701px)")
    block = _APP_CSS[block_start:block_start + 2500]
    assert ".main:has(" in block
    assert "#projects-body" in block
    assert ".board-view" in block
    assert ".board-col-strip" in block
    assert ".board-list" in block


# ----------------------------------------------------------- real browser


pytestmark_webkit = pytest.mark.skipif(
    not _webkit_installed,
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_the_board_fills_the_page_and_the_swatch_click_selects_in_a_real_browser(
    live_app: str, tmp_path,  # noqa: F811
) -> None:
    result = subprocess.run(
        ["node", str(_LAYOUT_CHECK), live_app, str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=240,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for leg in ("plain", "filtersOpen", "activeChips", "swimlanes", "itemEditorOpen", "width1024"):
        data = report[leg]
        assert data["found"], f"{leg}: no board column found"
        assert data["bottomWithinViewport"], f"{leg}: last column clipped below the viewport"
        assert data["pageHasNoSecondScrollbar"], f"{leg}: the page itself grew a second scrollbar"

    # The overloaded Backlog column (25 cards) has to actually be the thing
    # that scrolls, not the page -- proof the fix is "scroll internally",
    # not just "nothing visibly clipped because it happens to fit".
    assert report["plain"]["anyListScrollable"] is True

    swatch = report["colorSwatch"]
    assert swatch["inputValue"] == "red"
    assert swatch["redIsOn"] is True
    assert swatch["redPressed"] == "true"
    assert swatch["noneIsOn"] is False
    assert swatch["nonePressed"] == "false"
