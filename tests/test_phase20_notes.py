"""Phase 20 gate: the notes wall and its markdown renderer.

Two things are load-bearing here and both are about trust rather than features.

The renderer escapes its input **before** it builds a single tag, so a note can
never emit an element or an attribute the renderer did not construct itself.
That matters more than it looks: a note can be posted over the API by an agent,
and an agent that pasted a page it found on the internet into a note must not be
able to script this dashboard.

The markdown is stored as SOURCE and rendered on read. Storing rendered HTML
would mean a note could only ever be re-edited as HTML, and that is a one-way
door -- so there is a test that the body you get back is the body you typed.
"""

from __future__ import annotations

import base64

from app.models import Note, NoteAsset
from app.services import markdown as md
from app.services import notes as notes_svc

# A 1x1 PNG. Small enough to inline, real enough that a content-type check on
# the bytes would pass if one is ever added.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _note(client, body, **kw):
    r = client.post("/api/v1/notes", json={"body": body, **kw})
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ renderer


def test_headings_start_at_h2_so_a_body_cannot_outrank_the_title():
    html = md.render("# Big\n## Smaller")
    assert "<h2>Big</h2>" in html
    assert "<h3>Smaller</h3>" in html


def test_the_three_kinds_of_list():
    html = md.render("- one\n- two")
    assert html.count("<li>") == 2 and "<ul>" in html

    html = md.render("1. one\n2. two")
    assert "<ol>" in html and html.count("<li>") == 2

    html = md.render("- [ ] open\n- [x] done")
    assert html.count('type="checkbox"') == 2
    assert "checked" in html
    # Live now. It was disabled while there was nowhere to write the answer;
    # ticking one rewrites the stored markdown, so the box and the source can't
    # drift apart. Each carries its source position -- see toggle_task.
    assert "disabled" not in html
    assert 'data-task="0"' in html


def test_nested_lists_close_at_the_right_depth():
    html = md.render("- outer\n  - inner\n- outer again")
    assert html.count("<ul>") == 2
    assert html.count("</ul>") == 2


def test_emphasis_code_quotes_and_rules():
    assert "<strong>x</strong>" in md.render("**x**")
    assert "<em>x</em>" in md.render("*x*")
    # <s>, not <del>: the editor's own strikethrough command only knows how to
    # add and remove <s>/<strike>, so against a <del> it could turn the format
    # on and never off again. See the note in markdown.py.
    assert "<s>x</s>" in md.render("~~x~~")
    assert "<blockquote>" in md.render("> quoted")
    assert "<hr>" in md.render("---")
    assert "<pre" in md.render("```\ncode\n```")


def test_emphasis_inside_backticks_stays_literal():
    """Otherwise every note explaining a markdown syntax renders it instead."""
    html = md.render("use `**bold**` for bold")
    assert "<code>**bold**</code>" in html


def test_an_unclosed_fence_still_renders():
    """A half-typed note is the normal state of a note."""
    assert "<pre" in md.render("```\nstill typing")


# ------------------------------------------------------------------ escaping


def test_a_script_tag_in_a_note_is_text_not_a_script():
    html = md.render("<script>alert(1)</script>")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_an_event_handler_attribute_cannot_be_smuggled_in():
    html = md.render('<img src=x onerror="alert(1)">')
    assert "onerror" not in html or "&lt;img" in html
    assert "<img src=x" not in html


def test_javascript_urls_are_refused_in_links_and_images():
    """Refused rather than sanitised into a working link. The markdown stays on
    the page as literal text -- the note still reads correctly, it just isn't a
    link -- so the assertion is about the absence of an anchor, not about the
    absence of the word."""
    html = md.render("[click](javascript:alert(1))")
    assert "<a " not in html
    assert "href=" not in html

    html = md.render("![x](javascript:alert(1))")
    assert "<img" not in html


def test_data_urls_are_refused_too():
    html = md.render("![x](data:text/html;base64,PHNjcmlwdD4=)")
    assert "<img" not in html


