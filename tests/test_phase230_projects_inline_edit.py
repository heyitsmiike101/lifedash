"""Projects, Notion-style: inline rename of card and column titles, a quick-add
that stays open, and a keyboard model for a focused card.

Server side (fast, no browser): the `title` field on the existing
/ui/projects/items/{id}/field write -- the same route the list view's chips
post to, so no new endpoint -- and the board/list markup the inline editor
hooks into (title/pencil/column-name hooks, the column menu no longer carrying
its own rename form). Client side: tools/webkit/check_project_inline.mjs drives
the real UI in both engines this app ships against (WebKit for the phone,
Chromium for desktop Chrome/Edge) and this module owns its assertions.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.models import Note, Project, ProjectItem
from tests.test_phase116_projects_ui import (  # noqa: F401
    _create_project, _first_bucket_id, _seed_item,
)
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_project_inline.mjs"
_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _empty_boards(session):
    session.execute(delete(Project))
    session.commit()
    yield


# ---------------------------------------------------------------- server side


def _item(client, session, title="Ship it"):
    pid = _create_project(client)
    backlog = _first_bucket_id(session, pid, "Backlog")
    note_id = _seed_item(session, pid, backlog, title=title)
    item = session.scalars(select(ProjectItem).where(ProjectItem.note_id == note_id)).one()
    return pid, item, note_id


def test_title_field_renames_the_card_and_returns_the_board(client, session):
    pid, item, note_id = _item(client, session)
    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "title", "value": "  Shipped  ", "project": str(pid), "view": "board"},
    )
    assert r.status_code == 200
    assert 'id="projects-body"' in r.text and "Shipped" in r.text
    session.expire_all()
    assert session.get(Note, note_id).title == "Shipped"


def test_title_field_refuses_blank_and_keeps_the_old_title(client, session):
    pid, item, note_id = _item(client, session)
    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "title", "value": "   ", "project": str(pid), "view": "board"},
    )
    assert r.status_code == 400
    session.expire_all()
    assert session.get(Note, note_id).title == "Ship it"


def test_title_field_works_from_the_list_view_too(client, session):
    pid, item, note_id = _item(client, session)
    r = client.post(
        f"/ui/projects/items/{item.id}/field",
        data={"field": "title", "value": "Listed", "project": str(pid), "view": "list"},
    )
    assert r.status_code == 200
    assert "Listed" in r.text and 'class="projects-table"' in r.text


def test_board_markup_carries_the_inline_edit_hooks(client, session):
    pid, item, _ = _item(client, session)
    html = client.get(f"/projects?project={pid}&view=board").text
    assert 'data-title-edit' in html and 'data-title-edit-btn' in html
    assert 'data-bucket-rename=' in html
    # focusable cards (keyboard model) and a single-click opener still wired
    assert 'class="board-card"' in html and 'tabindex="0"' in html
    assert f'hx-post="/ui/notes/{item.note_id}/editing"' in html
    # the old details-menu rename form is gone; its other actions stay
    assert "/rename" not in html
    assert "/wip" in html and "/done" in html


def test_list_markup_carries_the_inline_edit_hooks(client, session):
    pid, _, _ = _item(client, session)
    html = client.get(f"/projects?project={pid}&view=list").text
    assert 'data-title-edit' in html and 'data-title-edit-btn' in html


def test_projects_js_pins_the_keyboard_and_editor_contract():
    # Source pins for the parts a headless unit can't see; the browser check
    # exercises them for real.
    assert "ArrowUp" in _JS and "ArrowDown" in _JS and "refocusItemId" in _JS
    assert "/ui/projects/buckets/" in _JS and 'field: "title"' in _JS
    assert "preventOnFilter: false" in _JS      # an editor in a card must take a caret
    assert ".submit(" not in _JS.split("inline title edit", 1)[1]   # never a real form submit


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
def test_inline_editing_and_keyboard_model_in_a_real_browser(live_app: str, engine: str) -> None:  # noqa: F811
    base = os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app
    r = _run(engine, base)
    tag = f"{engine}: "

    # 1. card title: the pencil edits in place (prefilled, focused, no modal)
    assert r["renameInput"] == {"focused": True, "prefilled": "Alpha", "modal": False}, tag
    assert r["enterSaves"]["titles"][0] == "Alpha renamed", tag
    assert not r["enterSaves"]["modal"] and r["enterSaves"]["inputs"] == 0
    assert r["enterSaves"]["sameDocument"], tag + "rename reloaded the page"
    assert r["escapeReverts"]["titles"][0] == "Alpha renamed" and r["escapeReverts"]["inputs"] == 0
    assert "SHOULD NOT SAVE" not in r["escapeReverts"]["titles"]
    assert r["blurSaves"]["titles"][1] == "Beta blurred"
    assert r["pencilVisibleOnHover"] and r["pencil"]["focused"] and not r["pencil"]["modal"]
    assert r["blankKeeps"]["titles"] == ["Alpha renamed", "Beta blurred", "Gamma"]
    assert r["singleClickOpens"] is True        # a single click still opens the card

    # list view: same editor, same single-click behaviour
    assert r["listEditor"]["modal"] is False
    assert "Gamma listed" in r["listRename"]["rows"] and not r["listRename"]["modal"]
    assert r["listSingleClickOpens"] is True

    # 2. column title: one click edits, Escape reverts, Enter saves + persists
    assert r["menuHasNoRename"] == {"renameInput": False, "wipInput": True}
    assert r["colEditor"] == {"focused": True, "prefilled": "Backlog"}
    assert r["colEscape"] == ["Backlog", "Doing", "Done"]
    assert r["colEnter"][0] == "Inbox" and r["colPersisted"][0] == "Inbox"

    # 3. quick-add: Enter clears + keeps focus + stays open, no reload; Escape closes
    assert r["quickAfterEnter"] == {"value": "", "focused": True, "open": True, "sameDocument": True}, tag
    assert r["quickSecond"]["titles"][-2:] == ["Quick one", "Quick two"] and r["quickSecond"]["focused"]
    assert r["quickEscape"]["open"] is False

    # 4. keyboard: focusable + visible ring, Alt+Up/Down reorder (persisted,
    #    focus kept), ends are no-ops, Alt+Right crosses columns, Enter opens
    assert r["cardFocusable"] == "0"
    assert r["focusRing"]["style"] != "none" and r["focusRing"]["width"] != "0px"
    start = r["keyboardStart"]
    assert r["altDown"]["order"][:2] == [start[1], start[0]] and r["altDown"]["focused"] == start[0]
    assert r["altUp"]["order"] == start and r["altUp"]["focused"] == start[0]
    assert r["altDownPersisted"][:2] == [start[1], start[0]]
    assert r["altDownAtEnd"] == r["altDownPersisted"]
    assert r["altRight"]["focused"] == r["altRight"]["movedTitle"]
    assert r["enterOpens"] is True
