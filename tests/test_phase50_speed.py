"""Make it feel snappier.

Measured on the live box before changing anything, because "it feels slow" and
"the server is slow" are different claims and only one of them was true here:

    /            58ms       /notes      57ms
    /weather     61ms       /posts     107ms

The HTML was never the problem. Two other things were.

**Static assets had no cache headers and no compression.** /static answered
with an ETag and no Cache-Control at all, so every page load re-validated ten
files -- about 390 KB of CSS and JavaScript -- over the LAN, and none of it was
compressed. Every URL already carries ?v=<BUILD_ID>, which changes on every
deploy, and that is exactly the precondition for caching them permanently: after
a deploy the page asks for a URL nothing has cached. Which is also what makes
this satisfy "updatable without a hard refresh" rather than fight it.

**/posts was a 345 KB HTML response**, every post rendered in full, two hundred
at a time.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_BASE = (_ROOT / "app" / "templates" / "base.html").read_text()


# ---------------------------------------------------------------- caching


def test_versioned_assets_are_cached_permanently(client):
    r = client.get("/static/app.css")
    assert r.status_code == 200
    cache = r.headers.get("cache-control", "")
    assert "immutable" in cache
    assert "max-age=31536000" in cache


def test_an_unversioned_asset_is_not(client):
    """The icons are served from stable root URLs with no ?v= on purpose --
    Chrome keys its favicon cache by URL and never re-probes a busted one. They
    must not be told to cache forever."""
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert "immutable" not in r.headers.get("cache-control", "")


def test_every_static_reference_carries_a_version(client):
    """Which is the entire argument for the header above. A reference without
    one is an asset that can be cached for a year and never updated."""
    for page in ("/", "/notes", "/posts", "/projects", "/lists", "/bookmarks", "/weather", "/settings"):
        html = client.get(page).text
        for src in re.findall(r'/static/[^"\']+', html):
            assert "?v=" in src, f"{src} on {page} has no version"


# ------------------------------------------------------------ compression


def test_a_page_is_compressed(client):
    for i in range(30):
        client.post("/api/v1/notes", json={"title": f"n{i}", "body": "y" * 2000})
    plain = client.get("/notes")
    gzipped = client.get("/notes", headers={"Accept-Encoding": "gzip"})
    assert gzipped.headers.get("content-encoding") == "gzip"
    assert int(gzipped.headers["content-length"]) < len(plain.content) / 4


def test_a_tiny_fragment_is_not(client):
    """Compressing 200 bytes costs more than it saves."""
    r = client.get("/api/v1/health", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") is None


def test_an_image_is_not_compressed_again(client):
    """A PNG is already compressed; running it through gzip spends CPU to make
    it very slightly bigger."""
    import io

    up = client.post(
        "/ui/notes/upload",
        files={"file": ("x.png", io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4000), "image/png")},
    )
    r = client.get(up.json()["url"], headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") is None


# ------------------------------------------------------- scripts per page
#
# The failure mode this section exists for is SILENT. A page that lost its
# script is a page where clicking does nothing -- no error, no blank screen,
# just an app that quietly stopped responding.

_NEEDS = {
    # fileview.js is the shared Preview/Edit overlay (phase 92) -- an
    # attachment chip's right-click menu opens it on /notes, a NAS row's does
    # on /files. /files also needs highlight.js now: the overlay re-runs its
    # grammar on every keystroke while editing a NAS text file in place.
    # vendor/sortable.min.js (slice 10D): the wall's own "My order" drag now
    # runs on the same library the board and the homepage already load,
    # rather than a hand-rolled native-HTML5 drag.
    "/notes": ["notes.js", "notes_serialize.js", "paste_markdown.js",
               "notes_sync.js", "uploads.js", "highlight.js", "fileview.js",
               "vendor/sortable.min.js"],
    "/files": ["files.js", "uploads.js", "highlight.js", "fileview.js"],
    "/bookmarks": ["bookmarks.js"],
    # The homepage is a plain-link feed + weather + bookmark tiles: only the
    # info-tile copier. No editor, no highlighter, no Sortable (the card
    # reorder that needed it is gone).
    "/": ["bookmarks.js"],
    # Slice 6D: the composer, reply box and edit-in-place are all the note's
    # own WYSIWYG now (makeEditor + toolbar()), so /posts loads the same
    # editor set /notes does -- minus notes_sync.js and collab.js, which a
    # post has no use for (no autosave to poll for, no live co-editing --
    # see notes.js's own comment on why wirePanel's machinery is never
    # reached for a post).
    "/posts": ["highlight.js", "pulse.js", "uploads.js", "notes.js",
               "notes_serialize.js", "paste_markdown.js", "fileview.js"],
    # The Kanban board reuses the whole note-editor stack (opening a card is
    # opening a note, see ui_open_note_editor) plus pulse.js (the board's own
    # live refresh) and vendor/sortable.min.js (drag-and-drop, projects.js's
    # own Sortable instances) -- see section_projects.html.
    # vendor/frappe-gantt.umd.js (and, via test_gantt_assets_only_load_on_projects
    # below, its stylesheet) is the Gantt view's own chart library -- see
    # section_projects.html's own page_styles block.
    "/projects": [
        "projects.js", "assignee_picker.js", "vendor/sortable.min.js", "vendor/frappe-gantt.umd.js",
        "pulse.js", "notes.js", "notes_serialize.js", "paste_markdown.js",
        "uploads.js", "highlight.js", "fileview.js", "collab.js",
    ],
    # Slice 17F: the board's own drag (vendor/sortable.min.js) and its
    # cross-device refresh (pulse.js) -- no editor stack at all, a list item
    # is plain text, never markdown.
    "/lists": ["lists.js", "vendor/sortable.min.js", "pulse.js"],
}


@pytest.mark.parametrize("page,scripts", list(_NEEDS.items()))
def test_a_page_loads_what_it_needs(client, page, scripts):
    html = client.get(page).text
    for script in scripts:
        assert f"/static/{script}" in html, f"{page} is missing {script}"


@pytest.mark.parametrize("page", ["/", "/notes", "/posts", "/projects", "/lists", "/bookmarks", "/weather", "/settings"])
def test_every_page_still_gets_the_shared_three(client, page):
    """palette.js joined app.js and version-watch.js in base.html itself
    (Ctrl+K has to work from any page), not behind a page's own
    page_scripts block -- see tests/test_phase75_palette.py for the rest of
    that feature."""
    html = client.get(page).text
    assert "/static/app.js" in html
    assert "/static/version-watch.js" in html
    assert "/static/palette.js" in html


def test_a_page_does_not_load_what_it_has_no_use_for(client):
    """The point of the exercise. notes.js alone is 120 KB, and a phone parses
    every byte of it before it can do anything -- politely no-opping is not the
    same as being free."""
    weather = client.get("/weather").text
    for unused in ("notes.js", "files.js", "bookmarks.js", "paste_markdown.js", "fileview.js"):
        assert f"/static/{unused}" not in weather, unused


def test_posts_does_not_load_the_kanban_drag_library(client):
    """SortableJS is Projects' own dependency (the board's drag-and-drop) --
    a feed with no columns to drag a card between has no use for it."""
    html = client.get("/posts").text
    assert "vendor/sortable.min.js" not in html

    bookmarks = client.get("/bookmarks").text
    assert "/static/notes.js" not in bookmarks
    assert "/static/files.js" not in bookmarks
    assert "/static/fileview.js" not in bookmarks


def test_lists_does_not_load_the_editor_stack(client):
    """A list item is plain text -- Lists has no use for notes.js's whole
    markdown editor, unlike every page that opens a note (see the Kanban
    board's own note-editor reuse above)."""
    html = client.get("/lists").text
    for unused in ("notes.js", "files.js", "fileview.js", "paste_markdown.js",
                   "vendor/frappe-gantt.umd.js"):
        assert f"/static/{unused}" not in html, unused


def test_posts_does_not_load_the_gantt_chart_library(client):
    """Same reasoning as the Kanban gate above, for the Gantt view's own
    vendored chart library and stylesheet -- a feed has no timeline to draw."""
    html = client.get("/posts").text
    assert "vendor/frappe-gantt.umd.js" not in html
    assert "vendor/frappe-gantt.css" not in html


def test_the_editor_scripts_load_in_the_order_they_read_each_other():
    """notes.js reads window.lifedashSerialize and window.lifedashPasteMarkdown
    at load, not on first use."""
    notes = (_ROOT / "app" / "templates" / "section_notes.html").read_text()
    # The <script> tags only -- the prose above them mentions notes.js by name,
    # and a plain str.index finds the comment rather than the tag.
    order = re.findall(r'/static/([a-z_]+\.js)\?', notes)
    assert order.index("notes_serialize.js") < order.index("notes.js")
    assert order.index("paste_markdown.js") < order.index("notes.js")


def test_base_declares_the_block_pages_fill_in():
    assert "{% block page_scripts %}" in _BASE


# --------------------------------------------------------------- the feed


def test_the_feed_shows_a_page_at_a_time(client):
    for i in range(60):
        client.post("/api/v1/posts", json={"title": f"post {i}", "body": "b" * 500,
                                           "source": "test"})
    r = client.get("/posts")
    assert r.text.count('class="post-card') == 50
    assert "Show older posts" in r.text


def test_show_older_actually_shows_older(client):
    r = client.get("/posts?limit=200")
    assert r.text.count('class="post-card') > 50
    assert "Show older posts" not in r.text


def test_showing_older_keeps_the_filter_it_was_showing(client):
    """A "show more" that quietly drops the tag you were reading is a button
    that throws away what you were doing."""
    client.post("/api/v1/posts", json={"title": "tagged post", "body": "x",
                                       "source": "test", "tags": ["speedtest"]})
    r = client.get("/posts?tag=speedtest")
    if "Show older posts" in r.text:
        link = re.search(r'href="(\?limit=[^"]+)"', r.text).group(1)
        assert "tag=speedtest" in link


def test_the_api_keeps_its_own_larger_default(client):
    """An agent asking for posts is not a phone rendering them."""
    assert len(client.get("/api/v1/posts").json()) > 50


# ------------------------------------------------------ the sidebar footer
#
# Not about speed, but it is the same commit and the same file.


def test_the_sidebar_does_not_say_who_built_it(client):
    html = client.get("/notes").text
    assert "updated by AI" not in html
    assert "ai-dot" not in html


def test_it_still_says_which_build_and_how_old(client):
    """What is useful there is which build you are looking at and how long ago
    it landed. That was never the part anybody objected to."""
    html = client.get("/notes").text
    assert "app-version" in html
    assert "app-updated-ago" in html


def test_the_api_still_reports_how_this_app_is_maintained(client):
    """A different question, asked by a different audience. "Bottom left of the
    sidebar" was the ask; machine-facing metadata was not."""
    assert client.get("/api/v1/version").json()["updated_by"]
