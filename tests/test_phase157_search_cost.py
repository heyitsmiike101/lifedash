"""Slice 13A: `/ui/search` was paying a NAS filename walk (nas.find_by_name's
own 4-second budget) for almost every request, because the only early
return was `kind=notes&format=json`. Everything else -- `kind=posts`,
`kind=bookmarks`, and critically `kind=all&format=json`, the exact request
the editor's "Link to..." picker (notes.js's openLinkToPanel) fires on
every keystroke -- fell through to `nas.find_by_name(...)` and paid its
full budget whenever the query didn't match a filename early. On the owner's
live host that turned "type a note's name into Link to..." into a 4-second
wait before the picker even offered the note, by which point he'd already
hit Enter and linked the wrong thing (see BRIEF_13A_search_nas_cost.md's
measurements).

Two changes in app/routers/ui.py::ui_global_search fix this:

1. The NAS walk itself is now gated on `kind in ("", "all", "files")` --
   the only kinds that can ever surface a file. `notes`, `items`, `posts`
   and `bookmarks` can't contain a file and now never pay for the walk,
   regardless of `format`.
2. A new `kind=link&format=json` -- `kind=all` minus bookmarks and files --
   is what notes.js's picker now asks for instead of `kind=all`. It was
   never rendering either of those two anyway (renderLinkToResults has no
   "file" or "bookmark" group), so the walk was pure dead weight for it.
   `kind=all` keeps searching Files: that JSON contract is Phase 5's, kept
   deliberately (see the brief's "Do not") even though nothing consumes a
   `file` row from it today, and the command palette that DOES ask for
   `kind=all` (palette.js) is a separate surface from the picker this bug
   was about.

This module asserts the call-count gate directly (monkeypatching
`app.routers.ui.nas.find_by_name` to record calls) rather than timing a
real sleep, so it stays fast and deterministic in CI; a real-browser timing
check lives in tools/webkit per the brief.
"""

from __future__ import annotations

from app.models import KVSetting
from app.services import files as files_svc
from app.services import notes as notes_svc
from app.services import nas
import app.routers.ui as ui_router