def test_a_normal_link_gets_noopener_and_a_new_tab():
    html = md.render("[docs](https://example.com)")
    assert 'href="https://example.com"' in html
    assert 'rel="noopener noreferrer"' in html


def test_an_uploaded_image_path_is_allowed():
    html = md.render("![shot](/media/abc123.png)")
    assert '<img src="/media/abc123.png"' in html
    assert 'loading="lazy"' in html


# ---------------------------------------------------------------------- tags


def test_inline_tags_are_extracted_and_linked():
    assert md.extract_tags("a #homelab note about #Ops") == ["homelab", "ops"]
    html = md.render("a #homelab note")
    assert 'href="/notes?tag=homelab"' in html


def test_a_hash_inside_a_word_or_a_code_span_is_not_a_tag():
    assert md.extract_tags("wrote it in C# yesterday") == []
    assert md.extract_tags("`#notatag` but #real") == ["real"]


def test_a_url_fragment_is_not_a_tag():
    assert md.extract_tags("see https://example.com/page#section") == []


# ------------------------------------------------------------------ storage


def test_a_note_round_trips_as_markdown_source(client):
    """Stored as source, rendered on read. If this ever stored HTML the note
    could only be re-edited as HTML, which is a one-way door."""
    body = "# Title\n\n- a list\n- **bold** item"
    created = _note(client, body)
    assert created["body"] == body
    assert client.get(f"/api/v1/notes?q=bold")


def test_tags_come_from_the_body_and_the_tag_field_together(client):
    created = _note(client, "an idea #inbox", tags=["later", "#Msp"])
    assert created["tags"] == ["inbox", "later", "msp"]


def test_removing_a_tag_from_the_body_removes_it_from_the_note(client, session):
    created = _note(client, "first #alpha")
    assert "alpha" in created["tags"]

    r = client.patch(f"/api/v1/notes/{created['id']}", json={"body": "first, retagged #beta"})
    assert r.json()["tags"] == ["beta"], "tags are recomputed, not accumulated"


def test_the_wall_is_newest_first_with_pinned_on_top(client, session):
    a = _note(client, "older note for ordering")
    b = _note(client, "newer note for ordering")
    rows = notes_svc.list_notes(session)
    ids = [n.id for n in rows]
    assert ids.index(b["id"]) < ids.index(a["id"])

    client.patch(f"/api/v1/notes/{a['id']}", json={"pinned": True})
    session.expire_all()
    assert notes_svc.list_notes(session)[0].id == a["id"]


def test_editing_an_old_note_does_not_yank_it_to_the_top(client, session):
    """The wall is a feed of captures. Ordering by updated_at would make fixing
    a typo in a six-month-old note read as new activity."""
    old = _note(client, "an old thought")
    _note(client, "something since")
    client.patch(f"/api/v1/notes/{old['id']}", json={"body": "an old thought, fixed"})

    session.expire_all()
    assert notes_svc.list_notes(session)[0].id != old["id"]


def test_filtering_by_tag(client):
    _note(client, "tagged one #filterme")
    _note(client, "untagged one")
    hits = client.get("/api/v1/notes?tag=filterme").json()
    assert hits and all("filterme" in n["tags"] for n in hits)


def test_deleting_a_note(client, session):
    created = _note(client, "delete me")
    assert client.delete(f"/api/v1/notes/{created['id']}").status_code == 204
    session.expire_all()
    assert session.get(Note, created["id"]) is None
    assert client.delete(f"/api/v1/notes/{created['id']}").status_code == 404


# ------------------------------------------------------------------ uploads


def test_an_image_upload_returns_markdown_to_splice_in(client, session):
    r = client.post("/ui/notes/upload",
                    files={"file": ("shot.png", TINY_PNG, "image/png")})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["markdown"] == f"![shot]({data['url']})"

    # And it actually serves back.
    assert client.get(data["url"]).status_code == 200

    session.expire_all()
    filename = data["url"].rsplit("/", 1)[-1]
    from sqlalchemy import select
    asset = session.scalar(select(NoteAsset).where(NoteAsset.filename == filename))
    assert asset is not None and asset.original_name == "shot.png"


