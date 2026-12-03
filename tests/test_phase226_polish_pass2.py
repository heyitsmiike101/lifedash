"""Regression tests for round 2 of the polish pass (worktree ui-polish-2,
2026-09-28), covering five findings from a live Chrome review:

1. Trash/Archive views (`/notes?archived=1`, `/notes?shelf=1`, `/posts?archived=1`,
   `/lists?trashed=1`, `/lists?archived=1`) kept the plain section h1/<title>
   with nothing naming which view was open (Nielsen #1 -- visibility of
   system status). Each now appends " · Trash" / " · Archive" / " · Archived"
   to both the <h1> and <title>, matching that view's own button wording
   (Notes: "Archive"; Lists: "Archived"; all three: "Trash").
2. The post thread page (`/posts?post=<id>`) showed the post's title twice:
   once as the page's own <h1> (section_post_thread.html) and again as
   post_card.html's own `<h2 class="post-title">` immediately below it. The
   card's `<h2>` is now suppressed on the thread page only (`thread` is
   already threaded through this shared partial for other conditionals) --
   the wall's teaser card is unchanged.
3. Lists Trash's empty state rendered as two separate `<p class="list-empty">`
   siblings directly inside the tile grid, so the CSS agent's per-tile grid
   gap put "Trash is empty." and its explanation in two different grid cells
   instead of reading as one message. Wrapped in a single `<div class="list-empty">`
   (CSS agent asked to span the grid row -- see report).
4. The weather "Next 24 hours" curve caption read "89° high73° low" with no
   separator: `.wx-curve-scale`'s flex row leans on `justify-content:
   space-between`, but `.wx-curve-label`'s own `margin-right: auto` eats the
   row's remaining space first, leaving zero gap between the two sibling
   spans. Merged into one span with a literal " · " separator that no
   sibling's margin can swallow.
5. The note/post editor toolbar (shared by notes and posts) used bare
   unicode characters as icons for Paragraph, Bulleted list, To-do list,
   Outdent, Indent, Quote, and Code block -- banned by craft-floor. Replaced
   with inline SVGs in the same family the sidebar's own `.nav-icon`
   data-icon glyphs use (viewBox 0 0 24 24, stroke="currentColor",
   stroke-width 2, round caps/joins), sized by the `.note-toolbar-icon`
   class the toolbar's own Attach button already established. B/I/S and
   H1-H3 stay as styled letterforms (they already read as their own result);
   Link/Img stay as text (the family has no generic link/image glyph).
   Every button in the toolbar now carries a matching `aria-label` (not just
   `title`).
"""

from __future__ import annotations

import re


# ---------------------------------------------------- 1: trash/archive titles


def test_notes_trash_view_names_itself_in_the_heading_and_title(client):
    html = client.get("/notes?archived=1").text
    assert re.search(r"<title>[^<]*Trash[^<]*</title>", html), html[:400]
    assert re.search(r"<h1>[^<]*Trash[^<]*</h1>", html), "h1 should say Trash"


def test_notes_archive_view_names_itself_in_the_heading_and_title(client):
    html = client.get("/notes?shelf=1").text
    assert re.search(r"<title>[^<]*Archive[^<]*</title>", html)
    assert re.search(r"<h1>[^<]*Archive[^<]*</h1>", html)


def test_notes_live_view_keeps_the_plain_heading(client):
    html = client.get("/notes").text
    m = re.search(r"<h1>([^<]*)</h1>", html)
    assert m and m.group(1).strip() == "Notes"


def test_posts_trash_view_names_itself(client):
    html = client.get("/posts?archived=1").text
    assert re.search(r"<title>[^<]*Trash[^<]*</title>", html)
    assert re.search(r"<h1>[^<]*Trash[^<]*</h1>", html)


def test_lists_trash_view_names_itself(client):
    html = client.get("/lists?trashed=1").text
    assert re.search(r"<title>[^<]*Trash[^<]*</title>", html)
    assert re.search(r"<h1>[^<]*Trash[^<]*</h1>", html)


def test_lists_archived_view_names_itself(client):
    html = client.get("/lists?archived=1").text
    assert re.search(r"<title>[^<]*Archived[^<]*</title>", html)
    assert re.search(r"<h1>[^<]*Archived[^<]*</h1>", html)


def test_lists_live_view_keeps_the_plain_heading(client):
    html = client.get("/lists").text
    m = re.search(r"<h1>([^<]*)</h1>", html)
    assert m and m.group(1).strip() == "Lists"


# ---------------------------------------------------- 2: post thread title


