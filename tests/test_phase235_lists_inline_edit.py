"""Lists edit like a Notion list: click an item's text to edit it in place,
Enter saves and opens a new item right below it, Backspace on an empty one
deletes it, Tab/Shift+Tab nest a to-do, Alt+Shift+Up/Down reorder, and
"+ section" is an inline field instead of window.prompt.

Real-browser work (tools/webkit/check_lists_keys.mjs, both engines) plus the
one server-side piece it needed: add_item's `after_id` -- "right below this
item" -- pinned here without a browser.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from app.services import lists as lists_svc

# --------------------------------------------------------- server: after_id


def _board(session, kind="todo"):
    board = lists_svc.create_board(session, name=f"after-{kind}-{time.time_ns()}", kind=kind)
    session.commit()
    return board


def _order(session, board, parent=None):
    items = [i for i in lists_svc._all_items(session, board) if i.parent_id == parent]
    return [i.name for i in sorted(items, key=lambda i: i.position)]


def test_after_id_lands_directly_below(client, session):
    board = _board(session)
    a = lists_svc.add_item(session, board, name="a")
    lists_svc.add_item(session, board, name="b")
    lists_svc.add_item(session, board, name="c")
    lists_svc.add_item(session, board, name="a2", after_id=a.id)
    session.commit()
    assert _order(session, board) == ["a", "a2", "b", "c"]


def test_after_id_on_last_item_just_appends(client, session):
    board = _board(session)
    lists_svc.add_item(session, board, name="a")
    b = lists_svc.add_item(session, board, name="b")
    lists_svc.add_item(session, board, name="b2", after_id=b.id)
    session.commit()
    assert _order(session, board) == ["a", "b", "b2"]


def test_after_id_inherits_section_and_parent(client, session):
    board = _board(session)
    sec = lists_svc.create_section(session, board, name="Kitchen")
    a = lists_svc.add_item(session, board, name="a", section_id=sec.id)
    kid = lists_svc.add_item(session, board, name="kid", parent_id=a.id)
    lists_svc.add_item(session, board, name="kid2", parent_id=a.id)
    session.commit()
    sib = lists_svc.add_item(session, board, name="a-sib", after_id=a.id)
    child = lists_svc.add_item(session, board, name="kid-mid", after_id=kid.id)
    session.commit()
    assert sib.section_id == sec.id and sib.parent_id is None
    assert child.parent_id == a.id
    assert _order(session, board, parent=a.id) == ["kid", "kid-mid", "kid2"]


def test_explicit_parent_wins_over_after(client, session):
    board = _board(session)
    a = lists_svc.add_item(session, board, name="a")
    lists_svc.add_item(session, board, name="b")
    # Tab on a fresh row under `a`: parent_id=a, after_id=a (the parent itself).
    c = lists_svc.add_item(session, board, name="c", parent_id=a.id, after_id=a.id)
    session.commit()
    assert c.parent_id == a.id
    assert _order(session, board) == ["a", "b"]
    assert _order(session, board, parent=a.id) == ["c"]


def test_after_id_in_shopping_keeps_category_and_ignores_a_foreign_item(client, session):
    shop = _board(session, kind="shopping")
    milk = lists_svc.add_item(session, shop, name="milk")
    lists_svc.add_item(session, shop, name="eggs")
    other = _board(session, kind="shopping")
    foreign = lists_svc.add_item(session, other, name="stranger")
    item = lists_svc.add_item(session, shop, name="zzzunknown", after_id=milk.id)
    plain = lists_svc.add_item(session, shop, name="plain", after_id=foreign.id)
    session.commit()
    assert item.category == milk.category
    assert _order(session, shop)[:2] == ["milk", "zzzunknown"]
    assert _order(session, shop)[-1] == "plain"   # foreign after_id: ordinary append
    assert plain.category == lists_svc.infer_category(session, "plain")


def test_ui_add_route_takes_after_id(client):
    r = client.post("/ui/lists", data={"name": "route after", "kind": "todo"}, follow_redirects=False)
    board_id = int(r.headers["location"].split("board=")[1])
    for n in ("one", "two"):
        client.post(f"/ui/lists/{board_id}/items", data={"name": n})
    one = client.get(f"/api/v1/lists/{board_id}").json()["items"][0]["id"]
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "one-and-a-half", "after_id": str(one)})
    assert r.status_code == 200
    # An empty or junk after_id is the plain add (flags arrive as strings).
    assert client.post(f"/ui/lists/{board_id}/items", data={"name": "tail", "after_id": ""}).status_code == 200
    assert client.post(f"/ui/lists/{board_id}/items", data={"name": "tail2", "after_id": "x"}).status_code == 200
    items = sorted(client.get(f"/api/v1/lists/{board_id}").json()["items"], key=lambda i: i["position"])
    assert [i["name"] for i in items] == ["one", "one-and-a-half", "two", "tail", "tail2"]


def test_inline_edit_markup_contract(client):
    r = client.post("/ui/lists", data={"name": "markup", "kind": "todo"}, follow_redirects=False)
    board_id = int(r.headers["location"].split("board=")[1])
    client.post(f"/ui/lists/{board_id}/items", data={"name": "x"})
    html = client.get(f"/lists?board={board_id}").text
    row_tag = html.split('<li class="list-item-row')[1].split(">")[0]
    assert 'tabindex="0"' in row_tag
    assert "window.prompt" not in client.get("/static/lists.js").text
    assert "<form" not in html.split("data-list-body")[1]


# ------------------------------------------------------- real-browser check

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_lists_keys.mjs"

pytestmark_browser = pytest.mark.skipif(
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
    port = _free_port()
    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("lists_keys") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/health", timeout=2)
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


def _run(engine: str, base: str) -> dict:
    result = subprocess.run(
        ["node", str(_CHECK), base, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


_TRUE = [
    "clickEdits", "clickDidNotToggle", "noFormInEditor", "enterOpensDraft", "draftIsDirectlyBelow",
    "emptyEnterEndsEditing", "noEmptyItemsOnServer", "newItemsKeepCategory", "shoppingInheritsCategory",
    "escapeReverts", "blurSaves", "backspaceDeletes", "backspaceFocusesPreviousAtEnd",
    "altShiftUp", "altShiftKeepsEditing", "altShiftDown", "arrowDownWalks", "arrowUpWalks",
    "spaceToggles", "noDialogs", "fastTypingNoDraftLeft", "tabNests", "tabKeepsEditing",
    "shiftTabUnnests", "tabOnFirstIsNoop", "parentWithChildCannotNest", "childCannotGoDeeper",
    "enterOnChildMakesChild", "tabOnDraftNests", "sectionInlineInput", "sectionEscapeCancels",
    "sectionEnterSaves", "sectionUsedNoPrompt", "todoSectionKept", "emptyBoardAutofocus",
    "nonEmptyBoardNoAutofocus", "addBoxKeepsFocus", "touchTapEdits", "touchCheckboxStillToggles",
    "touchNoOverflow",
]


@pytestmark_browser
@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_lists_inline_editing_in_a_real_browser(live_app: str, engine: str) -> None:
    report = _run(engine, os.environ.get("LIFEDASH_WEBKIT_BASE") or live_app)
    for key in _TRUE:
        assert report[key] is True, f"{engine}: {key} -> {report[key]!r}"
    assert report["shoppingBelowOrder"] == ["whole milk", "butter", "cream", "eggs", "bread"], engine
    assert report["fastTypingOrder"] == ["first", "s1", "s2", "s3", "s4", "last"], engine
    assert report["touchEditFontSize"] >= 16, engine
