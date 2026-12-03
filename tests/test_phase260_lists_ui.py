"""Phase 260: Lists UI-side fixes -- archived banner/restore, touch-visible
row buttons, edit-popover category, parent-delete confirm, rename posting only
on change, kind-switch confirm, empty to-do message, add-failure recovery and
the small keyboard/undo items. String checks on lists.js / app.css plus
rendered HTML, same style as test_phase180/235/258."""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_JS = (_ROOT / "app" / "static" / "lists.js").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


def _board(client, name, kind="todo"):
    r = client.post("/ui/lists", data={"name": name, "kind": kind}, follow_redirects=False)
    return int(re.search(r"board=(\d+)", r.headers["location"]).group(1))


# ---------------------------------------------------------- 1: archived board


def test_archived_board_shows_banner_restore_and_no_archive_button(client):
    bid = _board(client, "Arch UI")
    live = client.get(f"/lists?board={bid}").text
    assert "data-list-archived-banner" not in live
    assert "data-list-archive-go" in live
    assert 'href="/lists"' in live

    client.post(f"/ui/lists/{bid}/archive")
    html = client.get(f"/lists?board={bid}").text
    assert "This list is archived" in html
    assert f'hx-post="/ui/lists/{bid}/restore"' in html
    assert "data-list-archive-go" not in html
    assert 'class="list-back" href="/lists?archived=1"' in html


# ------------------------------------------------------------ 2: touch buttons


def test_touch_devices_see_row_buttons():
    start = _CSS.index("@media (hover: none) {\n  .list-item-add-sub,")
    block = _CSS[start:start + 500]
    assert ".list-item-more { opacity: 1; }" in block
    assert "min-width: 44px" in block


# ------------------------------------------------------ 3: edit popover category


def test_shopping_rows_carry_their_real_category(client):
    bid = _board(client, "Cat Row", kind="shopping")
    client.post(f"/ui/lists/{bid}/items", data={"name": "milk"})
    html = client.get(f"/lists?board={bid}").text
    assert 'data-category="dairy"' in html


def test_edit_popover_uses_row_category_and_sends_only_changes():
    assert "row.dataset.category" in _JS
    assert 'row.closest("[data-list-group]")' not in _JS
    assert "data-custom" in _JS
    assert "listEditCatOrig" in _JS
    assert "category = null;" in _JS


# ------------------------------------------------- 4: delete parent confirm


def test_deleting_a_parent_from_the_popover_confirms():
    assert "Click again" in _JS and "dataset.armed" in _JS
    assert "(?<![" not in _JS and "confirm(" not in _JS
    assert ":scope > .list-item-children > .list-item-row" in _JS


# ------------------------------------------------- 5: rename posts on change


def test_name_inputs_post_on_change_not_blur(client):
    bid = _board(client, "Rename Trig")
    client.post(f"/ui/lists/{bid}/sections", data={"name": "Kitchen"})
    html = client.get(f"/lists?board={bid}").text
    assert 'hx-trigger="blur' not in html.split("data-list-rename-input")[1][:400]
    for marker in ("data-list-rename-input", "data-list-section-rename"):
        tag = html[html.index(marker):]
        tag = tag[: tag.index(">")]
        assert 'hx-trigger="change"' in tag
    assert "[data-list-rename-input], [data-list-section-rename]" in _JS


# ------------------------------------------------- 6: kind switch confirm


def test_kind_radios_confirm_before_switching(client):
    bid = _board(client, "Kind Confirm")
    html = client.get(f"/lists?board={bid}").text
    assert html.count("data-list-kind-radio") == 2
    assert "Switch to Shopping? Sections are hidden and items are grouped by category." in _JS
    assert "Switch to To-do?" in _JS
    assert "data-list-kind-note" in html
    assert "data-list-kind-go" in html and "data-list-kind-cancel" in html
    assert "confirm(" not in _JS
    assert "stopPropagation()" in _JS and "}, true);" in _JS


# ------------------------------------------------- 7: empty to-do board


def test_empty_todo_board_says_so_and_a_filled_one_does_not(client):
    bid = _board(client, "Empty Todo")
    assert "Nothing on this list yet." in client.get(f"/lists?board={bid}").text
    client.post(f"/ui/lists/{bid}/items", data={"name": "something"})
    assert "Nothing on this list yet." not in client.get(f"/lists?board={bid}").text


def test_top_level_list_is_a_drop_target_when_empty():
    assert '.list-item-list[data-list-scope="top"] { min-height' in _CSS


# ------------------------------------------------- 8: add failure


def test_failed_add_restores_text_and_toasts():
    assert "function postAddItem(url, values, onFail)" in _JS
    assert "if (!state.input.value) state.input.value = name;" in _JS
    assert "Couldn't add" in _JS


# ------------------------------------------------- 9: smaller items


def test_enter_in_edit_popover_saves():
    assert "[state.name, state.catNew].forEach" in _JS
    assert "state.save.click();" in _JS


def test_sub_item_mode_survives_an_add():
    body = _JS[_JS.index("function submit()"):_JS.index("state.input.addEventListener(\"keydown\"")]
    assert "cancelSubItemMode()" not in body


def test_backspace_delete_offers_undo():
    assert 'label: "Undo"' in _JS
    assert "undoVals" in _JS
