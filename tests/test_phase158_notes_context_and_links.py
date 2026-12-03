"""Slice 14A -- three of the owner's own complaints from note #47, all about a
note losing track of the context it was opened in.

1. "When I go into archive, open a note, then close the note, it shows all
   regular notes but you're still on the 'archive' page." Every write to a
   note answers with the whole wall re-rendered, and the wall's own state
   travelled as two fields -- `tag` and `q` -- rendered only on the LIVE
   wall. Trash and the Archive sent neither, so every write from either of
   them (an autosave on the way out of a note included) came back as the
   live wall underneath a header still saying Archive. Four fields now, in
   every view: see WallView in routers/ui.py.

2. "I'm having a lot of trouble clicking around links in notes... it's
   almost as if the text box isn't selectable when a single link is added."
   That lives in a real browser -- tools/webkit/check_links.mjs leg 7, via
   tests/test_phase59_links.py -- because it is entirely about what a real
   click does to a real caret. The source-shape half of it lives in
   test_phase149_notes_editor_scroll.py, where the rule it replaces was
   written down.

3. "If a list name is changed, the links to the list should change their
   names as well." Two kinds of reference, only one of them actually stale:
   the Linked panel reads every title live off the row and always has, while
   a link TYPED INTO A BODY -- `[Backlog List](/notes?note=54)`, exactly what
   the editor's "Link to..." picker inserts -- stores the title as literal
   text. That one is fixed, and only where the text still reads as the name
   the target had; a link the owner rewrote in his own words is his prose, and
   this app does not edit his prose.
"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import select

from app.models import NoteRevision
from app.util import ensure_utc
from app.services import links as links_svc
from app.services import notes as notes_svc

_ROOT = Path(__file__).resolve().parents[1]
JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
WALL = (_ROOT / "app" / "templates" / "partials" / "notes_body.html").read_text(encoding="utf-8")
TILE = (_ROOT / "app" / "templates" / "partials" / "note_tile.html").read_text(encoding="utf-8")


# ============================================ 1: closing a note stays put


def _mk(client, title: str, body: str = "") -> int:
    return client.post("/api/v1/notes", json={"title": title, "body": body}).json()["id"]


def _titles(html: str) -> list[str]:
    """Every note title the wall actually rendered a tile for."""
    return re.findall(r'<h2 class="note-tile-title">(.*?)</h2>', html, re.S)


def test_a_save_from_the_archive_answers_with_the_archived_wall(client):
    """The close path: notes.js applies the LAST autosave's response as the
    new wall on the way out (applyPendingWall), so the wall a save answers
    with is the wall you are looking at a moment later."""
    shelved = _mk(client, "Put away for later", "shelved body")
    live = _mk(client, "Still on the wall", "live body")
    client.post(f"/ui/notes/{shelved}/archive", data={"on": "1"},
                headers={"HX-Request": "true"})

    html = client.post(
        f"/ui/notes/{shelved}/edit",
        data={"body": "shelved body, edited", "title": "Put away for later",
              "tags": "", "tag": "", "q": "", "archived": "", "shelf": "1"},
        headers={"HX-Request": "true"},
    ).text

    titles = _titles(html)
    assert "Put away for later" in titles
    assert "Still on the wall" not in titles
    # ...and the wall still says which wall it is, both to a reader and to
    # the next write that reads these inputs back.
    assert "Off the wall, never auto-deleted" in html
    assert '<input type="hidden" name="shelf" value="1">' in html

    client.delete(f"/api/v1/notes/{shelved}")
    client.delete(f"/api/v1/notes/{live}")


def test_a_save_from_a_tag_filtered_wall_answers_with_that_tag(client):
    """Same bug shape, the half that already worked -- kept here so the
    refactor that generalised it can't quietly drop it."""
    tagged = _mk(client, "Tagged one", "body #keepme")
    other = _mk(client, "Untagged one", "body")

    html = client.post(
        f"/ui/notes/{tagged}/edit",
        data={"body": "body #keepme edited", "title": "Tagged one", "tags": "",
              "tag": "keepme", "q": "", "archived": "", "shelf": ""},
        headers={"HX-Request": "true"},
    ).text

    titles = _titles(html)
    assert "Tagged one" in titles
    assert "Untagged one" not in titles
    assert '<input type="hidden" name="tag" value="keepme">' in html

    client.delete(f"/api/v1/notes/{tagged}")
    client.delete(f"/api/v1/notes/{other}")


