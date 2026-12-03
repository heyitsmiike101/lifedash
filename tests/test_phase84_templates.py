"""A note templates library: a note can be moved off the wall into a small
library of reusable starting points, and back.

Note.is_template (migration v22) is the whole of the model change. Every
reader of notes has to pick a side of that split -- see
services/notes.py::list_notes's own `templates` parameter for where it's
drawn, and its docstring for the default (closed: nothing sees a template
unless it explicitly asks). The wall, search, the homepage's recent-notes
card, the palette's kind=all mode and the export zip's "notes"/"trash"
folders all inherit that default with no code of their own; the library's own
list (GET /ui/notes/templates) and the export zip's "templates" folder are
the two places that ask for the other side.

Opening a template by id (GET /notes?note=<id>, the same route a bookmarked
note link already uses) is deliberately NOT filtered -- section_page's own
`note` query param resolves with session.get() directly, never through
list_notes(), which is what makes "Edit" from the library work by construction
rather than by a special case.

Most of this is a plain pytest; the parts only a real DOM can answer (the
library overlay sitting above the wall, Use opening the editor, the delete
popover actually appearing near the modal's foot) are proven in
tools/webkit/check_templates.mjs, modeled on check_history.mjs's own
live-WebKit wrapper.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.migrations.versions import SCHEMA_VERSION, run_migrations
from app.models import Note, utcnow
from app.services import notes as notes_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_templates.mjs"
_UI_PY = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")

_POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)


# =============================================================== migration

V21_NOTE_SCHEMA = """
CREATE TABLE kv_setting (key VARCHAR(64) PRIMARY KEY, value JSON, updated_at DATETIME);
CREATE TABLE note (
    id INTEGER PRIMARY KEY, title TEXT, body TEXT, tags JSON,
    pinned BOOLEAN, color VARCHAR(16), archived BOOLEAN, archived_at DATETIME,
    source VARCHAR(32), remind_at DATETIME, remind_sent_at DATETIME,
    created_at DATETIME, updated_at DATETIME
);
"""


@pytest.fixture
def v21_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'v21.db'}")
    with engine.begin() as conn:
        for statement in V21_NOTE_SCHEMA.strip().split(";"):
            if statement.strip():
                conn.execute(text(statement))
        conn.execute(text(
            "INSERT INTO note (title, body, tags, pinned, archived, source, "
            "created_at, updated_at) VALUES "
            "('Keep me', 'a note worth keeping', '[]', 0, 0, 'ui', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            "VALUES ('schema_version', '21', CURRENT_TIMESTAMP)"
        ))
    return engine


def _note_columns(engine):
    with engine.begin() as conn:
        return {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}


def test_v22_adds_is_template(v21_db):
    assert run_migrations(v21_db) == SCHEMA_VERSION
    assert "is_template" in _note_columns(v21_db)


def test_v22_existing_notes_survive_as_ordinary_notes(v21_db):
    run_migrations(v21_db)
    with v21_db.begin() as conn:
        row = conn.execute(text("SELECT title, is_template FROM note")).one()
    assert row[0] == "Keep me"
    assert not row[1]


def test_v22_is_idempotent(v21_db):
    run_migrations(v21_db)
    run_migrations(v21_db)  # must not raise (duplicate ALTER TABLE ADD COLUMN)
    assert "is_template" in _note_columns(v21_db)


# ================================================================== service


def test_set_template_flips_the_flag_and_nothing_else(client, session):
    note = notes_svc.create_note(session, body="body", title="Weekly Review",
                                  tags=["work"], color="blue", pinned=True)
    session.commit()

    notes_svc.set_template(session, note, True)
    session.commit()
    assert note.is_template is True
    assert note.title == "Weekly Review"
    assert note.tags == ["work"]
    assert note.color == "blue"
    assert note.pinned is True   # moving to the library changes nothing else

    notes_svc.set_template(session, note, False)
    session.commit()
    assert note.is_template is False


def test_use_template_titles_with_the_date_suffix(client, session, monkeypatch):
    monkeypatch.setattr(notes_svc, "utcnow", lambda: datetime(2026, 8, 24, tzinfo=UTC))
    template = notes_svc.create_note(session, body="agenda: ...", title="Weekly Review",
                                      tags=["work"], color="teal")
    notes_svc.set_template(session, template, True)
    session.commit()

    copy = notes_svc.use_template(session, template)
    session.commit()

    assert copy.title == "Weekly Review — Aug 24"
    assert copy.body == "agenda: ..."
    assert copy.tags == ["work"]
    assert copy.color == "teal"
    assert copy.pinned is False
    assert copy.is_template is False
    assert copy.source == "ui"


def test_use_template_with_a_blank_title_gets_untitled(client, session, monkeypatch):
    monkeypatch.setattr(notes_svc, "utcnow", lambda: datetime(2026, 8, 24, tzinfo=UTC))
    template = notes_svc.create_note(session, body="x")
    notes_svc.set_template(session, template, True)
    session.commit()

    copy = notes_svc.use_template(session, template)
    assert copy.title == "Untitled — Aug 24"


def test_use_template_carries_the_files_tag(client, session):
    up = notes_svc.store_upload(
        session, data=b"hello", content_type="text/plain", original_name="a.txt",
    )
    template = notes_svc.create_note(session, body=f"see [a.txt](/media/{up.filename})")
    notes_svc.set_template(session, template, True)
    session.commit()
    assert "files" in template.tags

    copy = notes_svc.use_template(session, template)
    assert "files" in copy.tags


# ------------------------------------------------------------ list_notes


def test_list_notes_defaults_exclude_templates(client, session):
    notes_svc.create_note(session, body="ordinary")
    template = notes_svc.create_note(session, body="template body")
    notes_svc.set_template(session, template, True)
    session.commit()

    ids = {n.id for n in notes_svc.list_notes(session)}
    assert template.id not in ids


def test_list_notes_templates_true_returns_only_templates(client, session):
    ordinary = notes_svc.create_note(session, body="ordinary two")
    template = notes_svc.create_note(session, body="template two")
    notes_svc.set_template(session, template, True)
    session.commit()

    rows = notes_svc.list_notes(session, templates=True)
    ids = {n.id for n in rows}
    assert template.id in ids
    assert ordinary.id not in ids


def test_list_notes_templates_none_returns_both(client, session):
    ordinary = notes_svc.create_note(session, body="ordinary three")
    template = notes_svc.create_note(session, body="template three")
    notes_svc.set_template(session, template, True)
    session.commit()

    ids = {n.id for n in notes_svc.list_notes(session, templates=None)}
    assert {ordinary.id, template.id} <= ids


# ------------------------------------------------------------- reminders


def test_due_reminders_tick_skips_a_template(client, session, monkeypatch):
    sent = []
    monkeypatch.setattr(notes_svc, "notify", lambda *a, **k: sent.append(1))
    template = notes_svc.create_note(session, body="remind me")
    notes_svc.set_template(session, template, True)
    template.remind_at = utcnow()
    session.commit()

    processed = notes_svc.due_reminders_tick(session)
    assert processed == 0
    assert sent == []
    session.refresh(template)
    assert template.remind_sent_at is None


def test_due_reminders_tick_still_fires_for_an_ordinary_note(client, session, monkeypatch):
    sent = []
    monkeypatch.setattr(notes_svc, "notify", lambda *a, **k: sent.append(1))
    note = notes_svc.create_note(session, body="remind me too")
    note.remind_at = utcnow()
    session.commit()

    processed = notes_svc.due_reminders_tick(session)
    assert processed == 1
    assert sent == [1]


# ===================================================================== routes


def test_templates_library_lists_only_templates(client, session):
    ordinary = notes_svc.create_note(session, body="on the wall", title="On the wall")
    template = notes_svc.create_note(session, body="in the library", title="In the library")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/ui/notes/templates")
    assert r.status_code == 200
    assert "In the library" in r.text
    assert "On the wall" not in r.text


def test_templates_library_empty_state_names_the_way_in():
    """A fresh library (no note has ever been made a template) shows the
    onboarding line rather than an unexplained blank list -- checked at the
    source rather than against the shared test database, which other tests
    in this module have already put templates into by the time this runs."""
    partial = (_ROOT / "app" / "templates" / "partials" / "notes_templates_list.html").read_text()
    assert "{% else %}" in partial
    empty_branch = partial.split("{% else %}", 1)[1]
    assert "Save as template" in empty_branch


def test_templates_library_escapes_a_script_title(client, session):
    template = notes_svc.create_note(session, body="x", title="<script>alert(1)</script>")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/ui/notes/templates")
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_template_preview_renders_body_and_actions(client, session):
    template = notes_svc.create_note(session, body="the agenda", title="Standup")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get(f"/ui/notes/templates/{template.id}")
    assert r.status_code == 200
    assert "the agenda" in r.text
    assert "Use template" in r.text
    assert "Move back to notes" in r.text
    assert "Delete" in r.text
    assert "Edit" in r.text


def test_template_preview_404s_for_an_ordinary_note(client, session):
    note = notes_svc.create_note(session, body="not a template")
    session.commit()
    r = client.get(f"/ui/notes/templates/{note.id}")
    assert r.status_code == 404


def test_template_preview_404s_for_a_missing_note(client):
    assert client.get("/ui/notes/templates/999999").status_code == 404


def test_toggle_route_saves_as_template_and_leaves_the_wall(client, session):
    note = notes_svc.create_note(session, body="soon a template", title="Soon")
    session.commit()

    r = client.post(f"/ui/notes/{note.id}/template", data={"on": "1"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "Soon" not in r.text   # the wall this answers with no longer has it
    session.refresh(note)
    assert note.is_template is True


def test_toggle_route_move_back_returns_it_to_the_wall(client, session):
    note = notes_svc.create_note(session, body="back and forth", title="BackForth")
    notes_svc.set_template(session, note, True)
    session.commit()

    r = client.post(f"/ui/notes/{note.id}/template", data={"on": "0"},
                     headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "BackForth" in r.text
    session.refresh(note)
    assert note.is_template is False


def test_toggle_route_404s_for_a_missing_note(client):
    r = client.post("/ui/notes/999999/template", data={"on": "1"})
    assert r.status_code == 404


def test_use_route_creates_a_dated_copy_and_redirects_to_it(client, session):
    template = notes_svc.create_note(session, body="checklist", title="Checklist")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.post(f"/ui/notes/templates/{template.id}/use",
                     headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 204
    redirect = r.headers["HX-Redirect"]
    assert redirect.startswith("/notes?note=")
    new_id = int(redirect.rsplit("=", 1)[1])
    assert new_id != template.id

    copy = session.get(Note, new_id)
    assert copy is not None
    assert copy.body == "checklist"
    assert copy.is_template is False
    assert copy.title.startswith("Checklist — ")


def test_use_route_404s_for_an_ordinary_note(client, session):
    note = notes_svc.create_note(session, body="not a template either")
    session.commit()
    r = client.post(f"/ui/notes/templates/{note.id}/use")
    assert r.status_code == 404


# ------------------------------------------------- opening a template by id


def test_note_query_param_opens_a_template_in_the_editor(client, session):
    """The one deliberate exception to "templates are excluded from the
    wall": /notes?note=<id> resolves with session.get() in section_page, not
    through list_notes(), so a template opens exactly like any other note --
    this is what makes the library's own "Edit" button work by reusing that
    route rather than growing a second server-side way to open an editor."""
    template = notes_svc.create_note(session, body="editable", title="Edit me")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get(f"/notes?note={template.id}")
    assert r.status_code == 200
    assert "Edit me" in r.text
    assert 'data-note-modal-template' in r.text
    assert "Remove from templates" in r.text


def test_editing_route_opens_a_template_too(client, session):
    template = notes_svc.create_note(session, body="editable2", title="Edit me too")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.post(f"/ui/notes/{template.id}/editing")
    assert r.status_code == 200
    assert "Edit me too" in r.text


def test_modal_foot_offers_save_as_template_for_an_ordinary_note(client, session):
    note = notes_svc.create_note(session, body="plain", title="Plain")
    session.commit()
    r = client.post(f"/ui/notes/{note.id}/editing")
    assert "Save as template" in r.text
    assert "Remove from templates" not in r.text
    assert 'data-on="1"' in r.text


# ============================================================ wall/search/palette


def test_wall_excludes_templates(client, session):
    ordinary = notes_svc.create_note(session, body="wall body", title="WallNote")
    template = notes_svc.create_note(session, body="library body", title="LibraryNote")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/notes")
    assert "WallNote" in r.text
    assert "LibraryNote" not in r.text


def test_homepage_recent_notes_excludes_templates(client, session):
    template = notes_svc.create_note(session, body="x", title="HomeHiddenTemplate")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/")
    assert "HomeHiddenTemplate" not in r.text


def test_global_search_excludes_templates(client, session):
    template = notes_svc.create_note(session, body="findme-template-xyz unique",
                                      title="SearchHiddenTemplate")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/ui/search", params={"q": "findme-template-xyz"})
    assert "SearchHiddenTemplate" not in r.text


def test_palette_kind_all_excludes_templates(client, session):
    template = notes_svc.create_note(session, body="palette-hide-xyz unique",
                                      title="PaletteHiddenTemplate")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/ui/search", params={"q": "palette-hide-xyz", "kind": "all", "format": "json"})
    assert r.status_code == 200
    titles = [row["title"] for row in r.json()]
    assert "PaletteHiddenTemplate" not in titles


def test_notes_json_search_mode_excludes_templates(client, session):
    """kind=notes&format=json -- the "Link to…" picker's own request shape,
    a sibling of the palette's kind=all mode checked just above."""
    template = notes_svc.create_note(session, body="link-hide-xyz unique",
                                      title="LinkPickerHiddenTemplate")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/ui/search", params={"q": "link-hide-xyz", "kind": "notes", "format": "json"})
    assert r.status_code == 200
    titles = [row["title"] for row in r.json()]
    assert "LinkPickerHiddenTemplate" not in titles