def _clear_nas(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


def _configure_nas(session):
    files_svc.save_host(
        session, name="Phase157 NAS", host="phase157.test", share="media",
        username="lifedash", password="hunter2",
    )
    session.commit()


class _CountingFinder:
    """Stands in for nas.find_by_name: records every call instead of
    dialing a share, so a test can assert "was this ever invoked" without
    needing a real (or fake-sleeping) NAS."""

    def __init__(self):
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        return {"truncated": False, "entries": []}


def _patch_finder(monkeypatch):
    finder = _CountingFinder()
    monkeypatch.setattr(ui_router.nas, "find_by_name", finder)
    return finder


# ------------------------------------------------ kinds that skip the walk


def test_notes_json_never_touches_the_nas(client, session, monkeypatch):
    _configure_nas(session)
    try:
        finder = _patch_finder(monkeypatch)
        r = client.get("/ui/search", params={"q": "Homelab", "kind": "notes", "format": "json"})
        assert r.status_code == 200
        assert finder.calls == 0
    finally:
        _clear_nas(session)


def test_items_json_never_touches_the_nas(client, session, monkeypatch):
    _configure_nas(session)
    try:
        finder = _patch_finder(monkeypatch)
        r = client.get("/ui/search", params={"q": "Homelab", "kind": "items", "format": "json"})
        assert r.status_code == 200
        assert finder.calls == 0
    finally:
        _clear_nas(session)


def test_posts_kind_never_touches_the_nas(client, session, monkeypatch):
    """kind=posts is not one of the two pre-existing JSON early returns,
    but posts still have no business paying for a file walk -- posts can't
    be files. Checked with both format values since the old code fell
    through to the walk regardless of format for this kind."""
    _configure_nas(session)
    try:
        finder = _patch_finder(monkeypatch)
        for fmt in ("", "json"):
            r = client.get("/ui/search", params={"q": "Homelab", "kind": "posts", "format": fmt})
            assert r.status_code == 200
        assert finder.calls == 0
    finally:
        _clear_nas(session)


def test_bookmarks_kind_never_touches_the_nas(client, session, monkeypatch):
    _configure_nas(session)
    try:
        finder = _patch_finder(monkeypatch)
        for fmt in ("", "json"):
            r = client.get("/ui/search", params={"q": "Homelab", "kind": "bookmarks", "format": fmt})
            assert r.status_code == 200
        assert finder.calls == 0
    finally:
        _clear_nas(session)


# --------------------------------------------- the editor's own picker call


def test_the_link_pickers_own_request_shape_never_touches_the_nas(client, session, monkeypatch):
    """The exact fetch notes.js's openLinkToPanel now issues: kind=link,
    format=json (see the fetch in app/static/notes.js's search()). It must
    be instant regardless of NAS health, and must still carry the note/
    item/post/project rows the picker actually renders."""
    _configure_nas(session)
    try:
        note = notes_svc.create_note(session, body="See the Homelab writeup.", title="Homelab notes")
        session.commit()
        finder = _patch_finder(monkeypatch)
        r = client.get("/ui/search", params={"q": "Homelab", "kind": "link", "format": "json"})
        assert r.status_code == 200
        assert finder.calls == 0
        rows = r.json()
        assert any(row["kind"] == "note" and row["id"] == note.id for row in rows)
        # And no "file" or "bookmark" kind ever appears -- renderLinkToResults
        # has no group for either, so kind=link never bothers building them.
        assert all(row["kind"] not in ("file", "bookmark") for row in rows)
    finally:
        _clear_nas(session)


def test_kind_link_matches_kind_all_minus_bookmarks_and_files(client, session):
    """kind=link isn't a different search, just kind=all with the two
    groups the picker never rendered removed -- so a note/item/post/project
    hit should show up identically in both."""
    note = notes_svc.create_note(session, body="Zzzlinkparity body", title="Zzzlinkparity note")
    session.commit()
    try:
        all_rows = client.get(
            "/ui/search", params={"q": "Zzzlinkparity", "kind": "all", "format": "json"},
        ).json()
        link_rows = client.get(
            "/ui/search", params={"q": "Zzzlinkparity", "kind": "link", "format": "json"},
        ).json()
        all_notes = [r for r in all_rows if r["kind"] == "note"]
        link_notes = [r for r in link_rows if r["kind"] == "note"]
        assert all_notes == link_notes
        assert any(r["id"] == note.id for r in all_notes)
    finally:
        pass


# ------------------------------------------- kinds that legitimately search files


def test_kind_all_still_calls_the_nas_when_configured(client, session, monkeypatch):
    """The command palette's own kind=all&format=json keeps its Phase 5
    file-search contract (the brief's "Do not remove file search from the
    command palette's own results") -- unlike the picker, it never switched
    off kind=all, so it still pays for (and still returns) a file hit."""
    _configure_nas(session)
    try:
        finder = _patch_finder(monkeypatch)
        r = client.get("/ui/search", params={"q": "Homelab", "kind": "all", "format": "json"})
        assert r.status_code == 200
        assert finder.calls == 1
    finally:
        _clear_nas(session)


def test_the_homepage_search_box_still_gets_file_hits(client, session, monkeypatch):
    """kind="" (or any kind not carved out above) is the homepage's own
    search box (overview.html's plain hx-get, no kind/format) -- the
    surface the owner asked to keep file search on. It should still call the
    NAS and still render a hit."""
    _configure_nas(session)
    try:
        def _fake_find_by_name(root, q, limit=8):
            entry = type("Entry", (), {"name": "Homelab-notes.pdf", "rel_path": "docs/Homelab-notes.pdf", "is_dir": False})()
            return {"truncated": False, "entries": [entry]}

        monkeypatch.setattr(ui_router.nas, "find_by_name", _fake_find_by_name)
        r = client.get("/ui/search", params={"q": "Homelab"})
        assert r.status_code == 200
        assert "Homelab-notes.pdf" in r.text
    finally:
        _clear_nas(session)


def test_a_nas_error_on_the_homepage_box_still_swallows_cleanly(client, session, monkeypatch):
    """The existing NasError swallow (defect 3 in the brief) still holds
    once the gate is an explicit kind allowlist rather than unconditional."""
    _configure_nas(session)
    try:
        def _raise(*args, **kwargs):
            raise nas.NasError("share unreachable")

        monkeypatch.setattr(ui_router.nas, "find_by_name", _raise)
        r = client.get("/ui/search", params={"q": "Homelab"})
        assert r.status_code == 200
    finally:
        _clear_nas(session)


def test_no_nas_configured_means_no_call_at_all(client, session, monkeypatch):
    """apply_config() returning nothing already short-circuits before the
    walk -- unchanged by this slice, asserted here as a baseline."""
    _clear_nas(session)
    finder = _patch_finder(monkeypatch)
    r = client.get("/ui/search", params={"q": "Homelab"})
    assert r.status_code == 200
    assert finder.calls == 0