def test_the_stored_name_is_not_the_uploaded_name(client):
    """Two phone screenshots are both IMG_0001.png, and a name that came from
    outside has no business deciding a path on disk."""
    first = client.post("/ui/notes/upload",
                        files={"file": ("IMG_0001.png", TINY_PNG, "image/png")}).json()
    second = client.post("/ui/notes/upload",
                         files={"file": ("IMG_0001.png", TINY_PNG, "image/png")}).json()
    assert first["url"] != second["url"]
    assert "IMG_0001" not in first["url"]


def test_svg_is_refused(client):
    """An SVG is a document that can carry script, and these are served from the
    app's own origin."""
    r = client.post("/ui/notes/upload",
                    files={"file": ("x.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml")})
    assert r.status_code == 422


def test_a_traversal_attempt_is_a_404_not_a_file(client):
    for attempt in ("../lifedash.db", "..%2Flifedash.db", "....//lifedash.db", "nope.png"):
        assert client.get(f"/media/{attempt}").status_code == 404


def test_an_empty_upload_is_refused(client):
    r = client.post("/ui/notes/upload", files={"file": ("empty.png", b"", "image/png")})
    assert r.status_code == 422


# ----------------------------------------------------------------------- ui


def test_the_page_has_a_start_line_and_no_navigating_form(client):
    """The composer -- a title box, a body and a Save button -- is gone
    (phase 85: "Start a note" creates the row instantly and opens the same
    editor an existing note uses). What replaces it is one line."""
    r = client.get("/notes")
    assert r.status_code == 200
    assert "data-notes-start" in r.text
    assert 'method="post"' not in r.text


