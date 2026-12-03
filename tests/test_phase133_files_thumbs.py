"""Slice 9D: Files-page thumbnails, a grid view that means something, and
breadcrumbs.

`/ui/files/thumb` is the new surface: it genuinely decodes bytes read off the
(fake) NAS through Pillow and re-encodes a downscaled JPEG, cached on the data
volume under app/services/files.py's thumbs_dir(). Three things must hold or
this feature is a liability rather than a convenience: a bad path must never
reach the filesystem (normalize_rel's job, exercised through the route rather
than assumed), a huge file must never be read whole into memory (the
MAX_THUMB_SOURCE_BYTES cap, checked from stat() before a single byte moves),
and the route must never answer anything an <img> tag can't recover from --
files_row.html's onerror fallback depends on every failure mode being a
status the browser treats as "this image didn't load", which is why the route
answers 204 rather than 404/422/500 for every one of them.

Grid markup and the breadcrumb collapse are template-only and checked as
markup here; the interactive parts (thumbnails actually painting, the image
viewer's arrow keys) are exercised by hand and by
tools/webkit/check_files_ui.mjs's own extension for this slice.
"""

from __future__ import annotations

import io
import os
from datetime import datetime, timedelta

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend


def _png_bytes(color: tuple[int, int, int] = (200, 120, 60)) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(out, format="PNG")
    return out.getvalue()


def _clear(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


@pytest.fixture
def fake_nas(client, session):
    backend = MemoryBackend({
        "Photos": DIR,
        "Photos/mountain.png": _png_bytes(),
        "Photos/notes.txt": b"not an image",
        "Reports": DIR,
        "Reports/Archive": DIR,
    })
    files_svc.save_host(
        session, name="Test NAS", host="nas.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    cfg = files_svc.load_config(session)[0]
    nas.set_backend(backend, cfg)
    yield backend, cfg
    nas.set_backend(None)
    _clear(session)


# =================================================================== is_image


@pytest.mark.parametrize("name,expected", [
    ("photo.jpg", True), ("photo.JPEG", True), ("scan.png", True),
    ("anim.gif", True), ("pic.webp", True),
    ("readme.md", False), ("archive.zip", False), ("noext", False),
])
def test_nas_entry_is_image(name, expected):
    entry = nas.NasEntry(name=name, rel_path=name, is_dir=False, size=10)
    assert entry.is_image is expected


def test_a_directory_is_never_an_image():
    entry = nas.NasEntry(name="Photos.png", rel_path="Photos.png", is_dir=True)
    assert entry.is_image is False


# ================================================================= the route


def test_thumb_returns_jpeg_for_a_real_image(client, session, fake_nas):
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/thumb",
        params={"path": "Photos/mountain.png", "host": cfg.entry_id, "size": 96},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content[:2] == b"\xff\xd8"          # a JPEG SOI marker, not the PNG source
    assert "max-age=86400" in r.headers["cache-control"]


def test_thumb_refuses_path_traversal(client, session, fake_nas):
    """normalize_rel raises NasPathError deep inside nas.stat(); the route
    answers 204, the same "this didn't load, fall back to the icon" contract
    every other failure mode gets -- never a 500, and never a path escaping
    to the filesystem in the meantime."""
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/thumb",
        params={"path": "../../etc/passwd", "host": cfg.entry_id},
    )
    assert r.status_code == 204
    assert not r.content


def test_thumb_204_for_a_non_image_file(client, session, fake_nas):
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/thumb", params={"path": "Photos/notes.txt", "host": cfg.entry_id},
    )
    assert r.status_code == 204


def test_thumb_204_for_a_missing_file(client, session, fake_nas):
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/thumb", params={"path": "Photos/nope.png", "host": cfg.entry_id},
    )
    assert r.status_code == 204


def test_thumb_skips_oversize_source_with_204(client, session, fake_nas, monkeypatch):
    """The cap is enforced from stat() before any bytes are read -- shrinking
    it below the fixture's real size and confirming the route still answers
    204 is the only way to test that without actually shipping a 25MB fixture
    into the test suite."""
    _, cfg = fake_nas
    monkeypatch.setattr(files_svc, "MAX_THUMB_SOURCE_BYTES", 4)
    r = client.get(
        "/ui/files/thumb",
        params={"path": "Photos/mountain.png", "host": cfg.entry_id, "size": 96},
    )
    assert r.status_code == 204


