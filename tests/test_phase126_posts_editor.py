"""Posts get the real editor (slice 6D).

The composer, the reply box and edit-in-place are all built on the same
WYSIWYG a note is (makeEditor + toolbar() -- see note_fields.html's rich_body
macro and notes.js's wirePostRich), instead of a plain markdown textarea.

This file covers the surface HOUSE_RULES and the slice brief both call out
explicitly: the markup shape (no textarea left in the composer or the boxes,
the toolbar and the contenteditable are really there), the doc adapter's
attributes on both a note panel and a post editor, the two new read-only JSON
routes the @mention/#tag autocomplete popover reads, and that edit-in-place
still refuses anyone but the owner. The actual keystroke-by-keystroke editor
behaviour (typing bold, a checklist, a live mention) is covered once, for
real, by the note editor's own WebKit checks plus tools/webkit/check_feed.mjs
-- there is exactly one editor, and it does not need proving twice.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey, Post
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc


@pytest.fixture(autouse=True)
def _empty_feed(client, session):
    """Same isolation as test_phase23_posts.py's own fixture -- the `client`
    fixture is session-scoped over one database, so posts would otherwise
    pile up across tests and every count/shape assertion here would depend on
    execution order.

    Takes `client` too, even though it never calls it directly: `client`
    is what actually runs the app's lifespan (migrations, `create_all`) --
    without it in this fixture's own signature, a test in this file that
    happens to need no fixture of its own (the markup-only checks below,
    which read a template straight off disk) could be the first one pytest
    ever sets up, and DELETE would run against a database nothing has
    created tables in yet.

    Also sweeps every ApiKey this module's own `_create_key` mints and puts
    both require-a-key toggles back to open -- same reset
    test_phase120_hardening.py's own `_clean_keys` does, for the same reason:
    api_keys_svc.create_key() flips both toggles ON the moment it mints the
    FIRST key the whole suite's shared database has ever seen, and a test
    file that mints one without resetting this locks every OTHER test in the
    shared session out of the open API for the rest of the run.
    """
    def _reset():
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()

    _reset()
    yield
    _reset()


def _create_key(client, *, handle: str, posts: str = "w"):
    """Same shape as test_phase120_hardening.py's own helper -- the UI's own
    key-creation form, not a JSON endpoint (there isn't one)."""
    data = {"name": "key", "actor_handle": handle, "actor_display_name": handle.title()}
    if "r" in posts:
        data["posts_r"] = "1"
    if "w" in posts:
        data["posts_w"] = "1"
    r = client.post("/ui/settings/api-keys", data=data, follow_redirects=False)
    assert r.status_code == 200, r.text
    match = re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text)
    assert match, r.text
    return match.group(1)


# ----------------------------------------------------------------- markup


def test_the_composer_is_the_real_editor_not_a_textarea(client):
    """No <textarea> left anywhere in the composer -- the body is
    .note-rich[contenteditable], wired by the same toolbar() macro a note
    uses (note_fields.html's rich_body)."""
    html = client.get("/posts").text
    start = html.index('id="post-composer"')
    end = html.index('data-pulse-url', start)   # posts_composer.html ends well before this marker
    composer = html[start:end]
    assert "<textarea" not in composer
    assert "post-rich-body note-rich" in composer
    assert 'contenteditable="true"' in composer
    assert "note-toolbar" in composer
    # The hidden field is what htmx actually submits -- see rich_body's own
    # comment on why the contenteditable itself carries no `name`.
    assert 'name="body"' in composer
    assert 'data-post-rich-hidden' in composer


def test_the_composer_toolbar_has_no_close_button(client):
    """Slice 9G: toolbar(close=False) is what rich_body (note_fields.html)
    passes for every composer/reply/edit-in-place surface -- the modal's
    phone-only Close (.note-toolbar-close) was bolted onto every toolbar()
    caller before this, which is what forced the composer's real buttons
    onto one unreachable scrolling line at a phone width (app.css's
    .post-rich .note-toolbar wraps them onto a second row now that nothing
    here needs the room the button used to eat)."""
    html = client.get("/posts").text
    start = html.index('id="post-composer"')
    end = html.index('data-pulse-url', start)
    composer = html[start:end]
    assert "note-toolbar-close" not in composer
    assert "data-note-toolbar-close" not in composer