def test_posting_to_ui_notes_directly_returns_the_whole_wall(client):
    """/ui/notes itself is unaffected by the composer's removal -- an agent
    or a future control can still POST a fully-formed note in one request,
    same as always. Only the composer FORM that used to be the one caller of
    this route is gone (see phase 85)."""
    r = client.post("/ui/notes", data={"body": "typed into the box #wall"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert 'id="notes-wall"' in r.text
    assert "typed into the box" in r.text
    # The tag rail picks it up in the same response, so the counts can't lag.
    assert "wall" in r.text


def test_an_empty_ui_notes_post_is_a_no_op_not_an_error(client, session):
    from sqlalchemy import select
    before = len(session.scalars(select(Note)).all())
    r = client.post("/ui/notes", data={"body": "   "}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    session.expire_all()
    assert len(session.scalars(select(Note)).all()) == before


def test_opening_a_note_returns_the_modal_not_the_wall(client):
    """The modal is a sibling of #notes-wall, not a swap-in-place editor -- the
    wall's tiles are absolutely positioned by notes.js's masonry pass, and
    swapping a tile for an editor there would relayout every other note just to
    look at one of them."""
    created = _note(client, "edit me in a modal")
    opened = client.post(f"/ui/notes/{created['id']}/editing",
                         headers={"HX-Request": "true"})
    assert opened.status_code == 200
    assert 'id="notes-wall"' not in opened.text
    assert "note-modal-backdrop" in opened.text
    assert 'data-note-id="%d"' % created["id"] in opened.text
    # Toolbar buttons are expected; a Save/Cancel pair is not -- autosave means
    # there is nothing left for either of them to do.
    assert 'type="submit"' not in opened.text
    assert ">Save<" not in opened.text and ">Cancel<" not in opened.text


def test_the_modal_has_the_full_toolbar(client):
    """One macro (note_fields.html's toolbar()) renders the toolbar; this
    used to also be shared with the composer, which is gone as of phase 85 --
    the modal is now the only place that macro is ever called from a live
    page, so this just checks the modal has all of it."""
    created = _note(client, "formatting please")
    modal = client.post(f"/ui/notes/{created['id']}/editing",
                        headers={"HX-Request": "true"}).text

    for command in ("bold", "italic", "strike", "h1", "h2", "h3", "bullet", "number",
                    "task", "quote", "code", "link", "image"):
        assert f'data-md="{command}"' in modal, f"modal is missing {command}"
    # And the surface it acts on is the rendered note, not its markdown source.
    assert 'contenteditable="true"' in modal
    assert "note-rich" in modal


def test_no_editing_surface_is_a_raw_markdown_textarea(client):
    """The user should never see raw markdown. The modal is contenteditable
    over rendered HTML; the markdown only exists in the hidden field the tag
    widget uses and in the body notes.js serializes back out on save. (The
    wall itself has no editing surface at all any more -- see phase 85 --
    so there is nothing of the kind to check there.)"""
    created = client.post(
        "/api/v1/notes", json={"body": "## Heading\n\n**bold** text"}
    ).json()

    wall = client.get("/notes").text
    assert "<textarea" not in wall

    modal = client.post(f"/ui/notes/{created['id']}/editing",
                        headers={"HX-Request": "true"}).text
    assert "<textarea" not in modal
    assert 'contenteditable="true"' in modal
    assert "## Heading" not in modal, "markdown source must not be shown"
    assert "<h3>Heading</h3>" in modal
    assert "<strong>bold</strong>" in modal


def test_the_tag_entry_box_closes_before_the_available_tags(client):
    """The bordered field is for making a tag that doesn't exist yet; the
    buttons beside it are the ones that already do. One box around both read as
    though clicking a chip was editing the text.

    Checked against the modal rather than the bare wall: the wall itself has
    no tag field of its own any more (the composer that used to carry one is
    gone, see phase 85) -- the widget only shows up once a note is open."""
    created = _note(client, "tagged up #already")
    wall = client.post(f"/ui/notes/{created['id']}/editing",
                       headers={"HX-Request": "true"}).text

    row = wall[wall.index("tag-row"):]
    row = row[:row.index("</div>", row.index("tag-chips"))]
    entry_box = row[row.index('class="tag-input"'):row.index("tag-chips")]
    assert "tag-input-entry" in entry_box, "the entry lives inside the box"
    assert "</div>" in entry_box, "and the box closes before the chips start"


def test_pinning_from_the_ui_toggles(client, session):
    created = _note(client, "pin me from the ui")
    client.post(f"/ui/notes/{created['id']}/pin", headers={"HX-Request": "true"})
    session.expire_all()
    assert session.get(Note, created["id"]).pinned is True

    client.post(f"/ui/notes/{created['id']}/pin", headers={"HX-Request": "true"})
    session.expire_all()
    assert session.get(Note, created["id"]).pinned is False


def test_a_filter_survives_a_write(client):
    """Saving a note while filtered to a tag must come back to that same filter,
    not silently dump you on the unfiltered wall."""
    _note(client, "already here #keepfilter")
    r = client.post("/ui/notes",
                    data={"body": "written while filtered #keepfilter", "tag": "keepfilter"},
                    headers={"HX-Request": "true"})
    assert "written while filtered" in r.text
    assert "already here" in r.text


def test_notes_has_no_sidebar_badge(client):
    """A wall you write yourself is never unread; a count next to it would only
    ever be a count of your own typing."""
    _note(client, "a note that must not raise a badge")
    r = client.get("/")
    assert 'id="sidebar-badge-notes"' in r.text          # the element exists...
    assert 'id="sidebar-badge-notes" class="badge badge-empty"' in r.text  # ...and stays empty


def test_the_homepage_shows_recent_notes_and_opens_them(client):
    """A summary of every page includes this one. The square is a link to the
    NOTE, not just to the wall it is on -- which is what ?note= is for."""
    _note(client, "belongs on the homepage")
    html = client.get("/").text
    assert "belongs on the homepage" in html
    assert 'href="/notes?note=' in html


# ------------------------------------------------------------ tag chip input


def test_every_tag_field_uses_the_chip_control(client):
    """The editor and the device setting both get the same control -- a tag
    you added is a button you can see and remove, not a substring to edit.
    (The composer used to be a third; it's gone as of phase 85, and the bare
    wall itself carries no tag field at all any more.)"""
    wall = client.get("/notes").text
    assert wall.count("data-tag-input") == 0

    created = client.post("/api/v1/notes", json={"body": "x"}).json()
    modal = client.post(f"/ui/notes/{created['id']}/editing",
                        headers={"HX-Request": "true"}).text
    assert modal.count("data-tag-input") == 1
    assert 'name="tags"' in modal

    settings = client.get("/settings").text
    assert "data-tag-input" in settings
    assert 'name="hidden_note_tags"' in settings


def _data_available(html: str) -> str:
    """The full space-separated value of the first data-available="..." seen."""
    start = html.index('data-available="') + len('data-available="')
    return html[start:html.index('"', start)]


def test_currently_used_tags_are_offered_as_buttons(client, session):
    """The entry field is the only way to type a brand-new tag; every tag
    already in use anywhere shows up next to it as a click-to-add button,
    server-rendered into data-available so the JS never has to guess.

    Checked against a note's editor rather than the bare wall: the wall
    itself carries no tag field of its own any more (the composer that used
    to is gone as of phase 85)."""
    seeded = _note(client, "seed a live tag #reused")

    modal = client.post(f"/ui/notes/{seeded['id']}/editing", headers={"HX-Request": "true"}).text
    assert "reused" in _data_available(modal).split()

    settings = client.get("/settings").text
    assert "reused" in _data_available(settings).split()


def test_a_tag_with_no_notes_left_is_no_longer_available(client, session):
    """Available tags are computed live from what's actually in use -- delete
    every note carrying a tag and the button for it disappears. Nothing to
    "remake" server-side; typing it again just starts it over."""
    created = client.post("/api/v1/notes", json={"body": "one #onceonly"}).json()
    # A second, unrelated note whose own editor is what gets checked -- the
    # first one gets deleted partway through, and its own editor would 404
    # once it has.
    other = client.post("/api/v1/notes", json={"body": "just here to open an editor"}).json()

    modal = client.post(f"/ui/notes/{other['id']}/editing", headers={"HX-Request": "true"}).text
    assert "onceonly" in _data_available(modal).split()

    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})

    modal = client.post(f"/ui/notes/{other['id']}/editing", headers={"HX-Request": "true"}).text
    assert "onceonly" not in _data_available(modal).split()
    client.post(f"/ui/notes/{other['id']}/delete", headers={"HX-Request": "true"})


def test_note_tile_shows_its_own_tags_next_to_the_datetime(client):
    created = client.post("/api/v1/notes", json={"body": "tagged #footer #tags"}).json()
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{created["id"]}"'):]
    foot = tile[tile.index("note-tile-foot"):tile.index("</article>")]
    assert 'href="/notes?tag=footer"' in foot
    assert 'href="/notes?tag=tags"' in foot
    assert "note-when" in foot


def test_the_editor_has_a_tag_field_seeded_with_the_notes_tags(client, session):
    """It previously had none, so the only way to add a tag to an existing note
    was to type it into the body."""
    created = client.post(
        "/api/v1/notes", json={"title": "Editable", "body": "body #alpha #beta"}
    ).json()

    html = client.post(
        f"/ui/notes/{created['id']}/editing", headers={"HX-Request": "true"}
    ).text
    assert "data-tag-input" in html
    assert 'value="alpha beta"' in html

    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})