def test_a_save_from_trash_answers_with_trash(client):
    """Trash had a half-fix for this in JS -- refreshWall sniffed
    location.search for archived=1 -- which covered the refresh path and no
    other. The field covers every path."""
    trashed = _mk(client, "In the bin", "gone")
    live = _mk(client, "Not in the bin", "here")
    client.post(f"/ui/notes/{trashed}/delete", data={"tag": "", "q": ""},
                headers={"HX-Request": "true"})

    html = client.post(
        f"/ui/notes/{trashed}/color",
        data={"color": "purple", "tag": "", "q": "", "archived": "1", "shelf": ""},
        headers={"HX-Request": "true"},
    ).text

    titles = _titles(html)
    assert "In the bin" in titles
    assert "Not in the bin" not in titles

    client.delete(f"/api/v1/notes/{live}")


def test_a_write_that_says_nothing_still_means_the_live_wall(client):
    """Every one of these fields is optional and defaults to the live wall --
    an older cached fragment, the API, or a test posting only `tag`/`q` must
    keep behaving exactly as it did."""
    live = _mk(client, "Plain old note", "body")
    html = client.post(f"/ui/notes/{live}/pin", data={"tag": "", "q": ""},
                       headers={"HX-Request": "true"}).text
    assert "Plain old note" in _titles(html)
    assert 'name="shelf" value=""' in html
    client.delete(f"/api/v1/notes/{live}")


def test_every_wall_view_renders_all_four_state_inputs(client):
    """The inputs are where notes.js reads the wall's state back from
    (addWallFilters). A view that doesn't render them is a view whose writes
    answer with somebody else's wall -- which is the bug."""
    for url in ("/notes", "/notes?archived=1", "/notes?shelf=1"):
        html = client.get(url).text
        for name in ("tag", "q", "archived", "shelf"):
            assert f'name="{name}"' in html, f"{url} is missing {name}"


def test_the_wall_state_inputs_are_not_behind_the_live_wall_gate():
    """Where this bug actually lived: the pair used to sit inside
    notes_body.html's `{% if not archived_view and not shelf_view %}`, next
    to the "Start a note" line that genuinely does belong there."""
    inputs = WALL.index('<input type="hidden" name="tag"')
    gate = WALL.index("{% if not archived_view and not shelf_view %}")
    assert inputs < gate


def test_the_tile_sends_its_own_view_with_every_write():
    """A tile's writes ride on hx-vals, not on the hidden inputs -- htmx only
    collects a form's fields, and there is no form here. Both places have to
    carry the same four facts or a tile action and an editor action from the
    same wall answer with different walls."""
    for name in ("tag", "q", "archived", "shelf"):
        assert f'"{name}":' in TILE, name


def test_notes_js_sends_the_view_and_no_longer_sniffs_the_url():
    names = JS[JS.index("var WALL_FILTERS ="):]
    names = names[:names.index(";")]
    assert '"tag"' in names and '"q"' in names
    assert '"archived"' in names and '"shelf"' in names
    # The old half-fix, gone: one place decides which wall this is.
    assert "window.location.search" not in JS[JS.index("function refreshWall"):][:1600]


# ==================================== 3: a rename renames the links to it


def test_renaming_a_note_relabels_a_link_that_still_says_the_old_name(session):
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    referrer = notes_svc.create_note(
        session, body=f"see [Backlog List](/notes?note={target.id}) for the rest",
    )
    session.commit()

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(referrer)
    assert referrer.body == f"see [Someday List](/notes?note={target.id}) for the rest"


