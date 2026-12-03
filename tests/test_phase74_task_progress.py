"""A note's checklist, summed on the outside of the tile.

task_progress() in app/services/notes.py counts the same `- [ ]` / `- [x]`
lines toggle_task() flips, reusing its _TASK_LINE pattern and its fenced-code
skip so the number on the tile can never disagree with what a click on a
checkbox would do. A note with no task lines gets no badge at all -- most
notes are never a checklist, and "0/0" on all of them would be noise.
"""

from __future__ import annotations

from app.services.notes import task_progress


# ------------------------------------------------------------- the helper


def test_a_note_with_no_tasks_is_none():
    assert task_progress("just some words") is None
    assert task_progress("") is None
    assert task_progress(None) is None


def test_a_note_with_only_prose_and_a_dash_bullet_is_none():
    # A plain `- ` bullet is not a task line -- no brackets, nothing to count.
    assert task_progress("- buy milk\n- walk the dog") is None


def test_mixed_done_and_open():
    body = "- [x] done one\n- [ ] still open\n- [x] done two"
    assert task_progress(body) == (2, 3)


def test_all_done():
    body = "- [x] a\n- [x] b\n- [x] c"
    assert task_progress(body) == (3, 3)


def test_all_open():
    body = "- [ ] a\n- [ ] b"
    assert task_progress(body) == (0, 2)


def test_uppercase_x_counts_as_done():
    # _TASK_LINE accepts [ xX] -- a task line ticked by hand with a capital X
    # (or pasted from somewhere else) must count exactly like a lowercase one.
    body = "- [X] shouted done\n- [ ] quiet one"
    assert task_progress(body) == (1, 2)


def test_task_lines_inside_a_fenced_code_block_are_ignored():
    body = (
        "- [ ] a real task\n"
        "```\n"
        "- [ ] this is example markdown, not a task\n"
        "- [x] neither is this\n"
        "```\n"
        "- [x] another real task\n"
    )
    assert task_progress(body) == (1, 2)


def test_nested_and_indented_tasks_are_counted():
    body = "- [x] parent\n  - [ ] child one\n  - [x] child two\n"
    assert task_progress(body) == (2, 3)


def test_star_and_plus_bullets_count_same_as_dash():
    # _TASK_LINE accepts -, * and + as the bullet character.
    body = "* [x] a\n+ [ ] b\n- [x] c"
    assert task_progress(body) == (2, 3)


# --------------------------------------------------------------- the wall


def _note(client, body, **kw):
    payload = {"title": "progress test", "body": body}
    payload.update(kw)
    return client.post("/api/v1/notes", json=payload).json()


def test_a_checklist_note_shows_its_badge_on_the_wall(client):
    note = _note(client, "- [x] a\n- [ ] b")
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note["id"]}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-progress" in tile
    assert "1/2" in tile
    assert "is-done" not in tile
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_plain_note_shows_no_badge(client):
    note = _note(client, "just some words, no checklist here")
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note["id"]}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-progress" not in tile
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_fully_checked_note_gets_the_done_class(client):
    note = _note(client, "- [x] a\n- [x] b\n- [x] c")
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note["id"]}"'):]
    tile = tile[:tile.index("</article>")]
    assert "note-tile-progress is-done" in tile
    assert "3/3" in tile
    client.delete(f"/api/v1/notes/{note['id']}")