def test_the_hidden_input_still_posts_a_plain_string(client, session):
    """The chips are decoration over the same space-separated value every route
    already expected, so nothing server-side had to learn about them."""
    r = client.post(
        "/ui/notes",
        data={"body": "chip test", "title": "", "tags": "one two", "tag": "", "q": ""},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    from app.models import Note
    from sqlalchemy import select

    note = session.scalars(select(Note).order_by(Note.id.desc())).first()
    assert set(note.tags) >= {"one", "two"}
    client.post(f"/ui/notes/{note.id}/delete", headers={"HX-Request": "true"})


def test_a_tile_is_clickable_to_open(client):
    client.post("/api/v1/notes", json={"title": "Clickable", "body": "open me"})
    html = client.get("/notes").text
    # The pencil is still there for anyone who wants it; the tile-wide click is
    # wired in JS against this same control.
    assert 'hx-post="/ui/notes/' in html and "/editing" in html


# ----------------------------------------------------------- live checkboxes


def test_a_rendered_task_is_tickable_and_numbered():
    """It used to render disabled, which was right while there was nowhere to
    write the answer. Now there is."""
    from app.services.markdown import render

    html = render("- [ ] first\n- [x] second")
    assert "disabled" not in html
    assert 'data-task="0"' in html and 'data-task="1"' in html
    assert html.count("checked") == 1


def test_ticking_a_task_rewrites_the_stored_markdown(client, session):
    """The body is the note. A tick that only lived in the DOM would vanish on
    the next reload, which is worse than a checkbox that doesn't move."""
    from app.models import Note

    created = client.post(
        "/api/v1/notes", json={"title": "Chores", "body": "- [ ] milk\n- [ ] bread"}
    ).json()

    r = client.post(
        f"/ui/notes/{created['id']}/task",
        data={"index": 1, "tag": "", "q": ""}, headers={"HX-Request": "true"},
    )
    assert r.status_code == 200

    session.expire_all()
    note = session.get(Note, created["id"])
    assert note.body == "- [ ] milk\n- [x] bread"

    # And back off again.
    client.post(f"/ui/notes/{created['id']}/task",
                data={"index": 1}, headers={"HX-Request": "true"})
    session.expire_all()
    assert session.get(Note, created["id"]).body == "- [ ] milk\n- [ ] bread"

    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})


