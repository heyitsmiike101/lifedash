"""Phase 143: Settings housekeeping for API keys and Agents, and a Projects
list-view date fix (release v1.37.0, BRIEF_10G_settings_keys_list_dates.md).

Three unrelated things this slice bundles because Fable's review flagged all
three at once:

1. The API keys table showed every revoked key forever, right alongside the
   handful still doing anything -- an install that has churned through a
   year of one-off agent keys ended up with a settings page that was mostly
   history. Revoked keys folded under a disclosure with a hard "Delete"
   (services/api_keys.py::delete, refused for a key that hasn't been
   revoked yet -- deleting a live credential's row would erase it with no
   "this stopped working" left behind). Since v1.41 an identity holds one
   key and a revoked one never shows on the page at all (slice 15B), so
   the service functions are what this module still pins.

2. The Agents panel's Delete button used to vanish outright when an actor
   had posts or keys, leaving no way to learn why short of checking the
   Keys/Posts columns yourself. It's now always offered (except the owner) and
   disabled with a title naming the reason, mirroring ui_delete_actor's own
   refusal exactly. (The inactive-agents fold this slice also added went
   with the table in 15B -- one list now.)

3. The Projects list view rendered Start as a raw ISO string while Due was
   already humanised through due_label -- an inconsistency nobody had
   reason to notice until the two columns sat side by side.
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey, Bucket, Post, Project
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import projects as projects_svc
from app.util import local_today

# ---------------------------------------------------------------- fixtures
#
# Same cleanup convention as test_phase108_api_keys.py: the `client` fixture
# shares one database across the whole suite, so a key or a flipped toggle
# left behind here would lock every OTHER module's unauthenticated
# `/api/v1` calls out from under it.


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


def _create_key(client, session, *, handle="agent", name="key", notes=None, posts=None):
    data = {"name": name, "actor_handle": handle, "actor_display_name": handle.title()}
    for resource, value in (("notes", notes), ("posts", posts)):
        if value and "r" in value:
            data[f"{resource}_r"] = "1"
        if value and "w" in value:
            data[f"{resource}_w"] = "1"
    r = client.post("/ui/settings/api-keys", data=data, follow_redirects=False)
    assert r.status_code == 200, r.text
    match = re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text)
    assert match, r.text
    plaintext = match.group(1)
    key = session.scalar(select(ApiKey).where(ApiKey.name == name).order_by(ApiKey.id.desc()))
    return plaintext, key


# ------------------------------------------------------- revoked keys, delete
#
# Slice 15B's identity panel has no revoked fold, no per-key hard Delete and
# no "Delete all revoked" button: an identity holds one key, and
# create_key() clears its older revoked rows on every rotation (that is
# where the bulk purge went). The SERVICE functions this slice added
# (api_keys_svc.delete / delete_revoked) are still the contract an upgrade
# with pre-v1.41 revoked rows relies on, so they are exercised directly.


def test_a_revoked_key_no_longer_shows_on_the_page_and_the_active_one_does(client, session):
    _plain, active = _create_key(client, session, handle="stays-active", name="active-key", posts="r")
    _plain2, dead = _create_key(client, session, handle="goes-revoked", name="dead-key", posts="r")
    client.post(f"/ui/settings/api-keys/{dead.id}/revoke", follow_redirects=False)

    html = client.get("/settings").text
    assert active.prefix in html
    assert dead.prefix not in html
    assert "revoked key" not in html


def test_deleting_an_active_key_is_refused(client, session):
    _plain, key = _create_key(client, session, handle="still-active", name="still-active-key", posts="r")
    with pytest.raises(ValueError, match="revoke"):
        api_keys_svc.delete(session, key)
    session.expire_all()
    assert session.get(ApiKey, key.id).revoked_at is None


def test_deleting_a_revoked_key_removes_the_row(client, session):
    _plain, key = _create_key(client, session, handle="revoke-then-delete", name="rtd-key", posts="r")
    client.post(f"/ui/settings/api-keys/{key.id}/revoke", follow_redirects=False)
    session.expire_all()
    api_keys_svc.delete(session, session.get(ApiKey, key.id))
    session.commit()
    # expunge, not expire: `key` is already in this session's identity map
    # from _create_key's own query, and session.get() on an EXPIRED (but
    # still identity-mapped) instance tries to refresh it from a row that no
    # longer exists -- ObjectDeletedError, not a clean None. Expunging first
    # means get() has nothing cached to refresh and just runs the query.
    session.expunge_all()
    assert session.get(ApiKey, key.id) is None


def test_delete_all_revoked_leaves_active_keys_alone(client, session):
    _plain, keep = _create_key(client, session, handle="keep-me", name="keep-key", posts="r")
    _plain2, gone1 = _create_key(client, session, handle="gone-one", name="gone-key-1", posts="r")
    _plain3, gone2 = _create_key(client, session, handle="gone-two", name="gone-key-2", posts="r")
    keep_id, gone1_id, gone2_id = keep.id, gone1.id, gone2.id
    client.post(f"/ui/settings/api-keys/{gone1_id}/revoke", follow_redirects=False)
    client.post(f"/ui/settings/api-keys/{gone2_id}/revoke", follow_redirects=False)

    session.expire_all()
    assert api_keys_svc.delete_revoked(session) == 2
    session.commit()

    # See test_deleting_a_revoked_key_removes_the_row for why the two
    # deleted ids need expunge_all(), not just expire_all(), before this
    # session's own identity map is asked about them again (and why the
    # ids were read off first: an expunged, expired row can't answer .id).
    session.expunge_all()
    assert session.get(ApiKey, keep_id) is not None
    assert session.get(ApiKey, gone1_id) is None
    assert session.get(ApiKey, gone2_id) is None


# ---------------------------------------------------------------------- agents
#
# Delete on a row: always offered (except the owner), disabled with a title
# naming why. The control is slice 15B's generic arm-then-confirm pair
# (`data-arm="identity-delete-<id>"`); the inactive-agents fold went with the
# table it folded (one list now, owner first, then by name).


def test_delete_button_is_disabled_with_a_reason_for_an_actor_with_an_active_key(client, session):
    actor = actors_svc.get_or_create(session, "zqx-keyed", display_name="Keyed")
    session.commit()
    session.add(ApiKey(
        actor_id=actor.id, name="k", prefix="ldk_zqxkeyd", key_hash="x" * 64, scopes={},
    ))
    session.commit()

    html = client.get("/settings").text
    match = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html)
    assert match is not None
    assert "disabled" in match.group(0)
    assert "key" in match.group(0).lower()


def test_delete_button_is_enabled_for_a_clean_actor(client, session):
    actor = actors_svc.get_or_create(session, "zqx-clean", display_name="Clean")
    session.commit()
    html = client.get("/settings").text
    match = re.search(rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html)
    assert match is not None
    assert "disabled" not in match.group(0)


def test_owner_never_gets_a_delete_button(client, session):
    owner = actors_svc.owner(session)
    html = client.get("/settings").text
    assert f'data-arm="identity-delete-{owner.id}"' not in html


def test_every_actor_is_in_the_one_list_owner_first(client, session):
    actor = actors_svc.get_or_create(session, "zqx-inactive", display_name="Inactive")
    session.commit()
    html = client.get("/settings").text
    assert f'data-arm="identity-delete-{actor.id}"' in html
    assert "agents-inactive-fold" not in html
    assert html.index("@owner<") < html.index("@zqx-inactive<")


# ---------------------------------------------------- projects list Start column


@pytest.fixture(autouse=True)
def _empty_boards_for_dates(session):
    # The Projects list view remembers a per-project board filter in the
    # device cookie (board_filters keyed by project id, ui.py's own
    # `/projects` handler). Project ids are freely reused in this shared
    # test database once every row is deleted, so a filter another module
    # left behind against ITS project 1 -- e.g. test_phase135_home_today.py's
    # own `due_status=today` deep link -- could silently hide an item THIS
    # module creates on a fresh project that also lands on id 1 (an item
    # with no due date at all doesn't match "due today"). None of that is
    # this slice's own template bug.
    #
    # BRIEF_10I item 4: the actual fix moved to tests/conftest.py's own
    # `_api_enforcement_reset`, which now clears this same shared client's
    # cookie jar after EVERY module, not just before this one's own tests --
    # the cross-module leak this comment used to work around here can no
    # longer happen by the time this module's first test runs. The explicit
    # clear() a 10G workaround once had here is gone; only the project-table
    # wipe below is this fixture's own job now.
    session.execute(delete(Project))
    session.commit()
    yield


def _create_project(client, name="Dates"):
    r = client.post("/ui/projects", data={"name": name}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("project=")[1].split("&")[0])


def test_start_column_is_humanised_with_iso_data_value(client, session):
    pid = _create_project(client)
    bucket = session.scalars(
        select(Bucket).where(Bucket.project_id == pid).order_by(Bucket.position)
    ).first()
    project = session.get(Project, pid)
    today = local_today()
    projects_svc.create_item(
        session, project, bucket, title="Starts today", start_date=today,
    )
    session.commit()

    html = client.get(f"/projects?project={pid}&view=list").text
    assert f'data-value="{today.isoformat()}"' in html
    assert ">Today<" in html
    # The raw ISO must not be what a person actually reads for Start.
    assert f">{today.isoformat()}<" not in html


def test_start_column_shows_a_dash_when_unset(client, session):
    pid = _create_project(client)
    bucket = session.scalars(
        select(Bucket).where(Bucket.project_id == pid).order_by(Bucket.position)
    ).first()
    project = session.get(Project, pid)
    projects_svc.create_item(session, project, bucket, title="No start")
    session.commit()

    html = client.get(f"/projects?project={pid}&view=list").text
    match = re.search(
        r'<button[^>]*data-field="start_date"[^>]*>(.*?)</button>', html, re.DOTALL,
    )
    assert match is not None
    assert 'data-value=""' in match.group(0)
    assert match.group(1).strip() == "—"


def test_start_column_has_no_overdue_colour_class(client, session):
    pid = _create_project(client)
    bucket = session.scalars(
        select(Bucket).where(Bucket.project_id == pid).order_by(Bucket.position)
    ).first()
    project = session.get(Project, pid)
    past = local_today() - timedelta(days=10)
    projects_svc.create_item(session, project, bucket, title="Started a while ago", start_date=past)
    session.commit()

    html = client.get(f"/projects?project={pid}&view=list").text
    # Due's own chip carries a due-{status} class; Start's chip must not.
    # The attributes wrap onto a second line in the template, so DOTALL is
    # needed the same way the "shows a dash" test above needs it.
    match = re.search(
        r'<button type="button" class="([^"]*)" data-field="start_date"[^>]*>', html, re.DOTALL,
    )
    assert match is not None
    assert "due-" not in match.group(1)