def test_post_thread_page_shows_the_title_only_once(client, session):
    r = client.post(
        "/ui/posts", data={"title": "Only Once", "body": "hello"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code < 400
    html = client.get("/posts").text
    m = re.search(r'id="post-(\d+)"[^>]*>.*?Only Once', html, flags=re.S)
    assert m, "couldn't find the new post on the wall"
    post_id = m.group(1)

    thread_html = client.get(f"/posts?post={post_id}").text
    # The page's own <h1> carries the title...
    assert re.search(r"<h1>\s*Only Once\s*</h1>", thread_html)
    # ...and the card's own <h2 class="post-title"> must not repeat it.
    assert '<h2 class="post-title">Only Once</h2>' not in thread_html


def test_post_wall_teaser_card_still_shows_its_own_title(client):
    r = client.post(
        "/ui/posts", data={"title": "Wall Teaser Title", "body": "hello"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code < 400
    wall_html = client.get("/posts").text
    assert '<h2 class="post-title">Wall Teaser Title</h2>' in wall_html


# ---------------------------------------------------- 3: lists trash empty


def test_lists_trash_empty_state_is_a_single_block(client):
    html = client.get("/lists?trashed=1").text
    assert "Trash is empty." in html
    # Both lines now live inside ONE .list-empty element instead of two
    # sibling <p class="list-empty"> tiles in the grid.
    assert html.count('class="list-empty"') == 1, (
        "the trash empty state should be one wrapper, not two grid siblings"
    )
    m = re.search(r'<div class="list-empty">(.*?)</div>', html, flags=re.S)
    assert m, "expected a single <div class=\"list-empty\"> wrapper"
    assert "Trash is empty." in m.group(1)
    assert "before they're gone for good" in m.group(1)


# ---------------------------------------------------- 4: weather caption


def _strip_jinja_comments(text: str) -> str:
    """Drop `{# ... #}` blocks before scanning markup -- this codebase's own
    template comments explain a fix in prose (including, sometimes, the
    literal broken/banned string being fixed), and that prose isn't the
    markup a regression test should be reading."""
    return re.sub(r"\{#.*?#\}", "", text, flags=re.S)


def test_weather_hourly_caption_has_a_separator_between_high_and_low():
    fields = (
        __import__("pathlib").Path("app/templates/partials/hourly_forecast.html").read_text()
    )
    m = re.search(r"<span>\{\{ curve\.high \}\}.*?</span>", fields)
    assert m, "couldn't find the curve high/low caption span"
    assert "&middot;" in m.group(0)
    assert m.group(0) == "<span>{{ curve.high }}&deg; high &middot; {{ curve.low }}&deg; low</span>"


# ---------------------------------------------------- 5: toolbar icons


_FIELDS = __import__("pathlib").Path(
    "app/templates/partials/note_fields.html"
).read_text()
_FIELDS_MARKUP = _strip_jinja_comments(_FIELDS)


def test_toolbar_no_longer_uses_bare_glyphs_for_these_buttons():
    banned = ("&para;", "&bull;", "&#9744;", "&#8592;", "&#8594;", "&ldquo;")
    for glyph in banned:
        assert glyph not in _FIELDS_MARKUP, f"{glyph} should have been replaced with an SVG icon"


def test_toolbar_icon_buttons_carry_an_svg_in_the_note_toolbar_icon_class():
    for data_md in ("text", "bullet", "task", "outdent", "indent", "quote", "codeblock"):
        idx = _FIELDS_MARKUP.find(f'data-md="{data_md}"')
        assert idx != -1, f"data-md={data_md} button not found"
        snippet = _FIELDS_MARKUP[idx: idx + 400]
        assert "note-toolbar-icon" in snippet, f"data-md={data_md} has no icon svg"
        # The button's own opening tag, attributes only -- up to its closing '>'.
        tag_end = snippet.index(">")
        assert "aria-label=" in snippet[:tag_end], (
            f"data-md={data_md} button lost its aria-label"
        )


def test_toolbar_letterform_buttons_are_unchanged_but_now_have_aria_labels():
    for data_md, letter in (("bold", "B"), ("italic", "I"), ("strike", "S")):
        idx = _FIELDS.find(f'data-md="{data_md}"')
        assert idx != -1
        snippet = _FIELDS[idx: idx + 200]
        assert f">{letter}<" in snippet or f">{letter}</" in snippet.replace(
            "<strong>", ""
        ).replace("<em>", "").replace("<s>", ""), snippet
        assert "aria-label=" in snippet

    for h in ("h1", "h2", "h3"):
        idx = _FIELDS.find(f'data-md="{h}"')
        assert idx != -1
        snippet = _FIELDS[idx: idx + 150]
        assert "aria-label=" in snippet


def test_link_and_image_buttons_stay_as_text_labels():
    # No icon in the sidebar's nav-icon family stands for a generic
    # link/image concept, so these stay text -- confirm they weren't
    # accidentally swapped to SVGs, and still carry aria-labels.
    for data_md, text in (("link", "Link"), ("image", "Img")):
        idx = _FIELDS.find(f'data-md="{data_md}"')
        assert idx != -1
        snippet = _FIELDS[idx: idx + 150]
        assert f">{text}<" in snippet
        assert "aria-label=" in snippet


def test_attach_button_icon_is_unchanged():
    idx = _FIELDS.find('data-md="attach"')
    assert idx != -1
    snippet = _FIELDS[idx: idx + 400]
    assert "note-toolbar-icon" in snippet
    assert 'aria-label="Attach a file"' in snippet
