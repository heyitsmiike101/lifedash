"""Two Files features: a per-device sort toggle, and a bounded "Recent files"
walk.

Sort is service-level (nas.sort_entries / nas.list_dir) with a cookie-driven
default at the route, mirroring FILES_VIEW_COOKIE exactly -- see
app/routers/ui.py's _resolve_sort. Recent is nas.find_recent(): a
breadth-first walk bounded by an entry budget AND a wall-clock budget,
whichever is hit first, that says so in the result rather than silently
presenting a partial answer as complete (the repo's "no silent caps" rule).
"""

from __future__ import annotations

import re
from datetime import datetime

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend

_POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)


def _clear(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


@pytest.fixture
def fake_nas(client, session):
    backend = MemoryBackend({
        "Sorted": DIR,
        "Sorted/AAA_dir": DIR,
        "Sorted/zzz_dir": DIR,
        "Recent": DIR,
        "Recent/Docs": DIR,
        "Recent/Docs/Sub": DIR,
        "Recent/Photos": DIR,
    })
    # ------------------------------------------------------------- for sort
    backend.put("Sorted/apple.txt", b"a" * 10, modified=datetime(2026, 1, 1))
    backend.put("Sorted/Cherry.txt", b"c" * 30, modified=datetime(2026, 1, 2))
    backend.put("Sorted/Banana.txt", b"b" * 50, modified=datetime(2026, 1, 3))

    # ----------------------------------------------------------- for recent
    # All under Recent/ so a walk scoped there sees only these five files --
    # Sorted/* lives elsewhere in the same tree precisely to prove the walk
    # respects subtree scope rather than crawling the whole share.
    backend.put("Recent/a.txt", b"1", modified=datetime(2026, 1, 1))
    backend.put("Recent/Docs/old.txt", b"2", modified=datetime(2026, 1, 2))
    backend.put("Recent/Photos/pic.jpg", b"3", modified=datetime(2026, 1, 3))
    backend.put("Recent/Docs/Sub/nested.txt", b"4", modified=datetime(2026, 1, 4))
    backend.put("Recent/Docs/report.pdf", b"5", modified=datetime(2026, 1, 5))
    # Newest of everything under Recent/, and must be excluded anyway: a
    # dotfile, mirroring the plain listing's default hidden-ness.
    backend.put("Recent/.DS_Store", b"junk", modified=datetime(2026, 1, 10))
    # The trash folder is always share-ROOT-level in the real app (nas.delete
    # -> ensure_dir(TRASH_DIR)), never nested under an arbitrary folder, so it
    # sits beside Sorted/ and Recent/ here too, dated newest of all.
    backend.put(nas.TRASH_DIR, DIR)
    backend.put(f"{nas.TRASH_DIR}/20260101-000000__old.txt", b"trash",
                modified=datetime(2026, 1, 11))

    files_svc.save_host(
        session, name="Test NAS", host="nas.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="",
        password="hunter2",
    )
    session.commit()
    nas.set_backend(backend, files_svc.load_config(session)[0])
    yield backend
    nas.set_backend(None)
    _clear(session)


# ==================================================================== sort ==


def test_sort_by_name_is_case_insensitive_dirs_first(fake_nas):
    entries = nas.list_dir("Sorted", sort="name", direction="asc")
    assert [e.is_dir for e in entries] == [True, True, False, False, False]
    dirs = [e.name for e in entries if e.is_dir]
    files = [e.name for e in entries if not e.is_dir]
    assert dirs == ["AAA_dir", "zzz_dir"]
    # Case-insensitive: "Banana" sorts between "apple" and "Cherry" by letter,
    # not shoved to the front by its capital B.
    assert files == ["apple.txt", "Banana.txt", "Cherry.txt"]


def test_sort_by_name_desc_flips_files_not_the_dirs_first_rule(fake_nas):
    entries = nas.list_dir("Sorted", sort="name", direction="desc")
    assert entries[0].is_dir and entries[1].is_dir, "dirs must still lead in desc"
    files = [e.name for e in entries if not e.is_dir]
    assert files == ["Cherry.txt", "Banana.txt", "apple.txt"]


def test_sort_by_mtime_both_directions(fake_nas):
    asc = [e.name for e in nas.list_dir("Sorted", sort="mtime", direction="asc") if not e.is_dir]
    assert asc == ["apple.txt", "Cherry.txt", "Banana.txt"]
    desc = [e.name for e in nas.list_dir("Sorted", sort="mtime", direction="desc") if not e.is_dir]
    assert desc == ["Banana.txt", "Cherry.txt", "apple.txt"]


def test_sort_by_size_both_directions(fake_nas):
    # apple=10 bytes, Cherry=30, Banana=50
    asc = [e.name for e in nas.list_dir("Sorted", sort="size", direction="asc") if not e.is_dir]
    assert asc == ["apple.txt", "Cherry.txt", "Banana.txt"]
    desc = [e.name for e in nas.list_dir("Sorted", sort="size", direction="desc") if not e.is_dir]
    assert desc == ["Banana.txt", "Cherry.txt", "apple.txt"]


@pytest.mark.parametrize("sort", ["name", "mtime", "size"])
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_dirs_always_group_before_files(fake_nas, sort, direction):
    entries = nas.list_dir("Sorted", sort=sort, direction=direction)
    flags = [e.is_dir for e in entries]
    assert flags == sorted(flags, reverse=True), (sort, direction, flags)


def test_route_defaults_from_the_sort_cookie(client, fake_nas):
    """No ?sort= at all -- the same shape as FILES_VIEW_COOKIE's own test."""
    try:
        client.cookies.set("lifedash_files_sort", "mtime,desc")
        r = client.get("/ui/files/list", params={"path": "Sorted"})
        assert r.status_code == 200
        assert r.text.index("Banana.txt") < r.text.index("Cherry.txt") < r.text.index("apple.txt")
    finally:
        client.cookies.delete("lifedash_files_sort")


def test_explicit_params_override_the_cookie(client, fake_nas):
    try:
        client.cookies.set("lifedash_files_sort", "mtime,desc")
        r = client.get("/ui/files/list", params={"path": "Sorted", "sort": "name", "dir": "asc"})
        assert r.status_code == 200
        assert r.text.index("apple.txt") < r.text.index("Banana.txt") < r.text.index("Cherry.txt")
    finally:
        client.cookies.delete("lifedash_files_sort")


def test_a_refresh_after_a_write_keeps_the_chosen_sort(client, fake_nas):
    """mkdir re-renders the same pane; it must not silently reset to Name/asc."""
    try:
        client.cookies.set("lifedash_files_sort", "size,desc")
        r = client.post("/ui/files/mkdir", data={"path": "Sorted", "name": "NewFolder"},
                        headers={"HX-Request": "true"})
        assert r.status_code == 200
        # Banana (50 bytes) then Cherry (30) then apple (10) -- size desc,
        # the cookie's choice, even though mkdir's own request never mentioned
        # sort at all.
        assert r.text.index("Banana.txt") < r.text.index("Cherry.txt") < r.text.index("apple.txt")
    finally:
        client.cookies.delete("lifedash_files_sort")


def test_sort_chips_render_active_state(client, fake_nas):
    r = client.get("/files", params={"path": "Sorted", "sort": "mtime", "dir": "desc"})
    assert r.status_code == 200
    assert 'data-sort-key="mtime"' in r.text
    assert 'data-sort-key="name"' in r.text
    assert 'data-sort-key="size"' in r.text
    assert not _POST_FORM.search(r.text), "the sort chips must not be a posting form"


# ================================================================== recent ==


def test_recent_returns_newest_first_files_only(fake_nas):
    result = nas.find_recent("Recent")
    names = [e.name for e in result["entries"]]
    assert names == ["report.pdf", "nested.txt", "pic.jpg", "old.txt", "a.txt"]
    assert all(not e.is_dir for e in result["entries"])
    assert result["truncated"] is False


def test_recent_respects_subtree_scope(fake_nas):
    result = nas.find_recent("Recent/Docs")
    names = {e.name for e in result["entries"]}
    assert names == {"report.pdf", "old.txt", "nested.txt"}
    assert "a.txt" not in names and "pic.jpg" not in names


def test_recent_skips_the_trash_folder(fake_nas):
    # Trash is share-root-level, so only a walk from the root can even reach
    # it -- Sorted/* and Recent/*'s own real files are along for the ride,
    # which is fine: the assertion is about what must NOT be there.
    result = nas.find_recent("")
    names = [e.name for e in result["entries"]]
    assert "old.txt" in names   # the real Recent/Docs/old.txt
    assert not any(e.rel_path.startswith(nas.TRASH_DIR) for e in result["entries"])


def test_recent_skips_hidden_entries(fake_nas):
    result = nas.find_recent("Recent")
    assert all(e.name != ".DS_Store" for e in result["entries"])


def test_recent_honors_the_entry_budget(fake_nas):
    for i in range(30):
        fake_nas.put(f"Recent/Photos/bulk{i:02d}.txt", b"x", modified=datetime(2026, 2, 1))
    result = nas.find_recent("Recent/Photos", entry_budget=5)
    assert result["truncated"] is True
    assert result["examined"] == 5
    assert len(result["entries"]) <= 5


def test_recent_route_error_pane_on_unknown_host(client, fake_nas):
    r = client.get("/ui/files/recent", params={"host": "not-a-real-host"})
    assert r.status_code == 200
    # Rendered through the same {{ error }} escaping as every other pane, so
    # the apostrophe in the message comes back as &#39; -- match around it.
    assert "one of the configured NAS hosts" in r.text


def test_recent_route_renders_newest_first_with_parent_links(client, fake_nas):
    r = client.get("/ui/files/recent", params={"path": "Recent"})
    assert r.status_code == 200
    text = r.text
    assert text.index("report.pdf") < text.index("nested.txt") < text.index("pic.jpg")
    # Each row's own folder, clickable back into the browser.
    assert "/ui/files/list?path=Recent/Docs" in text
    assert "/ui/files/list?path=Recent/Photos" in text
    # A way back to the ordinary listing of the same folder.
    assert "Back to browse" in text
    assert not _POST_FORM.search(text)


def test_recent_route_says_so_when_the_budget_was_hit(client, fake_nas, monkeypatch):
    monkeypatch.setattr(nas, "RECENT_ENTRY_BUDGET", 3)
    for i in range(20):
        fake_nas.put(f"Recent/Photos/bulk{i:02d}.txt", b"x", modified=datetime(2026, 2, 1))
    r = client.get("/ui/files/recent", params={"path": "Recent/Photos"})
    assert r.status_code == 200
    assert "Searched the first 3 entries" in r.text
    assert "may be missing" in r.text
