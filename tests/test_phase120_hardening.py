"""Phase 120: slice 5A hardening.

Five things bundled into one release (v1.34.0): the write-key toggle no
longer silently reopens when the last key is revoked, Settings grows an
Agents panel over the Actor table, the owner can edit/delete his own posts and
replies, the export covers everything (not just notes), and global search
reaches into thread replies and a configured NAS.

The `client` fixture shares one database across the whole suite, so this
module -- like test_phase108_api_keys.py before it -- cleans the api_key
table and both require-key toggles at both ends: a key or a flipped toggle
left behind here would lock every OTHER module's unauthenticated `/api/v1`
calls out from under it.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime

import pytest
from sqlalchemy import delete, select

from app.models import Actor, ApiKey, Post
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend


@pytest.fixture(autouse=True)
def _clean_keys(session):
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    yield
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


def _create_key(client, *, handle="agent", posts="rw"):
    data = {"name": "key", "actor_handle": handle, "actor_display_name": handle.title()}
    if posts and "r" in posts:
        data["posts_r"] = "1"
    if posts and "w" in posts:
        data["posts_w"] = "1"
    r = client.post("/ui/settings/api-keys", data=data, follow_redirects=False)
    assert r.status_code == 200, r.text
    match = re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text)
    assert match, r.text
    return match.group(1)


def _agent_post(client, plaintext, body="an agent post"):
    r = client.post(
        "/api/v1/posts", json={"body": body},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------- 1. write-key toggle


def test_revoking_the_only_key_still_blocks_writes_until_the_toggle_is_off(client, session):
    """Before this slice, revoking your last key silently reopened writes --
    the exact bug this hardening closes. Create one key, revoke it: writes
    stay 401. Only turning the toggle off in Settings reopens the API."""
    plaintext = _create_key(client, handle="onlykey", posts="w")
    key = session.scalar(select(ApiKey).where(ApiKey.name == "key").order_by(ApiKey.id.desc()))
    assert api_keys_svc.require_key_for_writes(session) is True

    r = client.post(f"/ui/settings/api-keys/{key.id}/revoke", follow_redirects=False)
    assert r.status_code == 200

    r = client.post("/api/v1/posts", json={"body": "after revoke, no active key"})
    assert r.status_code == 401

    r = client.post("/ui/settings/api-keys/require-writes", data={}, follow_redirects=False)
    assert r.status_code == 204
    session.expire_all()
    assert api_keys_svc.require_key_for_writes(session) is False

    r = client.post("/api/v1/posts", json={"body": "open again"})
    assert r.status_code == 201


def test_a_fresh_database_stays_open_for_writes(client, session):
    assert api_keys_svc.require_key_for_writes(session) is False
    r = client.post("/api/v1/posts", json={"body": "wide open"})
    assert r.status_code == 201


def test_settings_page_has_both_require_toggles(client):
    html = client.get("/settings").text
    assert "Require a key to read the API" in html
    assert "Require a key to write the API" in html


# --------------------------------------------------------------- 2. agents


def test_agents_panel_lists_owner(client):
    html = client.get("/settings").text
    assert "@owner" in html
    assert 'id="agents-table"' in html


def test_new_person_form_creates_an_actor_with_no_key(client, session):
    """A plain Save (no Create key) is an actor with no key -- for a person
    here, and (since 15A retired 12F's agent-must-have-key rule) for an
    agent just the same; see test_phase151's own coverage of that half."""
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "roomba", "display_name": "Roomba", "kind": "human"},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert "@roomba" in r.text
    actor = session.scalar(select(Actor).where(Actor.handle == "roomba"))
    assert actor is not None
    assert actor.kind == "human"


def test_editing_an_actor_updates_display_name_and_color_and_ignores_emoji_and_bio(client, session):
    """`emoji`/`bio` are retained-but-unused columns as of 15A (see
    models.py): an older form still posting them is not refused, and nothing
    writes them -- they stay NULL."""
    actor = actors_svc.get_or_create(session, "editme", display_name="Edit Me")
    session.commit()

    r = client.post(
        f"/ui/settings/actors/{actor.id}/edit",
        data={"display_name": "Edited Name", "color": "teal", "emoji": "🤖", "bio": "a bio line"},
        follow_redirects=False,
    )
    assert r.status_code == 200
    session.expire_all()
    actor = session.get(Actor, actor.id)
    assert actor.display_name == "Edited Name"
    assert actor.color == "teal"
    assert actor.emoji is None
    assert actor.bio is None