def test_a_link_owner_wrote_in_his_own_words_is_left_alone(session):
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    mine = notes_svc.create_note(
        session, body=f"see [the list I keep forgetting](/notes?note={target.id})",
    )
    session.commit()
    before = mine.body

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(mine)
    assert mine.body == before


def test_a_link_to_a_different_note_is_left_alone(session):
    """The text matching is necessary but not sufficient -- the URL has to
    name this note too, or two notes that briefly shared a title would
    relabel each other's links."""
    target = notes_svc.create_note(session, title="Backlog List", body="one")
    other = notes_svc.create_note(session, title="Backlog List", body="two")
    session.flush()
    referrer = notes_svc.create_note(
        session,
        body=f"[Backlog List](/notes?note={target.id}) and [Backlog List](/notes?note={other.id})",
    )
    session.commit()

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(referrer)
    assert f"[Someday List](/notes?note={target.id})" in referrer.body
    assert f"[Backlog List](/notes?note={other.id})" in referrer.body


def test_a_rename_records_a_revision_on_every_body_it_changed(session):
    """The rewrite goes through notes_svc.update_note, the same funnel a
    keystroke does -- not a direct write to Note.body. A body changed
    underneath the history table is a body nobody can get back."""
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    referrer = notes_svc.create_note(session, body=f"[Backlog List](/notes?note={target.id})")
    session.commit()
    before = session.scalars(
        select(NoteRevision).where(NoteRevision.note_id == referrer.id)
    ).all()

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    after = session.scalars(
        select(NoteRevision).where(NoteRevision.note_id == referrer.id)
    ).all()
    assert len(after) == len(before) + 1
    assert after[-1].body == f"[Backlog List](/notes?note={target.id})"


def test_the_rewrite_moves_updated_at_so_a_stale_editor_gets_its_409(session):
    """A note open in another editor has to notice. It does, and by the route
    that already exists: updated_at moved, so the next autosave carrying the
    old base_updated_at is refused with the conflict bar rather than silently
    putting the old name back."""
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    referrer = notes_svc.create_note(session, body=f"[Backlog List](/notes?note={target.id})")
    session.commit()
    before = referrer.updated_at

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(referrer)
    assert ensure_utc(referrer.updated_at) > ensure_utc(before)


def test_a_link_inside_code_is_left_exactly_as_typed(session):
    """A note explaining how link syntax works is a note about the shape, not
    a use of it -- the same courtesy extract_refs already extends by not
    counting one as a reference at all."""
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    doc = notes_svc.create_note(
        session,
        body=(
            f"inline `[Backlog List](/notes?note={target.id})` and\n\n"
            f"```\n[Backlog List](/notes?note={target.id})\n```\n"
        ),
    )
    session.commit()
    before = doc.body

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(doc)
    assert doc.body == before


def test_an_untitled_note_gaining_a_title_rewrites_nothing(session):
    """There is no old name to recognise, so there is nothing this may safely
    change -- an empty `old` must never match every link and blank them."""
    target = notes_svc.create_note(session, body="no title yet")
    session.flush()
    referrer = notes_svc.create_note(session, body=f"[](/notes?note={target.id}) and #{target.id}")
    session.commit()
    before = referrer.body

    notes_svc.update_note(session, target, title="Now It Has One")
    session.commit()

    session.refresh(referrer)
    assert referrer.body == before


def test_a_markdown_anchor_is_never_mistaken_for_a_note_ref(session):
    """`[Backlog List](#54)` is a page anchor. _HASH_REF is deliberately not
    consulted for a link's TARGET, so this stays as written even when note 54
    is the one being renamed."""
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    referrer = notes_svc.create_note(
        session, body=f"[Backlog List](#{target.id}) and /notes?note={target.id}",
    )
    session.commit()
    before = referrer.body

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(referrer)
    assert referrer.body == before


