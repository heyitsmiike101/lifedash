"""The favicon set.

This has been reported broken more than once while the file was sitting on disk
being served correctly, so the tests are about the things that actually decide
whether a browser paints it: the root paths resolve, the content types are
right, the ICO is a real multi-size ICO rather than a PNG with the wrong
extension, and -- the one that was genuinely wrong -- the HTML declares
/favicon.ico explicitly.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

ICON_PATHS = {
    "/favicon.ico": "image/x-icon",
    "/favicon.svg": "image/svg+xml",
    "/apple-touch-icon.png": "image/png",
    "/apple-touch-icon-precomposed.png": "image/png",
    "/manifest.webmanifest": "application/manifest+json",
}


@pytest.mark.parametrize("path,content_type", sorted(ICON_PATHS.items()))
def test_every_icon_resolves_at_its_root_path(client, path, content_type):
    """Root, not /static: a browser probing /favicon.ico, iOS looking for
    /apple-touch-icon.png, and every unfurler never parse the HTML at all."""
    r = client.get(path)
    assert r.status_code == 200, path
    assert r.headers["content-type"].split(";")[0] == content_type
    assert len(r.content) > 0


def test_the_content_type_is_stated_not_guessed(client):
    """FileResponse guesses from the extension via mimetypes, and a stripped
    container image has been known to answer application/octet-stream for .ico
    -- which a browser will not paint."""
    assert client.get("/favicon.ico").headers["content-type"].startswith("image/")


def test_the_ico_is_a_real_multi_size_icon():
    data = Path("app/static/favicon.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert reserved == 0 and kind == 1, "not an ICO container"
    assert count >= 3, f"only {count} size(s) -- 16/32/48 are all used somewhere"

    sizes = []
    for i in range(count):
        w, h, _c, _r, _p, _bpp, size, offset = struct.unpack(
            "<BBBBHHII", data[6 + i * 16: 22 + i * 16]
        )
        sizes.append(w or 256)
        assert offset + size <= len(data), "entry points past the end of the file"
        assert data[offset:offset + 8] == b"\x89PNG\r\n\x1a\n", "entry is not a PNG"
    assert {16, 32, 48} <= set(sizes), f"missing a size: {sorted(sizes)}"


def test_the_html_declares_the_ico_explicitly(client):
    """The actual bug. Once ANY rel="icon" is present, browsers use the declared
    list and many never probe /favicon.ico on their own -- so an undeclared ICO
    is an ICO nothing asks for."""
    html = client.get("/").text
    assert '<link rel="icon" href="/favicon.ico"' in html
    assert 'rel="apple-touch-icon"' in html
    assert 'rel="manifest"' in html


def test_icon_urls_carry_no_cache_busting_query(client):
    """A ?v= URL is a different URL every deploy, and Chrome keys its favicon
    cache by URL -- so busting it here re-fetches forever while the root probe,
    which has no query string, still returns the cached entry."""
    html = client.get("/").text
    for line in html.splitlines():
        if 'rel="icon"' in line or "apple-touch-icon" in line or 'rel="manifest"' in line:
            assert "?v=" not in line, line.strip()


def test_the_manifest_is_valid_and_points_at_real_files(client):
    manifest = json.loads(client.get("/manifest.webmanifest").text)
    assert manifest["name"]
    assert manifest["start_url"] == "/"
    assert len(manifest["icons"]) >= 2
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200, icon["src"]


def test_the_apple_icon_is_square_and_opaque():
    """iOS composites onto white and applies its own mask, so a transparent
    corner shows as a white notch inside the squircle."""
    data = Path("app/static/apple-touch-icon.png").read_bytes()
    width, height = struct.unpack(">II", data[16:24])
    assert (width, height) == (180, 180)
    colour_type = data[25]
    assert colour_type in (0, 2), "has an alpha channel; iOS wants it flattened"


def test_the_svg_declares_its_own_size():
    svg = Path("app/static/favicon.svg").read_text()
    assert "viewBox=" in svg
    assert "width=" in svg and "height=" in svg