def test_the_note_modal_toolbar_still_has_its_close_button():
    """Unchanged behaviour for the modal (test_phase102_mobile_toolbar.py
    covers this markup in detail) -- this just confirms the note_editor_modal
    partial's own toolbar() call still defaults to close=True. Slice 16A
    added a second keyword (hint=False, BRIEF item 5 -- the note editor's own
    hint line is gone, the post composer's is not) alongside it."""
    from pathlib import Path

    modal = (
        Path(__file__).resolve().parent.parent
        / "app" / "templates" / "partials" / "note_editor_modal.html"
    ).read_text(encoding="utf-8")
    assert "{{ fields.toolbar(hint=False) }}" in modal


def test_reply_and_edit_boxes_have_no_textarea_either(client, session):
    """A root post with at least one reply, so both the root's own reply/edit
    boxes and a reply's own reply/edit boxes are on the page at once."""
    client.post("/ui/posts", data={"body": "root post"}, headers={"HX-Request": "true"})
    post = session.scalar(select(Post).where(Post.body == "root post"))
    client.post(f"/ui/posts/{post.id}/reply", data={"body": "a reply"}, headers={"HX-Request": "true"})

    html = client.get("/posts").text
    assert "<textarea" not in html
    assert html.count('data-post-rich-input') >= 2   # the root's own edit + reply boxes
    # Every rich_body on the page -- reply box and edit-in-place both --
    # goes through the same toolbar(close=False) call now; none of them
    # should carry the modal-only Close button (slice 9G).
    assert "note-toolbar-close" not in html


def test_the_reply_toolbar_is_marked_compact(client):
    """The reply box gets the reduced toolbar (app.css hides the rest of the
    buttons for `.is-compact`) -- the root post's own edit box does not."""
    client.post("/ui/posts", data={"body": "a post to reply under"}, headers={"HX-Request": "true"})
    html = client.get("/posts").text
    assert 'post-rich is-compact' in html


# ------------------------------------------------------------- doc adapter


def test_a_note_panel_carries_the_note_shaped_doc_base(client, session):
    from app.services import notes as notes_svc

    note = notes_svc.create_note(session, title="t", body="b")
    session.commit()
    html = client.post(f"/ui/notes/{note.id}/editing", headers={"HX-Request": "true"}).text
    assert f'data-doc-base="/ui/notes/{note.id}"' in html
    assert 'data-doc-kind="note"' in html


def test_a_post_editor_carries_the_post_shaped_doc_base(client, session):
    client.post("/ui/posts", data={"body": "a root post"}, headers={"HX-Request": "true"})
    post = session.scalar(select(Post).where(Post.body == "a root post"))
    assert post is not None
    html = client.get(f"/posts?post={post.id}").text
    assert f'data-doc-base="/ui/posts/{post.id}"' in html
    assert 'data-doc-kind="post"' in html


def test_the_fresh_composer_names_where_a_post_is_headed(client):
    html = client.get("/posts").text
    assert 'data-doc-base="/ui/posts"' in html
    assert 'data-doc-kind="post"' in html


# ------------------------------------------------------------- round trip


def test_a_checklist_and_code_block_post_renders_back_correctly(client, session):
    """The exact shapes the composer's toolbar and the "[] " autoformat
    shortcut build -- see tests/test_phase35_roundtrip.py's own
    "post_shaped" case for the serializer half of this same guarantee."""
    body = (
        "- [ ] write the tests\n- [x] ship it\n\n"
        "```python\nprint('hi')\n```\n\n"
        "Ping @scout about #ops."
    )
    client.post("/ui/posts", data={"body": body}, headers={"HX-Request": "true"})
    post = session.scalar(select(Post).where(Post.body.like("%write the tests%")))
    assert post is not None

    html = client.get("/posts").text
    assert 'class="note-task"' in html or "note-task" in html
    assert "<pre" in html and "print" in html
    assert 'class="ai-mention"' in html
    assert 'data-handle="scout"' in html


