"""Linking: notes, items, posts and projects, connected on purpose or by
mention (Slice 4, release v1.33.0).

Why this exists: every earlier slice grew its own island -- a note, a post, a
project card -- with no way to say "these two things are about the same
thing" except copy-pasting a title into another one's text. This is the glue:
one `link` table (app/models.py), a service that both makes explicit links
and derives implicit ones from a body's own `#47`/`/notes?note=` mentions
(app/services/links.py), and a "Linked" panel that shows both, in either
direction, on a note, a post and a project.

Covers: the extraction grammar (positive and negative), reindex()'s
replace-implicit/preserve-explicit contract, the explicit-upgrades-implicit
rule, self-link and dangling-target refusal, note<->item normalisation,
linked()'s both-directions/hidden-tags/archived behaviour, the API's
per-source scope check, the UI panel's HTML for each kind, the unlink route,
the picker's kind=all rows, and a round trip for an inserted item link.
"""

from __future__ import annotations

import shutil

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey, Link
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc
from app.services import projects as projects_svc
from tests.test_phase35_roundtrip import _serialize


@pytest.fixture(autouse=True)
def _tables_exist(client):
    """Run alone, this module's first fixture is `session`, which opens the
    scratch DB before anything has run the app's lifespan -- so `link` (and
    every other table create_all makes) is missing and the first DELETE dies
    with "no such table". Requesting the session-scoped `client` first boots
    the app once, the same way the full suite happens to before this file."""
    return client


@pytest.fixture(autouse=True)
def _clean_links(session):
    """Session-scoped `client`, so a link/key/post left behind here would
    bleed into a later test file the same way test_phase109's own
    `_clean_feed` guards against -- same shape, scoped to what this file
    actually writes."""
    def _reset():
        session.execute(delete(Link))
        session.execute(delete(ApiKey))
        session.commit()
    _reset()
    yield
    _reset()


def _key(session, *, scopes):
    actor = actors_svc.get_or_create(session, "linker", display_name="Linker", kind="agent")
    key, plaintext = api_keys_svc.create_key(session, name="linker-key", actor=actor, scopes=scopes)
    api_keys_svc.set_require_key_for_reads(session, False)
    session.commit()
    return plaintext