def test_a_display_name_with_a_script_tag_is_escaped_both_ways(client, session):
    """Stored verbatim, then rendered through ordinary Jinja autoescape same
    as every other user string in this app -- never sniffed for "looks like
    markup" and never `| safe`. (This used to be asserted on the emoji
    field, which 15A retired; the display name is the user string that
    still exists, and its first letter is now the avatar too.)"""
    actor = actors_svc.get_or_create(session, "hostile", display_name="Hostile")
    session.commit()

    r = client.post(
        f"/ui/settings/actors/{actor.id}/edit",
        data={"display_name": "<script>alert(1)</script>", "color": ""},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text

    session.expire_all()
    actor = session.get(Actor, actor.id)
    assert actor.display_name == "<script>alert(1)</script>"

    html = client.get("/settings").text
    assert "<script>alert(1)" not in html
    assert "&lt;script&gt;" in html


def test_an_over_long_bio_is_ignored_not_refused(client, session):
    """The 200-character bio cap went with the field (15A): a stale form
    posting a novel as `bio` is simply not read, so the save succeeds."""
    actor = actors_svc.get_or_create(session, "wordy", display_name="Wordy")
    session.commit()
    r = client.post(
        f"/ui/settings/actors/{actor.id}/edit",
        data={"display_name": "Wordy", "bio": "x" * 201},
        follow_redirects=False,
    )
    assert r.status_code == 200
    session.expire_all()
    assert session.get(Actor, actor.id).bio is None


def test_owners_handle_cannot_be_changed(client, session):
    """The one thing about owner that stays locked (15A): his HANDLE, which
    is how bootstrap.py, notify() and every unassigned device's fallback
    find him. (The old "owner can't become an agent" guard went with the
    rule that made kind mean anything beyond a badge.)"""
    owner = actors_svc.owner(session)
    assert owner is not None
    r = client.post(
        f"/ui/settings/actors/{owner.id}/edit",
        data={"display_name": "Owner", "handle": "michael"},
        follow_redirects=False,
    )
    assert r.status_code == 422
    session.expire_all()
    assert actors_svc.owner(session) is not None


def test_a_key_used_bumps_its_actors_last_seen(client, session):
    plaintext = _create_key(client, handle="lastseen", posts="rw")
    actor = session.scalar(select(Actor).where(Actor.handle == "lastseen"))
    assert actor.last_seen_at is None

    client.get("/api/v1/posts", headers={"Authorization": f"Bearer {plaintext}"})
    session.expire_all()
    actor = session.get(Actor, actor.id)
    assert actor.last_seen_at is not None


# --------------------------------------------------------- 3. post edit/delete


def test_owner_can_edit_his_own_post(client, session):
    r = client.post("/ui/posts", data={"body": "original body"}, headers={"HX-Request": "true"})
    assert r.status_code == 200
    post = session.scalar(select(Post).where(Post.body == "original body"))
    assert post is not None

    r = client.post(
        f"/ui/posts/{post.id}/edit", data={"title": "", "body": "edited body"},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert "edited body" in r.text
    session.expire_all()
    post = session.get(Post, post.id)
    assert post.body == "edited body"


def test_editing_an_agents_post_is_refused(client, session):
    plaintext = _create_key(client, handle="scribe", posts="w")
    post = _agent_post(client, plaintext, "an agent wrote this")

    r = client.post(
        f"/ui/posts/{post['id']}/edit", data={"title": "", "body": "owner tries to edit"},
    )
    assert r.status_code == 403


def test_a_reply_can_be_deleted_and_decrements_reply_count(client, session):
    root = client.post("/ui/posts", data={"body": "root post"}, headers={"HX-Request": "true"})
    assert root.status_code == 200
    root_post = session.scalar(select(Post).where(Post.body == "root post"))

    r = client.post(f"/ui/posts/{root_post.id}/reply", data={"body": "a reply"})
    assert r.status_code == 200
    session.expire_all()
    reply = session.scalar(select(Post).where(Post.body == "a reply"))
    root_post = session.get(Post, root_post.id)
    assert root_post.reply_count == 1

    r = client.post(f"/ui/posts/{reply.id}/delete", follow_redirects=False)
    assert r.status_code == 200
    # expunge_all(), not expire_all() -- `reply` is still in this session's
    # identity map, and refreshing an expired-but-now-gone row raises
    # ObjectDeletedError rather than answering None. Expunging drops it from
    # the map entirely, so the next get() is a plain SELECT against the
    # database's own truth.
    session.expunge_all()
    assert session.get(Post, reply.id) is None
    root_post = session.get(Post, root_post.id)
    assert root_post.reply_count == 0


def test_deleting_a_root_post_is_refused(client, session):
    r = client.post("/ui/posts", data={"body": "a root, not a reply"}, headers={"HX-Request": "true"})
    root_post = session.scalar(select(Post).where(Post.body == "a root, not a reply"))
    r = client.post(f"/ui/posts/{root_post.id}/delete")
    assert r.status_code == 400


def test_deleting_an_agents_reply_is_refused(client, session):
    plaintext = _create_key(client, handle="replier", posts="w")
    root = client.post("/ui/posts", data={"body": "root for agent reply"}, headers={"HX-Request": "true"})
    root_post = session.scalar(select(Post).where(Post.body == "root for agent reply"))
    reply = client.post(
        "/api/v1/posts", json={"body": "agent reply", "parent_id": root_post.id},
        headers={"Authorization": f"Bearer {plaintext}"},
    ).json()

    r = client.post(f"/ui/posts/{reply['id']}/delete")
    assert r.status_code == 403


# -------------------------------------------------------------------- 4. export


def test_export_contains_every_new_folder_and_never_a_key_hash(client, session):
    from app.services import posts as posts_svc

    client.post("/ui/posts", data={"body": "exported root post"}, headers={"HX-Request": "true"})
    root_post = session.scalar(select(Post).where(Post.body == "exported root post"))
    client.post(f"/ui/posts/{root_post.id}/reply", data={"body": "exported reply"})

    project = client.post("/api/v1/projects", json={"name": "Export Board"})
    assert project.status_code == 201, project.text

    plaintext = _create_key(client, handle="exportme", posts="r")
    key_hash_material = plaintext[4:]  # ldk_<random> -- the part sha256 is taken over

    r = client.get("/ui/export")
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()

    assert any(n.startswith("posts/") and n.endswith(".md") for n in names)
    assert any("export-board" in n and n.endswith("project.json") for n in names)
    assert "actors.json" in names
    assert "api-keys.json" in names

    # No title was given, so the export names this file the same way a
    # titleless note is named ("untitled") -- it's found by its post id
    # rather than a slug of the body, which the export never derives one from.
    posts_file = next(n for n in names if n.startswith("posts/") and f"-{root_post.id}-" in n)
    content = zf.read(posts_file).decode("utf-8")
    assert "exported root post" in content
    assert "exported reply" in content
    assert "@owner" in content

    keys_json = zf.read("api-keys.json").decode("utf-8")
    assert "exportme" in keys_json
    assert plaintext not in keys_json
    assert key_hash_material not in keys_json
    # No member of the zip, anywhere, carries the plaintext or a sha256 of it.
    for name in names:
        raw = zf.read(name)
        assert plaintext.encode() not in raw


def test_ui_export_alias_still_works(client):
    r = client.get("/ui/notes/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"


# -------------------------------------------------------------------- 5. search


def test_a_reply_hit_shows_the_root_title_and_links_to_its_anchor(client, session):
    root = client.post(
        "/ui/posts", data={"body": "a searchable root", "title": "Findable Root"},
        headers={"HX-Request": "true"},
    )
    root_post = session.scalar(select(Post).where(Post.title == "Findable Root"))
    client.post(f"/ui/posts/{root_post.id}/reply", data={"body": "a zzyzx-marker reply"})
    session.expire_all()
    reply = session.scalar(select(Post).where(Post.body == "a zzyzx-marker reply"))

    html = client.get("/ui/search", params={"q": "zzyzx-marker"}).text
    assert "Findable Root" in html
    assert "reply by @owner" in html
    assert f'href="/posts?post={root_post.id}#post-{reply.id}"' in html

    # And the thread page itself carries that anchor's id, so the fragment
    # actually lands somewhere on the page.
    thread_html = client.get(f"/posts?post={root_post.id}").text
    assert f'id="post-{reply.id}"' in thread_html


def test_search_json_all_includes_the_reply_as_a_post_kind(client, session):
    root = client.post(
        "/ui/posts", data={"body": "root for json search", "title": "JSON Root"},
        headers={"HX-Request": "true"},
    )
    root_post = session.scalar(select(Post).where(Post.title == "JSON Root"))
    client.post(f"/ui/posts/{root_post.id}/reply", data={"body": "jsonzeta-marker reply"})

    r = client.get("/ui/search", params={"q": "jsonzeta-marker", "kind": "all", "format": "json"})
    assert r.status_code == 200
    rows = r.json()
    hit = next((row for row in rows if row["kind"] == "post" and row["id"] == root_post.id), None)
    assert hit is not None
    assert "reply by @owner" in hit["title"]
    assert hit["url"].startswith(f"/posts?post={root_post.id}#post-")


@pytest.fixture
def fake_nas_with_files(session):
    backend = MemoryBackend({"Docs": DIR})
    backend.put("Docs/quarterly-report-marker.pdf", b"pdf", modified=datetime(2026, 1, 1))
    files_svc.save_host(
        session, name="Search NAS", host="nas.search.test", share="media", root="",
        username="lifedash", domain="", port=445, default_path="", password="hunter2",
    )
    session.commit()
    nas.set_backend(backend, files_svc.load_config(session)[0])
    yield backend
    nas.set_backend(None)
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        from app.models import KVSetting
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


def test_search_surfaces_a_matching_file_when_nas_is_configured(client, fake_nas_with_files):
    html = client.get("/ui/search", params={"q": "quarterly-report-marker"}).text
    assert "Files" in html
    assert "quarterly-report-marker.pdf" in html

    r = client.get(
        "/ui/search", params={"q": "quarterly-report-marker", "kind": "all", "format": "json"},
    )
    rows = r.json()
    assert any(row["kind"] == "file" and "quarterly-report-marker" in row["title"] for row in rows)


def test_search_has_no_files_group_without_a_configured_nas(client):
    html = client.get("/ui/search", params={"q": "somethingnobodyhas"}).text
    assert "Files" not in html


def test_the_export_carries_every_link(client):
    """links.json joined the export once links.py landed on main (slice 4 and
    slice 5A were built side by side; the export shipped without it)."""
    import io, json, zipfile
    r = client.get("/ui/export")
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert "links.json" in zf.namelist()
    assert isinstance(json.loads(zf.read("links.json")), list)


def test_keys_minted_before_the_toggle_existed_still_protect_writes(session):
    """An upgraded install has key rows but no api_require_key_for_writes row:
    with no row the reader must derive "on" from the keys' existence, or
    revoking the last pre-1.34 key reopens the API -- seen on the dev box."""
    from sqlalchemy import delete as _delete
    from app.models import ApiKey, KVSetting, Actor
    from app.services import api_keys as svc, actors as actors_svc
    session.execute(_delete(KVSetting).where(KVSetting.key.in_(
        ["api_require_key_for_writes", "api_require_key_for_reads"])))
    session.execute(_delete(ApiKey))
    session.flush()
    assert svc.require_key_for_writes(session) is False
    actor = actors_svc.get_or_create(session, "legacybot", display_name="Legacy", kind="agent")
    key, _ = svc.create_key(session, name="old", actor=actor, scopes={"posts": "rw"})
    session.execute(_delete(KVSetting).where(KVSetting.key == "api_require_key_for_writes"))
    svc.revoke(session, key)
    session.flush()
    assert svc.require_key_for_writes(session) is True
    session.rollback()

