"""Slice 17F: the Lists page, its htmx routes, and the write/OOB contract.

Coded against LISTS_INTERFACE.md while slice 17E builds the real models and
services/lists.py in parallel on its own branch -- this module runs against
17F's own faithful stub of both (see app/services/lists.py's module
docstring), so a green run here is a statement about the UI layer, not proof
that 17E's eventual replacement behaves identically (that is what the
integrator's own merge pass is for).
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


def _create_board(client, name, kind="todo"):
    r = client.post("/ui/lists", data={"name": name, "kind": kind}, follow_redirects=False)
    assert r.status_code in (303, 200)
    location = r.headers.get("location", "")
    m = re.search(r"board=(\d+)", location)
    assert m, f"no board id in redirect: {location!r}"
    return int(m.group(1))


def test_the_grid_renders_with_no_board(client):
    r = client.get("/lists")
    assert r.status_code == 200
    assert "New list" in r.text or "Add list" in r.text


def test_a_shopping_board_renders_from_board_view(client):
    board_id = _create_board(client, "Groceries A", kind="shopping")
    client.post(f"/ui/lists/{board_id}/items", data={"name": "milk"})
    client.post(f"/ui/lists/{board_id}/items", data={"name": "bread"})
    r = client.get(f"/lists?board={board_id}")
    assert r.status_code == 200
    assert "milk" in r.text
    assert "bread" in r.text
    assert 'data-list-kind="shopping"' in r.text
    # milk infers dairy, bread infers bakery -- two separate category groups (17E's real list_categories.py uses lowercase category names).
    assert 'data-list-group="dairy"' in r.text
    assert 'data-list-group="bakery"' in r.text


def test_a_todo_board_renders_from_board_view(client):
    board_id = _create_board(client, "Chores A", kind="todo")
    client.post(f"/ui/lists/{board_id}/items", data={"name": "mow the lawn"})
    r = client.get(f"/lists?board={board_id}")
    assert r.status_code == 200
    assert "mow the lawn" in r.text
    assert 'data-list-kind="todo"' in r.text


def test_bad_board_query_falls_back_to_the_grid_not_500(client):
    for bad in ("", "not-a-number", "0", "999999"):
        r = client.get(f"/lists?board={bad}")
        assert r.status_code == 200
        # No board resolved -- rendered the grid, not a board's own body.
        assert "data-list-board=" not in r.text
        assert "list-grid" in r.text


# ------------------------------------------------------------- write routes


def test_every_write_route_survives_empty_query_flags(client):
    """Same bug class as tests/test_phase167_empty_query_flags.py -- this
    module's own routes carry `str` Form fields already, this just proves it
    end to end for the two hand-rolled optional-int Form fields
    (section_id/parent_id on add_item, has_section/has_parent on move)."""
    board_id = _create_board(client, "Empty Flags Board", kind="todo")
    r = client.post(f"/ui/lists/{board_id}/items",
                     data={"name": "a task", "section_id": "", "parent_id": ""})
    assert r.status_code == 200
    item_id = re.search(r'data-list-item="(\d+)"', r.text).group(1)
    r = client.post(f"/ui/lists/items/{item_id}/move",
                     data={"before_id": "", "section_id": "", "parent_id": "",
                           "has_section": "", "has_parent": ""})
    assert r.status_code == 200


def test_check_and_uncheck_round_trip(client):
    board_id = _create_board(client, "Check Board", kind="shopping")
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "eggs"})
    item_id = re.search(r'data-list-item="(\d+)"', r.text).group(1)

    r = client.post(f"/ui/lists/items/{item_id}/check", data={"checked": "1"})
    assert r.status_code == 200
    assert 'data-list-item-checked="1"' in r.text or "is-checked" in r.text

    r = client.post(f"/ui/lists/items/{item_id}/check", data={"checked": ""})
    assert r.status_code == 200
    assert "dairy" in r.text   # back under its category, not stuck at the bottom


def test_a_write_response_carries_the_oob_counts_tail(client):
    board_id = _create_board(client, "OOB Board", kind="todo")
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "a task"})
    assert 'hx-swap-oob="true"' in r.text
    assert f'id="list-tile-{board_id}"' in r.text


def test_renaming_a_board_and_an_item_escapes_html(client):
    board_id = _create_board(client, "<b>Escaping</b> Board", kind="todo")
    r = client.get(f"/lists?board={board_id}")
    assert "<b>Escaping</b>" not in r.text
    assert "&lt;b&gt;Escaping&lt;/b&gt;" in r.text

    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "<script>alert(1)</script>"})
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text

    r = client.post(f"/ui/lists/{board_id}/rename", data={"name": "<i>renamed</i>"})
    assert "<i>renamed</i>" not in r.text
    assert "&lt;i&gt;renamed&lt;/i&gt;" in r.text


def test_a_todo_board_supports_sections_and_one_level_of_children(client):
    board_id = _create_board(client, "Sectioned Board", kind="todo")
    r = client.post(f"/ui/lists/{board_id}/sections", data={"name": "Kitchen"})
    assert r.status_code == 200
    section_id = re.search(r'data-list-section-block="(\d+)"', r.text).group(1)

    r = client.post(f"/ui/lists/{board_id}/items",
                     data={"name": "wash dishes", "section_id": section_id})
    parent_id = re.search(r'data-list-item="(\d+)"', r.text).group(1)
    r = client.post(f"/ui/lists/{board_id}/items",
                     data={"name": "rinse", "parent_id": parent_id})
    assert r.status_code == 200
    assert "rinse" in r.text
    assert f'data-list-item-parent="{parent_id}"' in r.text

    # A sub-item can't itself take a parent (one level only).
    child_id = re.search(
        r'data-list-item="(\d+)"[^>]*data-list-item-parent="' + parent_id + r'"', r.text,
    )
    assert child_id, "no child row rendered under the parent"
    r = client.post(f"/ui/lists/{board_id}/items",
                     data={"name": "over-nested", "parent_id": child_id.group(1)})
    assert r.status_code == 422


def test_a_shopping_board_learns_a_manual_category(client):
    board_id = _create_board(client, "Learn Category Board", kind="shopping")
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "widget-xyz"})
    item_id = re.search(r'data-list-item="(\d+)"', r.text).group(1)
    r = client.post(f"/ui/lists/items/{item_id}/category", data={"category": "Snacks"})
    assert r.status_code == 200
    assert 'data-list-group="Snacks"' in r.text

    # A second, brand new item with the same name learns the override.
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "widget-xyz"})
    assert 'data-list-group="Snacks"' in r.text


def test_suggest_endpoint_ranks_by_use_then_recency(client):
    board_id = _create_board(client, "Suggest Board", kind="shopping")
    for _ in range(3):
        client.post(f"/ui/lists/{board_id}/items", data={"name": "milk"})
        client.post(f"/ui/lists/items/" +
                    re.search(r'data-list-item="(\d+)"',
                              client.get(f"/lists?board={board_id}").text).group(1) +
                    "/delete", data={})
    client.post(f"/ui/lists/{board_id}/items", data={"name": "mint"})

    r = client.get("/ui/lists/suggest", params={"kind": "shopping", "q": "mi"})
    assert r.status_code == 200
    names = r.json()
    assert "milk" in names
    assert names.index("milk") < names.index("mint")


def test_suggest_is_scoped_per_kind(client):
    shopping_id = _create_board(client, "Vocab Shopping", kind="shopping")
    todo_id = _create_board(client, "Vocab Todo", kind="todo")
    client.post(f"/ui/lists/{shopping_id}/items", data={"name": "uniquegroceryword"})
    client.post(f"/ui/lists/{todo_id}/items", data={"name": "uniquetodoword"})

    r = client.get("/ui/lists/suggest", params={"kind": "shopping", "q": "uniquetodo"})
    assert r.json() == []
    r = client.get("/ui/lists/suggest", params={"kind": "todo", "q": "uniquetodo"})
    assert "uniquetodoword" in r.json()


def test_archiving_hides_a_board_from_the_default_grid(client):
    board_id = _create_board(client, "Archive Me Board", kind="todo")
    r = client.post(f"/ui/lists/{board_id}/archive", follow_redirects=False)
    assert r.status_code in (303, 200)
    grid = client.get("/lists").text
    assert "Archive Me Board" not in grid
    archived = client.get("/lists?archived=1").text
    assert "Archive Me Board" in archived


def test_the_settings_popover_changes_kind_and_completed_action(client):
    board_id = _create_board(client, "Settings Board", kind="todo")
    r = client.post(f"/ui/lists/{board_id}/settings", data={"completed_action": "remove"})
    assert r.status_code == 200
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": "vanish on check"})
    item_id = re.search(r'data-list-item="(\d+)"', r.text).group(1)
    r = client.post(f"/ui/lists/items/{item_id}/check", data={"checked": "1"})
    assert "vanish on check" not in r.text


def test_the_settings_popover_can_clear_a_color(client):
    board_id = _create_board(client, "Color Board", kind="todo")
    r = client.post(f"/ui/lists/{board_id}/settings", data={"color": "blue"})
    assert "list-tile-blue" in r.text or "list-color-blue" in r.text
    r = client.post(f"/ui/lists/{board_id}/settings", data={"color": "__none__"})
    assert r.status_code == 200


def test_the_help_drawer_serves_lists(client):
    r = client.get("/ui/help/lists")
    assert r.status_code == 200
    assert "shopping" in r.text.lower()
    assert "to-do" in r.text.lower()


@pytest.mark.parametrize("query", ["archived", "board"])
def test_lists_page_query_flags_tolerate_empty(client, query):
    r = client.get(f"/lists?{query}=")
    assert r.status_code != 422


# ------------------------------------------------------- real-browser check
#
# SortableJS drag, the autocomplete popover, and right-click/long-press need
# a real browser -- see tools/webkit/README.md. Skips (not fails) anywhere
# the harness isn't installed, same as every other check_*.mjs wrapper.

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_lists.mjs"

pytestmark_webkit = pytest.mark.skipif(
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
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit_lists") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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


@pytestmark_webkit
def test_lists_in_a_real_browser(live_app: str) -> None:
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["suggestionAppeared"] is True
    assert report["milkUnderDairy"] is True
    assert report["checkedMovesToDone"] is True
    assert report["checkedIsGreyed"] is True
    assert report["uncheckedBackInDairy"] is True
    assert report["categoryMovedToSnacks"] is True
    assert report["dragOrderPersisted"] is True
    assert report["longPressOpensPopover"] is True
    assert report["sectionAdded"] is True
    assert report["topItemAdded"] is True
    assert report["subItemAdded"] is True
    assert report["checkedChildAtBottomOfParent"] is True

    # Mobile (375px) regressions -- see check_lists.mjs's own header comment
    # on the three iOS Safari bugs these pin: sideways page scroll from an
    # under-16px input, the add box losing focus/keyboard across an add, and
    # the "..." popover closing itself in the same click that opened it.
    assert report["mobileNoHorizontalOverflowOnLoad"] is True
    assert report["mobileAddInputFontSize"] >= 16
    assert report["mobileFocusSurvivesAdd"] is True
    assert report["mobileInputEmptyAfterAdd"] is True
    assert report["mobileScrollUnchangedAfterAdd"] is True
    assert report["mobileFirstItemAdded"] is True
    assert report["mobileNoHorizontalOverflowAfterAdd"] is True
    assert report["mobileSecondItemAdded"] is True
    assert report["mobileMoreOpensPopover"] is True
    assert report["mobileMoreClosesOnOutsideClick"] is True
    # pulse.js: our own write must re-baseline the pulse fingerprint instead
    # of the next poll tick flagging it "stale" while the add box is still
    # focused -- see pulse.js's own isOwnSwap/rebaseline comment. Waits past
    # one real 8s pulse tick (data-pulse-interval on the board).
    assert report["mobileMoreOpensAfterPulseLapse"] is True
