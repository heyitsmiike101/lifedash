"""Phase 108: named, scoped API keys.

The bug this fixes: `settings.api_token` (`LIFEDASH_API_TOKEN`) was
documented in `/api-docs` as an enforced shared secret and was checked by
nothing in the code -- any bearer, or none at all, got through to every
mutating endpoint. This replaces it with keys bound to an Actor, carrying a
scope per resource, enforced by app/auth.py::require_scope.

The `client` fixture shares one database across the whole suite, so this
module cleans the api_key table (and both require-key toggles) at both ends
-- a key or a flipped toggle left behind here would otherwise lock every
OTHER module's unauthenticated `/api/v1` calls out from under it. The writes
toggle needs this same cleanup as of Phase 120: unlike the reads toggle,
revoking every key never turns it back off on its own (that's the whole
point of it -- see api_keys.py::require_key_for_writes), so a test file that
leaves it on has no other way to notice its mistake.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete, func, select

from app.config import settings
from app.models import Actor, ApiKey
from app.services import api_keys as api_keys_svc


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


def _create_key(client, *, handle="agent", name="key", notes=None, bookmarks=None, posts=None):
    """Drives the real Settings form route rather than the service directly,
    so these tests also cover the UI's own scope-checkbox collapsing."""
    data = {"name": name, "actor_handle": handle, "actor_display_name": handle.title()}
    for resource, value in (("notes", notes), ("bookmarks", bookmarks), ("posts", posts)):
        if value and "r" in value:
            data[f"{resource}_r"] = "1"
        if value and "w" in value:
            data[f"{resource}_w"] = "1"
    r = client.post("/ui/settings/api-keys", data=data, follow_redirects=False)
    assert r.status_code == 200, r.text
    match = re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text)
    assert match, r.text
    return match.group(1)


# --------------------------------------------------------------- open by default


def test_writes_are_open_on_a_fresh_database(client):
    """No key has ever existed -- the LAN-only default this app has always
    had must not regress just because the feature to lock it down exists."""
    r = client.post("/api/v1/posts", json={"body": "open write"})
    assert r.status_code == 201