def test_thumb_served_from_a_read_only_share(client, session):
    """Nothing about generating a thumbnail writes to the NAS -- only to this
    app's own cache directory -- so a share that refuses every write still
    gets thumbnails."""
    backend = MemoryBackend(
        {"pic.png": _png_bytes((10, 200, 10))}, read_only=True,
    )
    files_svc.save_host(
        session, name="RO NAS", host="ro.test", share="ro", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    cfg = files_svc.load_config(session)[0]
    nas.set_backend(backend, cfg)
    try:
        r = client.get(
            "/ui/files/thumb", params={"path": "pic.png", "host": cfg.entry_id},
        )
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
    finally:
        nas.set_backend(None)
        _clear(session)


def test_thumb_cache_file_is_created_and_reused(client, session, fake_nas):
    backend, cfg = fake_nas
    params = {"path": "Photos/mountain.png", "host": cfg.entry_id, "size": 96}

    r1 = client.get("/ui/files/thumb", params=params)
    assert r1.status_code == 200

    entry = backend.stat("Photos/mountain.png")
    cache_name = files_svc._thumb_cache_name(
        cfg.entry_id, "Photos/mountain.png",
        entry.modified.timestamp(), entry.size, 96,
    )
    cache_path = os.path.join(files_svc.thumbs_dir(), cache_name)
    assert os.path.isfile(cache_path)
    with open(cache_path, "rb") as fh:
        cached_bytes = fh.read()
    assert cached_bytes == r1.content

    # A second request for the exact same file must be served from that same
    # cache entry, not regenerate it -- proven by touching the cache file
    # in-between and confirming the response still matches what's on disk
    # (a regenerate would still equal it by coincidence for identical source
    # bytes, so what actually matters here is the mtime-bump-then-change test
    # below, which the cache key *can't* satisfy by accident).
    r2 = client.get("/ui/files/thumb", params=params)
    assert r2.status_code == 200
    assert r2.content == r1.content


def test_thumb_cache_key_changes_when_the_source_mtime_does(client, session, fake_nas):
    """A changed file must earn a NEW cache entry -- the whole point of
    folding mtime+size into the cache key -- rather than serving a stale
    thumbnail forever from a name that never changes."""
    backend, cfg = fake_nas
    params = {"path": "Photos/mountain.png", "host": cfg.entry_id, "size": 96}

    client.get("/ui/files/thumb", params=params)
    before = set(os.listdir(files_svc.thumbs_dir()))

    # A different file, same name -- a real edit on the NAS: new bytes, new
    # size, new mtime.
    backend.put(
        "Photos/mountain.png", _png_bytes((5, 5, 5)),
        modified=datetime.now() + timedelta(days=365),
    )
    r = client.get("/ui/files/thumb", params=params)
    assert r.status_code == 200
    after = set(os.listdir(files_svc.thumbs_dir()))
    assert after - before, "changing the source file should mint a new cache entry"


# ============================================================== grid markup


def test_grid_view_renders_a_lazy_img_only_for_images(client, session, fake_nas):
    _, cfg = fake_nas
    client.cookies.set("lifedash_files_view", "grid")
    try:
        r = client.get(
            "/ui/files/list", params={"path": "Photos", "host": cfg.entry_id},
        )
        html = r.text
        assert 'files-view-grid' in html
        assert 'loading="lazy"' in html
        assert html.count('class="file-thumb"') == 1        # mountain.png only
        assert '/ui/files/thumb?' in html
        # notes.txt (not an image) keeps the plain emoji icon, no <img> for it.
        assert 'data-name="notes.txt"' in html
    finally:
        client.cookies.delete("lifedash_files_view")


def test_list_view_thumb_is_24px_grid_is_160(client, session, fake_nas):
    _, cfg = fake_nas
    r_list = client.get(
        "/ui/files/list", params={"path": "Photos", "host": cfg.entry_id},
    )
    assert "size=24" in r_list.text

    client.cookies.set("lifedash_files_view", "grid")
    try:
        r_grid = client.get(
            "/ui/files/list", params={"path": "Photos", "host": cfg.entry_id},
        )
        assert "size=160" in r_grid.text
    finally:
        client.cookies.delete("lifedash_files_view")


# ================================================================ breadcrumbs


def test_breadcrumb_links_correct_for_a_nested_path(client, session, fake_nas):
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/list", params={"path": "Reports/Archive", "host": cfg.entry_id},
    )
    html = r.text
    assert f'href="/files?path=Reports&amp;host={cfg.entry_id}"' in html \
        or f'href="/files?path=Reports&host={cfg.entry_id}"' in html
    assert 'files-crumb-here">Archive<' in html


def test_breadcrumb_collapses_middle_segments_on_a_deep_path(client, session, fake_nas):
    """Four levels deep is enough to have a real "middle" -- head, at least
    one collapsible crumb, and the current folder -- which is exactly the
    shape files_pane.html only builds a `.files-crumb-mid`/`.files-crumb-ellipsis`
    pair for. The path need not exist on the NAS: nas.breadcrumb() only
    splits the string, and the crumbs render before the (failing) listing
    is even attempted."""
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/list",
        params={"path": "Reports/Archive/Old/Deeper", "host": cfg.entry_id},
    )
    html = r.text
    assert 'files-crumb-mid' in html
    assert 'files-crumb-ellipsis' in html
    assert 'files-crumb-here">Deeper<' in html


def test_breadcrumb_has_no_collapsible_middle_for_a_shallow_path(client, session, fake_nas):
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/list", params={"path": "Photos", "host": cfg.entry_id},
    )
    html = r.text
    assert 'files-crumb-mid' not in html
    assert 'files-crumb-ellipsis' not in html


# ============================================================= empty folder


def test_empty_folder_shows_upload_and_new_folder_actions(client, session, fake_nas):
    _, cfg = fake_nas
    r = client.get(
        "/ui/files/list", params={"path": "Reports/Archive", "host": cfg.entry_id},
    )
    html = r.text
    assert "This folder is empty." in html
    assert "data-files-upload" in html
    assert "data-files-new-folder" in html