def _auth(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


# =================================================================== extract_refs


def test_a_hash_ref_is_a_note():
    assert links_svc.extract_refs("see #47 for details") == {("note", 47)}


def test_a_bare_tag_is_not_a_ref():
    """#groceries has no digits at all -- extract_tags' own job, not this one."""
    assert links_svc.extract_refs("filed under #groceries") == set()


def test_a_ref_immediately_followed_by_a_letter_is_not_a_ref():
    """#4a is not the id 47, nor any prefix of it -- the trailing \\b in the
    grammar refuses to hold between two word characters, so a partial-digit
    backtrack never fires."""
    assert links_svc.extract_refs("see #4a over there") == set()


def test_an_at_sign_before_a_hash_word_is_not_a_ref():
    """email#post-1 -- the hash isn't at a word boundary, so this must not be
    read as a hash-ref, and "post-1" isn't a digit run either way."""
    assert links_svc.extract_refs("contact email#post-1 about it") == set()


def test_a_notes_query_link_is_a_note():
    assert links_svc.extract_refs("see /notes?note=47 for it") == {("note", 47)}


def test_a_posts_query_link_is_a_post():
    assert links_svc.extract_refs("see /posts?post=12 for it") == {("post", 12)}


def test_a_posts_hash_link_is_a_post():
    assert links_svc.extract_refs("see /posts#post-12 for it") == {("post", 12)}


def test_a_projects_query_link_is_a_project():
    assert links_svc.extract_refs("see /projects?project=3 for it") == {("project", 3)}


def test_a_projects_item_query_link_is_an_item():
    assert links_svc.extract_refs("see /projects?item=47 for it") == {("item", 47)}


def test_an_absolute_url_is_still_recognised():
    refs = links_svc.extract_refs("http://lifedash.lan:8080/notes?note=47 is the one")
    assert refs == {("note", 47)}


def test_every_form_together_and_deduplicated():
    body = (
        "#47 and /notes?note=47 name the same note twice.\n"
        "/posts?post=12, /posts#post-12, /projects?project=3, /projects?item=9."
    )
    assert links_svc.extract_refs(body) == {
        ("note", 47), ("post", 12), ("project", 3), ("item", 9),
    }


def test_fenced_code_is_not_scanned():
    body = "```\nsee #47 in here\n```\nbut #48 out here counts"
    assert links_svc.extract_refs(body) == {("note", 48)}


def test_inline_code_is_not_scanned():
    assert links_svc.extract_refs("run `grep #47` please, but #48 counts") == {("note", 48)}


# ============================================================= link/unlink/reindex


def test_link_makes_an_explicit_row(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    session.commit()
    row = links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()
    assert row is not None
    assert row.implicit is False
    assert (row.src_kind, row.src_id, row.dst_kind, row.dst_id) == ("note", a.id, "note", b.id)


def test_link_is_idempotent(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    session.commit()
    first = links_svc.link(session, ("note", a.id), ("note", b.id))
    second = links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()
    assert first.id == second.id
    rows = session.scalars(
        select(Link).where(Link.src_kind == "note", Link.src_id == a.id)
    ).all()
    assert len(rows) == 1


def test_a_self_link_is_refused(session):
    a = notes_svc.create_note(session, body="a")
    session.commit()
    assert links_svc.link(session, ("note", a.id), ("note", a.id)) is None


def test_a_dangling_target_is_ignored(session):
    a = notes_svc.create_note(session, body="a")
    session.commit()
    assert links_svc.link(session, ("note", a.id), ("note", 999999)) is None
    assert links_svc.link(session, ("note", 999999), ("note", a.id)) is None


def test_explicit_upgrades_an_implicit_row(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body=f"mentions #{a.id}")
    session.commit()
    implicit_row = session.scalar(
        select(Link).where(Link.src_kind == "note", Link.src_id == b.id, Link.dst_id == a.id)
    )
    assert implicit_row is not None and implicit_row.implicit is True

    row = links_svc.link(session, ("note", b.id), ("note", a.id))
    session.commit()
    assert row.id == implicit_row.id
    assert row.implicit is False

    # And it survives the mention being edited back out -- reindex() only
    # ever touches implicit rows.
    notes_svc.update_note(session, b, body="no mention any more")
    session.commit()
    still_there = session.get(Link, row.id)
    assert still_there is not None


def test_unlink_refuses_an_implicit_row(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body=f"mentions #{a.id}")
    session.commit()
    assert links_svc.unlink(session, ("note", b.id), ("note", a.id)) is False
    row = session.scalar(select(Link).where(Link.src_id == b.id, Link.dst_id == a.id))
    assert row is not None


def test_unlink_removes_an_explicit_row(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    session.commit()
    links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()
    assert links_svc.unlink(session, ("note", a.id), ("note", b.id)) is True
    assert links_svc.unlink(session, ("note", a.id), ("note", b.id)) is False


def test_reindex_replaces_implicit_rows_as_the_body_changes(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    src = notes_svc.create_note(session, body=f"mentions #{a.id}")
    session.commit()

    notes_svc.update_note(session, src, body=f"now mentions #{b.id} instead")
    session.commit()

    rows = session.scalars(
        select(Link).where(Link.src_kind == "note", Link.src_id == src.id)
    ).all()
    targets = {(r.dst_kind, r.dst_id) for r in rows}
    assert targets == {("note", b.id)}


def test_reindex_never_touches_an_explicit_row(session):
    a = notes_svc.create_note(session, body="a")
    src = notes_svc.create_note(session, body="no mention yet")
    session.commit()
    links_svc.link(session, ("note", src.id), ("note", a.id))
    session.commit()

    notes_svc.update_note(session, src, body="still no mention")
    session.commit()
    row = session.scalar(select(Link).where(Link.src_id == src.id, Link.dst_id == a.id))
    assert row is not None and row.implicit is False


def test_post_bodies_are_reindexed(session):
    a = notes_svc.create_note(session, body="a note")
    session.commit()
    post, _ = posts_svc.create_post(session, body=f"filed re: #{a.id}")
    session.commit()
    row = session.scalar(
        select(Link).where(Link.src_kind == "post", Link.src_id == post.id, Link.dst_id == a.id)
    )
    assert row is not None and row.implicit is True


def test_project_descriptions_are_reindexed(session):
    a = notes_svc.create_note(session, body="a note")
    project = projects_svc.create_project(session, name="Remodel")
    session.commit()
    projects_svc.update_project(session, project, description=f"see #{a.id}")
    session.commit()
    row = session.scalar(
        select(Link).where(Link.src_kind == "project", Link.src_id == project.id, Link.dst_id == a.id)
    )
    assert row is not None and row.implicit is True


# ================================================================= normalise


def test_normalise_resolves_note_vs_item(session):
    plain = notes_svc.create_note(session, body="a plain note")
    project = projects_svc.create_project(session, name="Board")
    bucket = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, bucket, title="A card")
    session.commit()

    assert links_svc.normalise(session, "note", plain.id) == ("note", plain.id)
    assert links_svc.normalise(session, "item", plain.id) == ("note", plain.id)
    assert links_svc.normalise(session, "note", item.note_id) == ("item", item.note_id)
    assert links_svc.normalise(session, "item", item.note_id) == ("item", item.note_id)


def test_normalise_is_none_for_a_dangling_id(session):
    assert links_svc.normalise(session, "note", 999999) is None
    assert links_svc.normalise(session, "post", 999999) is None
    assert links_svc.normalise(session, "project", 999999) is None


def test_a_projects_item_ref_links_to_the_note_underneath(session):
    """/projects?item=<note id> in a body links to that note's row, and
    normalise() reports it as "item" since that's what the note actually is
    -- the ref grammar's own "item" kind and the row's true kind agree."""
    project = projects_svc.create_project(session, name="Board")
    bucket = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, bucket, title="Card")
    session.commit()
    src = notes_svc.create_note(session, body=f"see /projects?item={item.note_id}")
    session.commit()
    row = session.scalar(
        select(Link).where(Link.src_id == src.id, Link.dst_id == item.note_id)
    )
    assert row is not None
    assert row.dst_kind == "item"


# =================================================================== linked()


def test_linked_shows_both_directions(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    session.commit()
    links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()

    from_a = links_svc.linked(session, "note", a.id)
    from_b = links_svc.linked(session, "note", b.id)
    assert [row["id"] for row in from_a["notes"]] == [b.id]
    assert from_a["notes"][0]["direction"] == "out"
    assert [row["id"] for row in from_b["notes"]] == [a.id]
    assert from_b["notes"][0]["direction"] == "in"


def test_linked_groups_by_kind(session):
    note = notes_svc.create_note(session, body="a note")
    project = projects_svc.create_project(session, name="Board")
    post, _ = posts_svc.create_post(session, body="a post")
    session.commit()
    links_svc.link(session, ("note", note.id), ("project", project.id))
    links_svc.link(session, ("note", note.id), ("post", post.id))
    session.commit()

    groups = links_svc.linked(session, "note", note.id)
    assert [row["id"] for row in groups["projects"]] == [project.id]
    assert [row["id"] for row in groups["posts"]] == [post.id]
    assert groups["notes"] == []
    assert groups["items"] == []


def test_linked_drops_a_hidden_tagged_target(session):
    a = notes_svc.create_note(session, body="a", tags=["secret"])
    b = notes_svc.create_note(session, body="b")
    session.commit()
    links_svc.link(session, ("note", b.id), ("note", a.id))
    session.commit()
    # No hidden_tags given (the caller's own choice, same as any other reader
    # in this app) -- nothing is filtered, and the note shows.
    assert [row["id"] for row in links_svc.linked(session, "note", b.id)["notes"]] == [a.id]
    # This device hides an UNRELATED tag -- still shows.
    shown = links_svc.linked(session, "note", b.id, hidden_tags={"other-tag"})
    assert [row["id"] for row in shown["notes"]] == [a.id]
    # This device hides the tag `a` actually carries -- dropped entirely.
    hidden = links_svc.linked(session, "note", b.id, hidden_tags={"secret"})
    assert hidden["notes"] == []


def test_linked_flags_an_archived_target_but_keeps_it(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    session.commit()
    links_svc.link(session, ("note", b.id), ("note", a.id))
    notes_svc.archive_note(session, a.id)
    session.commit()
    rows = links_svc.linked(session, "note", b.id)["notes"]
    assert len(rows) == 1
    assert rows[0]["archived"] is True


def test_linked_drops_a_deleted_target(session):
    a = notes_svc.create_note(session, body="a")
    b = notes_svc.create_note(session, body="b")
    session.commit()
    links_svc.link(session, ("note", b.id), ("note", a.id))
    session.commit()
    notes_svc.delete_note(session, a.id)
    session.commit()
    assert links_svc.linked(session, "note", b.id)["notes"] == []


def test_title_for_says_item_not_note(session):
    project = projects_svc.create_project(session, name="Board")
    bucket = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, bucket)  # no title
    session.commit()
    assert links_svc.title_for(session, "item", item.note_id) == f"item {item.note_id}"


# ========================================================================= API


def test_api_creates_and_reads_a_link(client, session):
    plaintext = _key(session, scopes={"notes": "rw", "projects": "rw"})
    note = notes_svc.create_note(session, body="an api note")
    project = projects_svc.create_project(session, name="Api board")
    session.commit()

    r = client.post(
        "/api/v1/links",
        json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "project", "id": project.id}},
        headers=_auth(plaintext),
    )
    assert r.status_code == 201, r.text
    assert r.json()["dst"] == {"kind": "project", "id": project.id}

    r = client.get(f"/api/v1/note/{note.id}/links", headers=_auth(plaintext))
    assert r.status_code == 200
    assert [row["id"] for row in r.json()["projects"]] == [project.id]

    r = client.request(
        "DELETE", "/api/v1/links",
        json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "project", "id": project.id}},
        headers=_auth(plaintext),
    )
    assert r.status_code == 204
    r = client.get(f"/api/v1/note/{note.id}/links", headers=_auth(plaintext))
    assert r.json()["projects"] == []


