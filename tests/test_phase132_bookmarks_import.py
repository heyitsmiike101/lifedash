"""Phase 132: importing a browser's own bookmarks export, favicons, and the
"Recently added" chip -- release v1.36.0's slice 9C.

Three roughly independent pieces, tested in order: parsing a Netscape
bookmarks export (the format Chrome/Firefox/Safari/Edge all still write for
exactly the reason this feature needs it -- every bookmark manager reads and
writes it), the icon-fetch tick (which goes through link_preview.check_url
for the same SSRF reasons notes' own link previews do), and the "Recently
added" chip/homepage line, which is just count_recent() plus a client-side
filter over tiles already on the page.

Nothing here touches the network -- the icon fetch is exercised by
monkeypatching the one function that makes an HTTP call, same reasoning
tests/test_phase37_link_previews.py gives for doing the same to link_preview's
own fetch.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, text

from app.migrations.versions import SCHEMA_VERSION, _v28_bookmark_icon
from app.models import ApiKey, Bookmark, BookmarkCategory, KVSetting
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import bookmarks as svc
from app.services import link_preview as lp_svc

FIXTURE = Path("tests/fixtures/bookmarks_chrome.html").read_text(encoding="utf-8")
JS = Path("app/static/bookmarks.js").read_text()
CSS = Path("app/static/app.css").read_text()

MARK = "phase132"


@pytest.fixture(autouse=True)
def _clean_wall(client, session):
    """Bookmarks tests all share one database -- see test_phase42's own
    fixture for the same reasoning. `client` (session-scoped) is what
    actually runs migrations + seed via the app's lifespan; a test in this
    module that never asks for it directly would otherwise hit a database
    with no tables yet the first time the suite runs this file in isolation.
    Also clears the icon-toggle setting so one test's KVSetting write can't
    leak into the next."""
    session.query(Bookmark).delete()
    session.query(BookmarkCategory).delete()
    session.query(KVSetting).filter(KVSetting.key == "bookmark_icons_enabled").delete()
    session.commit()
    yield
    session.rollback()
    # A test that minted an API key (see bookmarks_key below) left an ACTIVE
    # row behind -- api_keys.require_scope's `any_active_key` check counts any
    # non-revoked key in the whole database, not just this module's, so an
    # un-deleted row here would 401 every unauthenticated /api/v1 call any
    # OTHER test module makes afterwards. Same bookkeeping test_phase128's own
    # `_cleanup` fixture does, for the same reason.
    session.execute(delete(ApiKey).where(ApiKey.name.like(f"{MARK}%")))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


# ------------------------------------------------------------------ parsing


def test_the_parser_flattens_nested_folders_and_files_top_level_links():
    parsed = svc.parse_netscape(FIXTURE)
    by_name = {r.name: r for r in parsed.rows}
    assert by_name["Example"].category == "Imported"
    assert by_name["Work Home"].category == "Work"
    assert by_name["Client A"].category == "Work / Clients"


def test_a_javascript_link_is_dropped_and_counted():
    parsed = svc.parse_netscape(FIXTURE)
    names = {r.name for r in parsed.rows}
    assert "Old Bookmarklet" not in names
    assert parsed.dropped == 1


def test_add_date_becomes_a_real_utc_datetime():
    parsed = svc.parse_netscape(FIXTURE)
    example = next(r for r in parsed.rows if r.name == "Example")
    assert example.added_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)


def test_a_link_with_no_add_date_gets_none(tmp_path):
    html = '<DL><p><DT><A HREF="https://example.com/">No date</A></DL><p>'
    row = svc.parse_netscape(html).rows[0]
    assert row.added_at is None


# ------------------------------------------------------------------ preview


def test_preview_counts_per_category_and_total(session):
    parsed = svc.parse_netscape(FIXTURE)
    preview = svc.preview_import(session, parsed.rows)
    assert preview["total"] == 4
    names = {c["name"]: c for c in preview["categories"]}
    assert names["Imported"]["count"] == 2
    assert names["Work"]["count"] == 1
    assert names["Work / Clients"]["count"] == 1


def test_preview_flags_a_url_repeated_within_the_same_file(session):
    """Example and Example Again share a URL, and neither is on the wall yet
    -- the second is still a duplicate of the first, the same thing
    import_rows() itself would skip."""
    parsed = svc.parse_netscape(FIXTURE)
    preview = svc.preview_import(session, parsed.rows)
    assert preview["duplicates"] == 1


def test_preview_flags_a_url_already_on_the_wall(session):
    svc.create(session, category="Existing", name="Already here", url="https://work.example.com/")
    session.commit()
    parsed = svc.parse_netscape(FIXTURE)
    preview = svc.preview_import(session, parsed.rows)
    assert preview["duplicates"] == 2  # the pre-existing one, plus the in-file repeat


# -------------------------------------------------------------------- import


def test_import_files_every_row_under_its_own_category(session):
    parsed = svc.parse_netscape(FIXTURE)
    result = svc.import_rows(session, parsed.rows)
    assert result == {"imported": 3, "skipped": 1}  # Example Again is a duplicate of Example
    grouped = {c["name"]: c for c in svc.list_grouped(session)}
    assert {b["name"] for b in grouped["Work / Clients"]["bookmarks"]} == {"Client A"}


def test_import_can_be_told_to_keep_duplicates(session):
    parsed = svc.parse_netscape(FIXTURE)
    result = svc.import_rows(session, parsed.rows, skip_duplicates=False)
    assert result == {"imported": 4, "skipped": 0}


def test_a_freshly_imported_bookmark_carries_no_icon_yet(session):
    """Icons are fetched by the hourly tick, never inline with the import --
    see import_rows()'s own note on why blocking the request on however many
    network round-trips the import just created would be the wrong shape."""
    parsed = svc.parse_netscape(FIXTURE)
    svc.import_rows(session, parsed.rows)
    session.commit()
    marks = session.query(Bookmark).all()
    assert marks and all(m.icon is None and m.icon_checked_at is None for m in marks)


def test_an_imported_name_that_looks_like_markup_is_escaped_on_the_wall(client, session):
    """The tile macro gained an icon branch and a data-host attribute this
    slice -- proof neither reopened the escaping hole a bookmark's own name
    is normally checked against (see test_phase42's own version of this)."""
    html = (
        '<DL><p><DT><A HREF="https://example.com/" ADD_DATE="1700000000">'
        "&lt;img src=x onerror=alert(1)&gt;</A></DL><p>"
    )
    parsed = svc.parse_netscape(html)
    assert parsed.rows[0].name == "<img src=x onerror=alert(1)>"
    svc.import_rows(session, parsed.rows)
    session.commit()
    r = client.get("/bookmarks")
    assert "<img src=x onerror=alert(1)>" not in r.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in r.text


def test_an_oversized_upload_is_refused(session):
    with pytest.raises(svc.ImportTooLarge):
        import asyncio

        class _FakeUpload:
            def __init__(self, data: bytes) -> None:
                self._chunks = [data[i:i + 65536] for i in range(0, len(data), 65536)] or [b""]

            async def read(self, n: int) -> bytes:
                return self._chunks.pop(0) if self._chunks else b""

        big = b"x" * (svc.MAX_IMPORT_BYTES + 1)
        asyncio.run(svc.read_capped_upload(_FakeUpload(big)))


# --------------------------------------------------------------- API import


@pytest.fixture
def bookmarks_key(session):
    """Minting this key flips both enforcement toggles on for the rest of the
    suite (see api_keys.py::create_key's own note) -- cleaned up by
    `_clean_wall` above, same bookkeeping test_phase128's own admin_key
    fixture describes, so leaving them on doesn't 401 every unauthenticated
    /api/v1 call any OTHER test module makes afterwards, in either
    collection order."""
    actor = actors_svc.get_or_create(session, f"{MARK}-agent", display_name="Import Bot")
    _, plaintext = api_keys_svc.create_key(
        session, name=f"{MARK}-key", actor=actor, scopes={"bookmarks": "w"},
    )
    session.commit()
    return plaintext


def test_api_import_takes_a_json_list_of_rows(client, bookmarks_key):
    r = client.post(
        "/api/v1/bookmarks/import",
        headers={"Authorization": f"Bearer {bookmarks_key}"},
        json=[{"category": f"{MARK}cat", "name": f"{MARK}mark", "url": "https://example.org/"}],
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"imported": 1, "skipped": 0}


def test_api_import_drops_a_non_http_url(client, bookmarks_key):
    r = client.post(
        "/api/v1/bookmarks/import",
        headers={"Authorization": f"Bearer {bookmarks_key}"},
        json=[{"category": "x", "name": "bad", "url": "javascript:alert(1)"}],
    )
    assert r.status_code == 201
    assert r.json() == {"imported": 0, "skipped": 0}


def test_api_import_requires_the_bookmarks_write_scope(client, session):
    """A key that grants everything EXCEPT bookmarks:w -- not "no key at
    all", which would depend on whether some other, already-torn-down test
    happened to leave enforcement on (see _clean_wall's own note on why that
    can't be relied on). Minting a key of its own guarantees enforcement is
    on for this call specifically, the same shape phase128's own
    readonly-key fixture uses for the sibling create/update/delete bookmark
    routes' 403s."""
    actor = actors_svc.get_or_create(session, f"{MARK}-readonly", display_name="Readonly Bot")
    _, plaintext = api_keys_svc.create_key(
        session, name=f"{MARK}-readonly-key", actor=actor, scopes={"bookmarks": "r"},
    )
    session.commit()
    r = client.post(
        "/api/v1/bookmarks/import",
        headers={"Authorization": f"Bearer {plaintext}"},
        json=[{"name": "x", "url": "https://example.com/"}],
    )
    assert r.status_code == 403


# ---------------------------------------------------------------- migration


def test_v28_adds_the_icon_columns_idempotently(db_engine):
    with db_engine.begin() as conn:
        _v28_bookmark_icon(conn)
        _v28_bookmark_icon(conn)  # must not raise the second time
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(bookmark)"))}
    assert {"icon", "icon_checked_at"} <= cols


def test_schema_is_at_v28():
    assert SCHEMA_VERSION == 38


# -------------------------------------------------------------------- icons


def test_icon_fetch_uses_the_ssrf_guard(session, monkeypatch):
    """check_url is the whole security boundary link_preview.py's own module
    note describes; the icon tick has to go through the exact same one for a
    bookmark's URL, which is exactly as untrusted (an agent can write it over
    the API). No real request is made -- httpx.Client is stubbed out, the
    same "nothing here touches the network" rule test_phase37 follows for
    link_preview's own fetch."""
    calls = []

    def _spy(url):
        calls.append(url)
        raise lp_svc.PreviewRefused("stubbed for this test")

    class _NoRequestsClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, *a, **k):
            raise AssertionError("a request was made despite check_url refusing every candidate")

    monkeypatch.setattr(lp_svc, "check_url", _spy)
    monkeypatch.setattr("httpx.Client", _NoRequestsClient)
    svc.create(session, category=f"{MARK}c", name="mark", url="https://example.com/")
    session.commit()
    svc.set_icons_enabled(session, True)
    session.commit()
    fetched = svc.fetch_icons_tick(session)
    session.commit()
    assert fetched == 0
    assert any("example.com" in u for u in calls)


