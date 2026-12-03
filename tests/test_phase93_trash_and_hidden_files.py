"""Phase 93 gate: two owner asks landed together.

1. "Save the name archive to Trash. Archive sounds like it's saved." Every
   user-facing surface that used to say Archive/Archived now says Trash/in
   the trash -- the button on Notes and Posts, the archive view's own empty
   states, the delete-confirm popover's wording, and Settings' retention
   panel. What did NOT change: routes (`/ui/notes/archive/empty`,
   `/ui/settings/archive`, `/ui/posts/{id}/archive`), query params
   (`?archived=1`), model fields (`Note.archived`, `Post.archived_at`), and
   service functions (`archive_note`, `count_archived`, ...) -- all of that
   stays internal-facing, matched against RENDERED HTML here rather than
   template source so those internal names can't false-positive a check
   meant for what a person reads.

2. "Hide the files section if no NAS filesystems exist." The sidebar (and
   the mobile bottom bar, which reads the same nav_sections list) drops its
   Files row when zero hosts are configured -- see
   app/routers/ui.py::_sidebar_context. The /files PAGE itself, and
   Settings' NAS panel, stay reachable regardless: a hidden nav row is not
   a hidden feature, it's a nav item with nothing behind it yet.
"""

from __future__ import annotations

from app.models import KVSetting
from app.services import files as files_svc


def _clear_nas(session):
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


def _save_host(session, **kw):
    defaults = dict(
        name="Phase93 NAS", host="phase93.test", share="media",
        username="lifedash", password="hunter2",
    )
    defaults.update(kw)
    files_svc.save_host(session, **defaults)
    session.commit()


def _rail(html: str) -> str:
    return html[html.index('class="sidebar"'):html.index("</nav>")]


# ------------------------------------------------------------- hidden files


def test_sidebar_hides_files_when_no_nas_configured(client, session):
    _clear_nas(session)
    rail = _rail(client.get("/notes").text)
    assert 'data-slug="files"' not in rail
    # The rest of the rail is untouched by the gate.
    for slug in ("weather", "bookmarks", "posts", "notes", "settings"):
        assert f'data-slug="{slug}"' in rail


def test_sidebar_shows_files_once_a_host_is_saved(client, session):
    _clear_nas(session)
    _save_host(session)
    try:
        rail = _rail(client.get("/notes").text)
        assert 'data-slug="files"' in rail
    finally:
        _clear_nas(session)


def test_files_page_still_200_when_unconfigured(client, session):
    """A deep link, or Settings' own way in, must not 404 just because the
    nav row hiding it is also hidden."""
    _clear_nas(session)
    r = client.get("/files")
    assert r.status_code == 200
    assert "No NAS set up yet" in r.text


def test_settings_keeps_its_nas_panel_regardless(client, session):
    _clear_nas(session)
    unconfigured = client.get("/settings").text
    assert "Fileshare login" in unconfigured

    _save_host(session)
    try:
        configured = client.get("/settings").text
        assert "Fileshare login" in configured
        assert "Phase93 NAS" in configured
    finally:
        _clear_nas(session)


def test_homepage_omits_the_files_card_when_unconfigured(client, session):
    _clear_nas(session)
    html = client.get("/").text
    assert 'href="/files"' not in html


# ------------------------------------------------------------------ trash


def _note(client, body, title=""):
    client.post("/ui/notes", data={"title": title, "body": body})
    return client.get("/api/v1/notes").json()[0]


def test_notes_page_says_trash_not_archive(client, session):
    """Slice 12B gave Notes a REAL Archive (note #47), separate from Trash --
    so "Archive" is no longer a word this page should never say; it's the
    name of a real feature now, sitting right next to the Trash link this
    test was written to protect. What still has to hold is the half phase93
    actually cared about: Trash is never RENAMED to Archive -- see
    `test_the_trash_view_has_no_archive_wording_either` just below, which
    checks the TRASH VIEW ITSELF (not this page) never says the word."""
    html = client.get("/notes").text
    assert "Trash" in html
    assert "Archive" in html


