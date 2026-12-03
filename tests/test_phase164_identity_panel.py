"""Phase 164: one identity panel -- one list, one form (slice 15B).

The owner, on the People & agents section as it stood: "the add people and key
settings section is way too confusing. please clean this up, make it
simpler. It just needs to be a name, api key, assign device name(s) to a
user, permissions as a chart (left column is type, next column is read
checkbox, next column is write checkbox), color. Users and agents should be
treated the same because a user can use an api key if they want but they
have full access in the ui."

What it was: a table with a key list nested per row, a standalone "Create a
key" form and a "New person or agent" form, each with its own copy of the
permissions grid, a kind radio, emoji, bio, key names, a "NO KEY / Mint"
marker, and a "Delete all revoked keys" button -- the same question asked
three ways. This module pins the replacement: the page renders ONE identity
list and exactly one form shape (fetched into the slot under a row), and
every capability the old panel had still works through it -- create with a
derived handle, key create / regenerate / revoke with the plaintext shown
once, device assign / move / unassign end to end through actors_svc.current,
the chart round-trips into scopes, the AI-agent checkbox flips the feed
badge and nothing else, the two API-access toggles still flip enforcement,
and Delete counts ACTIVE keys only.

test_phase108_api_keys.py is deliberately untouched by this slice: the key
route it drives (`POST /ui/settings/api-keys`) is the panel's own Create key
/ Regenerate, still answering with `id="api-key-plaintext"`.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete, select

from app.models import Actor, ApiKey, DeviceAssignment, Post
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import device as device_svc

MARK = "p164"


@pytest.fixture(autouse=True)
def _clean(session):
    """Keys and both toggles reset around every test (same convention as
    every api-keys-touching module -- see test_phase108's docstring), plus
    this module's own actors and assignments so a later test's "no key /
    no device" starting point is real."""
    def scrub():
        session.execute(delete(ApiKey))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.execute(delete(DeviceAssignment).where(DeviceAssignment.device_name.like(f"%{MARK}%")))
        for a in session.scalars(select(Actor).where(Actor.handle.like(f"{MARK}%"))).all():
            session.execute(delete(Post).where(Post.author_id == a.id))
            session.delete(a)
        session.commit()
    scrub()
    yield
    scrub()


def _hx(client, method, url, **kw):
    kw.setdefault("headers", {})["HX-Request"] = "true"
    return getattr(client, method)(url, follow_redirects=False, **kw)


def _actor(session, handle):
    return session.scalar(select(Actor).where(Actor.handle == handle))


def _plaintext(text):
    m = re.search(r'id="api-key-plaintext" value="([^"]+)"', text)
    return m.group(1) if m else None


def _row(html, handle):
    m = re.search(
        rf'<div class="identity-row" data-identity-row="\d+">(?:(?!data-identity-row=).)*@{re.escape(handle)}<(?:(?!data-identity-row=).)*',
        html, re.DOTALL,
    )
    assert m, handle
    return m.group(0)


def _as_device(client, name):
    """Give the test client's cookie jar a device name -- the same cookie a
    browser's own Settings -> This device writes (test_phase163's helper)."""
    client.cookies.set(
        device_svc.COOKIE_NAME,
        device_svc.serialize_view(device_svc.read(None), name=name),
    )


def _ui_post(client, body):
    r = client.post("/ui/posts", data={"body": body, "title": "", "tags": "", "tag": "", "q": ""},
                    headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text


# ------------------------------------------------------ one list, one form


def test_the_page_renders_one_identity_list_and_no_standalone_forms(client):
    html = client.get("/settings").text
    assert 'id="agents-table"' in html
    assert html.count('class="identity-list"') == 1
    # The old shapes are gone: two forms, the kind radio, emoji, bio, key
    # names, the marker, the bulk purge.
    for gone in (
        'id="api-key-create-form"', 'id="agent-create-form"', "New person or agent",
        "Create a key</h3>", 'name="emoji"', 'name="bio"', 'name="key_name"',
        'name="new_actor_handle"', 'name="want_key"', "agent-no-key", "Mint a key",
        "delete-revoked", "Delete all revoked", 'name="kind"',
        'class="settings-table agents-table"',
    ):
        assert gone not in html, gone
    # No form is open on first paint; each is fetched into its slot.
    assert 'class="settings-form identity-form"' not in html
    assert 'hx-get="/ui/settings/actors/form"' in html


def test_edit_and_add_fetch_the_same_form_shape(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Shape")
    session.commit()
    new_form = client.get("/ui/settings/actors/form").text
    edit_form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    for form in (new_form, edit_form):
        assert form.count("<form") == 1
        assert 'class="settings-form identity-form"' in form
        # Top to bottom: name, key, devices, chart, colour, badge.
        order = [form.index(s) for s in (
            'name="display_name"', "API key", "Devices", 'class="identity-perms"',
            "Colour", 'name="is_agent"',
        )]
        assert order == sorted(order), order
        assert form.count('class="identity-perms"') == 1
    assert 'hx-post="/ui/settings/actors"' in new_form
    assert f'hx-post="/ui/settings/actors/{actor.id}/edit"' in edit_form


def test_the_two_api_access_toggles_sit_above_the_list_and_still_flip_enforcement(client, session):
    html = client.get("/settings").text
    api_access = html.index('class="identity-api-access"')
    assert api_access < html.index('class="identity-list"')
    assert 'hx-post="/ui/settings/api-keys/require-reads"' in html
    assert 'hx-post="/ui/settings/api-keys/require-writes"' in html

    r = _hx(client, "post", "/ui/settings/api-keys/require-reads", data={"on": "1"})
    assert r.status_code == 204
    r = _hx(client, "post", "/ui/settings/api-keys/require-writes", data={"on": "1"})
    assert r.status_code == 204
    session.expire_all()
    assert api_keys_svc.require_key_for_reads(session) is True
    assert api_keys_svc.require_key_for_writes(session) is True
    assert client.get("/api/v1/posts").status_code == 401
    r = _hx(client, "post", "/ui/settings/api-keys/require-reads", data={})
    assert r.status_code == 204
    assert client.get("/api/v1/posts").status_code == 200


# ------------------------------------------------------------- creating


def test_creating_with_only_a_name_derives_the_handle(client, session):
    r = _hx(client, "post", "/ui/settings/actors", data={"display_name": f"{MARK} Research Scout"})
    assert r.status_code == 200, r.text
    actor = _actor(session, f"{MARK}-research-scout")
    assert actor is not None
    assert actor.display_name == f"{MARK} Research Scout"
    assert not actors_svc.is_agent(actor)
    assert f"@{MARK}-research-scout" in r.text
    # A plain Save closes the form.
    assert 'class="settings-form identity-form"' not in r.text


def test_the_handle_preview_route_answers_what_create_will_do(client, session):
    r = client.get("/ui/settings/actors/suggest-handle", params={"display_name": f"{MARK} Scout"})
    assert r.status_code == 200 and r.text == f"{MARK}-scout"
    actors_svc.create_actor(session, display_name=f"{MARK} Scout")
    session.commit()
    r = client.get("/ui/settings/actors/suggest-handle", params={"display_name": f"{MARK} Scout"})
    assert r.text == f"{MARK}-scout-2"
    # A handle is [a-z0-9_-] by construction (actors_svc.clean_handle), so
    # markup in the name can't survive into the DOM; the route escapes
    # anyway, belt and braces.
    r = client.get("/ui/settings/actors/suggest-handle", params={"display_name": "<b>x</b>"})
    assert r.text == "b-x-b"
    assert client.get("/ui/settings/actors/suggest-handle", params={"display_name": ""}).text == ""


def test_a_typed_handle_is_used_and_a_taken_one_is_refused(client, session):
    r = _hx(client, "post", "/ui/settings/actors",
            data={"display_name": f"{MARK} Typed", "handle": f"{MARK}-typed"})
    assert r.status_code == 200, r.text
    assert _actor(session, f"{MARK}-typed") is not None
    r = _hx(client, "post", "/ui/settings/actors",
            data={"display_name": f"{MARK} Typed Again", "handle": f"{MARK}-typed"})
    assert r.status_code == 409
    assert 'class="settings-error"' in r.text


def test_a_blank_name_is_refused_with_a_sentence(client):
    r = _hx(client, "post", "/ui/settings/actors", data={"display_name": "   "})
    assert r.status_code == 422
    assert "settings-error" in r.text


def test_creating_with_a_key_shows_the_plaintext_once_inside_that_rows_open_form(client, session):
    r = _hx(client, "post", "/ui/settings/actors", data={
        "display_name": f"{MARK} Keyed", "action": "create_key", "posts_r": "1", "posts_w": "1",
    })
    assert r.status_code == 200, r.text
    plaintext = _plaintext(r.text)
    assert plaintext and plaintext.startswith("ldk_")
    # Inside the form, which is inside that identity's own slot.
    actor = _actor(session, f"{MARK}-keyed")
    slot = r.text.index(f'id="identity-form-{actor.id}"')
    assert r.text.index('id="api-key-plaintext"') > slot
    assert r.text.count('class="settings-form identity-form"') == 1
    key = api_keys_svc.active_key_for(session, actor)
    assert key is not None and key.scopes["posts"] == "rw"

    html = client.get("/settings").text
    assert plaintext not in html
    assert key.prefix in html
    assert client.get(f"/ui/settings/actors/{actor.id}/form").text.count(plaintext) == 0
    r = client.post("/api/v1/posts", json={"body": "as the new key"},
                    headers={"Authorization": f"Bearer {plaintext}"})
    assert r.status_code == 201
    assert r.json()["author"]["handle"] == f"{MARK}-keyed"


# ------------------------------------------------------------- the key row


def _create_keyed(client, session, name):
    _hx(client, "post", "/ui/settings/actors", data={"display_name": name, "action": "create_key", "notes_r": "1"})
    handle = actors_svc.clean_handle(name)
    actor = _actor(session, handle)
    assert actor is not None
    return actor


def test_create_key_on_an_existing_identity_uses_the_chart(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Later")
    session.commit()
    form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    assert "No key" in form and "Create key" in form
    assert "once there is one" in form
    r = _hx(client, "post", "/ui/settings/api-keys",
            data={"actor_handle": actor.handle, "notes_r": "1", "projects_w": "1"})
    assert r.status_code == 200, r.text
    assert _plaintext(r.text)
    session.expire_all()
    key = api_keys_svc.active_key_for(session, actor)
    assert key.scopes == {
        "notes": "r", "bookmarks": None, "posts": None, "projects": "w", "lists": None,
    }
    # And the form now renders that chart back: write ticks read too.
    form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    assert re.search(r'name="projects_r"[^>]*checked', form, re.DOTALL)
    assert re.search(r'name="projects_w"[^>]*checked', form, re.DOTALL)
    assert not re.search(r'name="bookmarks_r"[^>]*checked', form, re.DOTALL)
    assert "Save applies a change to the current key" in form


def test_regenerate_replaces_the_key_and_revokes_the_old_one(client, session):
    actor = _create_keyed(client, session, f"{MARK} Rotate")
    old = api_keys_svc.active_key_for(session, actor)
    r = _hx(client, "post", "/ui/settings/api-keys",
            data={"actor_handle": actor.handle, "posts_w": "1", "posts_r": "1"})
    assert r.status_code == 200, r.text
    new_plain = _plaintext(r.text)
    assert new_plain
    session.expire_all()
    new = api_keys_svc.active_key_for(session, actor)
    assert new.id != old.id and new.prefix != old.prefix
    assert session.get(ApiKey, old.id).revoked_at is not None
    assert new.scopes["posts"] == "rw" and new.scopes["notes"] is None
    # Exactly one active key ever; the old prefix is gone from the page.
    html = client.get("/settings").text
    assert new.prefix in html and old.prefix not in html


def test_revoke_leaves_no_key_and_the_key_stops_working(client, session):
    actor = _create_keyed(client, session, f"{MARK} Revoke")
    key = api_keys_svc.active_key_for(session, actor)
    r = _hx(client, "post", f"/ui/settings/api-keys/{key.id}/revoke")
    assert r.status_code == 200, r.text
    # The reply keeps that identity's form open and it now says so.
    assert 'class="settings-form identity-form"' in r.text
    assert "No key" in r.text
    row = _row(client.get("/settings").text, actor.handle)
    assert "no key" in row
    session.expire_all()
    assert api_keys_svc.active_key_for(session, actor) is None


def test_the_api_keys_route_still_names_a_key_when_asked(client, session):
    """The scripted contract test_phase108 relies on: a `name` is kept."""
    r = _hx(client, "post", "/ui/settings/api-keys",
            data={"name": "seed", "new_actor_handle": f"{MARK}seed", "actor_display_name": "Seed", "posts_r": "1"})
    assert r.status_code == 200, r.text
    key = session.scalar(select(ApiKey).where(ApiKey.name == "seed"))
    assert key is not None and key.actor.handle == f"{MARK}seed"


# ---------------------------------------------------------------- devices


def test_assigning_a_device_puts_a_chip_on_the_row_and_the_device_posts_as_them(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Albus")
    session.commit()
    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/devices", data={"device": "Hedwig p164"})
    assert r.status_code == 200, r.text
    assert 'class="settings-form identity-form"' in r.text
    assert "Hedwig p164" in r.text
    row = _row(client.get("/settings").text, actor.handle)
    assert 'identity-device-chip">Hedwig p164' in row

    # 15A's current() end to end: a post from that device is theirs.
    _as_device(client, "Hedwig p164")
    _ui_post(client, f"{MARK} from Hedwig")
    post = session.scalar(select(Post).where(Post.body == f"{MARK} from Hedwig"))
    assert post.author_id == actor.id
    client.cookies.clear()


def test_assigning_a_device_someone_else_owns_moves_it_and_says_so(client, session):
    albus = actors_svc.create_actor(session, display_name=f"{MARK} Albus")
    minerva = actors_svc.create_actor(session, display_name=f"{MARK} Minerva")
    actors_svc.assign_device(session, albus, "Fawkes p164")
    session.commit()
    r = _hx(client, "post", f"/ui/settings/actors/{minerva.id}/devices", data={"device": "Fawkes p164"})
    assert r.status_code == 200, r.text
    assert f"Fawkes p164 was {MARK} Albus&#39;s" in r.text or f"Fawkes p164 was {MARK} Albus's" in r.text
    session.expire_all()
    assert actors_svc.devices_for(session, minerva) == ["Fawkes p164"]
    assert actors_svc.devices_for(session, albus) == []


def test_unassigning_removes_the_chip_and_only_from_its_own_row(client, session):
    albus = actors_svc.create_actor(session, display_name=f"{MARK} Albus")
    minerva = actors_svc.create_actor(session, display_name=f"{MARK} Minerva")
    actors_svc.assign_device(session, albus, "Errol p164")
    session.commit()
    # Minerva's form can't unassign Albus's device.
    _hx(client, "post", f"/ui/settings/actors/{minerva.id}/devices/unassign", data={"device": "Errol p164"})
    session.expire_all()
    assert actors_svc.devices_for(session, albus) == ["Errol p164"]
    r = _hx(client, "post", f"/ui/settings/actors/{albus.id}/devices/unassign", data={"device": "Errol p164"})
    assert r.status_code == 200
    session.expire_all()
    assert actors_svc.devices_for(session, albus) == []
    assert "Errol p164" not in _row(client.get("/settings").text, albus.handle)


def test_a_blank_device_is_refused_and_save_assigns_a_typed_one(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Typist")
    session.commit()
    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/devices", data={"device": "  "})
    assert r.status_code == 422
    # Enter in the device box submits the form -- Save honours the typed name.
    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit",
            data={"display_name": f"{MARK} Typist", "device": "Pigwidgeon p164"})
    assert r.status_code == 200, r.text
    session.expire_all()
    assert actors_svc.devices_for(session, actor) == ["Pigwidgeon p164"]


def test_the_device_picker_offers_this_browser_first_and_the_known_names(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Picker")
    other = actors_svc.create_actor(session, display_name=f"{MARK} Other")
    actors_svc.assign_device(session, other, "Known p164")
    session.commit()
    _as_device(client, "This Browser p164")
    form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    options = re.findall(r'<option value="([^"]*)">([^<]*)</option>', form)
    assert options[0] == ("This Browser p164", "this device")
    assert ("Known p164", "") in options
    assert 'This browser is "This Browser p164"' in form
    client.cookies.clear()


# ------------------------------------------------------------- the chart


def test_the_chart_is_one_table_with_a_read_and_a_write_column_per_resource(client, session):
    form = client.get("/ui/settings/actors/form").text
    table = form[form.index('class="identity-perms"'):form.index("</table>")]
    assert table.count("<tr>") == 1 + len(api_keys_svc.RESOURCES)
    for resource in api_keys_svc.RESOURCES:
        assert f'name="{resource}_r"' in table and f'name="{resource}_w"' in table
        # Every checkbox names both the resource and the direction.
        assert f'aria-label="{resource.capitalize()}: read"' in table
        assert f'aria-label="{resource.capitalize()}: write"' in table
    assert "<th scope=\"col\">Read</th><th scope=\"col\">Write</th>" in table


def test_write_only_from_a_script_is_still_stored_and_rendered_as_write_implies_read(client, session):
    """The chart's own JS ticks Read when Write is ticked; a scripted post
    that sends only `_w` is stored as "w" (services/api_keys.py::allows
    reads that as write AND read) and the chart renders both boxes ticked."""
    r = _hx(client, "post", "/ui/settings/actors",
            data={"display_name": f"{MARK} Writer", "action": "create_key", "bookmarks_w": "1"})
    assert r.status_code == 200, r.text
    actor = _actor(session, f"{MARK}-writer")
    assert api_keys_svc.active_key_for(session, actor).scopes["bookmarks"] == "w"
    form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    assert re.search(r'name="bookmarks_r"[^>]*checked', form, re.DOTALL)
    assert re.search(r'name="bookmarks_w"[^>]*checked', form, re.DOTALL)


def test_the_chart_js_ticks_read_with_write():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "data-perm-read" in js and "data-perm-write" in js
    assert "if (box === write && write.checked) read.checked = true;" in js


# ------------------------------------------------------------ the badge


def test_the_ai_agent_checkbox_toggles_the_feed_badge_and_nothing_else(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Badge", color="teal")
    key, _ = api_keys_svc.create_key(session, name="k", actor=actor, scopes={"posts": "rw"})
    actors_svc.assign_device(session, actor, "Badge Phone p164")
    from app.services import posts as posts_svc
    post, _ = posts_svc.create_post(session, body=f"{MARK} badge post", author=actor)
    session.commit()
    assert "post-agent-badge" not in _row(client.get("/settings").text, actor.handle)

    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit",
            data={"display_name": f"{MARK} Badge", "color": "teal", "is_agent": "1"})
    assert r.status_code == 200, r.text
    session.expire_all()
    assert actors_svc.is_agent(session.get(Actor, actor.id))
    assert "post-agent-badge" in _row(client.get("/settings").text, actor.handle)
    feed = client.get("/posts").text
    card = re.search(rf'<article class="post-card[^"]*" id="post-{post.id}">(?:(?!</article>).)*', feed, re.DOTALL)
    assert card and "post-agent-badge" in card.group(0)
    # Nothing else moved: key, device, colour, handle.
    assert api_keys_svc.active_key_for(session, actor).id == key.id
    assert actors_svc.devices_for(session, actor) == ["Badge Phone p164"]
    refreshed = session.get(Actor, actor.id)
    assert refreshed.color == "teal" and refreshed.handle == f"{MARK}-badge"

    # Unticked sends nothing -- and that means off.
    _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit",
        data={"display_name": f"{MARK} Badge", "color": "teal"})
    session.expire_all()
    assert not actors_svc.is_agent(session.get(Actor, actor.id))


# ------------------------------------------------------------------- name


def test_renaming_never_moves_the_handle_and_an_explicit_edit_does(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Scout")
    session.commit()
    _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit", data={"display_name": f"{MARK} Research Scout"})
    session.expire_all()
    actor = session.get(Actor, actor.id)
    assert actor.display_name == f"{MARK} Research Scout" and actor.handle == f"{MARK}-scout"
    form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    # Shown, not derived: no hx-get on the name field of an existing identity.
    assert "suggest-handle" not in form
    assert f'id="identity-handle-preview">{MARK}-scout<' in form
    _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit",
        data={"display_name": f"{MARK} Research Scout", "handle": f"{MARK}-rs"})
    session.expire_all()
    assert session.get(Actor, actor.id).handle == f"{MARK}-rs"


def test_owners_form_shows_the_handle_locked(client, session):
    owner = actors_svc.owner(session)
    form = client.get(f"/ui/settings/actors/{owner.id}/form").text
    assert "The owner&#39;s handle can&#39;t change" in form or "The owner's handle can't change" in form
    assert "data-handle-edit" not in form
    html = client.get("/settings").text
    assert f'data-arm="identity-delete-{owner.id}"' not in html


def test_a_name_with_markup_is_escaped_in_the_row_and_the_form(client, session):
    r = _hx(client, "post", "/ui/settings/actors", data={"display_name": f"{MARK} <b>bold</b>", "handle": f"{MARK}-markup"})
    assert r.status_code == 200, r.text
    assert "<b>bold</b>" not in r.text and "&lt;b&gt;bold&lt;/b&gt;" in r.text
    actor = _actor(session, f"{MARK}-markup")
    form = client.get(f"/ui/settings/actors/{actor.id}/form").text
    assert "<b>bold</b>" not in form and "&lt;b&gt;bold&lt;/b&gt;" in form


# ----------------------------------------------------------------- delete


def test_delete_with_only_a_revoked_key_succeeds_and_with_an_active_key_refuses(client, session):
    actor = _create_keyed(client, session, f"{MARK} Doomed")
    key = api_keys_svc.active_key_for(session, actor)
    html = client.get("/settings").text
    btn = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html).group(0)
    assert "disabled" in btn and "revoke it first" in btn
    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 400
    assert session.get(Actor, actor.id) is not None

    _hx(client, "post", f"/ui/settings/api-keys/{key.id}/revoke")
    html = client.get("/settings").text
    btn = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html).group(0)
    assert "disabled" not in btn
    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 200, r.text
    session.expunge_all()
    assert session.get(Actor, actor.id) is None
    assert f"@{actor.handle}" not in r.text


def test_delete_with_a_post_and_no_key_is_offered_not_refused(client, session):
    """16D reverses this slice's own original rule: the owner wanted the identity
    gone and its posts kept, not the identity kept because it has posts.
    Posts are no longer any part of `_identity_delete_reason` -- see
    tests/test_phase171_delete_colour_weather.py for what deleting one
    with posts actually does to them."""
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Poster")
    session.add(Post(body=f"{MARK} keeps me", author_id=actor.id))
    session.commit()
    html = client.get("/settings").text
    btn = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html).group(0)
    assert "disabled" not in btn
    assert _hx(client, "post", f"/ui/settings/actors/{actor.id}/delete").status_code == 200


# ------------------------------------------------------ the replies' shape


def test_every_panel_reply_carries_both_toggles_out_of_band_and_the_page_carries_them_once(client, session):
    r = _hx(client, "post", "/ui/settings/actors", data={"display_name": f"{MARK} Oob", "action": "create_key"})
    assert r.status_code == 200, r.text
    assert r.text.count('id="api-keys-require-reads"') == 1
    assert r.text.count('id="api-keys-require-writes"') == 1
    assert 'hx-swap-oob="true"' in r.text
    # Creating the FIRST key flipped both on, and the OOB copies say so.
    assert re.search(r'id="api-keys-require-reads"[^>]*checked', r.text, re.DOTALL)
    html = client.get("/settings").text
    assert html.count('id="api-keys-require-reads"') == 1
    assert html.count('id="api-keys-require-writes"') == 1


def test_nothing_in_the_panel_is_a_real_form_and_every_hx_input_has_a_name(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Forms")
    session.commit()
    for html in (client.get("/settings").text, client.get(f"/ui/settings/actors/{actor.id}/form").text,
                 client.get("/ui/settings/actors/form").text):
        assert '<form method="post"' not in html.lower()
        for tag in re.findall(r"<input[^>]*hx-(?:get|post)[^>]*>", html):
            assert 'name="' in tag, tag


def test_retired_routes_are_gone(client):
    for url in ("/ui/settings/api-keys/1/delete", "/ui/settings/api-keys/delete-revoked",
                "/ui/settings/actors/1/mint-key"):
        assert _hx(client, "post", url).status_code in (404, 405), url


# ================================================================= real webkit
#
# Same shape as test_phase161's own check: a real server on a scratch DB, a
# real WebKit, this module owning the assertions over the JSON the check
# prints. "Add someone, create its key, tick Write and see Read tick, assign
# this device, save, reload -- everything persisted, nothing overflowing at
# 375" is a sequence of real clicks, not something rendered HTML can prove.

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_identity_panel.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-15b") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def report(live_app, tmp_path_factory):
    out = tmp_path_factory.mktemp("identity-panel-15b-shots")
    result = subprocess.run(
        ["node", str(_CHECK), live_app, str(out)],
        capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("width", ["desktop", "mobile"])
def test_add_someone_opens_exactly_one_form_and_derives_the_handle_live(report, width):
    r = report[width]
    assert r["formsOpen"] == 1, r
    assert r["handlePreview"].startswith("scout-"), r


@pytest.mark.parametrize("width", ["desktop", "mobile"])
def test_ticking_write_ticks_read_and_create_key_shows_the_plaintext_in_place(report, width):
    r = report[width]
    assert r["readTickedByWrite"] is True, r
    assert r["plaintext"].startswith("ldk_"), r
    assert r["plaintextInsideForm"] is True and r["formsOpenAfterKey"] == 1, r
    assert r["chartAfterKey"] == {"postsR": True, "postsW": True, "notesR": False}, r


@pytest.mark.parametrize("width", ["desktop", "mobile"])
def test_this_device_is_offered_first_and_assigning_it_shows_a_chip(report, width):
    r = report[width]
    assert r["thisDeviceOffered"] is True, r
    assert r["chipShown"] is True, r


@pytest.mark.parametrize("width", ["desktop", "mobile"])
def test_save_then_reload_keeps_everything_and_never_shows_the_plaintext_again(report, width):
    r = report[width]
    assert r["afterReload"] is not None, r
    assert r["afterReload"]["badge"] is True, r
    assert r["afterReload"]["keyPrefix"].startswith("ldk_"), r
    assert r["afterReload"]["chip"] is True, r
    assert r["plaintextGoneAfterReload"] is True, r


def test_the_open_form_does_not_overflow_horizontally_at_375(report):
    m = report["mobile"]["overflow"]
    assert m["bodyScrollWidth"] <= m["innerWidth"], m
    assert m["docScrollWidth"] <= m["innerWidth"], m


def test_the_webkit_screenshots_were_written(report):
    for width in ("desktop", "mobile"):
        for key in ("screenshotList", "screenshotKey", "screenshotForm"):
            assert Path(report[width][key]).exists(), (width, key)


def test_save_applies_the_chart_to_the_existing_key_in_place(client, session):
    """Ticking boxes and pressing Save on a keyed identity grants the access
    (v1.48.1). It used to be ignored until Regenerate, which left a freshly
    made agent key with no scopes and every API call a 403."""
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Saver")
    key, plaintext = api_keys_svc.create_key(session, name="k", actor=actor, scopes={})
    session.commit()
    assert client.get("/api/v1/notes", headers={"Authorization": f"Bearer {plaintext}"}).status_code == 403

    r = _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit",
            data={"display_name": f"{MARK} Saver", "perms_present": "1",
                  "notes_r": "1", "notes_w": "1", "lists_r": "1"})
    assert r.status_code == 200, r.text
    session.expire_all()
    live = api_keys_svc.active_key_for(session, actor)
    assert live.id == key.id  # same key, not a regenerate
    assert live.scopes == {
        "notes": "rw", "bookmarks": None, "posts": None, "projects": None, "lists": "r",
    }
    assert client.get("/api/v1/notes", headers={"Authorization": f"Bearer {plaintext}"}).status_code == 200

    # Unticking everything and saving takes it away again.
    _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit",
        data={"display_name": f"{MARK} Saver", "perms_present": "1"})
    session.expire_all()
    assert all(v is None for v in api_keys_svc.active_key_for(session, actor).scopes.values())


def test_a_save_without_the_chart_leaves_scopes_alone(client, session):
    actor = actors_svc.create_actor(session, display_name=f"{MARK} Untouched")
    api_keys_svc.create_key(session, name="k", actor=actor, scopes={"posts": "rw"})
    session.commit()
    _hx(client, "post", f"/ui/settings/actors/{actor.id}/edit", data={"display_name": f"{MARK} Untouched 2"})
    session.expire_all()
    assert api_keys_svc.active_key_for(session, actor).scopes["posts"] == "rw"
