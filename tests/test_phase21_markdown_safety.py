"""Adversarial cases for the note markdown renderer.

A note is usually written by the person reading it -- but it can also be POSTed
by an agent, and an agent that pasted something it found on the internet must
not be able to script this dashboard. These are the inputs that would prove it
can, so they belong in the suite rather than in a one-off check.
"""

from __future__ import annotations

from app.services.markdown import render


def test_raw_html_is_escaped_not_passed_through():
    out = render("<script>alert(1)</script>")
    assert "<script" not in out
    assert "&lt;script&gt;" in out


def test_javascript_urls_do_not_become_links():
    """The scheme check refuses them, and the note falls back to plain text --
    so the string is still on the page, just inert. That's the honest failure:
    what matters is that no href or src is ever built from it."""
    for src in ("[x](javascript:alert(1))", "![x](javascript:alert(1))"):
        out = render(src)
        assert "<a href" not in out and "<img" not in out
        assert "href=\"javascript:" not in out


def test_data_urls_are_refused():
    out = render("![x](data:text/html;base64,PHN2Zz4=)")
    assert "<img" not in out


def test_quotes_in_a_url_cannot_open_a_new_attribute():
    """A quote in the URL never reaches the output unescaped, so it cannot end
    the attribute and start a handler. Here the link isn't built at all (the URL
    pattern stops at whitespace) and the text stays escaped."""
    out = render('[x](/a" onmouseover="alert(1))')
    assert "<a href" not in out
    assert '"' not in out.replace('<p>', '').replace('</p>', '')


def test_quotes_in_alt_text_cannot_open_a_new_attribute():
    """The alt text is escaped before the tag is built, so its quotes arrive as
    &quot; -- inside the attribute value, decoded as characters, never as a
    delimiter. The handler text is visible in alt and inert."""
    out = render('![" onerror="alert(1)](/ok.png)')
    assert out.count('alt="') == 1
    assert 'alt="&quot; onerror=&quot;alert(1)"' in out


def test_a_url_fragment_is_not_mangled_into_a_tag_link():
    """`#section` in a URL is a fragment, not a #tag. Rewriting it inside the
    href would nest an <a> inside an attribute and break the markup -- and the
    link would no longer go where it says."""
    out = render("See https://example.com/#section for more")
    assert 'href="https://example.com/#section"' in out
    assert "note-inline-tag" not in out


def test_a_fragment_in_an_explicit_link_survives_too():
    out = render("[docs](https://example.com/page#anchor)")
    assert 'href="https://example.com/page#anchor"' in out
    assert "note-inline-tag" not in out


def test_a_real_tag_still_becomes_a_chip():
    out = render("shipping notes #warehouse today")
    assert 'href="/notes?tag=warehouse"' in out


def test_an_html_entity_is_not_read_as_a_tag():
    """&#128077; is a thumbs-up, not a tag called 128077."""
    out = render("nice &#128077; work")
    assert "note-inline-tag" not in out


# ------------------------------------------------------------- tag extraction


def test_a_url_fragment_is_not_extracted_as_a_tag():
    """Found in review: a note reading "see https://example.com/#frag" was filed
    under a tag called "frag", which then appeared in the sidebar and the
    filters as though someone had chosen it."""
    from app.services.markdown import extract_tags

    assert extract_tags("see https://example.com/#frag for more") == []
    assert extract_tags("[docs](https://example.com/page#anchor)") == []
    assert extract_tags("real #warehouse tag") == ["warehouse"]


def test_tags_inside_code_are_still_ignored():
    from app.services.markdown import extract_tags

    assert extract_tags("use `#define` in c") == []
    assert extract_tags("```\n#notatag\n```") == []


def test_tags_are_deduplicated_in_first_seen_order():
    from app.services.markdown import extract_tags

    assert extract_tags("#b then #a then #b again") == ["b", "a"]


# ------------------------------------------------------- deliberate blank lines


def test_a_lone_backslash_line_becomes_a_blank_line():
    """The editor's marker for "I pressed Enter twice on purpose". A literal
    blank line can't carry that -- markdown already spends it separating
    blocks -- so notes.js emits a lone backslash and this consumes it."""
    out = render("first\n\n\\\n\nsecond")
    assert '<p class="note-blank"><br></p>' in out
    assert out.index("first") < out.index("note-blank") < out.index("second")


def test_the_backslash_marker_is_never_rendered_as_text():
    assert "\\" not in render("a\n\n\\\n\nb")


def test_consecutive_blank_lines_each_survive():
    out = render("a\n\n\\\n\n\\\n\nb")
    assert out.count('<p class="note-blank">') == 2


def test_a_backslash_inside_a_code_fence_is_left_alone():
    out = render("```\n\\\n```")
    assert "note-blank" not in out
    assert "\\" in out


def test_an_escaped_block_trigger_still_works_alongside_the_blank_marker():
    """A backslash FOLLOWED by a trigger char is the pre-existing escape and
    must keep meaning "plain text", not "blank line"."""
    out = render("\\# not a heading")
    assert "note-blank" not in out
    assert "<h" not in out
    assert "# not a heading" in out


def test_plain_text_drops_the_blank_line_marker():
    from app.services.markdown import plain_text

    assert "\\" not in plain_text("first\n\n\\\n\nsecond")
