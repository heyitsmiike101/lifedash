"""Three small ones, all in the tag widget, all filed by the owner off the
same bug note.

1. The tag rail's active chip re-applied its own filter instead of clearing
   it -- the only way off a tag was the separate "All" chip up front.
2. Clicking a suggestion chip focused the entry box right after, and entry
   has a datalist -- so adding a tag by hand popped the browser's suggestion
   dropdown open over the chip you just clicked.
3. Picking a tag FROM that dropdown only filled entry.value; nothing
   committed it until a separator key or a blur, so a mouse-only pick left a
   tag sitting in the box looking added.
"""

from __future__ import annotations

import re
from pathlib import Path

NOTES_BODY = Path("app/templates/partials/notes_body.html").read_text(encoding="utf-8")
JS = Path("app/static/notes.js").read_text(encoding="utf-8")


def _note(client, body, **kw):
    r = client.post("/api/v1/notes", json={"body": body, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def _balanced(text: str, start: int) -> str:
    """The text from `start` through the matching close of the first `{` at
    or after it -- so an assertion about one handler cannot be satisfied by
    an identical line elsewhere in the file."""
    i = text.index("{", start)
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[start:j + 1]
    raise AssertionError("unbalanced braces")


# --------------------------------------------------------- 1. the active chip


def test_the_active_tag_chip_links_back_to_notes(client):  # noqa: F811 (fixture)
    _note(client, "an idea #filtertag")
    r = client.get("/notes?tag=filtertag")
    assert r.status_code == 200
    html = r.text

    # The chip for the active tag: find its <a ...> opening tag by its text
    # and check where it points, not just that "/notes" appears somewhere on
    # the page (the "All" chip already points there).
    m = re.search(r'<a class="chip[^"]*is-active[^"]*"[^>]*>#filtertag', html)
    assert m, "no active chip for #filtertag found"
    tag_open = html.rfind("<a ", 0, m.end())
    tag = html[tag_open:m.end()]
    assert 'href="/notes"' in tag
    assert 'href="/notes?tag=' not in tag


def test_the_template_source_has_the_conditional_href():
    """Belt and suspenders on the route test above: the branch has to exist
    in source, not just happen to render right for one tag name."""
    section = re.search(
        r"note-tagrail.*?{% endfor %}", NOTES_BODY, flags=re.S
    )
    assert section, "tag rail markup moved -- re-point this test"
    body = section.group(0)
    assert "'/notes' if active_tag == tag else" in body


# --------------------------------------------- 2. suggestion chip click stops


def test_the_suggestion_chip_click_handler_does_not_refocus_entry():
    start = JS.index('e.target.closest("[data-tag-suggestion]")')
    handler = _balanced(JS, JS.rindex("box.addEventListener", 0, start))
    assert "toggle(chip.dataset.tagSuggestion)" in handler
    assert "entry.focus()" not in handler


# ------------------------------------------ 3. a datalist pick commits itself


def test_a_datalist_pick_commits_on_input():
    start = JS.index('entry.addEventListener("input"')
    handler = _balanced(JS, start)
    assert "insertReplacementText" in handler
    assert "commit()" in handler


def test_ordinary_typing_is_excluded():
    """insertText (a keystroke) and the other single-character inputTypes must
    not take this path -- only a replacement (the datalist pick) or an event
    with no inputType at all (some engines' autofill)."""
    start = JS.index('entry.addEventListener("input"')
    handler = _balanced(JS, start)
    assert 'e.inputType &&' in handler or "e.inputType &&" in handler
    assert '!==' in handler