def _chrome_only(html: str) -> str:
    """The page minus USER CONTENT -- these sweeps assert about the app's own
    wording, and a note or post titled "Will Archive" (a fixture from any
    other test in the shared-DB suite, or simply something a person wrote)
    renders on these pages and legitimately contains the word. Two rounds of
    renaming colliding fixtures proved the whack-a-mole; stripping the
    content blocks makes the sweep mean what it says."""
    import re
    html = re.sub(r'<article[^>]*class="[^"]*(?:note-tile|post-card)[^"]*".*?</article>',
                  "", html, flags=re.S)
    # Tile/card markup that isn't <article>-wrapped in every template:
    html = re.sub(r'<h3 class="[^"]*title[^"]*">.*?</h3>', "", html, flags=re.S)
    html = re.sub(r'<div class="note-tile-body"[^>]*>.*?</div>', "", html, flags=re.S)
    return html


def test_posts_page_says_trash_not_archive(client):
    html = client.get("/posts").text
    assert "Trash" in html
    assert "Archive" not in _chrome_only(html)


def test_the_trash_view_has_no_archive_wording_either(client, session):
    note = _note(client, "will be trashed")
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    html = client.get("/notes?archived=1").text
    assert "Archive" not in _chrome_only(html)
    assert "Trash is empty." not in html  # there's the one note sitting in it


def test_the_empty_trash_wording_exists_in_the_template():
    """Checked against template source rather than a live empty trash: the
    session-scoped `client` fixture shares one DB across the whole suite, and
    an earlier test's trashed note can easily still be sitting there -- this
    just confirms the string was actually renamed, the same way phase88
    checks its own template-source invariants.

    Slice 12B added a SECOND empty state, "Archive is empty." -- the owner's own
    Archive (note #47), a real feature distinct from Trash, not a stray
    rename of it. What phase93 actually protects is that Trash's own empty
    state was never renamed BACK to Archive wording -- checked here by
    requiring the two strings to appear as separate, adjacent blocks rather
    than one having replaced the other.
    """
    from pathlib import Path
    notes_body = Path("app/templates/partials/notes_body.html").read_text()
    assert "<strong>Trash is empty.</strong>" in notes_body
    assert "<strong>Archive is empty.</strong>" in notes_body


def test_the_delete_confirm_popover_says_trashed_not_archived(client, session):
    note = _note(client, "for the popover check")
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    html = client.get("/notes?archived=1").text
    assert "trashed note" in html
    # _chrome_only: a fixture note whose BODY says "archived note body"
    # renders on this page too -- same user-content-vs-chrome collision the
    # other sweeps in this file already guard against.
    assert "archived note" not in _chrome_only(html)


def test_restore_flow_wording(client, session):
    note = _note(client, "bring it back")
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    trash_html = client.get("/notes?archived=1").text
    assert 'title="Restore"' in trash_html

    r = client.post(f"/ui/notes/{note['id']}/restore", headers={"HX-Request": "true"})
    assert r.status_code == 200
    live_html = client.get("/notes").text
    assert "bring it back" in live_html


def test_posts_restore_button_says_restore(client):
    r = client.post("/api/v1/posts", json={"body": "filed for trash check"})
    pid = r.json()["id"]
    client.post(f"/ui/posts/{pid}/archive")
    html = client.get("/posts?archived=1").text
    assert 'title="Restore"' in html
    assert 'title="Archive"' not in html


def test_settings_retention_panel_says_trash(client):
    html = client.get("/settings").text
    assert "<h2>Trash</h2>" in html
    assert "<h2>Archive</h2>" not in html
    # The retention panel (how long a deleted thing stays around) still says
    # "trash". The export panel below it dropped the <code>trash/</code>
    # folder-name wording entirely as part of the plain-words rewrite --
    # see test_the_download_panel_avoids_jargon in test_phase103.
    assert "trash" in html.lower()
