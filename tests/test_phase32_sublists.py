"""Sub-bullets: Tab nests, Shift+Tab comes back out, and the result is markup
a spec actually describes.

The editing half lives in notes.js (Tab -> execCommand indent inside a list)
and round-trips through serializeList. What is testable here is the other half:
that the renderer emits a nested list as a CHILD of the item it hangs under.
<ul> and <ol> admit no element but <li>, and this used to park the sub-list
next to its parent instead -- markup browsers tolerate, every strict parser
does not, and which had already cost one silent data-loss bug (see the comment
in serializeList about indented items vanishing on autosave).
"""

from __future__ import annotations

import re

from app.services.markdown import render


def _child_of_li(html: str) -> bool:
    """True when no list opens immediately after a closed item."""
    flat = re.sub(r"\s+", "", html)
    return "</li><ul>" not in flat and "</li><ol>" not in flat


# ------------------------------------------------------------------ nesting


def test_a_sub_bullet_is_nested_inside_its_parent_item():
    html = render("- parent\n  - child")
    assert _child_of_li(html)
    assert re.sub(r"\s+", "", html) == "<ul><li>parent<ul><li>child</li></ul></li></ul>"


def test_three_levels_nest_and_unwind_in_order():
    html = re.sub(r"\s+", "", render("- a\n  - b\n    - c\n- d"))
    assert html == (
        "<ul><li>a<ul><li>b<ul><li>c</li></ul></li></ul></li><li>d</li></ul>"
    )


def test_coming_back_out_a_level_closes_only_what_it_should():
    """Shift+Tab's server-side counterpart: the outdented item is a sibling of
    the one it was nested under, not of its grandparent."""
    html = re.sub(r"\s+", "", render("- a\n  - b\n    - deep\n  - back"))
    assert html == (
        "<ul><li>a<ul><li>b<ul><li>deep</li></ul></li><li>back</li></ul></li></ul>"
    )


def test_an_ordered_sub_list_nests_the_same_way():
    assert _child_of_li(render("1. a\n  1. b"))


def test_switching_marker_at_one_depth_stays_inside_the_same_item():
    """A bulleted and a numbered sub-list under one parent are both that
    parent's children -- the <li> is not closed and reopened between them."""
    html = re.sub(r"\s+", "", render("- a\n  - b\n  1. c"))
    assert html == "<ul><li>a<ul><li>b</li></ul><ol><li>c</li></ol></li></ul>"


def test_any_consistent_indent_width_nests():
    for pad in ("  ", "    ", "\t"):
        assert _child_of_li(render(f"- a\n{pad}- b")), pad


# ------------------------------------------------------------- not over-nesting


def test_a_flat_list_gains_no_nesting():
    assert re.sub(r"\s+", "", render("- a\n- b")) == "<ul><li>a</li><li>b</li></ul>"


def test_two_lists_separated_by_a_blank_line_stay_separate():
    html = re.sub(r"\s+", "", render("- a\n\n- b"))
    assert html == "<ul><li>a</li></ul><ul><li>b</li></ul>"


def test_a_list_following_a_paragraph_does_not_nest_into_it():
    assert _child_of_li(render("some words\n\n- a\n  - b"))


# ------------------------------------------------------------------ checkboxes


def test_a_nested_task_keeps_its_own_source_index():
    """The index is what maps a click back to a line, and nesting must not
    renumber anything -- ticking the sub-task has to tick the sub-task."""
    html = render("- [ ] top\n  - [ ] nested\n- [ ] last")
    assert _child_of_li(html)
    assert re.findall(r'data-task="(\d+)"', html) == ["0", "1", "2"]


def test_ticking_a_nested_task_edits_the_nested_line(client, session):
    from app.services import notes as notes_svc

    note = notes_svc.create_note(session, body="- [ ] top\n  - [ ] nested\n- [ ] last")
    session.commit()
    notes_svc.toggle_task(session, note, 1)
    session.commit()
    assert note.body == "- [ ] top\n  - [x] nested\n- [ ] last"


def test_a_nested_list_under_a_task_is_not_laid_out_beside_it():
    """In normal flow a sub-list is a block child and lands under its parent's
    text on its own. The flex layout that once needed a wrap rule for this is
    gone -- and must stay gone: WebKit picks what Enter splits by LAYOUT, and
    a flex task <li> made iOS Safari split the text span instead of the item,
    putting the new line beside the old one instead of below it."""
    css = open("app/static/app.css").read()
    for scope in (".note-tile-body", ".note-rich"):
        assert f"{scope} li.note-task > ul" in css
    for rule in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if "li.note-task" in rule[0]:
            assert "flex" not in rule[1]


# ------------------------------------------------------------------ end to end


def test_a_nested_list_survives_a_save_and_re_render(client, session):
    """What the editor serializes is what the renderer takes back."""
    body = "- parent\n  - child\n    - grandchild\n- second"
    client.post("/api/v1/notes", json={"body": body})
    stored = client.get("/api/v1/notes?q=grandchild").json()[0]["body"]
    assert stored == body
    assert _child_of_li(render(stored))