def test_api_scope_is_checked_against_the_source(client, session):
    """A posts:w-only key cannot link FROM a note -- scope follows `src`,
    never `dst`."""
    plaintext = _key(session, scopes={"posts": "rw"})
    note = notes_svc.create_note(session, body="a note")
    post, _ = posts_svc.create_post(session, body="a post")
    session.commit()

    r = client.post(
        "/api/v1/links",
        json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "post", "id": post.id}},
        headers=_auth(plaintext),
    )
    assert r.status_code == 403

    # But the reverse direction (src is the post) is allowed by the same key.
    r = client.post(
        "/api/v1/links",
        json={"src": {"kind": "post", "id": post.id}, "dst": {"kind": "note", "id": note.id}},
        headers=_auth(plaintext),
    )
    assert r.status_code == 201, r.text


def test_api_refuses_a_dangling_or_self_link(client, session):
    plaintext = _key(session, scopes={"notes": "rw"})
    note = notes_svc.create_note(session, body="a note")
    session.commit()

    r = client.post(
        "/api/v1/links",
        json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "note", "id": 999999}},
        headers=_auth(plaintext),
    )
    assert r.status_code == 422

    r = client.post(
        "/api/v1/links",
        json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "note", "id": note.id}},
        headers=_auth(plaintext),
    )
    assert r.status_code == 422


