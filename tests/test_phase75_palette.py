"""The command palette: Ctrl+K / Cmd+K from any page.

One route change, one new static file, one line in base.html. The route half
is an ADDITIVE extension of /ui/search (see its own docstring in ui.py): a
new `kind=all&format=json` mode that fans out over the same three services'
searches the HTML mode already uses, answered as
`[{kind, id, title, url}]` instead of a rendered fragment -- the palette's
own "one request per keystroke". The existing `kind=notes&format=json`
contract (the editor's "Link to..." picker, and test_phase59_links.py) is
untouched; the tests here prove that rather than assume it.

Decision, stated once here rather than only in a comment: an INFO bookmark
(no `url`, click-to-copy everywhere else it appears -- the wall, the
homepage's own search box) is left OUT of the palette's bookmark results
entirely, rather than given a fake URL or a special "navigate to /bookmarks
instead" case. The palette's contract is uniformly "Enter goes somewhere";
copy-to-clipboard is a different verb, and mixing it into the same Enter key
would make the one row you can't predict what it does.

Everything a keystroke actually has to answer -- does Ctrl+K really reach
the page over whatever the browser wants to do with that combination, does
typing find a real note, does Enter land on /notes?note=<id> with the modal
already open, does Escape close only the palette -- is proven for real in
tools/webkit/check_palette.mjs, modeled on check_links.mjs and
check_search.mjs. Everything else here is a plain pytest: the route's JSON
shape, and source assertions mirroring test_phase59_links.py's own
(textContent-only rows, no dynamic value ever reaching innerHTML, capture-
phase Escape, the metaKey-or-ctrlKey guard).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import Note, Post
from app.services import bookmarks as bm_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_palette.mjs"
_BASE_HTML = (_ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
_PALETTE_JS = (_ROOT / "app" / "static" / "palette.js").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _empty_slate(client, session):
    """Same isolation test_phase55_global_search.py uses for this same route
    -- a note, post or bookmark left behind by another test file would
    otherwise show up as a false hit in a kind=all response here."""
    session.execute(delete(Note))
    session.execute(delete(Post))
    bm_svc.save_all(session, [])
    session.commit()
    yield
    session.execute(delete(Note))
    session.execute(delete(Post))
    bm_svc.save_all(session, [])
    session.commit()


def _note(client, body, title=None):
    payload = {"body": body}
    if title is not None:
        payload["title"] = title
    r = client.post("/api/v1/notes", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _post(client, body, title=None):
    payload = {"body": body}
    if title is not None:
        payload["title"] = title
    r = client.post("/api/v1/posts", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _bookmark(session, name, *, url=None, info=None):
    mark = {"id": None, "name": name}
    mark["url"] = url or ""
    mark["info"] = info or ""
    bm_svc.save_all(session, [{"id": None, "name": "Palette Test", "bookmarks": [mark]}])
    session.commit()
    session.expire_all()
    return bm_svc.list_grouped(session)[0]["bookmarks"][0]


# ============================================================ /ui/search


def test_kind_all_returns_typed_rows_for_note_post_and_bookmark(client, session):
    marker = "palette-xyzzy-marker"
    note = _note(client, f"a note about {marker}", title=f"Note {marker}")
    post = _post(client, f"a post about {marker}", title=f"Post {marker}")
    bm = _bookmark(session, f"Bookmark {marker}", url="https://example.test/palette-thing")

    r = client.get("/ui/search", params={"q": marker, "kind": "all", "format": "json"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    rows = r.json()

    assert {
        "kind": "note", "id": note["id"], "title": f"Note {marker}",
        "url": f"/notes?note={note['id']}",
    } in rows
    assert {
        "kind": "post", "id": post["id"], "title": f"Post {marker}",
        "url": f"/posts#post-{post['id']}",
    } in rows
    assert {
        "kind": "bookmark", "id": bm["id"], "title": f"Bookmark {marker}",
        "url": bm["url"],
    } in rows


def test_kind_all_excludes_an_info_bookmark(client, session):
    marker = "palette-info-marker"
    _bookmark(session, f"IP {marker}", info="10.20.30.40")

    r = client.get("/ui/search", params={"q": marker, "kind": "all", "format": "json"})
    rows = r.json()
    assert not any(row["kind"] == "bookmark" for row in rows)


def test_kind_all_respects_this_devices_hidden_tags(client):
    """Same courtesy the HTML mode and the notes-only JSON mode already give
    -- a note this browser hides from the wall must not be offered by the
    palette either."""
    note = client.post("/api/v1/notes", json={
        "title": "quiet palette note", "body": "palette-hidden-marker",
        "tags": ["palettehideme"],
    }).json()
    try:
        client.post("/ui/settings/device", data={"hidden_note_tags": "palettehideme"},
                    headers={"HX-Request": "true"})
        r = client.get("/ui/search?q=palette-hidden-marker&kind=all&format=json",
                        headers={"HX-Request": "true"})
        assert r.json() == []

        client.post("/ui/settings/device", data={"hidden_note_tags": ""},
                    headers={"HX-Request": "true"})
        r = client.get("/ui/search?q=palette-hidden-marker&kind=all&format=json",
                        headers={"HX-Request": "true"})
        assert any(row["id"] == note["id"] for row in r.json())
    finally:
        client.post("/ui/settings/device", data={"hidden_note_tags": ""},
                    headers={"HX-Request": "true"})


def test_kind_all_on_an_empty_query_is_an_empty_list(client):
    r = client.get("/ui/search", params={"q": "", "kind": "all", "format": "json"})
    assert r.status_code == 200
    assert r.json() == []


def test_the_old_notes_json_contract_is_unchanged(client):
    """kind=notes&format=json must still answer exactly {id, title} -- the
    editor's "Link to..." picker (notes.js) and test_phase59_links.py both
    depend on this shape byte for byte. kind=all is additive, never a
    replacement for it."""
    note = _note(client, "a body about palette contract kumquats", title="Contract Kumquats")
    r = client.get("/ui/search",
                    params={"q": "palette contract kumquats", "kind": "notes", "format": "json"})
    assert r.status_code == 200
    assert r.json() == [{"id": note["id"], "title": "Contract Kumquats"}]


# =========================================================== base.html


def test_base_loads_palette_js_with_a_version():
    assert re.search(r'/static/palette\.js\?v=\{\{\s*static_version\s*\}\}', _BASE_HTML)


# ============================================================ palette.js


def test_rows_are_built_with_textcontent_only():
    assert "kindEl.textContent = KIND_LABEL[kind] || kind;" in _PALETTE_JS
    assert "titleEl.textContent = label;" in _PALETTE_JS


def test_no_innerhtml_ever_carries_a_row_value():
    """A note or post title, or a bookmark name, is content someone else
    wrote -- the only assignment to innerHTML anywhere in this file must be
    the harmless "clear the results box" one, never something built from a
    row or a page. Comments stripped first, the same way
    test_phase59_links.py strips them before checking notes.js -- otherwise
    this docstring's own prose (which says "innerHTML") would trip its own
    assertion."""
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _PALETTE_JS, flags=re.S)
    rhs = re.findall(r"innerHTML\s*=\s*(.+?);", code, flags=re.S)
    assert rhs, "expected at least the results-list clear"
    for value in rhs:
        assert "label" not in value
        assert "row." not in value
        assert "page." not in value


def test_escape_is_caught_on_the_capture_phase():
    """The same "topmost wins" shape notes.js's attach-pop and file-viewer
    overlays use against the note modal's own bubble-phase Escape handler
    (grep -a notes.js for "capture") -- a plain bubble listener here would
    lose the registration-order race if a note happened to be open
    underneath when Ctrl+K was pressed."""
    assert 'document.addEventListener("keydown", onKeyCapture, true);' in _PALETTE_JS
    assert 'document.removeEventListener("keydown", onKeyCapture, true);' in _PALETTE_JS
    assert 'e.key !== "Escape"' in _PALETTE_JS


def test_ctrl_k_checks_meta_or_ctrl():
    assert "e.metaKey || e.ctrlKey" in _PALETTE_JS


def test_ctrl_k_always_preventdefaults_before_checking_open_state():
    """Swallowed unconditionally on the combination -- there is no reliable
    way to tell a browser-chrome binding on Ctrl/Cmd+K apart from an
    ordinary page keydown listener, so the only binding that wins every time
    is one that never asks the question."""
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _PALETTE_JS, flags=re.S)
    m = re.search(
        r'if \(!\(e\.metaKey \|\| e\.ctrlKey\)\) return;\s*e\.preventDefault\(\);',
        code,
    )
    assert m, "expected preventDefault immediately after the ctrl/cmd guard"


def test_debounce_is_about_150ms():
    assert "150)" in _PALETTE_JS
    assert "setTimeout" in _PALETTE_JS


def test_stale_responses_are_discarded_via_a_sequence_counter():
    assert "mySeq !== seq" in _PALETTE_JS
    assert "++seq" in _PALETTE_JS or "seq++" in _PALETTE_JS


def test_one_kind_all_request_per_keystroke():
    assert "kind=all&format=json&q=" in _PALETTE_JS


def test_bookmarks_open_in_a_new_tab_notes_and_posts_do_not():
    assert 'window.open(row.url, "_blank", "noopener,noreferrer");' in _PALETTE_JS
    assert "window.location.href = row.url;" in _PALETTE_JS


def test_arrow_keys_and_enter_walk_the_results():
    assert '"ArrowDown"' in _PALETTE_JS and '"ArrowUp"' in _PALETTE_JS
    assert '"is-active"' in _PALETTE_JS
    assert "activeItem.click()" in _PALETTE_JS


def test_the_fixed_page_list_covers_every_page():
    for url in ('"/"', '"/notes"', '"/posts"', '"/bookmarks"', '"/files"',
                '"/weather"', '"/settings"'):
        assert url in _PALETTE_JS


def test_no_window_prompt():
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _PALETTE_JS, flags=re.S)
    assert "window.prompt" not in code


# ---------------------------------------------------------------- real WebKit


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_palette_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["openedOnCtrlK"] is True
    assert report["foundNoteRow"] is True
    assert report["urlAfterEnter"].endswith("/notes?note=" + str(report["noteId"]))
    assert report["modalOpenAfterEnter"] is True

    # Reopen; Escape closes ONLY the palette.
    assert report["paletteGoneAfterEscape"] is True
    assert report["noteModalUntouchedAfterEscape"] is True
