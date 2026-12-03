"""The Files page.

The three things in here that genuinely must not regress are path traversal,
zip-slip and zip bombs. Everything else is a file browser; those three are the
difference between a file browser and a way to write anywhere on the NAS.
"""

from __future__ import annotations

import io
import zipfile

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from app.services import unzip as unzip_svc
from tests.fake_nas import DIR, MemoryBackend


@pytest.fixture
def fake_nas(client, session):
    backend = MemoryBackend({
        "Photos": DIR,
        "Photos/2026": DIR,
        "Photos/2026/beach.jpg": b"jpegbytes",
        "Docs": DIR,
        "Docs/report.pdf": b"%PDF-1.4",
        "secret.txt": b"top secret",
    })
    files_svc.save_host(
        session, name="Test NAS", host="nas.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    # The config handed to set_backend has to be exactly what load_config
    # returns, or apply_config sees a change on the first request and throws
    # the fake away in favour of a real SMB connection.
    nas.set_backend(backend, files_svc.load_config(session)[0])
    yield backend
    nas.set_backend(None)
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


# ============================================================== path safety ==


@pytest.mark.parametrize("bad", [
    "../etc/passwd", "a/../../b", "..", "./..", "a/..",
    "//evil/share/x",
    "\\\\evil\\share\\x", "a\\..\\..\\b",
    "C:/Windows", "c:\\windows",
    "photos/\x00.txt",
    "a/con.txt", "a/PRN", "a/name.", "a/name ",
    "a/b:stream", "a/b?c", "a/b*", 'a/b"c', "a/b|c", "a/b<c", "a/b\x01c",
    "a/" + "b" * 300,
    "/".join(["x"] * 100),
    "x" * 2000,
])
def test_normalize_rel_refuses(bad):
    with pytest.raises(nas.NasPathError):
        nas.normalize_rel(bad)


@pytest.mark.parametrize("raw,expected", [
    ("", ""),
    ("a", "a"),
    ("a/b", "a/b"),
    ("a//b", "a/b"),
    ("a/./b", "a/b"),
    ("a\\b", "a/b"),            # both separators mean the same thing
    ("/leading", "leading"),
    ("trailing/", "trailing"),
    ("Photos/2026/beach.jpg", "Photos/2026/beach.jpg"),
    ("naïve café.txt", "naïve café.txt"),
    ("a file with spaces & #hash.txt", "a file with spaces & #hash.txt"),
])
def test_normalize_rel_accepts(raw, expected):
    assert nas.normalize_rel(raw) == expected


def test_dot_dot_is_refused_not_resolved():
    """Popping components makes the result depend on how many came before, and
    every traversal bug in this shape of code is a disagreement about that
    arithmetic. Nothing in the UI ever needs to send '..'."""
    with pytest.raises(nas.NasPathError, match=r"\.\."):
        nas.normalize_rel("a/b/../c")


def test_trailing_dots_and_spaces_are_refused():
    """Windows silently strips them, so 'report.txt ' and 'report.txt' are the
    same file to the server and different strings to us -- which defeats every
    check that compares paths."""
    for bad in ("report.txt ", "report.txt.", "folder "):
        with pytest.raises(nas.NasPathError):
            nas.check_component(bad)


TRAVERSALS = ["../../etc/passwd", "..", "a/../../b", "\\\\evil\\share", "C:/Windows"]


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_no_read_route_accepts_a_traversal(client, fake_nas, bad):
    fake_nas.calls.clear()
    r = client.get("/ui/files/list", params={"path": bad})
    assert r.status_code == 200        # an error pane, never a 500
    assert "not allowed" in r.text or "not accepted" in r.text or "isn't" in r.text
    # The traversal itself must never reach the backend. Asserting "no scandir
    # at all" was too strong once the page started purging the trash on open --
    # that is a legitimate listing of a known-safe path, and MemoryBackend
    # raises on its own if anything unsafe ever gets through.
    assert not any(bad in path for _op, path in fake_nas.calls), fake_nas.calls


@pytest.mark.parametrize("route", ["/ui/files/delete", "/ui/files/unzip"])
@pytest.mark.parametrize("bad", TRAVERSALS)
def test_no_write_route_accepts_a_traversal(client, fake_nas, route, bad):
    before = dict(fake_nas.files)
    r = client.post(route, data={"path": bad}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert fake_nas.files == before, "a traversal changed something on the NAS"


@pytest.mark.parametrize("bad", ["../evil", "a/b", "..", "con.txt", "name."])
def test_the_name_field_is_validated_too(client, fake_nas, bad):
    """The field a reviewer's eye slides past. `path` gets the attention;
    `name` is where a separator would actually land."""
    before = dict(fake_nas.files)
    r = client.post("/ui/files/mkdir", data={"path": "", "name": bad},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert fake_nas.files == before


def test_rename_cannot_move_a_file_out_of_its_folder(client, fake_nas):
    r = client.post("/ui/files/rename",
                    data={"path": "Docs/report.pdf", "name": "../report.pdf"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "docs/report.pdf" in fake_nas.paths()
    assert "report.pdf" not in fake_nas.paths()


def test_upload_relative_path_is_validated(client, fake_nas):
    r = client.post(
        "/ui/files/upload",
        data={"path": "Docs", "relative_path": "../../escaped.txt"},
        files={"file": ("x.txt", io.BytesIO(b"x"), "text/plain")},
        headers={"HX-Request": "true"},
    )
    assert r.json()["ok"] is False
    assert "escaped.txt" not in fake_nas.paths()


def test_the_root_cannot_be_deleted(client, fake_nas):
    r = client.post("/ui/files/delete", data={"path": ""}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert fake_nas.files, "the whole share was emptied"


# =================================================================== unzip ==


def _zip(entries, dirs=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in dirs:
            zf.writestr(name if name.endswith("/") else name + "/", "")
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def test_unzip_extracts_into_a_new_sibling_folder(client, fake_nas):
    fake_nas.put("backup.zip", _zip([("a.txt", "one"), ("sub/b.txt", "two")]))
    r = client.post("/ui/files/unzip", data={"path": "backup.zip"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "backup/a.txt" in fake_nas.paths()
    assert "backup/sub/b.txt" in fake_nas.paths()


def test_unzip_refuses_a_zip_slip(client, fake_nas):
    """And the entry BEFORE the bad one must not have been written either --
    that is the point of validating the whole archive first."""
    fake_nas.put("evil.zip", _zip([("ok.txt", "fine"), ("../../escaped.txt", "not fine")]))
    r = client.post("/ui/files/unzip", data={"path": "evil.zip"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "unsafe name" in r.text
    assert "evil/ok.txt" not in fake_nas.paths()
    assert not any("escaped" in p for p in fake_nas.paths())


def test_unzip_refuses_an_absolute_entry(client, fake_nas):
    fake_nas.put("abs.zip", _zip([("C:/Windows/x.txt", "no")]))
    r = client.post("/ui/files/unzip", data={"path": "abs.zip"},
                    headers={"HX-Request": "true"})
    assert "unsafe name" in r.text


def test_unzip_refuses_a_symlink_entry(client, fake_nas):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "../../../etc/passwd")
    fake_nas.put("link.zip", buf.getvalue())
    r = client.post("/ui/files/unzip", data={"path": "link.zip"},
                    headers={"HX-Request": "true"})
    assert "symbolic link" in r.text


def test_unzip_refuses_a_compression_bomb(client, fake_nas):
    """50MB of zeros compresses several thousand to one. Real text archives
    reach 40:1 and SQL dumps 100:1, so the 200:1 limit has real headroom."""
    fake_nas.put("bomb.zip", _zip([("big.bin", "\0" * (50 * 1024 * 1024))]))
    r = client.post("/ui/files/unzip", data={"path": "bomb.zip"},
                    headers={"HX-Request": "true"})
    assert "compresses" in r.text
    assert not any(p.startswith("bomb/") for p in fake_nas.paths())


def test_unzip_refuses_too_many_entries(client, fake_nas):
    entries = [(f"f{i}.txt", "x") for i in range(unzip_svc.MAX_ENTRIES + 1)]
    fake_nas.put("many.zip", _zip(entries))
    r = client.post("/ui/files/unzip", data={"path": "many.zip"},
                    headers={"HX-Request": "true"})
    assert "more than" in r.text


def test_unzip_refuses_a_lying_header(client, fake_nas, monkeypatch):
    """The declared sizes are a cheap pre-filter on a header the archive
    controls. This is the check that actually holds: bytes counted on the way
    out. Without it the ratio guard is decorative."""
    monkeypatch.setattr(unzip_svc, "MAX_ENTRY_UNCOMPRESSED", 1024)
    monkeypatch.setattr(unzip_svc, "RATIO_FLOOR", 10 ** 9)      # disable the pre-filter
    monkeypatch.setattr(unzip_svc, "MAX_TOTAL_UNCOMPRESSED", 10 ** 9)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", "A" * 100_000)
    raw = bytearray(buf.getvalue())
    fake_nas.put("liar.zip", bytes(raw))

    r = client.post("/ui/files/unzip", data={"path": "liar.zip"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert not any(p.startswith("liar/") and p.endswith(".bin") for p in fake_nas.paths())


def test_unzip_refuses_a_password_protected_archive():
    """Tested against plan_extract directly: zipfile recomputes flag_bits on
    write, so it cannot produce an encrypted archive to round-trip. Without
    this guard the failure is a RuntimeError halfway through extraction."""
    info = zipfile.ZipInfo("secret.txt")
    info.flag_bits |= 0x1

    class _FakeZip:
        def infolist(self):
            return [info]

    with pytest.raises(unzip_svc.UnzipRefused, match="password-protected"):
        unzip_svc.plan_extract(_FakeZip(), "dest")


def test_a_folder_name_is_trimmed_rather_than_rejected(client, fake_nas):
    """A trailing space is a typo, not an attack. It is stripped before
    validation so the user gets the folder they meant -- check_component still
    refuses one that survives, because Windows would silently strip it later
    and every path comparison after that would disagree."""
    client.post("/ui/files/mkdir", data={"path": "", "name": "New Folder "},
                headers={"HX-Request": "true"})
    assert "new folder" in fake_nas.paths()


def test_unzip_will_not_overwrite_an_existing_folder(client, fake_nas):
    fake_nas.put("backup.zip", _zip([("a.txt", "one")]))
    fake_nas.files["backup"] = DIR
    r = client.post("/ui/files/unzip", data={"path": "backup.zip"},
                    headers={"HX-Request": "true"})
    assert "already exists" in r.text


def test_unzip_cleans_up_after_a_failure(client, fake_nas, monkeypatch):
    """Half-extracted is worse than not extracted: it looks like it worked."""
    fake_nas.put("half.zip", _zip([("a.txt", "one"), ("b.txt", "two")]))

    real_open_write = nas.open_write
    state = {"n": 0}

    def flaky(rel, *, overwrite=False):
        state["n"] += 1
        if state["n"] > 1:
            raise nas.NasError("simulated NAS failure")
        return real_open_write(rel, overwrite=overwrite)

    monkeypatch.setattr(nas, "open_write", flaky)
    monkeypatch.setattr(unzip_svc.nas, "open_write", flaky)

    client.post("/ui/files/unzip", data={"path": "half.zip"}, headers={"HX-Request": "true"})
    assert not any(p.startswith("half/") for p in fake_nas.paths())


# ============================================================== credentials ==


def test_the_password_is_never_rendered_anywhere(client, fake_nas, session):
    entry_id = files_svc.save_host(
        session, host="nas.test", share="media", username="lifedash",
        password="s3cr3t-sentinel",
    )
    session.commit()
    token = session.get(KVSetting, files_svc.SECRET_KEY).value["tokens"][entry_id]

    for path in ("/settings", "/files", "/", "/ui/files/list"):
        body = client.get(path).text
        assert "s3cr3t-sentinel" not in body, path
        assert token not in body, path


def test_the_stored_value_is_not_the_plaintext(client, fake_nas, session):
    files_svc.save_host(
        session, host="h", share="s", username="u", password="plaintext-here",
    )
    session.commit()
    row = session.get(KVSetting, files_svc.SECRET_KEY)
    assert "plaintext-here" not in str(row.value)


def test_a_blank_password_keeps_the_saved_one(client, fake_nas, session):
    entry_id = files_svc.save_host(
        session, name="Keeper", host="h", share="s", username="u", password="original",
    )
    session.commit()
    before = session.get(KVSetting, files_svc.SECRET_KEY).value["tokens"][entry_id]

    files_svc.save_host(
        session, entry_id=entry_id, name="Keeper", host="moved", share="s",
        username="u", password=None,
    )
    session.commit()
    session.expire_all()
    assert session.get(KVSetting, files_svc.SECRET_KEY).value["tokens"][entry_id] == before
    kept = [c for c in files_svc.load_config(session) if c.entry_id == entry_id][0]
    assert kept.password == "original"
    assert kept.host == "moved"


def test_clearing_the_password_removes_it(client, fake_nas, session):
    entry_id = files_svc.save_host(
        session, name="Clearme", host="h", share="s", username="u", password="gone-soon",
    )
    session.commit()
    files_svc.save_host(
        session, entry_id=entry_id, name="Clearme", host="h", share="s",
        username="u", password=None, clear_password=True,
    )
    session.commit()
    assert files_svc.has_password(session, entry_id) is False


def test_a_password_that_does_not_decrypt_degrades_quietly(client, fake_nas, session):
    """A rotated or lost key must not throw, and must not be handed to the NAS
    as a garbage password that walks the account into a lockout."""
    row = session.get(KVSetting, files_svc.SECRET_KEY)
    row.value = {"v": 2, "tokens": dict.fromkeys(row.value["tokens"], "not-a-real-token")}
    session.commit()

    cfgs = files_svc.load_config(session)
    assert cfgs
    assert all(c.password == "" for c in cfgs)
    assert client.get("/settings").status_code == 200


# ================================================================== the page ==


def test_the_page_lists_a_folder(client, fake_nas):
    html = client.get("/files").text
    assert "Photos" in html
    assert "Docs" in html
    assert "secret.txt" in html
    assert 'data-files-filter' in html, "the filter box is the whole point"


def test_ancestor_folders_render_as_their_own_columns(client, fake_nas):
    """Desktop shows the path you took, so a sibling is one click rather than a
    click and a back. Mobile hides all but the active one in CSS."""
    html = client.get("/ui/files/list", params={"path": "Photos/2026"}).text
    assert html.count("data-column-path=") == 3        # root, Photos, 2026
    assert 'data-column-path="Photos/2026"' in html
    assert "files-column is-active" in html


def test_only_the_deepest_column_is_active(client, fake_nas):
    html = client.get("/ui/files/list", params={"path": "Photos/2026"}).text
    assert html.count("files-column is-active") == 1


def test_the_open_child_is_marked_in_its_parent_column(client, fake_nas):
    """So the column stack reads as a path rather than as three unrelated
    lists."""
    html = client.get("/ui/files/list", params={"path": "Photos/2026"}).text
    assert "is-open" in html


def test_junk_files_are_marked_hidden_rather_than_dropped(client, fake_nas):
    """In the DOM so the toggle is instant, and counted so the count is honest.
    A .DS_Store in every folder is the single noisiest thing on a share that a
    Mac has ever touched."""
    fake_nas.put(".DS_Store", b"junk")
    html = client.get("/ui/files/list", params={"path": ""}).text
    assert 'data-hidden="1"' in html
    assert "is-hidden" in html


def test_a_row_carries_what_the_client_sorts_on(client, fake_nas):
    """Filter and sort run over the DOM, so every row needs its own key, size
    and timestamp -- reading them out of the text would break on the first
    filename containing a number."""
    html = client.get("/ui/files/list", params={"path": "Docs"}).text
    assert 'data-key="report.pdf"' in html
    assert "data-size=" in html
    assert "data-modified=" in html


def test_a_huge_folder_is_truncated_rather_than_slow(client, fake_nas, monkeypatch):
    from app.routers import ui as ui_module

    monkeypatch.setattr(ui_module, "FILES_MAX_ENTRIES", 5)
    for i in range(12):
        fake_nas.put(f"Docs/file{i:02d}.txt", b"x")
    html = client.get("/ui/files/list", params={"path": "Docs"}).text
    assert "more not shown" in html


def test_navigating_into_a_folder(client, fake_nas):
    html = client.get("/ui/files/list", params={"path": "Photos/2026"}).text
    assert "beach.jpg" in html
    assert "files-crumbs" in html


def test_an_unconfigured_nas_says_so_instead_of_erroring(client, session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()
    nas.set_backend(None)

    r = client.get("/files")
    assert r.status_code == 200
    assert "No NAS set up yet" in r.text


def test_an_unreachable_nas_renders_an_error_not_a_500(client, fake_nas):
    fake_nas.fail_with = ConnectionRefusedError("connection refused")
    r = client.get("/files")
    assert r.status_code == 200
    assert "settings-error" in r.text


def test_an_unreachable_nas_does_not_touch_any_other_page(client, fake_nas):
    """The sidebar renders on every page in the app. If it ever learns to ask
    the NAS anything, a sleeping NAS takes the whole dashboard down."""
    fake_nas.fail_with = ConnectionRefusedError("connection refused")
    fake_nas.calls.clear()
    for path in ("/", "/weather", "/notes", "/settings"):
        assert client.get(path).status_code == 200
    assert fake_nas.calls == [], f"the NAS was contacted by: {fake_nas.calls}"


def test_mkdir_creates_a_folder(client, fake_nas):
    r = client.post("/ui/files/mkdir", data={"path": "Docs", "name": "2027"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "docs/2027" in fake_nas.paths()


def test_rename_within_a_folder(client, fake_nas):
    client.post("/ui/files/rename",
                data={"path": "Docs/report.pdf", "name": "final.pdf"},
                headers={"HX-Request": "true"})
    assert "docs/final.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()


def test_delete_removes_a_folder_and_its_contents(client, fake_nas):
    client.post("/ui/files/delete", data={"path": "Photos"},
                headers={"HX-Request": "true"})
    assert not any(p.startswith("photos") for p in fake_nas.paths())


def test_upload_streams_a_file_into_the_current_folder(client, fake_nas):
    r = client.post(
        "/ui/files/upload",
        data={"path": "Docs", "relative_path": "notes.txt"},
        files={"file": ("notes.txt", io.BytesIO(b"hello nas"), "text/plain")},
        headers={"HX-Request": "true"},
    )
    assert r.json()["ok"] is True
    assert fake_nas.files["docs/notes.txt"] == b"hello nas"


def test_upload_rebuilds_a_dropped_folders_tree(client, fake_nas):
    client.post(
        "/ui/files/upload",
        data={"path": "", "relative_path": "trip/day1/a.txt"},
        files={"file": ("a.txt", io.BytesIO(b"x"), "text/plain")},
        headers={"HX-Request": "true"},
    )
    assert "trip/day1/a.txt" in fake_nas.paths()


def test_upload_will_not_overwrite(client, fake_nas):
    r = client.post(
        "/ui/files/upload",
        data={"path": "", "relative_path": "secret.txt"},
        files={"file": ("secret.txt", io.BytesIO(b"replaced"), "text/plain")},
        headers={"HX-Request": "true"},
    )
    assert r.json()["ok"] is False
    assert fake_nas.files["secret.txt"] == b"top secret"


def test_download_is_always_an_attachment(client, fake_nas):
    """Guessing a content type would serve an .html sitting on the NAS as
    active content from this app's own origin."""
    fake_nas.put("evil.html", b"<script>alert(1)</script>")
    r = client.get("/ui/files/download", params={"path": "evil.html"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"


def test_download_survives_a_hostile_filename(client, fake_nas):
    """A newline inside a response header is a second header."""
    fake_nas.put('bad"name\r\nX-Injected: yes.txt', b"x")
    r = client.get("/ui/files/download",
                   params={"path": 'bad"name\r\nX-Injected: yes.txt'})
    # Either it is refused as an invalid path, or the header is safe. Both are
    # correct; a CRLF reaching a header value is not.
    if r.status_code == 200:
        for value in r.headers.values():
            assert "\r" not in value and "\n" not in value
    assert "x-injected" not in {k.lower() for k in r.headers}


def test_a_folder_is_not_downloadable(client, fake_nas):
    assert client.get("/ui/files/download", params={"path": "Photos"}).status_code == 422


# =================================================================== chrome ==


def test_pinning_and_unpinning_a_shortcut(client, fake_nas, session):
    client.post("/ui/files/shortcut", data={"path": "Photos/2026", "label": "2026"},
                headers={"HX-Request": "true"})
    assert files_svc.shortcuts(session) == [
        {"label": "2026", "path": "Photos/2026", "host": "h1"}
    ]

    client.post("/ui/files/shortcut", data={"path": "Photos/2026", "remove": "1"},
                headers={"HX-Request": "true"})
    session.expire_all()
    assert files_svc.shortcuts(session) == []


def test_the_view_cookie_decides_the_first_paint(client, fake_nas):
    """Server-rendered from the cookie so the page doesn't paint one view and
    snap to the other a frame later, on every load."""
    assert "files-view-list" in client.get("/files").text     # list is the default
    client.cookies.set("lifedash_files_view", "grid")
    assert "files-view-grid" in client.get("/files").text
    client.cookies.delete("lifedash_files_view")


def test_a_cross_origin_write_is_refused(client, fake_nas):
    """The app has no login, so any page the browser loads can POST to it --
    same-origin policy stops the attacker reading the response, not the side
    effect. Before this feature that risked a note; now it risks the NAS."""
    before = dict(fake_nas.files)
    r = client.post("/ui/files/delete", data={"path": "secret.txt"},
                    headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert fake_nas.files == before


def test_files_is_in_the_sidebar(client, fake_nas):
    assert 'href="/files"' in client.get("/").text


# =================================================================== layout ==


def test_the_page_does_not_make_body_a_scroll_container():
    """`overflow-x: hidden` on body silently breaks position:sticky for
    everything inside it -- the Files toolbar stuck to a box that had already
    scrolled away, which reads as "sticky doesn't work" rather than as this
    rule. `clip` cuts the overflow without becoming a scrollport."""
    from pathlib import Path

    css = Path("app/static/app.css").read_text()
    assert "overflow-x: clip" in css
    assert "overflow-x: hidden" not in css


def _rule_bodies(selector: str) -> list[str]:
    """Every declaration block written for a selector, anywhere in the sheet.

    Scanning the file rather than slicing at the first @media, which is what the
    first version of these tests did -- app.css has several breakpoints and it
    was reading the wrong one.
    """
    from pathlib import Path

    css = Path("app/static/app.css").read_text()
    bodies, cursor = [], 0
    needle = selector + " {"
    while True:
        start = css.find(needle, cursor)
        if start == -1:
            return bodies
        end = css.index("}", start)
        bodies.append(css[start:end])
        cursor = end


def test_the_toolbar_sticks_on_narrow_screens():
    """604 rows is a long scroll and the control that shortens it must not be
    the first thing to leave the screen."""
    assert any("position: sticky" in body for body in _rule_bodies(".files-bar"))


def test_the_mobile_filter_is_16px_so_ios_does_not_zoom():
    """Safari zooms the whole page when a focused input is under 16px, and it
    does not zoom back out afterwards."""
    assert any("font-size: 16px" in body for body in _rule_bodies(".files-search input"))


def test_upload_progress_is_shared_and_not_owned_by_a_page(client, fake_nas):
    """One bar per file, from one helper, on every page that uploads. It hangs
    off body rather than off the Files pane because an upload outlives the
    thing that started it -- navigating a folder swaps the pane out from under
    an in-flight transfer, and a bar parented to it would vanish mid-upload."""
    from pathlib import Path

    # Both pages that can upload load it, and it is the SAME file -- which is
    # the whole claim in this test's name. It used to sit in base.html, which
    # proved it by giving it to every page including the six that cannot
    # upload anything; now each page that needs it says so.
    for page in ("section_files.html", "section_notes.html"):
        assert "uploads.js" in Path("app/templates", page).read_text(), page

    pane = Path("app/templates/partials/files_pane.html").read_text()
    assert "files-progress" not in pane, "the old single-bar strip is back"

    js = Path("app/static/uploads.js").read_text()
    # XHR is load-bearing: fetch cannot report upload progress at all.
    assert "XMLHttpRequest" in js
    assert "upload.onprogress" in js


# ==================================================================== trash ==


def test_delete_moves_to_the_trash_rather_than_destroying(client, fake_nas):
    """SMB has no recycle bin. Every other destructive action in this app is
    reversible for 30 days; delete was the one that wasn't, on a share that
    holds the only copy of things."""
    client.post("/ui/files/delete", data={"path": "Docs/report.pdf"},
                headers={"HX-Request": "true"})
    assert "docs/report.pdf" not in fake_nas.paths()
    trashed = [p for p in fake_nas.paths() if "__" in p]
    assert len(trashed) == 1
    assert "docs~report.pdf" in trashed[0], "the original path has to be recoverable"


def test_a_trashed_file_can_be_put_back(client, fake_nas):
    client.post("/ui/files/delete", data={"path": "Docs/report.pdf"},
                headers={"HX-Request": "true"})
    trashed = next(p for p in fake_nas.paths() if "__" in p)
    original = fake_nas.names[trashed]

    client.post("/ui/files/restore", data={"path": original},
                headers={"HX-Request": "true"})
    assert "docs/report.pdf" in fake_nas.paths()
    assert not [p for p in fake_nas.paths() if "__" in p]


def test_emptying_the_trash_deletes_for_real(client, fake_nas):
    """Without `permanent`, deleting something already IN the trash would move
    it deeper into the trash forever."""
    client.post("/ui/files/delete", data={"path": "Docs/report.pdf"},
                headers={"HX-Request": "true"})
    trashed = next(p for p in fake_nas.paths() if "__" in p)
    nas.delete(fake_nas.names[trashed], permanent=True)
    assert not [p for p in fake_nas.paths() if "__" in p]


def test_purge_removes_only_what_is_old_enough(client, fake_nas):
    from datetime import datetime, timedelta

    old = (datetime.now() - timedelta(days=120)).strftime("%Y%m%d-%H%M%S")
    new = datetime.now().strftime("%Y%m%d-%H%M%S")
    # The real delete path calls ensure_dir first; the fake needs the folder to
    # exist before it will list it, same as a real share would.
    fake_nas.put(nas.TRASH_DIR, DIR)
    fake_nas.put(f"{nas.TRASH_DIR}/{old}__ancient.txt", b"x")
    fake_nas.put(f"{nas.TRASH_DIR}/{new}__recent.txt", b"x")
    fake_nas.put(f"{nas.TRASH_DIR}/not-one-of-ours.txt", b"x")

    # Default retention is 90 days now, and configurable in Settings.
    assert nas.purge_trash() == 1
    remaining = fake_nas.paths()
    assert not any("ancient" in p for p in remaining)
    assert any("recent" in p for p in remaining)
    # Something we didn't put there is left alone rather than assumed disposable.
    assert any("not-one-of-ours" in p for p in remaining)


def test_the_purge_window_follows_the_setting(client, fake_nas):
    """One retention value governs notes, removed attachments and NAS files.
    Three separate settings would only ever disagree with each other."""
    from datetime import datetime, timedelta

    stamp = (datetime.now() - timedelta(days=45)).strftime("%Y%m%d-%H%M%S")
    fake_nas.put(nas.TRASH_DIR, DIR)
    fake_nas.put(f"{nas.TRASH_DIR}/{stamp}__middling.txt", b"x")

    assert nas.purge_trash(90) == 0, "45 days old, inside a 90-day window"
    assert nas.purge_trash(30) == 1, "same file, outside a 30-day window"


# =================================================== new file in a folder


def test_a_new_file_is_created_empty(client, fake_nas):
    """Reached from "New text file" on the folder menu."""
    from app.services import nas

    nas.new_file("", "todo")
    assert nas.exists("todo.txt")
    with nas.open_read("todo.txt") as fh:
        assert fh.read() == b""


def test_a_name_with_no_extension_becomes_txt(client, fake_nas):
    from app.services import nas

    assert nas.new_file("", "shopping") == "shopping.txt"


def test_a_name_that_has_its_own_extension_is_left_alone(client, fake_nas):
    """"notes.md" is not a request for "notes.md.txt"."""
    from app.services import nas

    assert nas.new_file("", "notes.md") == "notes.md"


def test_a_new_file_never_overwrites(client, fake_nas):
    """This is reached from a menu item, where quietly truncating a file that
    already had that name is the worst possible reading of the request."""
    from app.services import nas

    nas.write_stream("keep.txt", [b"important"])
    with pytest.raises(nas.NasError, match="already exists"):
        nas.new_file("", "keep.txt")
    with nas.open_read("keep.txt") as fh:
        assert fh.read() == b"important"


def test_a_new_file_needs_a_name(client, fake_nas):
    from app.services import nas

    with pytest.raises(nas.NasError):
        nas.new_file("", "   ")


def test_a_new_file_cannot_escape_the_share(client, fake_nas):
    from app.services import nas

    with pytest.raises(nas.NasError):
        nas.new_file("", "../escaped.txt")


def test_the_route_creates_the_file_in_the_named_folder(client, fake_nas):
    from app.services import nas

    nas.mkdir("", "NewFileTarget")
    r = client.post("/ui/files/newfile", data={"path": "NewFileTarget", "name": "plan"},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert nas.exists("NewFileTarget/plan.txt")


def test_the_newfile_prompt_posts_to_the_newfile_route(client, fake_nas):
    html = client.get("/ui/files/prompt?action=newfile&path=").text
    assert "/ui/files/newfile" in html
    assert "New text file" in html
