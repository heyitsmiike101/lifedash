"""Preview cards for links, and the guard that decides what may be fetched.

The guard is the point of this file. Fetching a URL that arrived in a note body
means this server makes a request somebody else chose, and note bodies can be
written by an agent over the API. On a box inside a home LAN the interesting
targets are all local -- the router, the NAS, something on 127.0.0.1 that trusts
whatever can reach it -- so every one of those has a test here.

Nothing in this file touches the network. The fetch itself is exercised by
monkeypatching the one function that does, because a test that depends on
Zillow being up and willing is a test that fails for reasons that are nobody's
fault. The real fetch was verified by hand against the URL this feature was
asked for.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services import link_preview as lp
from app.services.markdown import render

JS = Path("app/static/notes.js").read_text()
CSS = Path("app/static/app.css").read_text()


# ------------------------------------------------------------------ the guard


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8080/admin",
    "http://localhost/anything",
    "http://[::1]/",
    "http://10.11.12.129:8080/",          # the LAN box this app runs on
    "http://192.168.1.1/",                # the router's admin page
    "http://172.16.4.4/",
    "http://169.254.169.254/latest/meta-data/",   # cloud metadata
    "http://0.0.0.0/",
])
def test_a_local_address_is_never_fetched(url: str) -> None:
    with pytest.raises(lp.PreviewRefused):
        lp.check_url(url)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "gopher://example.com/",
    "ftp://example.com/x",
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
])
def test_only_http_is_fetchable(url: str) -> None:
    with pytest.raises(lp.PreviewRefused):
        lp.check_url(url)


def test_a_hostname_that_resolves_to_a_local_address_is_refused(monkeypatch) -> None:
    """The check is on the ADDRESS, not on the spelling of the host.

    "internal.example.com resolves to 10.0.0.5" is the ordinary shape of an
    SSRF, and a name-based blocklist would wave it straight through.
    """
    monkeypatch.setattr(
        lp, "_addresses", lambda host: [__import__("ipaddress").ip_address("10.0.0.5")]
    )
    with pytest.raises(lp.PreviewRefused):
        lp.check_url("https://sneaky.example.com/")


def test_a_public_address_is_allowed(monkeypatch) -> None:
    monkeypatch.setattr(
        lp, "_addresses", lambda host: [__import__("ipaddress").ip_address("93.184.216.34")]
    )
    assert lp.check_url("https://example.com/x") == "https://example.com/x"


def test_the_stored_picture_name_cannot_choose_a_path() -> None:
    for name in ["../../etc/passwd", "/etc/passwd", "..%2f..%2fetc", "", "a.jpg/../b"]:
        assert lp.image_path(name) is None


def test_the_user_agent_says_what_this_is() -> None:
    """Honest, and not only for manners: Zillow answers an honest agent with a
    card and answers a spoofed Chrome string with a 403."""
    assert "LifeDashBot" in lp.USER_AGENT
    assert "Mozilla" not in lp.USER_AGENT


def test_there_are_ceilings_on_what_gets_read() -> None:
    assert lp.MAX_PAGE_BYTES <= 1024 * 1024
    assert lp.MAX_IMAGE_BYTES <= 16 * 1024 * 1024
    assert lp.TIMEOUT_SECONDS <= 15
    assert lp.MAX_REDIRECTS <= 5


def test_svg_is_not_an_allowed_preview_image() -> None:
    """It is a document that can carry script, and these are served from this
    app's own origin. Same rule as the uploader's."""
    assert "image/svg+xml" not in lp.ALLOWED_IMAGE_TYPES


# ------------------------------------------------------------------ the parse


def test_the_card_is_read_out_of_the_head() -> None:
    parser = lp._CardParser()
    parser.feed(
        '<html><head><title>Fallback</title>'
        '<meta property="og:title" content="A House">'
        '<meta property="og:description" content="Two bedrooms.">'
        '<meta property="og:image" content="https://cdn.example.com/a.jpg">'
        '<meta property="og:site_name" content="Zillow">'
        "</head><body>"
        '<meta property="og:title" content="Not this one">'
        "</body></html>"
    )
    assert parser.meta["og:title"] == "A House"
    assert parser.meta["og:site_name"] == "Zillow"
    assert parser.title == "Fallback"


def test_a_title_only_page_still_makes_a_card(monkeypatch) -> None:
    """No og: tags at all is the common case for a plain page."""
    parser = lp._CardParser()
    parser.feed("<html><head><title>  Just   a title </title></head>")
    assert lp._clean(parser.title, 200) == "Just a title"


# ------------------------------------------------------------------ rendering


ZIL = "https://www.zillow.com/homedetails/7305-Jones-Rd-Wilmington-NC-28401/44845852_zpid/"


def test_a_link_on_its_own_line_becomes_a_card_placeholder() -> None:
    html = render(f"Look at this.\n\n{ZIL}", link_cards=True)
    assert 'class="link-card is-loading"' in html
    assert "/ui/link-preview?u=" in html
    # The link itself is the fallback, so it degrades to what it replaced.
    assert ZIL in html


def test_the_card_targets_itself_and_not_the_wall() -> None:
    """htmx attributes are INHERITED. The tile this sits in carries
    hx-target="#notes-wall", so a card without its own target loaded itself
    over the whole wall and took every other note with it. Found by opening
    the page; kept here so it cannot come back."""
    html = render(ZIL, link_cards=True)
    assert 'hx-target="this"' in html


def test_a_link_inside_a_sentence_stays_a_link() -> None:
    """A link in prose is a citation. Turning it into a picture would bury the
    sentence it belongs to."""
    html = render(f"I looked at {ZIL} today.", link_cards=True)
    assert "link-card" not in html
    assert "<a href=" in html


def test_cards_are_opt_in_at_the_renderer() -> None:
    assert "link-card" not in render(f"{ZIL}", link_cards=False)
    assert "link-card" in render(f"{ZIL}", link_cards=True)


def test_both_surfaces_ask_for_cards() -> None:
    """The editor shows them too. It did not at first, because the editable DOM
    is a closed vocabulary the serializer walks back into markdown -- so the
    card was taught to carry its own URL and to keep the caret out, and the
    round-trip test in test_phase35 is what says that worked."""
    tile = Path("app/templates/partials/note_tile.html").read_text()
    modal = Path("app/templates/partials/note_editor_modal.html").read_text()
    assert "note_markdown_cards" in tile
    assert "note_markdown_cards" in modal


def test_a_card_is_atomic_inside_the_editor() -> None:
    """contenteditable=false so the caret cannot get inside it and backspace
    takes the whole thing; data-link-url so it can be written back out."""
    html = render(ZIL, link_cards=True)
    assert 'contenteditable="false"' in html
    assert f'data-link-url="{ZIL}"' in html


def test_the_loaded_card_is_atomic_too(client, monkeypatch) -> None:
    monkeypatch.setattr(lp, "fetch", lambda url: _card())
    for style in ("card", "plain"):
        r = client.post("/ui/link-preview/style",
                        data={"u": "https://example.com/x", "style": style})
        assert 'contenteditable="false"' in r.text, style
        assert 'data-link-url="https://example.com/x"' in r.text, style


def test_a_url_becomes_a_link_as_it_is_typed() -> None:
    """It always became one -- on the way back from the server, after the note
    was saved, which is somewhere the writer is no longer looking."""
    assert "function linkifyTyped" in JS
    assert "linkifyTyped(ed, true)" in JS, "Enter at the end of a URL does not linkify"
    # Not while the URL is still being typed, and not inside code.
    assert "closestIn(ed.el, \"pre\")" in JS


def test_a_card_url_is_query_encoded() -> None:
    """The URL goes into an attribute, so its own & must not end the value."""
    html = render("https://example.com/?a=1&b=2", link_cards=True)
    hx = html.split('hx-get="')[1].split('"')[0]
    assert "%26" in hx and "&b=2" not in hx


def test_a_url_containing_a_quote_never_becomes_a_card() -> None:
    """Belt to the encoding's braces: the pattern that decides what is a lone
    URL refuses quotes and angle brackets outright, so the one string that could
    break out of an attribute never reaches one."""
    for hostile in ['https://example.com/"onmouseover=alert(1)',
                    "https://example.com/'x", "https://example.com/<script>"]:
        assert "link-card" not in render(hostile, link_cards=True)


# ------------------------------------------------------------- the whole path


def _card(**over):
    card = {"ok": "1", "title": "A House", "description": "Two bedrooms.",
            "site_name": "Zillow", "image": None, "error": None}
    card.update(over)
    return card


def test_the_endpoint_renders_a_card_and_caches_it(client, monkeypatch) -> None:
    calls = []

    def fake(url):
        calls.append(url)
        return _card()

    monkeypatch.setattr(lp, "fetch", fake)
    first = client.get("/ui/link-preview", params={"u": ZIL})
    assert first.status_code == 200
    assert "A House" in first.text and "Zillow" in first.text

    second = client.get("/ui/link-preview", params={"u": ZIL})
    assert "A House" in second.text
    assert len(calls) == 1, "the second look went back to the network"


def test_a_refused_url_renders_the_plain_link(client) -> None:
    """A card is decoration. The note it belongs to still has to render."""
    r = client.get("/ui/link-preview", params={"u": "http://127.0.0.1:8080/admin"})
    assert r.status_code == 200
    assert "link-card-plain" in r.text
    assert "link-card-title" not in r.text


def test_a_page_with_no_card_renders_the_plain_link(client, monkeypatch) -> None:
    monkeypatch.setattr(lp, "fetch", lambda url: _card(ok=None, title=None,
                                                       error="no card on the page"))
    r = client.get("/ui/link-preview", params={"u": "https://example.com/nocard"})
    assert "link-card-plain" in r.text


def test_right_click_can_turn_the_card_off_and_on(client, monkeypatch) -> None:
    monkeypatch.setattr(lp, "fetch", lambda url: _card())
    url = "https://example.com/toggle-me"

    assert "link-card-title" in client.get("/ui/link-preview", params={"u": url}).text

    off = client.post("/ui/link-preview/style", data={"u": url, "style": "plain"})
    assert "link-card-plain" in off.text and "link-card-title" not in off.text
    # And it stays off for the next render of the wall.
    assert "link-card-plain" in client.get("/ui/link-preview", params={"u": url}).text
    # The plain form advertises that a card IS available, so the menu can offer it.
    assert 'data-link-can-card="1"' in off.text

    on = client.post("/ui/link-preview/style", data={"u": url, "style": "card"})
    assert "link-card-title" in on.text


def test_the_menu_only_offers_a_preview_when_there_is_one() -> None:
    # dataset.linkCanCard is how the data-link-can-card attribute is read.
    assert "linkCanCard" in JS
    assert "Show the URL" in JS and "Show a preview" in JS


def test_the_menu_reaches_a_phone() -> None:
    """Long-press, same as the Files page. A right-click-only control does not
    exist on the device this dashboard is opened on most."""
    block = JS[JS.index("Right-click a link"):]
    assert "touchstart" in block and "500" in block


def test_the_card_never_hotlinks_the_far_end(client, monkeypatch) -> None:
    """The browser showing a note about a house must not tell that house's
    website who is reading it."""
    monkeypatch.setattr(lp, "fetch", lambda url: _card(image="abc12345.jpg"))
    r = client.get("/ui/link-preview", params={"u": "https://example.com/pic"})
    assert "/preview-image/abc12345.jpg" in r.text
    assert "cdn.example.com" not in r.text


def test_the_image_route_refuses_a_traversal(client) -> None:
    assert client.get("/preview-image/..%2f..%2fetc%2fpasswd").status_code == 404
    assert client.get("/preview-image/nope.jpg").status_code == 404


def test_everything_on_the_card_comes_from_outside_and_is_escaped(client, monkeypatch) -> None:
    monkeypatch.setattr(lp, "fetch", lambda url: _card(
        title='<script>alert(1)</script>', description='"><img src=x onerror=alert(1)>',
        site_name="<b>evil</b>",
    ))
    r = client.get("/ui/link-preview", params={"u": "https://example.com/xss"})
    # What matters is that none of it is a live TAG. The text "onerror=" is
    # allowed to appear -- as text, inside an escaped one, which is exactly what
    # a page title saying that should look like.
    assert "<script" not in r.text
    assert "<img" not in r.text
    assert "<b>evil" not in r.text
    assert "&lt;script&gt;" in r.text and "&lt;img" in r.text


def test_the_card_has_styling_to_go_with_it() -> None:
    for selector in [".link-card", ".link-card-image", ".link-card-title", ".link-card-plain"]:
        assert selector in CSS, f"{selector} is emitted but never styled"
