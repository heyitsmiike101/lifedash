"""A downloaded attachment keeps the name it arrived with.

The name on disk is random on purpose -- two phone screenshots are both
IMG_0001 -- so the real one lives only in the database. Nothing put it on the
wire until now: the chip carried a BARE ``download`` attribute, which means
"save it, and name it from the URL", and the URL is the random token. Every
attachment saved as qv3OZWL3xwVEeiuoePlpJw.pdf.

Most of what follows is about the header being built from a name that came from
outside. A filename is the classic place a newline gets into a response, and a
response with a newline in a header value has two headers in it.
"""

from __future__ import annotations

import io

from app.services.markdown import render
from app.util import content_disposition


# ------------------------------------------------------- building the header


def test_a_plain_name_travels_in_both_encodings():
    got = content_disposition("report.pdf")
    assert 'filename="report.pdf"' in got
    assert "filename*=UTF-8''report.pdf" in got
    assert got.startswith("inline;")


def test_an_accented_name_keeps_a_readable_fallback():
    """filename* carries the truth; filename= is what an old browser reads, and
    it has to still look like the file rather than like a row of underscores."""
    got = content_disposition("réunion été.pdf")
    assert "filename*=UTF-8''r%C3%A9union%20%C3%A9t%C3%A9.pdf" in got
    assert 'filename="r_union _t_.pdf"' in got


def test_a_quote_cannot_close_the_quoted_form():
    """Two quotes in the whole header, and they are the pair around the ascii
    name. A third would mean the value ended early and the rest of the filename
    is being read as header parameters."""
    got = content_disposition('evil"; drop=1.pdf')
    assert got.count('"') == 2
    ascii_part = got.split('filename="', 1)[1].split('"', 1)[0]
    assert '"' not in ascii_part


def test_a_newline_never_reaches_the_header():
    """The one that matters: a bare CR or LF in a header value starts a second
    header. It is DROPPED rather than substituted -- no filename contains a
    line break on purpose, so there is no intent to preserve."""
    got = content_disposition("a\r\nX-Injected: yes.pdf")
    assert "\r" not in got
    assert "\n" not in got
    # And the percent-encoded half must not smuggle one back in: %0d / %0a
    # decode to exactly the bytes that were just removed.
    assert "%0d" not in got.lower()
    assert "%0a" not in got.lower()


def test_a_control_character_is_dropped_not_substituted():
    got = content_disposition("re\x00port\x07.pdf")
    assert "\x00" not in got and "\x07" not in got


def test_a_name_is_never_a_path():
    assert 'filename="report.pdf"' in content_disposition(r"C:\Users\alex\report.pdf")
    assert 'filename="passwd"' in content_disposition("../../etc/passwd")
    assert 'filename="x.pdf"' in content_disposition("trip/day1/x.pdf")


def test_a_path_that_hides_a_newline_still_loses_it():
    """Order of operations: the path split happens first, so a break cannot
    survive by sitting in a segment that gets dropped afterwards."""
    got = content_disposition("evil\r\nX-Bad: 1/real.pdf")
    assert "\r" not in got and "\n" not in got


def test_nothing_worth_saying_says_nothing():
    assert content_disposition(None) is None
    assert content_disposition("") is None
    assert content_disposition("   ") is None
    assert content_disposition(".") is None
    assert content_disposition("..") is None
    assert content_disposition("/") is None


def test_a_fallback_stands_in_for_a_name_that_stripped_to_nothing():
    assert 'filename="download"' in content_disposition("..", fallback="download")


def test_a_very_long_name_is_capped():
    got = content_disposition("x" * 900 + ".pdf")
    assert len(got) < 2000


def test_attachment_when_it_is_only_ever_a_download():
    assert content_disposition("x.pdf", inline=False).startswith("attachment;")


# ------------------------------------------------------------- the chip


def test_the_chip_names_the_file_it_saves():
    html = render("[report.pdf](/media/abc12345.pdf)")
    assert 'download="report.pdf"' in html
    assert " download " in html or 'download="' in html


