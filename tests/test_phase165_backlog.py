"""Phase 165: slice 15C's backlog sweep -- two small, unrelated leftovers.

Item 1 (BRIEF_15C): slice 12C converted the project COMPOSE form's colour
picker from a `<select>` to the note editor's own swatch buttons, but
scoped the edit-project panel (behind the board's own ⋮ menu) out of that
pass -- the owner never noticed because both write the same plain `color` field
over htmx either way. This converts the edit panel to the exact same
`[data-project-color-pick]` markup the compose form and the note editor
already use (projects.js's existing delegated click handler needs no
changes -- it walks up from the click to `.parentElement`'s
`[data-project-color-input]`, which both forms now have).

Item 4 (BRIEF_15C): a regression guard for the note history detail overlay
and the templates library preview overlay, both of which slice 10I
(v1.37.1) already moved from an orphaned `<h3>` to an `<h2>` -- the nearest
heading above either, once the note modal is open, is the page's own `<h1>`.
tests/test_phase145_backlog_closeout.py already covers this at both the
server-rendered-fragment level and with a real-WebKit `--open-overlays`
sweep; this is a second, cheap tripwire living where a slice 15C reader
would expect to find it, on the theory that a template someone edits later
is more likely to break a nearby assertion than to go hunting a differently
numbered module for one.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import delete

from app.models import Project

_ROOT = Path(__file__).resolve().parent.parent


def _create_project(client, name="Swatch Test"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("project=")[1].split("&")[0])


# --------------------------------------------------------- item 1: colour picker


def test_the_edit_project_panel_renders_swatch_buttons_not_a_select(client, session):
    pid = _create_project(client)
    try:
        html = client.get(f"/projects?project={pid}").text
        menu_at = html.index('class="project-menu-panel"')
        panel = html[menu_at:]
        # The project menu (⋮) panel is where the old <select name="color">
        # lived (the panel's field-edit list view separately renders its own
        # unrelated `<select name="bucket_id">`, so this checks for the
        # colour select specifically) -- confirm it is gone and the same
        # swatch markup the compose form above it already uses has taken
        # its place.
        assert 'select name="color"' not in panel
        assert 'data-project-color-pick' in panel
        assert 'data-project-color-input' in panel
        assert '<button type="button" class="note-color-dot is-none is-on"' in panel
    finally:
        session.execute(delete(Project).where(Project.id == pid))
        session.commit()


def test_posting_a_colour_through_the_edit_panel_still_saves(client, session):
    pid = _create_project(client)
    try:
        r = client.post(
            f"/ui/projects/{pid}/edit",
            data={"name": "Swatch Test", "color": "teal", "view": "board"},
        )
        assert r.status_code == 200, r.text
        session.expire_all()
        project = session.get(Project, pid)
        assert project.color == "teal"
        # The re-rendered panel reflects the saved colour as the on swatch.
        assert 'note-color-teal is-on' in r.text
    finally:
        session.execute(delete(Project).where(Project.id == pid))
        session.commit()


# ------------------------------------------------------ item 4: heading order


def test_note_history_and_template_preview_overlays_have_no_orphaned_h3():
    """Slice 10I already fixed this (v1.37.1): both fragments render an
    `<h2>` for their own title, not an `<h3>`, because the nearest heading
    above either -- once the note modal they're injected into is open -- is
    the page's own `<h1>`. Confirmed live with a real WebKit run of
    tools/webkit/audit_a11y.mjs --open-overlays during this slice: zero
    offenders, unchanged before and after (no template edit was needed)."""
    for name in ("note_history_view.html", "notes_template_preview.html"):
        src = (_ROOT / "app" / "templates" / "partials" / name).read_text(encoding="utf-8")
        assert "<h3" not in src, f"{name} regressed an orphaned h3"
        assert "<h2" in src, f"{name} lost its title heading entirely"