# ==================================================================== export


def test_export_zip_puts_templates_in_their_own_folder(client, session):
    ordinary = notes_svc.create_note(session, body="in notes folder", title="ExportOrdinary")
    template = notes_svc.create_note(session, body="in templates folder", title="ExportTemplate")
    notes_svc.set_template(session, template, True)
    session.commit()

    r = client.get("/ui/notes/export")
    assert r.status_code == 200
    zf = zipfile.ZipFile(BytesIO(r.content))
    names = zf.namelist()
    assert any(n.startswith("notes/") and f"{ordinary.id:04d}" in n for n in names)
    assert any(n.startswith("templates/") and f"{template.id:04d}" in n for n in names)
    assert not any(n.startswith("notes/") and f"{template.id:04d}" in n for n in names)


def test_export_zip_archived_template_lands_in_archive_not_templates(client, session):
    template = notes_svc.create_note(session, body="was a template", title="ExportArchivedTemplate")
    notes_svc.set_template(session, template, True)
    session.commit()
    notes_svc.archive_note(session, template.id)
    session.commit()

    r = client.get("/ui/notes/export")
    zf = zipfile.ZipFile(BytesIO(r.content))
    names = zf.namelist()
    # "trash/" not "archive/" -- the export folder was renamed alongside the
    # rest of the user-facing vocabulary (CLAUDE.md item 1).
    assert any(n.startswith("trash/") and f"{template.id:04d}" in n for n in names)
    assert not any(n.startswith("templates/") and f"{template.id:04d}" in n for n in names)