def test_a_quote_in_the_label_stays_inside_the_attribute():
    html = render('[a "quoted" name.pdf](/media/abc12345.pdf)')
    assert 'download="a &quot;quoted&quot; name.pdf"' in html


def test_an_image_is_not_a_chip():
    html = render("![shot](/media/abc12345.png)")
    assert "note-attachment" not in html
    assert "download" not in html


# -------------------------------------------------- the sentinel restore
#
# Found while adding the above. Not about downloads, but it is the same code
# path and it was putting NUL bytes on the page.


def test_an_escaped_character_inside_a_link_label_renders():
    """The stash is restored back-to-front because a late entry (a finished <a>)
    can contain an early sentinel (its own label). Restoring forwards replaced
    the inner one while it was still hidden inside an entry the loop had not
    reached, then walked past it -- and a raw \\x00CODE0\\x00 reached the page."""
    html = render(r"[re\*port.pdf](/media/abc12345.pdf)")
    assert "\x00" not in html
    assert "re*port.pdf" in html


def test_inline_code_inside_a_link_label_renders():
    html = render("[`code`.pdf](/media/abc12345.pdf)")
    assert "\x00" not in html
    assert "<code>code</code>" in html


def test_a_label_that_needed_the_stash_does_not_name_the_download():
    """A sentinel is replaced after the chip is built, so letting one into the
    attribute would drop <code> tags into it. Such a label declines to name the
    file and the route's own header answers instead."""
    html = render("[`code`.pdf](/media/abc12345.pdf)")
    assert 'download="' not in html
    assert "download " in html


def test_no_sentinel_survives_any_of_the_shapes_that_stash():
    for src in (
        r"a \*literal\* star",
        "see #tagged and `code`",
        r"[a \*b\* c](https://example.com)",
        "`x` then https://example.com/#frag",
        r"> quoted \#hash and `code`",
    ):
        assert "\x00" not in render(src), src


# --------------------------------------------------------------- the route


def _upload(client, name: str, data: bytes = b"hello", ctype: str = "text/plain"):
    r = client.post(
        "/ui/notes/upload",
        files={"file": (name, io.BytesIO(data), ctype)},
    )
    assert r.status_code == 200, r.text
    return r.json()["url"]


def test_a_download_arrives_under_its_original_name(client):
    url = _upload(client, "Quarterly Report.pdf", b"%PDF-1.4 x", "application/pdf")
    r = client.get(url)
    assert r.status_code == 200
    assert r.content == b"%PDF-1.4 x"
    assert "Quarterly Report.pdf" in r.headers["content-disposition"]


def test_the_disposition_is_inline_so_a_picture_still_draws(client):
    url = _upload(client, "shot.png", b"\x89PNG\r\n\x1a\n", "image/png")
    r = client.get(url)
    assert r.headers["content-disposition"].startswith("inline;")


def test_an_asset_with_no_remembered_name_still_serves(client, session):
    from app.models import NoteAsset

    url = _upload(client, "temp.txt")
    filename = url.rsplit("/", 1)[-1]
    asset = session.query(NoteAsset).filter_by(filename=filename).one()
    asset.original_name = None
    session.commit()

    r = client.get(url)
    assert r.status_code == 200
    assert "content-disposition" not in r.headers


def test_a_bogus_filename_is_still_a_404(client):
    assert client.get("/media/../../etc/passwd").status_code == 404
    assert client.get("/media/nope.txt").status_code == 404


def test_a_removed_attachment_keeps_its_name_in_the_archive(client, session):
    """An archive you cannot retrieve from is a slower delete -- and one that
    hands back a random token is barely better."""
    from app.services import notes as notes_svc

    url = _upload(client, "receipt.pdf", b"x", "application/pdf")
    filename = url.rsplit("/", 1)[-1]
    notes_svc.trash_asset(session, filename)
    session.commit()

    r = client.get(url)
    assert r.status_code == 200
    assert "receipt.pdf" in r.headers["content-disposition"]
