"""Drag-and-drop move for the Files page.

Service-level: nas.move() is the one place that composes destination-dir +
source-basename into a target path -- the whole point of a two-path signature
being here instead of in a router. Route-level: POST /ui/files/move mirrors
every sibling write route in ui.py -- apply_host, a NasError becomes the
inline error pane at 200 rather than a 500 or a raw 422, and success
re-renders the folder the moved thing came OUT of. Client-side: files.js wires
draggable rows to that endpoint without ever touching a path itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend

FILES_JS = Path("app/static/files.js").read_text()
FILES_ROW = Path("app/templates/partials/files_row.html").read_text()
FILES_PANE = Path("app/templates/partials/files_pane.html").read_text()

TRAVERSALS = ["../../etc/passwd", "..", "a/../../b", "\\\\evil\\share", "C:/Windows"]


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
    _clear(session)


@pytest.fixture
def two_nas(client, session):
    """Two boxes, so a `share=` alias test proves something -- picking the
    only configured entry would pass even if the alias resolution were dead
    code."""
    first = MemoryBackend({"Photos": DIR, "Photos/a.jpg": b"x"})
    second = MemoryBackend({"Backups": DIR, "Backups/db.sql": b"y"})
    files_svc.save_host(
        session, name="nas1", host="nas1.test", share="media",
        username="lifedash", password="hunter2",
    )
    files_svc.save_host(
        session, name="Attic", host="attic.test", share="cold",
        username="lifedash", password="hunter2",
    )
    session.commit()

    cfgs = files_svc.load_config(session)
    nas.set_backend(first, cfgs[0])
    nas.add_test_backend(second, cfgs[1])
    yield first, second
    nas.use_host(None)
    nas.set_backend(None)
    _clear(session)


# ============================================================ service level


def test_move_a_file_into_a_child_folder(fake_nas):
    target = nas.move("Docs/report.pdf", "Photos/2026")
    assert target == "Photos/2026/report.pdf"
    assert "photos/2026/report.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()


def test_move_a_file_up_to_the_parent_folder(fake_nas):
    nas.move("Photos/2026/beach.jpg", "Photos")
    assert "photos/beach.jpg" in fake_nas.paths()
    assert "photos/2026/beach.jpg" not in fake_nas.paths()


def test_move_a_file_up_to_the_root(fake_nas):
    nas.move("Docs/report.pdf", "")
    assert "report.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()


def test_move_a_whole_folder_and_its_contents(fake_nas):
    """Reuses the exact smbclient.rename() call nas.delete() already relies on
    to relocate a directory into TRASH_DIR -- so if that works in production,
    this does too."""
    target = nas.move("Photos/2026", "Docs")
    assert target == "Docs/2026"
    assert "docs/2026/beach.jpg" in fake_nas.paths()
    assert "photos/2026" not in fake_nas.paths()
    assert "photos/2026/beach.jpg" not in fake_nas.paths()


def test_move_refuses_a_missing_source(fake_nas):
    with pytest.raises(nas.NasError):
        nas.move("Docs/nope.pdf", "Photos")


def test_move_refuses_a_missing_destination_directory(fake_nas):
    with pytest.raises(nas.NasPathError):
        nas.move("Docs/report.pdf", "Nowhere")


def test_move_refuses_a_destination_that_is_a_file_not_a_folder(fake_nas):
    with pytest.raises(nas.NasPathError):
        nas.move("Docs/report.pdf", "secret.txt")


def test_move_refuses_a_name_collision(fake_nas):
    fake_nas.put("Photos/report.pdf", b"already here")
    with pytest.raises(nas.NasError):
        nas.move("Docs/report.pdf", "Photos")
    # and nothing was touched
    assert fake_nas.files["docs/report.pdf"] == b"%PDF-1.4"
    assert fake_nas.files["photos/report.pdf"] == b"already here"


def test_move_refuses_a_folder_into_itself(fake_nas):
    with pytest.raises(nas.NasPathError):
        nas.move("Photos", "Photos")


def test_move_refuses_a_folder_into_its_own_child(fake_nas):
    with pytest.raises(nas.NasPathError):
        nas.move("Photos", "Photos/2026")
    # the tree is exactly as it was
    assert "photos/2026/beach.jpg" in fake_nas.paths()


def test_move_to_the_same_folder_is_a_refused_no_op(fake_nas):
    with pytest.raises(nas.NasError):
        nas.move("Docs/report.pdf", "Docs")
    assert "docs/report.pdf" in fake_nas.paths()


def test_move_refuses_the_root_folder_as_the_source(fake_nas):
    with pytest.raises(nas.NasPathError):
        nas.move("", "Docs")


# =============================================================== the route


def test_move_route_moves_a_file_into_a_child_folder(client, fake_nas):
    r = client.post("/ui/files/move",
                     data={"path": "Docs/report.pdf", "dest": "Photos"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "photos/report.pdf" in fake_nas.paths()
    assert "docs/report.pdf" not in fake_nas.paths()


def test_move_route_returns_the_refreshed_listing_for_where_the_item_left(client, fake_nas):
    """Mirrors the sibling routes: the pane rendered afterwards is the folder
    the moved thing came OUT of (its old parent), the same as rename()."""
    r = client.post("/ui/files/move",
                     data={"path": "Docs/report.pdf", "dest": "Photos"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert 'id="files-pane"' in r.text
    assert "report.pdf" not in r.text


def test_move_route_reports_a_refusal_as_an_inline_error_not_a_crash(client, fake_nas):
    r = client.post("/ui/files/move",
                     data={"path": "Docs/report.pdf", "dest": "Nowhere"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "doesn&#39;t exist" in r.text or "doesn't exist" in r.text
    assert "docs/report.pdf" in fake_nas.paths()   # nothing moved


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_move_route_refuses_a_traversal_in_the_source(client, fake_nas, bad):
    before = dict(fake_nas.files)
    r = client.post("/ui/files/move", data={"path": bad, "dest": "Photos"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert fake_nas.files == before, "a traversal changed something on the NAS"
    assert "not allowed" in r.text or "not accepted" in r.text or "isn't" in r.text


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_move_route_refuses_a_traversal_in_the_destination(client, fake_nas, bad):
    before = dict(fake_nas.files)
    r = client.post("/ui/files/move", data={"path": "Docs/report.pdf", "dest": bad},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert fake_nas.files == before, "a traversal changed something on the NAS"


def test_move_route_handles_an_unknown_host_like_its_siblings(client, two_nas):
    r = client.post("/ui/files/move",
                     data={"path": "Photos/a.jpg", "dest": "", "host": "nope"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "isn&#39;t one of the configured NAS hosts" in r.text or \
           "isn't one of the configured NAS hosts" in r.text


def test_move_route_accepts_the_legacy_share_alias(client, two_nas):
    """Every link (and, now, every drop) this app writes carries `host=`, but
    `share=<name>` is what every link written before v1.10 said, and the
    other write routes still accept it -- so does this one."""
    first, second = two_nas
    r = client.post("/ui/files/move",
                     data={"path": "Backups/db.sql", "dest": "", "share": "cold"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "db.sql" in second.paths()
    assert "backups/db.sql" not in second.paths()
    assert "db.sql" not in first.paths()


# ========================================================== client wiring


def test_rows_are_draggable():
    assert 'draggable="true"' in FILES_ROW


def test_the_up_arrow_and_breadcrumbs_are_named_drop_targets():
    assert "data-drop-path=" in FILES_PANE


def test_files_js_wires_drag_and_drop_to_the_move_route():
    assert "dragstart" in FILES_JS
    assert "dragover" in FILES_JS
    assert '"drop"' in FILES_JS
    assert "/ui/files/move" in FILES_JS
    # a custom mimetype, so this can never be mistaken for (or mistake) an
    # OS-file drop handled by the same delegated listeners
    assert "text/lifedash-path" in FILES_JS
