"""Slice 18A: the fix pass for three parallel audits run against v1.44.0
(AUDIT_FINDINGS_b/c/d) that all landed on Lists, the phone bar's default
pin set, and the two gates (measure.py, audit_a11y.mjs) that were supposed
to catch the newest section and didn't.

Covers findings 1-6, 9 and 10 from BRIEF_18A_lists_phonebar_gates.md:

1. `/lists?board=` gets a real `<h1>` (d-P1) and category headings move from
   `<h3>` to `<h2>` so heading order doesn't skip a level.
2. A fresh install seeds `Section.mobile_pinned` with the same rule the v33
   backfill applies to an upgrade (d-P2) -- test_phase176_phone_menu.py's own
   module carries the fuller nav-rendering coverage for this; this module
   only pins the bootstrap-level fact.
3. Deleting a todo section now confirms first and offers "move items to
   another section" (b-P2/b-P3), via a popover rather than an unconfirmed
   inline `hx-post`.
4. The add-box autocomplete carries real combobox ARIA (b-P2).
5. Checkbox + item name share one `<label>` so the whole name is a 44px-tall
   tap target, not just the checkbox itself (b-P3/d).
6. `archive_board`/`restore_board` now bump `updated_at` like every other
   board write (c-P3).
9. Migration v34 adds `ix_note_kind_archived_shelved` (d-P3).
10. `/guide` gains a Lists section (b-P1).
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session as OrmSession

from app.migrations.versions import SCHEMA_VERSION, _v34_note_wall_index
from app.models import Base, Note, Section
from app.services import lists as lists_svc


def _create_board(client, name, kind="todo"):
    r = client.post("/ui/lists", data={"name": name, "kind": kind}, follow_redirects=False)
    assert r.status_code in (303, 200)
    location = r.headers.get("location", "")
    m = re.search(r"board=(\d+)", location)
    assert m, f"no board id in redirect: {location!r}"
    return int(m.group(1))


# --------------------------------------------------------------- finding 1


def test_schema_is_at_v34():
    assert SCHEMA_VERSION == 38


def test_board_page_has_one_h1_and_category_headings_are_h2(client):
    board_id = _create_board(client, "Audit Groceries", kind="shopping")
    client.post(f"/ui/lists/{board_id}/items", data={"name": "milk"})
    html = client.get(f"/lists?board={board_id}").text
    assert html.count("<h1") == 1, "board page must carry exactly one <h1>"
    assert "<h3" not in html, "category headings must not be <h3> any more"
    assert '<h2 class="list-category-heading">' in html


def test_the_grid_page_still_has_exactly_one_h1(client):
    # The h1 fix only touches the board branch -- the grid's own <h1> (which
    # already existed) must not have gained a second one.
    html = client.get("/lists").text
    assert html.count("<h1") == 1


# --------------------------------------------------------------- finding 2


def test_bootstrap_seeds_the_same_pinned_set_the_v33_backfill_produces(session):
    """overview/settings plus the first four others by sort_order (weather,
    bookmarks, lists, projects) pinned; posts/notes/files not -- see
    bootstrap.SEED_SECTIONS and test_phase176_phone_menu.py's own module
    docstring for the fuller nav-rendering half of this fix."""
    rows = {
        row.slug: row.mobile_pinned
        for row in session.query(Section).all()
    }
    for slug in ("overview", "settings", "weather", "bookmarks", "lists", "projects"):
        assert rows.get(slug) is True, f"{slug} should be pinned by default"
    for slug in ("posts", "notes", "files"):
        assert rows.get(slug) is False, f"{slug} should not be pinned by default"


# --------------------------------------------------------------- finding 3


def test_section_delete_button_no_longer_posts_unconfirmed(client):
    board_id = _create_board(client, "Audit Chores", kind="todo")
    client.post(f"/ui/lists/{board_id}/sections", data={"name": "Kitchen"})
    html = client.get(f"/lists?board={board_id}").text
    # No inline hx-post on the DELETE button any more -- lists.js intercepts
    # its click and opens the shared delete-confirm-and-move popover instead
    # (the section's own rename input still legitimately posts to
    # .../sections/{id}/rename, so the assertion is scoped to /delete only).
    assert re.search(r'hx-post="/ui/lists/sections/\d+/delete"', html) is None
    assert "data-list-section-delete=" in html
    assert "data-list-section-delete-url=" in html
    assert 'aria-label="Delete section Kitchen"' in html


def test_section_delete_popover_offers_move_to_other_sections(client):
    board_id = _create_board(client, "Audit Chores 2", kind="todo")
    client.post(f"/ui/lists/{board_id}/sections", data={"name": "Kitchen"})
    client.post(f"/ui/lists/{board_id}/sections", data={"name": "Yard"})
    html = client.get(f"/lists?board={board_id}").text
    assert "data-list-section-delete-popover" in html
    assert 'role="dialog"' in html
    assert "data-list-section-delete-target" in html
    assert ">Kitchen<" in html and ">Yard<" in html
    assert ">No section<" in html


def test_deleting_a_section_with_move_to_relocates_its_items(client):
    """The route already accepted `move_to` (app/services/lists.py's own
    `delete_section(..., move_items_to=...)`) -- this pins that it still
    works with the new popover-driven call shape (a plain form POST with
    `move_to` set, same as before)."""
    board_id = _create_board(client, "Audit Chores 3", kind="todo")
    client.post(f"/ui/lists/{board_id}/sections", data={"name": "Kitchen"})
    client.post(f"/ui/lists/{board_id}/sections", data={"name": "Yard"})
    section_rows = client.get(f"/api/v1/lists/{board_id}/sections").json()
    kitchen_id = next(s["id"] for s in section_rows if s["name"] == "Kitchen")
    yard_id = next(s["id"] for s in section_rows if s["name"] == "Yard")

    item = client.post(
        f"/ui/lists/{board_id}/items",
        data={"name": "wash dishes", "section_id": str(kitchen_id)},
    )
    assert item.status_code == 200

    r = client.post(
        f"/ui/lists/sections/{kitchen_id}/delete", data={"move_to": str(yard_id)},
    )
    assert r.status_code == 200

    items = client.get(f"/api/v1/lists/{board_id}/items").json()
    dishes = next(i for i in items if i["name"] == "wash dishes")
    assert dishes["section_id"] == yard_id
    remaining_sections = {s["name"] for s in client.get(f"/api/v1/lists/{board_id}/sections").json()}
    assert remaining_sections == {"Yard"}


# --------------------------------------------------------------- finding 4


def test_add_box_autocomplete_carries_combobox_aria(client):
    board_id = _create_board(client, "Audit ARIA", kind="shopping")
    html = client.get(f"/lists?board={board_id}").text
    assert 'role="combobox"' in html
    assert 'aria-autocomplete="list"' in html
    assert 'aria-expanded="false"' in html
    assert 'aria-controls="list-autocomplete-menu"' in html
    assert 'id="list-autocomplete-menu"' in html
    assert 'role="listbox"' in html


# --------------------------------------------------------------- finding 5


def test_checkbox_and_name_share_one_label(client):
    board_id = _create_board(client, "Audit Touch", kind="shopping")
    client.post(f"/ui/lists/{board_id}/items", data={"name": "milk"})
    html = client.get(f"/lists?board={board_id}").text
    assert '<label class="list-item-label">' in html
    label = html[html.index('<label class="list-item-label">'):]
    label = label[:label.index("</label>") + len("</label>")]
    assert 'type="checkbox"' in label
    assert 'class="list-item-name"' in label
    # The drag handle and the "..." menu stay OUTSIDE the label -- neither
    # should toggle the checkbox on a click.
    assert "list-item-drag" not in label
    assert "list-item-more" not in label


# --------------------------------------------------------------- finding 6


def test_archive_and_restore_bump_updated_at(session):
    board = lists_svc.create_board(session, name="Audit Archive Bump", kind="todo")
    session.commit()
    from datetime import UTC, datetime, timedelta
    stale = datetime.now(UTC) - timedelta(days=1)
    board.updated_at = stale
    session.commit()

    lists_svc.archive_board(session, board)
    session.commit()
    assert board.updated_at > stale, "archive_board must bump updated_at"

    board.updated_at = stale
    session.commit()
    lists_svc.restore_board(session, board)
    session.commit()
    assert board.updated_at > stale, "restore_board must bump updated_at"


# --------------------------------------------------------------- finding 9


def test_migration_v34_creates_the_index_idempotently(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v34.db'}")
    Base.metadata.create_all(engine)
    # Drop the index create_all already built, the same way other index
    # migration tests (e.g. _v29_performance_indexes' own suite) exercise
    # the ALTER against a table that predates it.
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_note_kind_archived_shelved"))
    with engine.begin() as conn:
        _v34_note_wall_index(conn)
    names = {ix["name"] for ix in inspect(engine).get_indexes("note")}
    assert "ix_note_kind_archived_shelved" in names
    # Running it again must not raise (CREATE INDEX IF NOT EXISTS).
    with engine.begin() as conn:
        _v34_note_wall_index(conn)


def test_note_model_carries_the_composite_index():
    names = {ix.name for ix in Note.__table__.indexes}
    assert "ix_note_kind_archived_shelved" in names


# -------------------------------------------------------------- finding 10


def test_guide_has_a_lists_section(client):
    html = client.get("/guide").text
    assert 'id="lists"' in html
    assert '>Lists<' in html
    assert 'href="#lists">Lists</a>' in html
    # The same partial the per-page help drawer already served (b-P1's own
    # repro: the content existed, guide.html just never included it).
    assert "headed sections you name yourself" in html


def test_guide_lists_entry_sits_between_bookmarks_and_projects(client):
    """Matches the sidebar's own sort_order (bookmarks 25, lists 27,
    projects 28) -- not load-bearing for the fix itself, just keeping the
    jump bar in the same order the owner sees in the nav. Scoped to start at
    `<nav class="guide-toc"` itself: the page's own SIDEBAR is also a `<nav>`
    (`_sidebar.html`) and renders first, so a bare `html.index("</nav>")`
    would find its closing tag instead of the guide's jump bar's."""
    html = client.get("/guide").text
    start = html.index('<nav class="guide-toc"')
    toc = html[start:html.index("</nav>", start)]
    assert toc.index("#bookmarks") < toc.index("#lists") < toc.index("#projects")