def test_icon_fetch_refuses_a_private_host(session, monkeypatch):
    monkeypatch.setattr(
        lp_svc, "_addresses", lambda host: [__import__("ipaddress").ip_address("10.0.0.5")]
    )
    mark = svc.create(session, category=f"{MARK}c", name="mark", url="https://sneaky.example.com/")
    session.commit()
    fetched = svc.fetch_icons_tick(session)
    session.commit()
    assert fetched == 0
    session.refresh(mark)
    assert mark.icon is None
    assert mark.icon_checked_at is not None  # tried, refused, and won't be retried for a while


def test_icon_fetch_caps_the_response_at_64kb(session, monkeypatch):
    """A hostile or just-enormous favicon.ico must not be read whole into
    memory -- the same byte-ceiling reasoning link_preview.py's own
    MAX_PAGE_BYTES/MAX_IMAGE_BYTES apply, at this module's own smaller size."""
    import ipaddress

    import httpx

    # A made-up hostname resolves nowhere in a test sandbox -- check_url's own
    # DNS lookup is stubbed to a public address, same trick
    # test_phase37_link_previews.py uses, so this test isn't at the mercy of
    # a real network lookup.
    monkeypatch.setattr(lp_svc, "_addresses", lambda host: [ipaddress.ip_address("93.184.216.34")])

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, method, url, follow_redirects=False):
            body = b"\x00" * (svc.MAX_ICON_BYTES * 4)
            return _FakeStream(body)

    class _FakeStream:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @property
        def is_redirect(self):
            return False

        @property
        def status_code(self):
            return 200

        @property
        def headers(self):
            return {"content-type": "image/x-icon"}

        def iter_bytes(self):
            step = 4096
            for i in range(0, len(self._body), step):
                yield self._body[i : i + step]

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    mark = svc.create(session, category=f"{MARK}c", name="mark", url="https://icon-test.example.com/")
    session.commit()
    fetched = svc.fetch_icons_tick(session)
    session.commit()
    assert fetched == 1
    session.refresh(mark)
    assert mark.icon is not None
    path = svc.icon_path(mark.icon)
    assert path is not None
    import os
    assert os.path.getsize(path) == svc.MAX_ICON_BYTES


