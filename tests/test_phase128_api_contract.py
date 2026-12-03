"""Phase 128: the whole /api/v1 surface, proven working, and proven documented.

Slice 6F's brief: every endpoint under /api/v1 gets a realistic happy-path
call plus the negative paths the docs promise (401/403/404/409/413/422), and
the router can never silently drift from what /llms.txt and /api-docs.md
claim exists -- both directions, checked here, not just eyeballed. Two real
bugs this module's writing caught and slice 6F fixed elsewhere in the same
commit: several `datetime` fields were serializing naive (no `+00:00`) after
a round trip through SQLite, and error bodies carried no machine-readable
`code` an agent could branch on without string-matching `detail`.

This module mints its own API key (which flips both enforcement toggles on
for the rest of the session -- same as every other module here that makes a
key) and cleans up everything it creates by a `phase128-` marker rather than
wiping whole tables, so it is safe to run before or after any other test
file in the suite.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey, Bookmark, Link, ListBoard, Note, Post, Project
from app.schemas import ActorOut, ListBoardOut, NoteOut, PostOut, ProjectOut
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services.docs_content import API_DOCS_MARKDOWN, LLMS_TXT, ROUTE_TABLE

MARK = "phase128"
_ROOT = Path(__file__).resolve().parent.parent


def _norm(path: str) -> tuple[str, ...]:
    """A route's path as a shape -- `{note_id}` and `{id}` compare equal, and
    so does a REAL id substituted in during the walkthrough below
    (`/api/v1/notes/1`) -- only literal segments and segment COUNT matter.
    This is what lets the router's own param names (`{note_id}`), the docs'
    generic ones (`{id}`), and an actual call's real id all be checked
    against each other without needing to agree on spelling."""
    out = []
    for seg in path.strip("/").split("/"):
        is_placeholder = (seg.startswith("{") and seg.endswith("}")) or seg.isdigit()
        out.append("*" if is_placeholder else seg)
    return tuple(out)


def _flatten_api_v1_routes(app) -> set[tuple[str, str]]:
    """(METHOD, path) for every real `/api/v1` route, however deep FastAPI's
    own router nesting goes -- include_router wraps a mounted router in an
    object that itself is only visible via `.original_router.routes` this
    FastAPI version, not a flat list on `app.routes`, so this walks either
    shape rather than assuming one."""
    found: set[tuple[str, str]] = set()

    def walk(routes) -> None:
        for r in routes:
            path = getattr(r, "path", None)
            if path and path.startswith("/api/v1"):
                for m in sorted((getattr(r, "methods", None) or set()) - {"HEAD", "OPTIONS"}):
                    found.add((m, path))
            nested = getattr(r, "original_router", None)
            if nested is not None:
                walk(nested.routes)
            sub = getattr(r, "routes", None)
            if sub:
                walk(sub)

    walk(app.routes)
    return found


# --------------------------------------------------------- router <-> docs


def test_every_real_route_is_in_route_table():
    """The inverse of the next test -- a route added to agent.py with no row
    added to ROUTE_TABLE would otherwise ship completely undocumented."""
    from app.main import app

    real = {(m, _norm(p)) for m, p in _flatten_api_v1_routes(app)}
    documented = {(r.method, _norm(r.path)) for r in ROUTE_TABLE}
    missing = real - documented
    assert not missing, f"routes with no ROUTE_TABLE entry: {sorted(missing)}"


def test_every_route_table_entry_is_a_real_route():
    """The inverse bug: a route retired from agent.py but never removed from
    ROUTE_TABLE would otherwise send an agent at a 404 the docs swear works."""
    from app.main import app

    real = {(m, _norm(p)) for m, p in _flatten_api_v1_routes(app)}
    documented = {(r.method, _norm(r.path)) for r in ROUTE_TABLE}
    stale = documented - real
    assert not stale, f"ROUTE_TABLE entries with no real route: {sorted(stale)}"


def test_every_route_is_named_in_api_docs_markdown_and_llms_txt():
    """Both documents render ROUTE_TABLE's own endpoint reference (see
    docs_content.py) -- this locks that generation in rather than trusting
    it never gets hand-edited back out from under the table."""
    for r in ROUTE_TABLE:
        needle = f"`{r.path}`"
        assert needle in API_DOCS_MARKDOWN, f"{r.method} {r.path} missing from API_DOCS_MARKDOWN"
        assert r.path in LLMS_TXT, f"{r.method} {r.path} missing from LLMS_TXT"


def test_readme_and_feed_agent_example_only_reference_real_routes():
    """These two files are read cold by a person or a run deciding whether to
    trust an example -- a leftover reference to a retired path would send them
    at a 404. Literal ids in an example (`/posts/42`, `/items/1/move`) are
    real path segments, not placeholders, so they normalize to `*` exactly
    like a `{param}` does before comparison.

    Skipped where the files aren't there to read: the Docker test image
    (see the Dockerfile's `test` stage) copies in only `app/` and `tests/`,
    not README.md or cowork/ -- same reasoning test_phase51_public.py's own
    git-ls-files guard skips under, and for the same reason: honest as a
    SKIP so the run's summary says it didn't happen, rather than a silent
    pass or a failure this environment could never fix."""
    import re

    if not (_ROOT / "README.md").is_file() or not (
        _ROOT / "cowork" / "tasks" / "feed-agent.example.md"
    ).is_file():
        pytest.skip("README.md / cowork/ not present in this environment (e.g. the Docker test image)")

    from app.main import app

    real_shapes = {_norm(p) for _, p in _flatten_api_v1_routes(app)}

    pattern = re.compile(r"/api/v1/[A-Za-z0-9_\-{}./]+")
    for doc_path in ("README.md", "cowork/tasks/feed-agent.example.md"):
        text = (_ROOT / doc_path).read_text(encoding="utf-8")
        for match in pattern.findall(text):
            path = match.rstrip(".,)`'\"").split("?")[0]
            assert _norm(path) in real_shapes, f"{doc_path} references {match!r}, no such route"


# ------------------------------------------------------------------- setup


@pytest.fixture()
def admin_key(session):
    """Full rw on every resource -- the key most of this module's happy-path
    calls use. Minting it flips both enforcement toggles on for the rest of
    the suite (see api_keys.py::create_key); that is intentional here, not
    cleaned up at teardown -- api_key rows for OTHER modules already do their
    own toggle bookkeeping, and slice 6F's own house rules ask this module to
    prove auth is actually enforced, not to leave it looking untested."""
    actor = actors_svc.get_or_create(session, f"{MARK}-admin", display_name="Contract Bot")
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{MARK}-admin-key", actor=actor,
        scopes={"notes": "rw", "bookmarks": "rw", "posts": "rw", "projects": "rw", "lists": "rw"},
    )
    session.commit()
    yield plaintext


def _auth(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _cleanup(client, session):
    # `client` (session-scoped) is what actually runs migrations + seed via
    # the app's lifespan -- a test in THIS module that never asks for it
    # directly (the router/docs cross-checks below don't touch the API at
    # all) would otherwise hit a database with no tables yet the first time
    # the suite runs this file in isolation.
    yield
    session.execute(delete(Link))
    session.execute(delete(Post).where(Post.body.like(f"%{MARK}%")))
    session.execute(delete(Bookmark).where(Bookmark.name.like(f"{MARK}%")))
    session.execute(delete(Project).where(Project.name.like(f"{MARK}%")))
    session.execute(delete(ListBoard).where(ListBoard.name.like(f"{MARK}%")))
    session.execute(delete(Note).where(Note.body.like(f"%{MARK}%")))
    session.execute(delete(ApiKey).where(ApiKey.name.like(f"{MARK}%")))
    # Same bookkeeping test_phase108/111 do: this module minted keys, which
    # flips both enforcement toggles on as a side effect (create_key's own
    # is_first_key check) -- leaving them on would 401 every unauthenticated
    # `/api/v1` call any OTHER test module makes afterwards, in either run
    # order.
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    # The walkthrough's own PATCH /api/v1/settings/notify flips notify_enabled
    # on to prove the route works -- leaving it on would change what OTHER
    # modules' own notify.notify() calls decide ("suppressed" vs "failed")
    # depending on run order, same class of leak as the toggles above.
    from app.models import KVSetting

    row = session.get(KVSetting, "notify_enabled")
    if row is not None:
        row.value = False
    session.commit()


# --------------------------------------------------------- the walkthrough


def test_the_full_api_surface_works_end_to_end(client, admin_key, session):
    """One long, sequential, table-adjacent walkthrough: every route in
    ROUTE_TABLE gets exercised at least once with a realistic call and a
    2xx assertion (shape-checked with the matching *Out model where one
    exists), tracked in `touched` so the final assertion catches any route
    this walkthrough forgot -- the whole point being that "documented" and
    "works" are checked by the same pass, not two that can disagree.
    """
    h = _auth(admin_key)
    touched: set[tuple[str, tuple[str, ...]]] = set()

    def hit(method, path, **kw):
        r = client.request(method, path, **kw)
        touched.add((method, _norm(path.split("?")[0])))
        return r

    # ---- system (open, no key needed)
    assert hit("GET", "/api/v1/version").status_code == 200
    assert hit("GET", "/api/v1/health").status_code == 200
    r = hit("GET", "/api/v1/manifest")
    assert r.status_code == 200
    manifest = r.json()
    assert manifest["docs"]["llms"] == "/llms.txt"
    assert "notes" in manifest["auth"]["scopes"]

    # ---- settings
    assert hit("GET", "/api/v1/weather/current", headers=h).status_code == 200
    assert hit("GET", "/api/v1/settings/notify", headers=h).status_code == 200
    r = hit("PATCH", "/api/v1/settings/notify", headers=h, json={"enabled": True})
    assert r.status_code == 200
    assert hit("GET", "/api/v1/settings/location", headers=h).status_code == 200
    r = hit("PATCH", "/api/v1/settings/location", headers=h, json={"label": f"{MARK} town"})
    assert r.status_code == 200
    r = hit("GET", "/api/v1/settings/geocode", headers=h, params={"zip": "10001"})
    assert r.status_code in (200, 404)  # network-dependent; either is a working endpoint

    # ---- actors
    r = hit("POST", "/api/v1/actors", headers=h, json={"handle": f"{MARK}bot", "display_name": "Bot"})
    assert r.status_code in (200, 201)
    actor = ActorOut.model_validate(r.json())
    r = hit("GET", "/api/v1/actors", headers=h)
    assert r.status_code == 200
    r = hit(f"GET", f"/api/v1/actors/{actor.handle}", headers=h)
    assert r.status_code == 200
    touched.add(("GET", _norm("/api/v1/actors/{handle}")))

    # ---- notes
    r = hit("POST", "/api/v1/notes", headers=h, json={"body": f"{MARK} note #{MARK}tag"})
    assert r.status_code == 201
    note = NoteOut.model_validate(r.json())
    assert f"{MARK}tag" in note.tags
    r = hit("GET", "/api/v1/notes", headers=h, params={"tag": f"{MARK}tag"})
    assert r.status_code == 200 and any(n["id"] == note.id for n in r.json())
    assert hit("GET", "/api/v1/notes", headers=h, params={"since": "2020-01-01"}).status_code == 200
    assert hit("GET", "/api/v1/notes/tags", headers=h).status_code == 200
    assert hit("GET", "/api/v1/notes/mentions", headers=h).status_code == 200
    r = hit(f"GET", f"/api/v1/notes/{note.id}", headers=h)
    assert r.status_code == 200
    r = hit(f"PATCH", f"/api/v1/notes/{note.id}", headers=h, json={"title": f"{MARK} title"})
    assert r.status_code == 200 and r.json()["title"] == f"{MARK} title"
    r = hit(f"POST", f"/api/v1/notes/{note.id}/append", headers=h, json={"markdown": "- [ ] a task"})
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/notes/{note.id}/tasks/0", headers=h, json={"done": True})
    assert r.status_code == 200
    r = hit("POST", "/api/v1/notes", headers=h, json={"body": f"{MARK} disposable note"})
    disposable_note_id = r.json()["id"]
    r = hit(f"DELETE", f"/api/v1/notes/{disposable_note_id}", headers=h)
    assert r.status_code == 204

    # ---- posts
    r = hit("POST", "/api/v1/posts", headers=h, json={"body": f"{MARK} post one"})
    assert r.status_code == 201
    post = PostOut.model_validate(r.json())
    assert post.created_at.tzinfo is not None, "created_at must carry a UTC offset"
    r = hit("GET", "/api/v1/posts", headers=h, params={"q": MARK})
    assert r.status_code == 200
    assert hit("GET", "/api/v1/posts/tags", headers=h).status_code == 200
    r = hit(f"GET", f"/api/v1/posts/{post.id}", headers=h)
    assert r.status_code == 200
    r = hit(f"GET", f"/api/v1/posts/{post.id}/thread", headers=h)
    assert r.status_code == 200
    r = hit(f"PATCH", f"/api/v1/posts/{post.id}", headers=h, json={"title": "t"})
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/posts/{post.id}/reactions", headers=h, json={"value": 1})
    assert r.status_code == 201
    r = hit(f"DELETE", f"/api/v1/posts/{post.id}/reactions", headers=h)
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/posts/{post.id}/pin", headers=h, json={"pinned": True})
    assert r.status_code == 200

    # ---- inbox (reply to generate one, from a second actor)
    r = hit("POST", "/api/v1/actors", headers=h, json={"handle": f"{MARK}bot2"})
    assert r.status_code in (200, 201)
    r = hit("POST", "/api/v1/posts", headers=h, json={"body": f"@{MARK}bot reply", "parent_id": post.id})
    assert r.status_code == 201
    r = hit("GET", "/api/v1/inbox", headers=h, params={"since": "2020-01-01"})
    assert r.status_code == 200
    r = hit("POST", "/api/v1/inbox/seen", headers=h, json={})
    assert r.status_code == 200

    # ---- bookmarks
    r = hit("POST", "/api/v1/bookmarks", headers=h,
            json={"category": f"{MARK}cat", "name": f"{MARK}mark", "url": "https://example.com"})
    assert r.status_code == 201
    bookmark_id = r.json()["id"]
    assert hit("GET", "/api/v1/bookmarks", headers=h).status_code == 200
    assert hit("GET", "/api/v1/bookmarks/categories", headers=h).status_code == 200
    r = hit(f"PATCH", f"/api/v1/bookmarks/{bookmark_id}", headers=h, json={"starred": True})
    assert r.status_code == 200
    r = hit(f"DELETE", f"/api/v1/bookmarks/{bookmark_id}", headers=h)
    assert r.status_code == 204
    r = hit("POST", "/api/v1/bookmarks/import", headers=h,
            json=[{"category": f"{MARK}cat", "name": f"{MARK}imported", "url": "https://example.org"}])
    assert r.status_code == 201 and r.json()["imported"] == 1

    # ---- projects, buckets, items, dependencies
    r = hit("POST", "/api/v1/projects", headers=h, json={"name": f"{MARK} project"})
    assert r.status_code == 201
    project = ProjectOut.model_validate(r.json())
    assert hit("GET", "/api/v1/projects", headers=h).status_code == 200
    r = hit(f"GET", f"/api/v1/projects/{project.id}", headers=h)
    assert r.status_code == 200
    r = hit(f"PATCH", f"/api/v1/projects/{project.id}", headers=h, json={"description": "d"})
    assert r.status_code == 200
    r = hit(f"GET", f"/api/v1/projects/{project.id}/board", headers=h)
    assert r.status_code == 200
    r = hit(f"GET", f"/api/v1/projects/{project.id}/gantt", headers=h)
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/projects/{project.id}/buckets", headers=h, json={"name": "Review"})
    assert r.status_code == 201
    bucket_id = r.json()["id"]
    r = hit(f"POST", f"/api/v1/projects/{project.id}/items", headers=h, json={"title": f"{MARK} item 1"})
    assert r.status_code == 201
    item1 = r.json()
    r = hit(f"POST", f"/api/v1/projects/{project.id}/items", headers=h, json={"title": f"{MARK} item 2"})
    assert r.status_code == 201
    item2 = r.json()
    r = hit(f"GET", f"/api/v1/projects/{project.id}/items", headers=h, params={"since": "2020-01-01"})
    assert r.status_code == 200
    r = hit(f"GET", f"/api/v1/items/{item1['id']}", headers=h)
    assert r.status_code == 200
    r = hit(f"PATCH", f"/api/v1/items/{item1['id']}", headers=h, json={"priority": "high"})
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/items/{item1['id']}/move", headers=h, json={"bucket_id": bucket_id})
    assert r.status_code == 200
    r = hit(f"PATCH", f"/api/v1/buckets/{bucket_id}", headers=h, json={"wip_limit": 5})
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/items/{item2['id']}/dependencies", headers=h,
            json={"depends_on": item1["id"]})
    assert r.status_code == 201
    r = hit(f"DELETE", f"/api/v1/items/{item2['id']}/dependencies/{item1['id']}", headers=h)
    assert r.status_code == 200
    # Slice 9A: the floating action bar's own API twin -- both items at
    # once, back to `none` priority (item1 is already "high" from the PATCH
    # above; asserting the response counts both back to the SAME value is
    # what proves the batch actually touched both ids, not just the first).
    r = hit(f"POST", f"/api/v1/projects/{project.id}/items/bulk", headers=h,
            json={"ids": [item1["id"], item2["id"]], "action": "priority", "value": "none"})
    assert r.status_code == 200
    assert r.json() == {"updated": 2, "requested": 2}
    # DELETE /buckets/{id} needs a body naming move_to -- any OTHER bucket on
    # this project (the board always has at least the seeded Backlog).
    other_bucket = next(
        row["bucket"]["id"]
        for row in client.get(f"/api/v1/projects/{project.id}/board", headers=h).json()
        if row["bucket"]["id"] != bucket_id
    )
    r = hit("DELETE", f"/api/v1/buckets/{bucket_id}", headers=h, json={"move_to": other_bucket})
    assert r.status_code == 200
    r = hit(f"DELETE", f"/api/v1/items/{item2['id']}", headers=h)
    assert r.status_code == 204
    r = hit(f"DELETE", f"/api/v1/projects/{project.id}", headers=h)
    assert r.status_code == 200

    # ---- lists, sections, items
    r = hit("POST", "/api/v1/lists", headers=h, json={"name": f"{MARK} shopping", "kind": "shopping"})
    assert r.status_code == 201
    shop = ListBoardOut.model_validate(r.json())
    assert hit("GET", "/api/v1/lists", headers=h).status_code == 200
    r = hit(f"GET", f"/api/v1/lists/{shop.id}", headers=h)
    assert r.status_code == 200 and r.json()["kind"] == "shopping"
    r = hit(f"PATCH", f"/api/v1/lists/{shop.id}", headers=h, json={"completed_action": "strike_in_place"})
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/lists/{shop.id}/items", headers=h, json={"name": "milk"})
    assert r.status_code == 201
    shop_item = r.json()
    assert shop_item["category"] == "dairy"
    r = hit(f"GET", f"/api/v1/lists/{shop.id}/items", headers=h, params={"checked": "false"})
    assert r.status_code == 200
    r = hit(f"GET", f"/api/v1/list-items/{shop_item['id']}", headers=h)
    assert r.status_code == 200
    r = hit(f"PATCH", f"/api/v1/list-items/{shop_item['id']}", headers=h, json={"checked": True})
    assert r.status_code == 200
    r = hit(f"DELETE", f"/api/v1/list-items/{shop_item['id']}", headers=h)
    assert r.status_code == 204
    r = hit("GET", "/api/v1/lists/vocab", headers=h, params={"kind": "shopping", "q": "mi"})
    assert r.status_code == 200 and "milk" in r.json()

    r = hit("POST", "/api/v1/lists", headers=h, json={"name": f"{MARK} todo", "kind": "todo"})
    assert r.status_code == 201
    todo = r.json()
    r = hit(f"POST", f"/api/v1/lists/{todo['id']}/sections", headers=h, json={"name": "Errands"})
    assert r.status_code == 201
    section = r.json()
    assert hit(f"GET", f"/api/v1/lists/{todo['id']}/sections", headers=h).status_code == 200
    r = hit(f"PATCH", f"/api/v1/list-sections/{section['id']}", headers=h, json={"name": "Chores"})
    assert r.status_code == 200
    r = hit(f"POST", f"/api/v1/lists/{todo['id']}/items", headers=h,
            json={"name": "call plumber", "section_id": section["id"]})
    assert r.status_code == 201
    todo_item = r.json()
    r = hit(f"POST", f"/api/v1/list-items/{todo_item['id']}/move", headers=h, json={"position": 5000})
    assert r.status_code == 200
    r = hit(f"DELETE", f"/api/v1/list-sections/{section['id']}", headers=h)
    assert r.status_code == 204
    r = hit(f"DELETE", f"/api/v1/lists/{todo['id']}", headers=h)
    assert r.status_code == 204
    r = hit(f"DELETE", f"/api/v1/lists/{shop.id}", headers=h)
    assert r.status_code == 204

    # ---- links
    r = hit("POST", "/api/v1/links", headers=h,
            json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "post", "id": post.id}})
    assert r.status_code == 201
    r = hit(f"GET", f"/api/v1/note/{note.id}/links", headers=h)
    assert r.status_code == 200
    touched.add(("GET", _norm("/api/v1/{kind}/{link_id}/links")))
    r = hit("DELETE", "/api/v1/links", headers=h,
            json={"src": {"kind": "note", "id": note.id}, "dst": {"kind": "post", "id": post.id}})
    assert r.status_code == 204

    # ---- coverage: every documented route got exercised above
    expected = {(r.method, _norm(r.path)) for r in ROUTE_TABLE}
    missing = expected - touched
    assert not missing, f"walkthrough never exercised: {sorted(missing)}"


# ------------------------------------------------------------- negative paths


def test_write_without_a_key_is_401_with_a_code(client, admin_key):
    """admin_key's own creation flipped write enforcement on for the whole
    session (see the fixture) -- a plain POST with no header must now fail,
    not silently succeed the way it would have on a fresh install."""
    r = client.post("/api/v1/notes", json={"body": "no key"})
    assert r.status_code == 401
    assert r.json() == {"detail": "api key required", "code": "api_key_required"}


def test_wrong_scope_is_403_with_a_code(client, session):
    actor = actors_svc.get_or_create(session, f"{MARK}-readonly", display_name="Reader")
    _, plaintext = api_keys_svc.create_key(
        session, name=f"{MARK}-readonly-key", actor=actor, scopes={"bookmarks": "r"},
    )
    session.commit()
    r = client.post("/api/v1/posts", json={"body": "x"}, headers=_auth(plaintext))
    assert r.status_code == 403
    assert r.json() == {"detail": "key lacks posts:w", "code": "scope_missing"}


def test_missing_note_is_404_with_a_code(client, admin_key):
    r = client.get("/api/v1/notes/999999999", headers=_auth(admin_key))
    assert r.status_code == 404
    assert r.json() == {"detail": "note not found", "code": "not_found"}


def test_appending_to_an_archived_note_is_409_with_a_code(client, admin_key):
    h = _auth(admin_key)
    note = client.post("/api/v1/notes", headers=h, json={"body": f"{MARK} archive me"}).json()
    client.patch(f"/api/v1/notes/{note['id']}", headers=h, json={"archived": True})
    r = client.post(f"/api/v1/notes/{note['id']}/append", headers=h, json={"markdown": "more"})
    assert r.status_code == 409
    assert r.json() == {"detail": "note is archived", "code": "conflict"}


def test_a_dependency_cycle_is_409_with_a_code(client, admin_key):
    h = _auth(admin_key)
    project = client.post("/api/v1/projects", headers=h, json={"name": f"{MARK} cycle"}).json()
    a = client.post(f"/api/v1/projects/{project['id']}/items", headers=h, json={"title": "A"}).json()
    b = client.post(f"/api/v1/projects/{project['id']}/items", headers=h, json={"title": "B"}).json()
    r = client.post(f"/api/v1/items/{b['id']}/dependencies", headers=h, json={"depends_on": a["id"]})
    assert r.status_code == 201
    r = client.post(f"/api/v1/items/{a['id']}/dependencies", headers=h, json={"depends_on": b["id"]})
    assert r.status_code == 409
    assert r.json()["code"] == "conflict"


def test_a_bookmark_with_both_url_and_info_is_422_with_a_code(client, admin_key):
    h = _auth(admin_key)
    r = client.post("/api/v1/bookmarks", headers=h,
                     json={"category": f"{MARK}c", "name": f"{MARK}n", "url": "https://x.com", "info": "y"})
    assert r.status_code == 422
    assert r.json()["code"] == "validation"


def test_an_append_over_the_size_cap_is_413_with_a_code(client, admin_key):
    h = _auth(admin_key)
    note = client.post("/api/v1/notes", headers=h, json={"body": f"{MARK} big"}).json()
    r = client.post(f"/api/v1/notes/{note['id']}/append", headers=h,
                     json={"markdown": "x" * (64 * 1024 + 1)})
    assert r.status_code == 413
    assert r.json()["code"] == "validation"


def test_openapi_schema_still_builds(client):
    """The other half of "AI-friendly": if this ever throws, /docs and
    /openapi.json are both down for every consumer, not just this test."""
    from app.main import app

    schema = app.openapi()
    json.dumps(schema)  # must be plain-JSON-serializable
    assert schema["info"]["version"] != "0.1.0", "app version metadata never got wired up"
    tag_names = {t["name"] for t in schema.get("tags", [])}
    assert {"Notes", "Posts & feed", "Projects", "Links", "Bookmarks", "System"} <= tag_names
