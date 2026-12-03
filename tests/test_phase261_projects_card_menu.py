"""Phase 261: Projects -- a click outside a multi-selection clears it, a card's
title opens it even mid-selection, a right-click quick-action menu on cards
(Board, List, Calendar) built from the bulk bar's own verbs, and a per-device,
per-project column Width with drag-to-pan on a board wider than the window.

Server/markup pins here; tools/webkit/check_projects_card_menu.mjs drives the
real UI in both engines and this module owns its assertions.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import Project
from tests.test_phase116_projects_ui import (  # noqa: F401
    _create_project, _first_bucket_id, _seed_item,
)
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_projects_card_menu.mjs"
_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    return client


@pytest.fixture(autouse=True)
def _empty_boards(session):
    session.execute(delete(Project))
    session.commit()
    yield


# ---------------------------------------------------------------- markup


def test_width_select_is_in_project_settings_not_the_filter_bar(client, session):
    pid = _create_project(client)
    board = client.get(f"/projects?project={pid}&view=board").text
    assert "data-col-width-select" not in board and "board-width-toggle" not in board
    assert 'name="col_width"' in board
    for value in ("narrow", "normal", "wide", "xwide"):
        assert f'<option value="{value}"' in board


def test_every_card_view_carries_the_bar_the_menu_reads_its_actions_from(client, session):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    _seed_item(session, pid, backlog, title="Menu me")
    for view in ("board", "list", "calendar"):
        html = client.get(f"/projects?project={pid}&view={view}").text
        assert "data-bulk-bar" in html and "data-bulk-delete" in html, view
        assert 'data-bulk-action="move"' in html, view


def test_menu_is_built_from_the_bar_and_posts_the_bulk_verbs():
    menu = _JS.split("---- card context menu", 1)[1].split("A different project or view", 1)[0]
    assert "function barActions" in menu and "[data-bulk-bar]" in menu
    assert "postBulk(" in menu and "offerUndo(" in menu        # same write, same Undo
    assert "confirm(" not in _JS and "window.prompt" not in _JS
    assert '"contextmenu"' in menu and '"ContextMenu"' in menu and '"F10"' in menu
    assert "LONG_PRESS_MS" in menu                              # touch
    assert "projects:rename" in _JS and "startItemEdit(e.target)" in _JS


def test_click_outside_and_open_rules_in_the_capture_handler():
    sel = _JS.split("multi-select", 1)[1].split("---- card context menu", 1)[0]
    assert "KEEPS_SELECTION" in sel and "[data-bulk-bar]" in sel and "#toast-root" in sel
    # a plain click on a card no longer toggles just because a selection exists
    assert "selectionSize > 0) {" not in sel
    assert "clearSelection();" in sel


def test_width_is_a_server_setting_and_desktop_only():
    tail = _JS.split("drag-to-pan", 1)[1]
    assert "lifedash:board-col-width:" not in _JS               # no per-device copy any more
    assert "fetch(" not in tail
    assert '[data-board-col-width="xwide"] .board-col' in _CSS
    assert "@media (min-width: 701px)" in _CSS


def test_pan_never_starts_on_a_card_header_or_control():
    tail = _JS.split("drag-to-pan", 1)[1]
    no_pan = tail.split("var NO_PAN", 1)[1].split(";", 1)[0]
    for sel in (".board-card", ".board-col-head", "button", "input", "summary", "a,"):
        assert sel in no_pan, sel
    assert ".board-col-strip.can-pan" in _CSS and "cursor: grab" in _CSS


# ---------------------------------------------------------------- real browser

pytestmark_web = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _run(engine: str, base: str) -> dict:
    result = subprocess.run(
        ["node", str(_CHECK), base, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        cwd=_CHECK.parent,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytestmark_web
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_card_menu_selection_width_and_pan_in_a_real_browser(live_app: str, engine: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    r = _run(engine, base)
    tag = f"{engine}: "

    # 1. a click outside the selection clears it; the bar itself doesn't
    assert r["selectedBefore"] == 2 and r["afterBarClick"] == 2, tag
    assert r["afterOutsideClick"] == {"selected": 0, "bar": False}, tag

    # 2. a title click opens the card mid-selection; an unselected card's
    #    click is outside the selection (cleared), a selected one keeps it
    assert r["unselectedTitleOpens"] == {"modal": True, "selected": 0}, tag
    assert r["selectedTitleOpens"] == {"modal": True, "selected": 2}, tag
    assert r["selectionAfterEditorClose"] == 2, tag
    assert r["nearCheckbox"] == {"modal": False, "gammaSelected": True}, tag

    # 3. context menu: every bar action plus Open/Rename; Mark done -> Done
    items = r["singleMenu"]["items"]
    assert items[:2] == ["Open", "Rename"] and r["singleMenu"]["head"] == 0, tag
    for label in ("Mark done", "Move to", "Set priority", "Assign", "Add tag", "Delete"):
        assert any(label in i for i in items), tag + label
    assert r["markDone"] == {"doneColumn": ["Delta"], "menuOpen": 0}, tag
    assert r["moveSub"] == ["‹ Back", "Backlog", "Doing", "Done"], tag
    assert r["moveSubBack"] == items and r["menuClosedByEscape"], tag
    # an unselected card acts alone and leaves the selection be
    assert r["unselectedMenu"] == {"head": 0, "selected": 1}, tag
    assert r["clickAway"] == {"menu": 0, "selected": 1}, tag

    # 4. Delete on a selection, then Undo
    assert r["multiMenu"]["head"] == "2 cards", tag
    assert "Open" not in r["multiMenu"]["items"] and "Delete" in r["multiMenu"]["items"], tag
    assert r["afterDelete"]["titles"] == ["Gamma"] and "Deleted 2 cards" in r["afterDelete"]["toast"], tag
    assert r["afterUndo"]["titles"] == ["Alpha", "Beta", "Gamma"], tag

    # 5. keyboard
    assert r["keyboardMenu"] == {
        "focusInMenu": True, "secondFocused": "Rename", "closed": True, "focusBack": "Gamma",
    }, tag

    # 6. List view has the same menu
    assert r["listMenu"] == items, tag

    # 7. width: remembered across a reload, narrow < normal < extra wide
    assert r["widthInFilterBar"] == 0, tag
    assert r["widthDefault"]["value"] == "normal", tag
    assert r["widthXwide"] >= 520 and r["widthNarrow"] == 220, tag
    assert r["widthNarrow"] < r["widthDefault"]["px"] < r["widthXwide"], tag
    assert r["widthAfterReload"] == {"value": "xwide", "attr": "xwide", "px": r["widthXwide"]}, tag

    # 8. drag-pan on empty space scrolls the board and keeps the selection;
    #    it never starts on a card or the column's `...` menu, which still opens
    assert r["pannable"] == {"can": True, "over": True}, tag
    assert r["panCursor"] is True and r["panScroll"] >= 250, tag
    assert r["selectionAfterPan"] == 1, tag
    assert r["overflowX"] == "auto", tag
    assert r["kebabOpens"] is True, tag
    assert r["kebabNoPan"] == {"panning": False, "scroll": 0}, tag
    assert r["cardNoPan"] == {"panning": False, "scroll": 0}, tag

    # 9. phone: one column per screen whatever the saved width; no control
    assert r["phone"]["widthControlShown"] is False and r["phone"]["pageOverflow"] is False, tag
    assert r["phone"]["col"] == r["phone"]["vw"] - 52, tag
