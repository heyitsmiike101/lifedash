"""Phase 18 gate: nothing in this app submits a real HTML form.

The dashboard is served over plain HTTP on the LAN and is never getting a
certificate. Browsers interrupt any genuine form submission from an insecure
page with "the information you're about to submit is not secure" and refuse to
send until you dismiss it -- which once put a modal in front of every thumbs-up
on a retired digest. htmx sends the identical request over XHR and no
browser has an opinion about that. (That digest is retired; the rule it taught
us is not, which is why this file outlived it.)

So the rule this file enforces is blunt and page-wide: no rendered page may
contain a form that would navigate. It is written as a sweep over every page
rather than a check on the two controls that prompted it, because the next
feature that adds a `<form method="post">` will reintroduce the dialog on a page
nobody thought to re-test.
"""

from __future__ import annotations

import re

import pytest

# `method="get"` is fine: a GET form navigates without submitting anything the
# browser considers sensitive, and the search box above Posts and Notes is one.
_POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)


@pytest.mark.parametrize(
    "path",
    [
        "/", "/posts", "/weather", "/settings", "/notes",
        # Slice 1A: the sweep only ever covered five paths. /files renders its
        # "no NAS set up yet" empty state with no NAS configured (see
        # _sidebar_context's own comment on why that's safe without one) --
        # no LIFEDASH_FAKE_NAS needed just to load the page.
        "/bookmarks", "/files", "/guide", "/api-docs",
        # Slice 3B: Projects' own "+ New project"/menu forms are all
        # hx-post, same rule as every other write in this app.
        "/projects",
    ],
)
def test_no_page_posts_a_real_form(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert not _POST_FORM.search(r.text), f"{path} still has a navigating form"


def test_settings_and_weather_writes_redirect_via_the_hx_header(client):
    """The weather ZIP lookup deliberately reloads rather than swaps
    fragments. HX-Redirect preserves that while keeping the request an XHR."""
    r = client.post("/ui/weather/location", data={"zip": "28401"},
                    headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 204
    assert r.headers["HX-Redirect"] == "/weather?zip=28401"


def test_menu_move_swaps_in_place_instead_of_reloading(client):
    """Menu options' move/rename/show used to answer with HX-Redirect, which
    reloads the whole page and throws the scroll position back to the top --
    exactly the bug this round fixed. The reply is now two out-of-band swaps
    (the menu list and the sidebar nav), so there is no redirect header and
    no 204 at all."""
    r = client.post("/ui/settings/menu/weather/move", data={"direction": "down"},
                    headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 200
    assert "HX-Redirect" not in r.headers
    assert 'id="menu-order"' in r.text
    assert 'id="nav-list"' in r.text
    # Put it back so menu-order assertions elsewhere aren't left holding a
    # sidebar this test reshuffled.
    client.post("/ui/settings/menu/weather/move", data={"direction": "up"},
                follow_redirects=False)


def test_settings_page_title_is_a_title(client):
    """The menu-order and API-docs panels had been pasted into `{% block title %}`
    as well as into the content block, so the whole of both rendered inside the
    <title> element and the browser tab read as a wall of markup."""
    r = client.get("/settings")
    title = re.search(r"<title>(.*?)</title>", r.text, re.DOTALL).group(1)
    assert title.strip() == "Settings · Life Dash"
    # And each panel appears exactly once on the page.
    assert r.text.count("Menu options") == 1
    assert r.text.count("Documentation") == 1