def test_a_task_inside_a_code_fence_is_not_counted(client, session):
    """`- [ ]` in a code block is text about a checkbox, not one -- and if the
    counting disagreed with the renderer the wrong line would flip."""
    from app.models import Note

    body = "```\n- [ ] not a task\n```\n- [ ] a real one"
    created = client.post("/api/v1/notes", json={"title": "Fenced", "body": body}).json()

    client.post(f"/ui/notes/{created['id']}/task",
                data={"index": 0}, headers={"HX-Request": "true"})
    session.expire_all()
    note = session.get(Note, created["id"])
    assert "- [ ] not a task" in note.body     # untouched inside the fence
    assert "- [x] a real one" in note.body

    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})


def test_an_index_with_no_task_is_rejected(client):
    created = client.post("/api/v1/notes", json={"body": "no tasks here"}).json()
    r = client.post(f"/ui/notes/{created['id']}/task", data={"index": 3})
    assert r.status_code == 422
    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})


# ------------------------------------------------------------ archive/delete


def test_delete_has_no_confirm_dialog_and_archives_instead(client, session):
    """The button still says Delete, but there's no browser confirm -- the undo
    IS the confirmation now, and it lives in the archive for 30 days."""
    from app.models import Note

    created = _note(client, "gone but not gone")
    wall = client.get("/notes").text
    tile = wall[wall.index(f'id="note-{created["id"]}"'):]
    assert "hx-confirm" not in tile.split("</article>")[0]

    r = client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "gone but not gone" not in r.text

    session.expire_all()
    note = session.get(Note, created["id"])
    assert note.archived is True
    assert note.archived_at is not None