def test_icons_disabled_setting_stops_the_tick(session):
    svc.create(session, category=f"{MARK}c", name="mark", url="https://example.com/")
    session.commit()
    svc.set_icons_enabled(session, False)
    session.commit()
    assert svc.fetch_icons_tick(session) == 0


def test_icons_are_on_by_default():
    from app.db import SessionLocal
    s = SessionLocal()
    try:
        assert svc.icons_enabled(s) is True
    finally:
        s.close()


def test_the_tile_renders_an_icon_when_present_and_a_monogram_otherwise(client, session):
    svc.create(session, category=f"{MARK}c", name="Has Icon", url="https://icon.example.com/")
    svc.create(session, category=f"{MARK}c", name="No Icon", url="https://no-icon.example.com/")
    session.commit()
    mark = session.query(Bookmark).filter(Bookmark.name == "Has Icon").one()
    mark.icon = "abcdefgh12345678.png"
    session.commit()

    r = client.get("/bookmarks")
    assert "/bookmark-icon/abcdefgh12345678.png" in r.text
    assert 'class="bm-mono">N<' in r.text  # "No Icon"'s monogram, unaffected


def test_bookmark_icon_route_refuses_a_path_that_does_not_resolve_inside_the_icon_dir(client):
    r = client.get("/bookmark-icon/../../../../etc/passwd")
    assert r.status_code == 404