def test_creating_any_key_locks_writes_until_the_right_scope_shows_up(client):
    """Even a key with no posts scope at all is enough to flip write
    enforcement on for EVERY resource -- "any key exists" is the trigger, not
    "a key for this resource exists"."""
    _create_key(client, handle="reader-only", notes="r")

    r = client.post("/api/v1/posts", json={"body": "should be blocked"})
    assert r.status_code == 401
    assert r.json()["detail"] == "api key required"

    r = client.post(
        "/api/v1/posts", json={"body": "wrong bearer"},
        headers={"Authorization": "Bearer ldk_not-a-real-key-at-all"},
    )
    assert r.status_code == 401

    reader = _create_key(client, handle="reader", posts="r")
    r = client.post(
        "/api/v1/posts", json={"body": "still blocked"},
        headers={"Authorization": f"Bearer {reader}"},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "key lacks posts:w"

    writer = _create_key(client, handle="writer", posts="w")
    r = client.post(
        "/api/v1/posts", json={"body": "now allowed"},
        headers={"Authorization": f"Bearer {writer}"},
    )
    assert r.status_code == 201


def test_a_revoked_key_is_refused(client, session):
    # A second, still-active key keeps write enforcement ON after the first
    # is revoked -- revoking your only key would otherwise drop "any active
    # key exists" back to false and reopen writes, which is a different rule
    # (tested above) than "this particular key no longer works".
    _create_key(client, handle="keepalive", posts="w")
    plaintext = _create_key(client, handle="revokeme", posts="w")
    key = session.scalar(select(ApiKey).where(ApiKey.name == "key").order_by(ApiKey.id.desc()))
    assert key is not None

    r = client.post(f"/ui/settings/api-keys/{key.id}/revoke", follow_redirects=False)
    assert r.status_code == 200

    r = client.post(
        "/api/v1/posts", json={"body": "after revoke"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 401


# ------------------------------------------------------------- read gating


def test_creating_the_first_key_flips_the_read_toggle_on(client, session):
    assert api_keys_svc.require_key_for_reads(session) is False
    _create_key(client, handle="firstkey", notes="r")
    session.expire_all()
    assert api_keys_svc.require_key_for_reads(session) is True


def test_reads_open_until_the_toggle_is_on_then_401_without_a_key(client, session):
    reader = _create_key(client, handle="notes-reader", notes="r")
    # The first key just flipped the toggle on automatically -- turn it back
    # off to exercise the "before you flip it" state honestly.
    api_keys_svc.set_require_key_for_reads(session, False)
    session.commit()
    assert client.get("/api/v1/notes").status_code == 200

    api_keys_svc.set_require_key_for_reads(session, True)
    session.commit()
    r = client.get("/api/v1/notes")
    assert r.status_code == 401

    r = client.get("/api/v1/notes", headers={"Authorization": f"Bearer {reader}"})
    assert r.status_code == 200


# --------------------------------------------------------------------- legacy


def test_legacy_env_token_is_accepted_with_full_scope(client, monkeypatch):
    monkeypatch.setattr(settings, "api_token", "legacy-shared-secret")
    r = client.post(
        "/api/v1/posts", json={"body": "via the legacy token"},
        headers={"Authorization": "Bearer legacy-shared-secret"},
    )
    assert r.status_code == 201

    r = client.post(
        "/api/v1/posts", json={"body": "wrong legacy bearer"},
        headers={"Authorization": "Bearer not-the-secret"},
    )
    assert r.status_code == 401


# --------------------------------------------------------------- key hygiene


def test_plaintext_never_appears_in_settings_html_after_creation(client):
    plaintext = _create_key(client, handle="secretive", notes="rw")
    assert plaintext not in client.get("/settings").text


def test_the_key_prefix_is_shown_but_not_the_full_key(client):
    plaintext = _create_key(client, handle="prefixed", posts="r")
    html = client.get("/settings").text
    assert "ldk_" in html
    assert plaintext not in html


def test_last_used_at_updates_on_use(client, session):
    plaintext = _create_key(client, handle="user1", posts="rw")
    key = session.scalar(select(ApiKey).where(ApiKey.name == "key").order_by(ApiKey.id.desc()))
    assert key.last_used_at is None

    client.get("/api/v1/posts", headers={"Authorization": f"Bearer {plaintext}"})
    session.expire_all()
    key = session.get(ApiKey, key.id)
    assert key.last_used_at is not None


def test_owner_actor_is_seeded_exactly_once(session):
    from app.bootstrap import seed

    def _count():
        return session.scalar(
            select(func.count()).select_from(Actor).where(Actor.handle == "owner")
        )

    assert _count() == 1
    seed(session)
    seed(session)  # boot twice -- idempotent either way
    assert _count() == 1


# ------------------------------------------------------------------ bookmarks


def test_bookmarks_crud_and_the_exactly_one_invariant(client):
    plaintext = _create_key(client, handle="bookmarker", bookmarks="rw")
    headers = {"Authorization": f"Bearer {plaintext}"}

    r = client.post(
        "/api/v1/bookmarks",
        json={"category": "Media", "name": "Plex", "url": "https://plex.example.lan"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    bookmark_id = r.json()["id"]
    assert r.json()["category"] == "Media"
    assert r.json()["hostname"] == "plex.example.lan"

    r = client.get("/api/v1/bookmarks/categories", headers=headers)
    assert any(c["name"] == "Media" for c in r.json())

    r = client.patch(
        f"/api/v1/bookmarks/{bookmark_id}", json={"starred": True}, headers=headers
    )
    assert r.status_code == 200
    assert r.json()["starred"] is True

    r = client.delete(f"/api/v1/bookmarks/{bookmark_id}", headers=headers)
    assert r.status_code == 204
    assert client.get("/api/v1/bookmarks", headers=headers).status_code == 200

    # Both set is as wrong as neither set.
    r = client.post(
        "/api/v1/bookmarks",
        json={"category": "Media", "name": "Bad", "url": "https://x.example", "info": "y"},
        headers=headers,
    )
    assert r.status_code == 422
    r = client.post(
        "/api/v1/bookmarks", json={"category": "Media", "name": "Bad"}, headers=headers,
    )
    assert r.status_code == 422


def test_bookmarks_write_requires_its_own_scope_not_notes_or_posts(client):
    plaintext = _create_key(client, handle="wrongscope", posts="rw")
    r = client.post(
        "/api/v1/bookmarks", json={"category": "Media", "name": "Nope", "url": "https://x.example"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "key lacks bookmarks:w"


# --------------------------------------------------------------------- docs


def test_docs_markdown_tables_render_as_real_tables(client):
    """The bare `| a | b |` table in API_DOCS_MARKDOWN's opening summary, and
    the new Auth scopes table, both went through markdown_to_html as literal
    pipe characters before this fix."""
    html = client.get("/api-docs").text
    assert "<table" in html
    assert "<th>" in html
    assert "<td>" in html
    assert "|---|" not in html and "| --- |" not in html
