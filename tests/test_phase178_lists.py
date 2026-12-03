"""Phase 178: Lists (slice 17E) -- the service layer.

`app/services/lists.py` + `app/services/list_categories.py`, against the
frozen contract in `LISTS_INTERFACE.md` (17E/17F's shared brief): two kinds
(shopping/todo), category inference (override wins over the keyword table,
General as the fallback), the checked-item positioning rules (move_bottom,
strike_in_place, remove) and their exact restore-on-uncheck behaviour, one
level of nesting, and the two `board_view()` shapes.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from app.models import ListBoard, ListCategoryOverride, ListItem, ListSection, ListVocabTerm
from app.services import list_categories
from app.services import lists as lists_svc


@pytest.fixture(autouse=True)
def _clean_lists(session):
    """Every test gets a blank slate -- vocab and category overrides are
    deliberately GLOBAL, not per-board (see models.py), so two tests that
    each add "milk" would otherwise share one vocab row's use_count across
    the whole module."""
    def _wipe():
        session.execute(text("DELETE FROM list_item"))
        session.execute(text("DELETE FROM list_section"))
        session.execute(text("DELETE FROM list_board"))
        session.execute(text("DELETE FROM list_category_override"))
        session.execute(text("DELETE FROM list_vocab_term"))
        session.commit()

    _wipe()
    yield
    _wipe()


# ------------------------------------------------------------------- boards


def test_create_board_defaults_to_todo(session):
    board = lists_svc.create_board(session, name="Groceries")
    assert board.kind == "todo"
    assert board.completed_action == "move_bottom"
    assert board.color is None
    assert board.archived_at is None


def test_create_board_rejects_a_bad_kind(session):
    with pytest.raises(ValueError):
        lists_svc.create_board(session, name="x", kind="wishlist")


def test_list_boards_filters_by_kind_and_archived(session):
    shop = lists_svc.create_board(session, name="phase178 shop", kind="shopping")
    todo = lists_svc.create_board(session, name="phase178 todo", kind="todo")
    lists_svc.archive_board(session, todo)

    active = lists_svc.list_boards(session, archived=False)
    assert shop.id in {b.id for b in active}
    assert todo.id not in {b.id for b in active}

    archived = lists_svc.list_boards(session, archived=True)
    assert todo.id in {b.id for b in archived}

    shopping_only = lists_svc.list_boards(session, kind="shopping", archived=False)
    assert all(b.kind == "shopping" for b in shopping_only)


def test_get_board_returns_none_for_a_missing_id(session):
    assert lists_svc.get_board(session, 999999999) is None


def test_rename_board(session):
    board = lists_svc.create_board(session, name="old name")
    lists_svc.rename_board(session, board, "new name")
    assert board.name == "new name"


def test_update_settings_validates_kind_and_completed_action(session):
    board = lists_svc.create_board(session, name="x")
    with pytest.raises(ValueError):
        lists_svc.update_settings(session, board, kind="bogus")
    with pytest.raises(ValueError):
        lists_svc.update_settings(session, board, completed_action="bogus")


def test_update_settings_color_sentinel_vs_explicit_none(session):
    board = lists_svc.create_board(session, name="x")
    lists_svc.update_settings(session, board, color="blue")
    assert board.color == "blue"
    # Not mentioning color at all leaves it alone.
    lists_svc.update_settings(session, board, completed_action="strike_in_place")
    assert board.color == "blue"
    # An explicit None clears it.
    lists_svc.update_settings(session, board, color=None)
    assert board.color is None


def test_archive_and_restore_board(session):
    board = lists_svc.create_board(session, name="x")
    lists_svc.archive_board(session, board)
    assert board.archived_at is not None
    lists_svc.restore_board(session, board)
    assert board.archived_at is None


def test_delete_board_cascades_sections_and_items(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    item = lists_svc.add_item(session, board, name="a", section_id=section.id)
    board_id, section_id, item_id = board.id, section.id, item.id

    lists_svc.delete_board(session, board)
    session.commit()
    # session.get() would answer from the identity map without re-querying --
    # a raw COUNT is what actually proves the DB-level ON DELETE CASCADE ran,
    # not just that the Python object is unreferenced.
    assert session.execute(text("SELECT COUNT(*) FROM list_board WHERE id=:id"), {"id": board_id}).scalar() == 0
    assert session.execute(text("SELECT COUNT(*) FROM list_section WHERE id=:id"), {"id": section_id}).scalar() == 0
    assert session.execute(text("SELECT COUNT(*) FROM list_item WHERE id=:id"), {"id": item_id}).scalar() == 0


def test_reorder_boards(session):
    a = lists_svc.create_board(session, name="a")
    b = lists_svc.create_board(session, name="b")
    lists_svc.reorder_boards(session, [b.id, a.id])
    assert b.position < a.position


# ----------------------------------------------------------------- sections


def test_create_section_refused_on_a_shopping_board(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    with pytest.raises(ValueError):
        lists_svc.create_section(session, board, name="s")


def test_create_and_list_sections_in_position_order(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    first = lists_svc.create_section(session, board, name="first")
    second = lists_svc.create_section(session, board, name="second")
    sections = lists_svc.list_sections(session, board)
    assert [s.id for s in sections] == [first.id, second.id]


def test_rename_section(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="old")
    lists_svc.rename_section(session, section, "new")
    assert section.name == "new"


def test_reorder_sections(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    a = lists_svc.create_section(session, board, name="a")
    b = lists_svc.create_section(session, board, name="b")
    lists_svc.reorder_sections(session, board, [b.id, a.id])
    assert b.position < a.position


def test_delete_section_with_no_target_makes_items_sectionless(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    item = lists_svc.add_item(session, board, name="a", section_id=section.id)
    lists_svc.delete_section(session, section, move_items_to=None)
    assert item.section_id is None


def test_delete_section_moves_items_to_target(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    target = lists_svc.create_section(session, board, name="t")
    item = lists_svc.add_item(session, board, name="a", section_id=section.id)
    lists_svc.delete_section(session, section, move_items_to=target.id)
    assert item.section_id == target.id


def test_delete_section_refuses_a_target_on_another_board(session):
    board_a = lists_svc.create_board(session, name="a", kind="todo")
    board_b = lists_svc.create_board(session, name="b", kind="todo")
    section = lists_svc.create_section(session, board_a, name="s")
    other = lists_svc.create_section(session, board_b, name="o")
    with pytest.raises(ValueError):
        lists_svc.delete_section(session, section, move_items_to=other.id)


# ------------------------------------------------------------- category rules


@pytest.mark.parametrize(
    "name,expected",
    [
        ("ice cream", "frozen"),
        ("chicken", "meat & seafood"),
        ("milk", "dairy"),
        ("beer", "alcohol"),
        ("bread", "bakery"),
        ("paper towels", "household"),
        ("rice", "pantry"),
        ("apples", "produce"),
    ],
)
def test_infer_category_keyword_cases(session, name, expected):
    assert lists_svc.infer_category(session, name) == expected


def test_infer_category_falls_back_to_general(session):
    assert lists_svc.infer_category(session, "xyzzy-not-a-real-grocery") == "General"


def test_infer_category_is_case_and_whitespace_insensitive(session):
    assert lists_svc.infer_category(session, "  MILK  ") == "dairy"


def test_set_category_creates_an_override_that_wins(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    item = lists_svc.add_item(session, board, name="special k")
    assert item.category == "General"  # not in the keyword table at all

    lists_svc.set_category(session, item, "breakfast")
    assert item.category == "breakfast"

    override = session.scalar(
        select(ListCategoryOverride).where(ListCategoryOverride.name_norm == "special k")
    )
    assert override is not None and override.category == "breakfast"

    # The override wins for the NEXT item with the same name too.
    assert lists_svc.infer_category(session, "Special K") == "breakfast"
    second = lists_svc.add_item(session, board, name="special k")
    assert second.category == "breakfast"


def test_set_category_overrides_a_keyword_match(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    item = lists_svc.add_item(session, board, name="chicken broth")
    lists_svc.set_category(session, item, "soups")
    assert lists_svc.infer_category(session, "chicken broth") == "soups"


def test_categorize_by_keywords_matches_words_not_substrings():
    # "rice" must not fire on a name that merely contains those letters.
    assert list_categories.categorize_by_keywords("a pricey gadget") is None
    assert list_categories.categorize_by_keywords("brown rice") == "pantry"


# ---------------------------------------------------------------------- vocab


def test_add_item_bumps_vocab_and_suggest_ranks_by_use(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    lists_svc.add_item(session, board, name="milk")
    lists_svc.add_item(session, board, name="milk")
    lists_svc.add_item(session, board, name="mint")

    row = session.scalar(
        select(ListVocabTerm).where(ListVocabTerm.kind == "shopping", ListVocabTerm.name_norm == "milk")
    )
    assert row is not None and row.use_count == 2

    suggestions = lists_svc.suggest(session, "shopping", "mi")
    assert suggestions[0] == "milk"  # higher use_count ranks first
    assert "mint" in suggestions


def test_suggest_is_scoped_to_one_kind(session):
    shop = lists_svc.create_board(session, name="s", kind="shopping")
    todo = lists_svc.create_board(session, name="t", kind="todo")
    lists_svc.add_item(session, shop, name="milk")
    lists_svc.add_item(session, todo, name="mildew check")
    assert lists_svc.suggest(session, "shopping", "mil") == ["milk"]
    assert lists_svc.suggest(session, "todo", "mil") == ["mildew check"]


def test_rename_item_keeps_category_but_bumps_vocab(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    item = lists_svc.add_item(session, board, name="milk")
    lists_svc.rename_item(session, item, "oat milk")
    assert item.category == "dairy"  # unchanged, not re-inferred
    assert "oat milk" in lists_svc.suggest(session, "shopping", "oat")


# ---------------------------------------------------------------------- items


def test_add_item_to_a_shopping_board_infers_category(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    item = lists_svc.add_item(session, board, name="chicken")
    assert item.category == "meat & seafood"


def test_add_item_to_a_todo_board_never_sets_category(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    item = lists_svc.add_item(session, board, name="call the vet")
    assert item.category is None


def test_add_item_refuses_a_section_on_a_shopping_board(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    with pytest.raises(ValueError):
        lists_svc.add_item(session, board, name="milk", section_id=1)


def test_add_item_refuses_a_section_from_another_board(session):
    board_a = lists_svc.create_board(session, name="a", kind="todo")
    board_b = lists_svc.create_board(session, name="b", kind="todo")
    other_section = lists_svc.create_section(session, board_b, name="s")
    with pytest.raises(ValueError):
        lists_svc.add_item(session, board_a, name="x", section_id=other_section.id)


def test_add_item_refuses_nesting_two_levels_deep(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    parent = lists_svc.add_item(session, board, name="parent")
    child = lists_svc.add_item(session, board, name="child", parent_id=parent.id)
    with pytest.raises(ValueError):
        lists_svc.add_item(session, board, name="grandchild", parent_id=child.id)


def test_add_item_refuses_a_parent_from_another_board(session):
    board_a = lists_svc.create_board(session, name="a", kind="todo")
    board_b = lists_svc.create_board(session, name="b", kind="todo")
    other_parent = lists_svc.add_item(session, board_b, name="p")
    with pytest.raises(ValueError):
        lists_svc.add_item(session, board_a, name="c", parent_id=other_parent.id)


def test_child_inherits_parents_section(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    parent = lists_svc.add_item(session, board, name="parent", section_id=section.id)
    child = lists_svc.add_item(session, board, name="child", parent_id=parent.id)
    assert child.section_id == section.id


def test_new_items_land_at_the_end_of_their_scope(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    first = lists_svc.add_item(session, board, name="a")
    second = lists_svc.add_item(session, board, name="b")
    third = lists_svc.add_item(session, board, name="c")
    assert first.position < second.position < third.position


def test_delete_item(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    item = lists_svc.add_item(session, board, name="a")
    item_id = item.id
    lists_svc.delete_item(session, item)
    assert session.get(ListItem, item_id) is None


# ----------------------------------------------------------- toggle_check


def test_toggle_check_move_bottom_and_uncheck_restores_position_todo(session):
    board = lists_svc.create_board(session, name="x", kind="todo")  # default move_bottom
    a = lists_svc.add_item(session, board, name="a")
    b = lists_svc.add_item(session, board, name="b")
    c = lists_svc.add_item(session, board, name="c")
    b_original_position = b.position

    result = lists_svc.toggle_check(session, b, True)
    assert result is b
    assert b.checked is True
    assert b.position > c.position  # parked past every unchecked sibling
    assert b.position_before_check == b_original_position

    lists_svc.toggle_check(session, b, False)
    assert b.checked is False
    assert b.position_before_check is None
    # Restored to its original rank: still between a and c.
    assert a.position < b.position < c.position


def test_toggle_check_move_bottom_uncheck_restores_position_shopping(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    a = lists_svc.add_item(session, board, name="apples")
    b = lists_svc.add_item(session, board, name="bananas")
    c = lists_svc.add_item(session, board, name="carrots")

    lists_svc.toggle_check(session, b, True)
    assert b.position > c.position
    lists_svc.toggle_check(session, b, False)
    assert a.position < b.position < c.position


def test_toggle_check_strike_in_place_never_moves(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    lists_svc.update_settings(session, board, completed_action="strike_in_place")
    a = lists_svc.add_item(session, board, name="a")
    original = a.position
    lists_svc.toggle_check(session, a, True)
    assert a.checked is True
    assert a.position == original
    assert a.position_before_check is None


def test_toggle_check_remove_deletes_and_returns_none(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    lists_svc.update_settings(session, board, completed_action="remove")
    a = lists_svc.add_item(session, board, name="a")
    item_id = a.id
    result = lists_svc.toggle_check(session, a, True)
    assert result is None
    assert session.get(ListItem, item_id) is None


def test_toggle_check_scope_is_per_parent_for_children(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    parent = lists_svc.add_item(session, board, name="parent")
    other_parent = lists_svc.add_item(session, board, name="other parent")
    child_a = lists_svc.add_item(session, board, name="ca", parent_id=parent.id)
    child_b = lists_svc.add_item(session, board, name="cb", parent_id=parent.id)
    other_child = lists_svc.add_item(session, board, name="oc", parent_id=other_parent.id)

    lists_svc.toggle_check(session, child_a, True)
    # Parked past its OWN sibling under the same parent...
    assert child_a.position > child_b.position
    # ...and the other parent's child is untouched -- still unchecked, still
    # sitting wherever it started, proof the scope is per-parent, not board-wide.
    assert other_child.checked is False
    assert other_child.position < lists_svc._CHECKED_BAND


# -------------------------------------------------------------------- move_item


def test_move_item_renumbers_siblings_on_collision(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    a = lists_svc.add_item(session, board, name="a")
    b = lists_svc.add_item(session, board, name="b")
    c = lists_svc.add_item(session, board, name="c")

    # Force a collision: ask for c to land exactly on a's own position.
    lists_svc.move_item(session, c, position=a.position)
    positions = sorted([a.position, b.position, c.position])
    assert len(set(positions)) == 3  # renumbered to three distinct slots


def test_move_item_can_change_section(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    item = lists_svc.add_item(session, board, name="a")
    lists_svc.move_item(session, item, position=1, section_id=section.id)
    assert item.section_id == section.id


def test_move_item_can_change_parent_and_inherits_its_section(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    parent = lists_svc.add_item(session, board, name="parent", section_id=section.id)
    child = lists_svc.add_item(session, board, name="child")
    lists_svc.move_item(session, child, position=1, parent_id=parent.id)
    assert child.parent_id == parent.id
    assert child.section_id == section.id


def test_move_item_refuses_nesting_under_a_child(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    parent = lists_svc.add_item(session, board, name="parent")
    child = lists_svc.add_item(session, board, name="child", parent_id=parent.id)
    grandchild_candidate = lists_svc.add_item(session, board, name="gc")
    with pytest.raises(ValueError):
        lists_svc.move_item(session, grandchild_candidate, position=1, parent_id=child.id)


# --------------------------------------------------------------------- counts


def test_counts_open_and_total(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    a = lists_svc.add_item(session, board, name="a")
    lists_svc.add_item(session, board, name="b")
    lists_svc.toggle_check(session, a, True)
    open_count, total = lists_svc.counts(session, board)
    assert (open_count, total) == (1, 2)


# ------------------------------------------------------------------ board_view


def test_board_view_shopping_groups_and_orders_categories(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    lists_svc.add_item(session, board, name="milk")       # dairy
    lists_svc.add_item(session, board, name="chicken")    # meat & seafood
    lists_svc.add_item(session, board, name="mystery item xyzzy")  # General

    view = lists_svc.board_view(session, board)
    categories = [g["category"] for g in view["groups"]]
    assert categories.index("dairy") < categories.index("meat & seafood")
    assert categories[-1] == "General"  # unknown/General sorts after every CATEGORIES entry
    assert view["checked"] == []


def test_board_view_shopping_move_bottom_parks_checked_at_the_bottom(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    milk = lists_svc.add_item(session, board, name="milk")
    lists_svc.add_item(session, board, name="chicken")
    lists_svc.toggle_check(session, milk, True)

    view = lists_svc.board_view(session, board)
    assert len(view["checked"]) == 1
    assert view["checked"][0].id == milk.id
    all_group_items = [i for g in view["groups"] for i in g["items"]]
    assert milk.id not in {i.id for i in all_group_items}


def test_board_view_shopping_strike_in_place_keeps_checked_in_its_group(session):
    board = lists_svc.create_board(session, name="x", kind="shopping")
    lists_svc.update_settings(session, board, completed_action="strike_in_place")
    milk = lists_svc.add_item(session, board, name="milk")
    lists_svc.toggle_check(session, milk, True)

    view = lists_svc.board_view(session, board)
    assert view["checked"] == []
    dairy_group = next(g for g in view["groups"] if g["category"] == "dairy")
    assert milk.id in {i.id for i in dairy_group["items"]}


def test_board_view_todo_sectionless_items_come_first(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    section = lists_svc.create_section(session, board, name="s")
    lists_svc.add_item(session, board, name="loose item")
    lists_svc.add_item(session, board, name="sectioned item", section_id=section.id)

    view = lists_svc.board_view(session, board)
    assert view["sections"][0]["section"] is None
    assert len(view["sections"][0]["items"]) == 1
    assert view["sections"][1]["section"].id == section.id
    assert len(view["sections"][1]["items"]) == 1


def test_board_view_todo_nests_children_under_their_item(session):
    board = lists_svc.create_board(session, name="x", kind="todo")
    parent = lists_svc.add_item(session, board, name="parent")
    child = lists_svc.add_item(session, board, name="child", parent_id=parent.id)

    view = lists_svc.board_view(session, board)
    row = next(r for r in view["sections"][0]["items"] if r["item"].id == parent.id)
    assert [c.id for c in row["children"]] == [child.id]