# ========================================================================== UI


def test_the_note_linked_panel_renders(client, session):
    a = notes_svc.create_note(session, body="a", title="Alpha")
    b = notes_svc.create_note(session, body="b", title="Beta")
    session.commit()
    links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()

    r = client.get(f"/ui/links/note/{a.id}")
    assert r.status_code == 200
    assert "Linked" in r.text
    assert "Beta" in r.text
    assert f'id="linked-panel-note-{a.id}"' in r.text


def test_the_post_linked_panel_renders(client, session):
    post, _ = posts_svc.create_post(session, body="a post", title="A post")
    project = projects_svc.create_project(session, name="A board")
    session.commit()
    links_svc.link(session, ("post", post.id), ("project", project.id))
    session.commit()

    r = client.get(f"/ui/links/post/{post.id}")
    assert r.status_code == 200
    assert "A board" in r.text


def test_the_project_linked_panel_renders(client, session):
    project = projects_svc.create_project(session, name="A board")
    note = notes_svc.create_note(session, body="a note", title="A note")
    session.commit()
    links_svc.link(session, ("project", project.id), ("note", note.id))
    session.commit()

    r = client.get(f"/ui/links/project/{project.id}")
    assert r.status_code == 200
    assert "A note" in r.text


def test_an_unknown_kind_404s(client):
    r = client.get("/ui/links/frobnicate/1")
    assert r.status_code == 404