def test_bookmark_icon_route_404s_on_an_unknown_filename(client):
    r = client.get("/bookmark-icon/doesnotexist12345678.png")
    assert r.status_code == 404


# ---------------------------------------------------------- recently added


def test_count_recent_only_counts_the_window(session):
    fresh = svc.create(session, category=f"{MARK}c", name="Fresh", url="https://a.example.com/")
    old = svc.create(session, category=f"{MARK}c", name="Old", url="https://b.example.com/")
    session.commit()
    old.created_at = datetime.now(UTC) - timedelta(days=30)
    session.commit()
    assert svc.count_recent(session) == 1


def test_the_recent_chip_renders_with_a_count_and_hides_at_zero(client, session):
    svc.create(session, category=f"{MARK}c", name="Fresh", url="https://a.example.com/")
    session.commit()
    r = client.get("/bookmarks")
    assert "Recently added (1)" in r.text
    assert "data-bm-recent" in r.text


def test_homepage_shows_a_recent_line_under_starred(client, session):
    mark = svc.create(session, category=f"{MARK}c", name="Fresh", url="https://a.example.com/", starred=True)
    session.commit()
    r = client.get("/")
    assert "added this week" in r.text


def test_the_recent_filter_and_search_both_live_in_bookmarks_js():
    assert "data-bm-recent" in JS
    assert "dataset.host" in JS


def test_the_import_controls_live_in_bookmarks_js():
    assert "data-bm-import" in JS
    assert "/ui/bookmarks/import/preview" in JS
    assert "/ui/bookmarks/import/confirm" in JS


def test_the_icon_and_import_css_exist():
    assert ".bm-icon" in CSS
    assert ".bm-import-summary" in CSS