def test_archived_note_can_be_restored(client, session):
    from app.models import Note

    created = _note(client, "restore me")
    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})

    archive = client.get("/notes?archived=1").text
    assert "restore me" in archive

    r = client.post(f"/ui/notes/{created['id']}/restore", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "restore me" not in r.text, "restoring leaves the archive view it was clicked from"

    session.expire_all()
    note = session.get(Note, created["id"])
    assert note.archived is False
    assert note.archived_at is None

    wall = client.get("/notes").text
    assert "restore me" in wall
    client.post(f"/ui/notes/{created['id']}/delete", headers={"HX-Request": "true"})


def test_expired_archives_are_purged_on_the_way_into_notes(client, session):
    from datetime import timedelta

    from app.models import Note, utcnow
    from app.services import notes as notes_svc

    created = _note(client, "should age out")
    note = session.get(Note, created["id"])
    notes_svc.archive_note(session, note.id)
    note.archived_at = utcnow() - timedelta(days=notes_svc.retention_days(session) + 1)
    session.commit()

    client.get("/notes")  # opportunistic purge, no cron in this app
    session.expire_all()
    assert session.get(Note, created["id"]) is None


def test_archive_view_has_no_start_line_or_tag_rail(client):
    _note(client, "in the archive #keep")
    archive = client.get("/notes?archived=1").text
    assert "data-notes-start" not in archive
    assert "note-tagrail" not in archive


# --------------------------------------------------- WYSIWYG escape syntax


def test_a_backslash_escaped_line_start_renders_as_literal_text():
    """Added for the modal editor's serializer: a paragraph that happens to
    start with '#' or '-' must round-trip as that literal text, not become a
    heading or a bullet the next time the note is rendered."""
    from app.services.markdown import render

    html = render("\\# not a heading\n\\- not a bullet")
    assert "<h" not in html
    assert "<li>" not in html
    assert "# not a heading" in html
    assert "- not a bullet" in html
    assert "\\" not in html, "the escaping backslash is consumed, never shown"


def test_every_block_starter_the_serializer_can_escape_is_decodable():
    """The escape class has to cover every character that can START a block,
    or the editor could emit an escape this can't undo and the backslash would
    show up in the rendered note. Digits ("1. text" as a sentence) and "_" (the
    ___ rule) were both missing."""
    from app.services.markdown import render

    for source, banned in (
        ("\\1. not a list", "<ol>"),
        ("\\> not a quote", "<blockquote>"),
        ("\\___", "<hr>"),
        ("\\* not a bullet", "<li>"),
        ("\\``` not a fence", "<pre>"),
    ):
        html = render(source)
        assert banned not in html, f"{source!r} was still parsed as a block"
        assert "\\" not in html, f"{source!r} leaked its escaping backslash"


def test_emphasis_at_the_start_of_a_line_is_not_a_block_and_needs_no_escape():
    """"**bold**" starts with "*" but is not a bullet -- the serializer used to
    escape it on the first character alone, which rendered correctly but wrote
    "\\**bold**" into the markdown an agent reads over the API."""
    from app.services.markdown import render

    assert "<strong>bold</strong>" in render("**bold** leads the line")
    assert "<li>" not in render("**bold** leads the line")


# ------------------------------------------------------- reading list (wrap)


def test_add_to_reading_list_creates_then_appends(client, session):
    from app.services import notes as notes_svc

    note = notes_svc.add_to_reading_list(session, title="Article one", url="https://x.test/1")
    session.commit()
    assert note.title == "Reading List"
    assert "[Article one](https://x.test/1)" in note.body

    same = notes_svc.add_to_reading_list(session, title="Article two", url="https://x.test/2")
    session.commit()
    assert same.id == note.id, "one standing note, appended to"
    session.expire_all()
    note = session.get(Note, note.id)
    assert "[Article one](https://x.test/1)" in note.body
    assert "[Article two](https://x.test/2)" in note.body


def test_add_to_reading_list_ignores_an_archived_list(client, session):
    """Archiving the reading list is how you clear it -- the next add starts a
    fresh one rather than silently resurrecting the archived note."""
    from app.services import notes as notes_svc

    old = notes_svc.add_to_reading_list(session, title="Old article", url=None)
    session.commit()
    notes_svc.archive_note(session, old.id)
    session.commit()

    fresh = notes_svc.add_to_reading_list(session, title="New article", url=None)
    session.commit()
    assert fresh.id != old.id
    assert "New article" in fresh.body
    assert "Old article" not in fresh.body


# ------------------------------------------------------------ getting back out


def test_the_note_editor_has_a_visible_way_to_close(client, session):
    """On a phone the modal panel is full-bleed -- there is no backdrop left to
    tap and no Escape key to press -- so without an explicit control an opened
    note is a room with no door. Backdrop-click and Escape are desktop-only
    affordances and neither is discoverable."""
    note = notes_svc.create_note(session, body="a note to open")
    session.commit()

    html = client.post(f"/ui/notes/{note.id}/editing").text
    assert "data-note-modal-close" in html
    # "Close", not "Done": autosave has already written everything back, so
    # there is nothing this button finishes. "Done" reads like the one that
    # commits, which makes leaving any other way feel like losing work.
    assert ">Close</button>" in html
    assert ">Done</button>" not in html


def test_the_close_control_stays_reachable_in_a_long_note():
    """Close must never be somewhere a long note can scroll it away to.

    Two different rooms, because the panel is two different things.

    On a PHONE it is the whole screen, there is no backdrop left to tap and
    no Escape key to press, so the exit has to stay on screen -- and it does,
    not by being sticky: the header scrolls away with the writing there
    (v1.27) and the TOOLBAR's own Close is what stays pinned.

    On a DESKTOP the header used to be sticky and floated over the note.
    Slice 12A stopped that ("when I scroll a note, the top bar shows over
    everything. this case should have the entire top scroll as one"), so the
    header's Close scrolls off the top of a long note along with the rest of
    the panel's top -- with Escape, a click on the backdrop around the panel,
    and one scroll back up all still there. What this asserts for desktop is
    therefore the shape rather than the pin: the header travels with the
    note, and nothing under it is a second scroller.
    """
    from pathlib import Path

    css = Path("app/static/app.css").read_text()

    # Desktop: the rule with its own line, outside every media block. Slice
    # 17A folded the standalone header into the title row itself
    # (.note-modal-titlebar) -- the shape this asserts (not sticky, travels
    # with the note) is unchanged, just renamed.
    desktop = css[css.index(".note-modal-titlebar {\n"):].split("}")[0]
    assert "position: sticky" not in desktop
    body_rule = css[css.index(".note-modal-body {\n"):].split("}")[0]
    assert "overflow: visible" in body_rule
    assert "max-height" not in body_rule

    # Phone: the panel itself does not scroll -- one box inside it does, and
    # the header is a sibling ABOVE that box rather than a row within it.
    panel = css[css.index(".note-modal-panel {\n    width: 100%"):]
    assert "overflow: hidden" in panel.split("}")[0]
    scroller = css[css.index(".note-modal-scroll {\n    display: block"):]
    scroller = scroller.split("}")[0]
    assert "overflow-y: auto" in scroller
    assert "overscroll-behavior: contain" in scroller


def test_the_tag_field_offers_autofill_without_restricting_to_it(client, session):
    """Free text WITH suggestions. A <select> could not do the first half, and
    showing every tag as a chip made unapplied ones look applied -- which is
    alarming to see on a note you are editing."""
    note = notes_svc.create_note(session, body="a note #alpha")
    session.commit()

    html = client.post(f"/ui/notes/{note.id}/editing").text
    assert "<datalist" in html
    assert 'list="tags-tag-options"' in html


def test_the_pin_control_is_not_a_colour_emoji(client, session):
    """Every other control on a tile is a monochrome glyph; one full-colour
    emoji among them read as a different kind of thing."""
    notes_svc.create_note(session, body="pin me")
    session.commit()
    html = client.get("/notes").text
    assert "\U0001F4CC" not in html, "the pushpin emoji is back"
    assert "&#9734;" in html or "☆" in html