# --------------------------------------------------------------- edit-in-place


def test_edit_box_never_carries_the_rendered_post_inline(client, session):
    """The box starts empty -- section_posts.html's edit-toggle fetches
    POST /ui/render on first open instead (never injecting the stored
    markdown as markup, see post_card.html's own comment on why). The raw
    markdown sits in an UNNAMED hidden field for that fetch to read, which is
    the one place it is allowed to appear verbatim in the page (same
    treatment a note's own edit box gave a plain textarea before this
    slice)."""
    client.post("/ui/posts", data={"body": "SECRETMARKER body text"}, headers={"HX-Request": "true"})
    post = session.scalar(select(Post).where(Post.body.like("%SECRETMARKER%")))
    html = client.get("/posts").text
    box = re.search(
        r'<div class="post-edit-box" data-post-edit-box="%d"[^>]*>(.*?)</form>' % post.id,
        html, re.S,
    )
    assert box, "edit box not found"
    # The raw markdown is present exactly once, as the unnamed hidden field's
    # value -- and the contenteditable itself (data-post-rich-input) starts
    # empty, not pre-filled with rendered HTML built from it.
    assert 'data-post-raw-body value="SECRETMARKER body text"' in box.group(1)
    rich_input = re.search(r'data-post-rich-input[^>]*>(.*?)</div>', box.group(1), re.S)
    assert rich_input and rich_input.group(1).strip() == ""


def test_only_owner_can_edit_a_post(client, session):
    plaintext = _create_key(client, handle="scribe")
    r = client.post("/api/v1/posts", json={"body": "an agent's own post"},
                     headers={"Authorization": f"Bearer {plaintext}"})
    assert r.status_code == 201
    post_id = r.json()["id"]

    r = client.post(f"/ui/posts/{post_id}/edit", data={"title": "", "body": "owner tries to edit"})
    assert r.status_code == 403


def test_ui_render_escapes_a_script_tag(client):
    """/ui/render (the same alias /ui/notes/render already answers) is what
    edit-in-place fetches to fill a reopened box -- see section_posts.html's
    edit-toggle. It must go through the real markdown pipeline, the same
    escape-first guarantee every other round trip in this app gets, never
    echo raw HTML back."""
    r = client.post("/ui/render", data={"markdown": "<script>alert(1)</script>"})
    assert r.status_code == 200
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text


# --------------------------------------------------------------- JSON routes


def test_actors_json_shape(client, session):
    actors_svc.get_or_create(session, "scout", display_name="Scout", kind="agent")
    session.commit()
    rows = client.get("/ui/actors.json").json()
    assert isinstance(rows, list) and rows
    handles = {r["handle"] for r in rows}
    assert "owner" in handles and "scout" in handles
    row = next(r for r in rows if r["handle"] == "scout")
    assert row["display_name"] == "Scout"
    assert row["kind"] == "agent"


def test_posts_tags_json_shape(client, session):
    client.post("/ui/posts", data={"body": "x #alpha #beta"}, headers={"HX-Request": "true"})
    tags = client.get("/ui/posts/tags.json").json()
    assert isinstance(tags, list)
    assert "alpha" in tags and "beta" in tags


def test_posts_tags_json_is_hidden_tag_aware(client, session):
    """Same rule _notes_context's own tag listing follows for a NOTE tag
    filter -- see ui.py's ui_posts_tags_json docstring for why this one, and
    not available_tags on the page itself, is the one that filters."""
    client.post("/ui/posts", data={"body": "x #secretproject"}, headers={"HX-Request": "true"})
    r = client.post("/ui/settings/device", data={"hidden_note_tags": "secretproject"})
    assert r.status_code == 200
    try:
        tags = client.get("/ui/posts/tags.json").json()
        assert "secretproject" not in tags
    finally:
        # `client` is session-scoped -- leaving this set would silently hide
        # tags from every test that runs after this one.
        client.post("/ui/settings/device", data={"hidden_note_tags": ""})