# ================================================================ no real forms


def test_new_partials_have_no_navigating_form(client, session):
    template = notes_svc.create_note(session, body="x", title="FormCheck")
    notes_svc.set_template(session, template, True)
    session.commit()

    list_html = client.get("/ui/notes/templates").text
    preview_html = client.get(f"/ui/notes/templates/{template.id}").text
    assert not _POST_FORM.search(list_html)
    assert not _POST_FORM.search(preview_html)


def test_notes_page_still_has_no_navigating_form(client):
    r = client.get("/notes")
    assert not _POST_FORM.search(r.text)


# ============================================================ delete popover


def test_delete_confirm_is_an_anchored_popover_not_the_old_top_bar():
    """The owner's request, verbatim: the delete confirmation should be a
    small popover just above the Delete button, not a bar across the top of
    the note. This replaces the old ".attach-confirm" bar the modal used to
    insertAdjacentElement after ".note-modal-head" -- see the git history for
    what stood here before phase 84."""
    start = _NOTES_JS.index('var deleteButton = panel.querySelector("[data-note-modal-delete]");')
    end = _NOTES_JS.index(
        "// The only way out on a phone,",
    )
    region = _NOTES_JS[start:end]
    assert '"attach-pop"' in region
    assert "attach-confirm" not in region, "still building the old full-width bar"
    assert "Cancel" in region
    assert "Delete ' + noun" in region  # "Delete note" or "Delete card"
    assert 'placeAttachPopover(panel, deleteButton.getBoundingClientRect(), box, true)' in region
    assert 'insertAdjacentElement("afterend"' not in region, "still using the old bar's placement"


