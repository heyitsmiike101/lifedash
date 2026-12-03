"""The human guide: an in-app page at /guide explaining every section and
option in plain words, for a person -- not /api-docs, which is for an agent.

Same routing risk as every other literal path in ui.py (see
test_phase24_urls.py's own docstring): Starlette matches in registration
order with no static-beats-dynamic precedence, so /guide has to be declared
above section_page's bare "/{slug}" or a Section slugged "guide" (should one
ever exist) would swallow it silently. RESERVED_SLUGS is the other half of
that guard -- it stops a Section from claiming the slug in the first place.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.models import RESERVED_SLUGS

_ROOT = Path(__file__).resolve().parent.parent


def test_guide_page_loads(client):
    r = client.get("/guide")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_guide_is_reserved(client):
    assert "guide" in RESERVED_SLUGS


def test_guide_route_is_registered_before_the_slug_catch_all():
    """The regression test_phase24_urls.py exists for, applied to this route:
    read the source order rather than relying on a 200 alone, since a 200
    from section_page's own 404 page would still assert False downstream but
    only after a confusing failure elsewhere."""
    src = (_ROOT / "app" / "routers" / "ui.py").read_text()
    guide_pos = src.index('@router.get("/guide")')
    slug_pos = src.index('@router.get("/{slug}")')
    assert guide_pos < slug_pos, "/guide must be registered before /{slug}"


def test_guide_has_a_heading_per_major_section(client):
    r_text = client.get("/guide").text
    for heading in (
        "Home", "Weather", "Bookmarks", "Posts", "Notes", "Files",
        "Trash", "Settings", "Keyboard shortcuts",
    ):
        assert f">{heading}<" in r_text, f"guide is missing a heading for {heading}"


def test_guide_mentions_the_specific_features_asked_for(client):
    """Not just section headings -- the specific things the owner named:
    basin checkboxes and "Watching", the editor's slash menu/tables/tags/
    templates/history/reminders/split view, hidden tags, My order drag,
    Ctrl+K, @claude, and Files' select mode/drag-move/zip/preview."""
    text = client.get("/guide").text
    for term in (
        "basin", "Watching", "slash menu", "Tables", "idden tag",
        "template", "History", "eminder", "plit view", "browse",
        "My order", "Ctrl", "@claude", "Select mode", "zip",
        "Preview", "hide",
    ):
        assert term in text, f"guide never mentions {term!r}"


def test_guide_is_off_the_sidebar(client):
    """Furniture, like /api-docs, not a Section -- see CLAUDE.md. It has no
    Section row to seed a nav-icon from, so a nav-driven test would have
    nothing to assert; this instead checks the guide is reachable but not
    listed as a nav item anywhere a Section would render one."""
    home = client.get("/").text
    assert 'href="/guide"' not in home, "guide leaked into a sidebar-driven page"


def test_guide_posts_no_real_form(client):
    """Same phase18 rule, applied to the new page: plain HTTP, so nothing may
    submit a native form."""
    _POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)
    text = client.get("/guide").text
    assert not _POST_FORM.search(text)


def test_guide_loads_no_page_script_it_does_not_need(client):
    """Static content only -- it shouldn't need any of the heavier per-page
    scripts phase50 tracks pairings for."""
    text = client.get("/guide").text
    for unused in (
        "notes.js", "files.js", "bookmarks.js", "paste_markdown.js",
        "fileview.js", "collab.js", "notes_sync.js",
    ):
        assert f"/static/{unused}" not in text, unused


def test_guide_still_gets_the_shared_three(client):
    text = client.get("/guide").text
    assert "/static/app.js" in text
    assert "/static/version-watch.js" in text
    assert "/static/palette.js" in text


def test_guide_static_references_are_versioned(client):
    text = client.get("/guide").text
    for src in re.findall(r'/static/[^"\']+', text):
        assert "?v=" in src, f"{src} on /guide has no version"


def test_guide_linked_from_readme():
    readme = _ROOT / "README.md"
    if not readme.exists():
        # The Docker test image copies app/ and tests/ and nothing else --
        # same reason the phase51 repo-hygiene guards skip there. The check
        # still runs on the host, where commits actually happen.
        pytest.skip("README.md not present in this environment")
    readme = (_ROOT / "README.md").read_text()
    assert "/guide" in readme


# ------------------------------------------------------- /api-docs sanity
#
# Not new tests of the API docs feature itself (test_phase5_settings.py and
# test_phase89_ai_mentions.py already own that) -- one broad regression that
# /api-docs.md still renders every endpoint family docs_content.py claims to
# cover, since this review pass edited that file's Posts-section prose
# (Archive -> Trash) and a typo there would otherwise go unnoticed until an
# agent actually tried the wrong endpoint.


def test_api_docs_md_renders_unmangled(client):
    text = client.get("/api-docs.md").text
    # Every fenced code block opens and closes -- an odd count means one
    # example's ``` never closed, which is the exact class of bug
    # test_markdown_to_html_merges_multiline_list_items_before_inline_formatting
    # (test_phase24_urls.py) exists for on the HTML rendering; this is the
    # same check applied to the plain-markdown source itself.
    assert text.count("```") % 2 == 0
    assert client.get("/api-docs").status_code == 200


@pytest.mark.parametrize(
    "family,needle",
    [
        ("posts", "POST /api/v1/posts"),
        ("notes", "POST /api/v1/notes"),
        ("notes mentions", "/api/v1/notes/mentions"),
        ("notes append", "/append"),
        ("notes tasks", "/tasks/"),
        ("weather", "/api/v1/weather/current"),
        ("location", "/api/v1/settings/location"),
        ("geocode", "/api/v1/settings/geocode"),
        ("notify", "/api/v1/settings/notify"),
        ("auth", "Authorization: Bearer"),
        ("bookmarks", "/api/v1/bookmarks"),
    ],
)
def test_every_endpoint_family_is_documented(client, family, needle):
    text = client.get("/api-docs.md").text
    assert needle in text, f"{family} endpoint family missing from /api-docs.md"
