"""Phase 173: emphasis delimiters around a bare URL must never straddle a tag.

Note 108 on the owner's host, 2026-09-14. He struck through a URL:

    ~~https://newportricheyfencecompany.com/index.html~~

The bare-URL pass ran BEFORE the emphasis passes and took the closing "~~"
into the href. _STRIKE then matched from the opening "~~" to the first "~~"
it could find -- inside the anchor -- and handed the editor

    <a href="https://.../index.html</s>"> ... </a>

with an <s> that never closed, so every line after it rendered struck
through ("crossing everything off"). The serializer wrote that DOM back as
"~~\~\~https://...~~" and the next autosave added another layer.

Two rules, both pinned here: a URL sheds trailing emphasis delimiters the
way it sheds sentence punctuation, and an emphasis pair may contain whole
tags but never open outside one and close inside it.
"""

from __future__ import annotations

import pytest

from app.services.markdown import render


@pytest.mark.parametrize(
    "md,expect",
    [
        ("~~https://example.com/index.html~~",
         '<s><a href="https://example.com/index.html"'),
        ("**https://x.com/p**", '<strong><a href="https://x.com/p"'),
        ("*https://x.com/p*", '<em><a href="https://x.com/p"'),
        ("~~**bold** https://x.com/p~~ after",
         '<s><strong>bold</strong> <a href="https://x.com/p"'),
        ("~~[label](https://x.com/q)~~", '<s><a href="https://x.com/q"'),
        ("- ~~9/9~~", "<li><s>9/9</s></li>"),
    ],
)
def test_emphasis_wraps_a_link_instead_of_leaking_into_its_href(md, expect):
    out = render(md)
    assert expect in out, out
    assert "</s>\"" not in out and "</strong>\"" not in out and "</em>\"" not in out, out


def test_a_struck_url_round_trips_to_the_same_markdown_shape():
    """The corruption was a LOOP: each render+serialize added a layer. The
    render side of that loop must produce an <s> that closes, so there is
    nothing for the serializer to escape."""
    out = render("~~https://example.com/a~~")
    assert out.count("<s>") == 1 and out.count("</s>") == 1
    assert "~~" not in out


def test_a_url_ending_in_a_delimiter_sheds_it_like_punctuation():
    out = render("https://example.com/a~~")
    assert 'href="https://example.com/a"' in out
    out = render("https://example.com/a**")
    assert 'href="https://example.com/a"' in out


def test_a_delimiter_inside_a_href_can_never_close_a_pair():
    """Explicit links run first, so this href already holds a "~~" by the
    time _STRIKE runs. The pair must open and close in prose only."""
    out = render("~~see [x](https://example.com/a~~b) here~~")
    assert '<a href="https://example.com/a~~b"' in out
    assert "</s>\"" not in out