def test_the_linked_panel_was_never_the_stale_one(session):
    """Reported here because the brief asked where the stale name actually
    lives: linked() builds every row's title from the row itself, so it has
    always been right the instant a rename lands. Nothing was fixed here --
    this is the assertion that says so."""
    target = notes_svc.create_note(session, title="Backlog List", body="the list")
    session.flush()
    referrer = notes_svc.create_note(session, body=f"see #{target.id}")
    session.commit()

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    rows = links_svc.linked(session, "note", referrer.id)["notes"]
    assert [r["title"] for r in rows] == ["Someday List"]


def test_a_rename_over_the_api_gets_the_same_rewrite(client):
    """The hook is in update_note, not in a route, so PATCH /api/v1/notes and
    the MCP tool that calls the same service function get it for free."""
    target = client.post("/api/v1/notes", json={"title": "Backlog List", "body": "x"}).json()
    referrer = client.post(
        "/api/v1/notes",
        json={"body": f"[Backlog List](/notes?note={target['id']})"},
    ).json()

    client.patch(f"/api/v1/notes/{target['id']}", json={"title": "Someday List"})

    body = client.get(f"/api/v1/notes/{referrer['id']}").json()["body"]
    assert body == f"[Someday List](/notes?note={target['id']})"

    client.delete(f"/api/v1/notes/{target['id']}")
    client.delete(f"/api/v1/notes/{referrer['id']}")


def test_nothing_recurses_when_two_notes_name_each_other(session):
    """The rewrite only ever changes BODIES, and a body-only update_note
    leaves the title alone -- so there is no second rename to chase."""
    a = notes_svc.create_note(session, title="Alpha List", body="")
    b = notes_svc.create_note(session, title="Beta List", body="")
    session.flush()
    a.body = f"[Beta List](/notes?note={b.id})"
    b.body = f"[Alpha List](/notes?note={a.id})"
    session.flush()
    links_svc.reindex(session, "note", a.id, a.body)
    links_svc.reindex(session, "note", b.id, b.body)
    session.commit()

    notes_svc.update_note(session, a, title="Alpha Backlog")
    session.commit()

    session.refresh(a)
    session.refresh(b)
    assert b.body == f"[Alpha Backlog](/notes?note={a.id})"
    assert a.body == f"[Beta List](/notes?note={b.id})"
    assert a.title == "Alpha Backlog" and b.title == "Beta List"


def test_the_rewrite_escapes_nothing_and_invents_nothing(session):
    """A title is data. One that looks like markup goes into the body as the
    literal text it is -- markdown.render() is what escapes it on the way
    out, the same as for a title somebody typed."""
    target = notes_svc.create_note(session, title="Backlog List", body="x")
    session.flush()
    referrer = notes_svc.create_note(session, body=f"[Backlog List](/notes?note={target.id})")
    session.commit()

    notes_svc.update_note(session, target, title="<script>alert(1)</script>")
    session.commit()

    session.refresh(referrer)
    assert referrer.body == f"[<script>alert(1)</script>](/notes?note={target.id})"
    from app.services import markdown as md
    rendered = md.render(referrer.body)
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_a_note_whose_body_stopped_mentioning_the_target_is_not_rewritten(session):
    """The bodies to look in come from the implicit-link index, which the
    referring note's own last save keeps honest -- so a note that used to
    mention this one is not even a candidate."""
    target = notes_svc.create_note(session, title="Backlog List", body="x")
    session.flush()
    stranger = notes_svc.create_note(session, body="[Backlog List](/notes?note=999999)")
    session.commit()
    before = stranger.body

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(stranger)
    assert stranger.body == before


def test_retitle_references_reports_what_it_changed(session):
    """Its return value is the contract a caller (or a future MCP tool) reads
    -- the ids it actually rewrote, not everything it looked at."""
    target = notes_svc.create_note(session, title="Backlog List", body="x")
    session.flush()
    hit = notes_svc.create_note(session, body=f"[Backlog List](/notes?note={target.id})")
    miss = notes_svc.create_note(session, body=f"[my own words](/notes?note={target.id})")
    session.commit()

    changed = links_svc.retitle_references(
        session, "note", target.id, "Backlog List", "Someday List",
    )
    session.commit()
    assert changed == [hit.id]
    session.refresh(miss)
    assert "my own words" in miss.body