def test_place_attach_popover_supports_anchoring_above():
    body = _NOTES_JS[
        _NOTES_JS.index("function placeAttachPopover"):
        _NOTES_JS.index("function confirmRemoval")
    ]
    assert "above" in body
    assert "anchorRect.top - h - 6" in body


# ==================================================== registration order


@pytest.mark.parametrize("decorator", [
    '@router.get("/ui/notes/templates")',
    '@router.get("/ui/notes/templates/{note_id}")',
    '@router.post("/ui/notes/{note_id}/template")',
    '@router.post("/ui/notes/templates/{note_id}/use")',
])
def test_template_routes_are_registered_before_the_bare_slug_route(decorator):
    assert decorator in _UI_PY
    assert _UI_PY.index(decorator) < _UI_PY.index("def section_page(")


# ---------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_templates_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["tileGoneFromWallAfterSavingAsTemplate"] is True
    assert report["libraryAboveEverything"] is True
    assert report["cardShowsInTheLibrary"] is True
    assert report["previewShowsTheBody"] is True
    assert report["copyTitleHasTheDateSuffix"] is True
    assert report["copyIsNotItselfATemplate"] is True
    # The owner's own request, checked the only way a real layout can be:
    # the delete popover has to land in the lower half of the panel, not at
    # its top the way the old full-width bar did.
    assert report["deletePopoverIsBelowThePanelMidpoint"] is True
    assert report["noOldTopBarPresent"] is True
    assert report["noteStillOpenAfterCancel"] is True