def test_ui_link_and_unlink_round_trip(client, session):
    a = notes_svc.create_note(session, body="a", title="Alpha")
    b = notes_svc.create_note(session, body="b", title="Beta")
    session.commit()

    r = client.post(
        "/ui/links",
        data={"src_kind": "note", "src_id": a.id, "dst_kind": "note", "dst_id": b.id},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "Beta" in r.text

    r = client.post(
        "/ui/links/unlink",
        data={"src_kind": "note", "src_id": a.id, "dst_kind": "note", "dst_id": b.id},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "Beta" not in r.text
    assert "Nothing linked yet" in r.text


def test_picker_json_carries_kind_for_every_row(client, session):
    """GET /ui/search?kind=all&format=json -- the same route the picker's
    own kind=all fetch now hits (Slice 4 widened it from kind=notes-only) --
    tags every row with its kind, including item and project."""
    project = projects_svc.create_project(session, name="Zzzpicker board")
    bucket = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, bucket, title="Zzzpicker item")
    session.commit()

    r = client.get("/ui/search", params={"q": "Zzzpicker", "kind": "all", "format": "json"})
    assert r.status_code == 200
    rows = {row["kind"]: row for row in r.json()}
    assert rows["project"]["title"] == "Zzzpicker board"
    assert rows["item"]["title"] == "Zzzpicker item"
    assert rows["item"]["url"] == f"/projects?project={project.id}&item={item.note_id}"


def test_links_picker_partial_offers_a_result(client, session):
    notes_svc.create_note(session, body="a note", title="Zzzlinkpicker note")
    session.commit()
    r = client.get("/ui/links/picker", params={"q": "Zzzlinkpicker"})
    assert r.status_code == 200
    assert "Zzzlinkpicker note" in r.text
    assert "linked-panel-pick" in r.text


# =============================================================== round trip


@pytest.mark.skipif(
    shutil.which("node") is None,
    reason="node runs the editor's serializer; the Dockerfile test stage installs it",
)
def test_an_inserted_item_link_round_trips():
    """insertPickedLink() (notes.js) builds an ordinary internal <a> for
    ANY picked row -- an item's link is no different in shape from a note's
    (see markdown.py::_a, which has no special case for /projects?item=) --
    so this is the same guarantee test_phase59_links.py already proves for
    a plain note link, extended to the URL shape an item picks."""
    markdown = "See [Pull permit](/projects?project=3&item=47) for the card."
    assert _serialize(markdown) == markdown