def test_an_item_link_is_relabelled_too(session):
    """An item IS a note (services/projects.py), and its own deep link is
    `/projects?project=N&item=M` -- the URL grammar differs, the rule does
    not."""
    target = notes_svc.create_note(session, title="Ship the thing", body="x")
    session.flush()
    referrer = notes_svc.create_note(
        session, body=f"blocked by [Ship the thing](/projects?item={target.id})",
    )
    session.commit()

    notes_svc.update_note(session, target, title="Ship it")
    session.commit()

    session.refresh(referrer)
    assert referrer.body == f"blocked by [Ship it](/projects?item={target.id})"


def test_two_stale_links_in_one_body_both_move(session):
    target = notes_svc.create_note(session, title="Backlog List", body="x")
    session.flush()
    referrer = notes_svc.create_note(
        session,
        body=(
            f"[Backlog List](/notes?note={target.id}) at the top\n\n"
            f"and again: [Backlog List](/notes?note={target.id})"
        ),
    )
    session.commit()

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(referrer)
    assert referrer.body.count("[Someday List]") == 2
    assert "Backlog List" not in referrer.body


def test_a_note_that_still_names_itself_is_not_rewritten_by_its_own_rename(session):
    """A self-reference is not a link this app makes (link() refuses one), so
    there is no row for it and nothing to rewrite -- asserted rather than
    assumed, because "rename rewrites bodies" plus "a note can mention
    itself" is exactly the shape a loop comes from."""
    target = notes_svc.create_note(
        session, title="Backlog List", body="I am [Backlog List](/notes?note=0)",
    )
    session.flush()
    fixed = f"I am [Backlog List](/notes?note={target.id})"
    notes_svc.update_note(session, target, body=fixed)
    session.commit()

    notes_svc.update_note(session, target, title="Someday List")
    session.commit()

    session.refresh(target)
    assert target.body == fixed


def test_the_hook_lives_in_update_note_and_only_fires_on_a_rename(session):
    """A colour, a pin or an ordinary body edit must not walk the link index
    -- the guard is the title comparison, not a try/except."""
    target = notes_svc.create_note(session, title="Backlog List", body="x")
    session.flush()
    referrer = notes_svc.create_note(session, body=f"[Backlog List](/notes?note={target.id})")
    session.commit()
    before = referrer.updated_at

    notes_svc.update_note(session, target, body="x edited", color="purple", pinned=True)
    session.commit()

    session.refresh(referrer)
    assert ensure_utc(referrer.updated_at) == ensure_utc(before)


def test_a_note_can_be_found_again_by_a_wall_search_after_the_rewrite(client):
    """End to end over the UI, because the rewrite is only useful if the wall
    agrees with it: rename through the editor's own save route and the other
    note's tile shows the new name."""
    target = client.post("/api/v1/notes", json={"title": "Backlog List", "body": "x"}).json()
    referrer = client.post(
        "/api/v1/notes",
        json={"title": "Points at it", "body": f"[Backlog List](/notes?note={target['id']})"},
    ).json()

    client.post(
        f"/ui/notes/{target['id']}/edit",
        data={"body": "x", "title": "Someday List", "tags": "",
              "tag": "", "q": "", "archived": "", "shelf": ""},
        headers={"HX-Request": "true"},
    )

    # Scoped to this note's own editor body, not the whole page: the wall
    # behind it carries every other note this module made, several of which
    # were also called "Backlog List" on purpose.
    html = client.get(f"/notes?note={referrer['id']}").text
    panel = html[html.index('data-note-modal-body'):]
    panel = panel[:panel.index("</div>")]
    assert "Someday List" in panel
    assert "Backlog List" not in panel

    client.delete(f"/api/v1/notes/{target['id']}")
    client.delete(f"/api/v1/notes/{referrer['id']}")
