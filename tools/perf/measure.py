"""Perf snapshot: SQL statement counts, wall time, and response weight.

Dev-only, stdlib plus the app's own runtime deps (SQLAlchemy's own
`before_cursor_execute` event and the TestClient this repo already depends on
for its test suite -- no new dependency for a script nobody ships).

Boots the app on a SCRATCH database (a throwaway temp file, never the real
`./data/lifedash.db`), seeds a realistic volume of content straight through
the service layer (the same functions the API and UI routes call -- no HTTP
round trip needed just to make rows exist), then for every page/route this
slice cares about: counts the SQL statements the request issued, times it
(median of 5 runs, one warm request first so a cold-cache first hit never
skews the median), and measures the response body both raw and gzipped.

Run it from the repo root:

    python tools/perf/measure.py

Prints one markdown table. Paste it into a report; nothing here is asserted
-- tests/test_phase139_performance.py is where the same counts become gates.
"""

from __future__ import annotations

import gzip
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

# Must precede any `app.*` import -- the engine is built at import time from
# `settings.db_path` (see app/db.py), so the env var has to land first, the
# same constraint tests/conftest.py documents for the same reason.
_TMPDIR = tempfile.mkdtemp(prefix="lifedash-perf-")
os.environ["LIFEDASH_DB_PATH"] = str(Path(_TMPDIR) / "perf.db")
os.environ.setdefault("LIFEDASH_FAKE_NAS", "0")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, select  # noqa: E402

from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Bucket, ListBoard, Post, Project  # noqa: E402
from app.services import actors as actors_svc  # noqa: E402
from app.services import bookmarks as bookmarks_svc  # noqa: E402
from app.services import lists as lists_svc  # noqa: E402
from app.services import notes as notes_svc  # noqa: E402
from app.services import posts as posts_svc  # noqa: E402
from app.services import projects as projects_svc  # noqa: E402
from app.services import weather as weather_svc  # noqa: E402

# This box may or may not have a route to the open-meteo/NWS APIs, and either
# way a live fetch's latency (or a rate limit's) has nothing to do with this
# slice's own query-count work -- every HTML page pulls the sidebar's weather
# assessment, so an unmocked fetch would swamp every page's wall-time number
# in network noise having nothing to do with app code. Same "the NAS is
# allowed to be asleep" contract overview() already extends to a sleeping
# machine (see that route's own docstring) -- here it's a network that isn't
# there at all, and the app is expected to degrade the same way.
weather_svc._fetch_live = lambda url, headers: (_ for _ in ()).throw(  # noqa: SLF001
    ConnectionError("perf harness: network calls disabled")
)

# --------------------------------------------------------------- statement counter

_statements: list[str] = []


@event.listens_for(engine, "before_cursor_execute")
def _count_statement(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
    _statements.append(statement)


def _reset() -> None:
    _statements.clear()


def _count() -> int:
    return len(_statements)


# --------------------------------------------------------------------------- seed


def seed(session) -> dict[str, int]:
    """Realistic volume, straight through the service layer -- see module
    docstring for why this skips the API/HTTP layer entirely for seeding."""
    actors = [
        actors_svc.get_or_create(session, f"agent{i}", display_name=f"Agent {i}")
        for i in range(6)
    ]
    owner = actors_svc.owner(session)

    notes = []
    for i in range(200):
        note = notes_svc.create_note(
            session, body=f"Note body {i} with some #tag{i % 15} content.",
            title=f"Note {i}", tags=[f"tag{i % 15}"], source="perf-seed",
        )
        notes.append(note)

    roots = []
    for i in range(50):
        author = actors[i % len(actors)]
        post, _ = posts_svc.create_post(
            session, body=f"Post {i} talking about #{notes[i % len(notes)].id} and stuff.",
            title=f"Post {i}", tags=[f"tag{i % 10}"], source=author.handle, author=author,
        )
        roots.append(post)

    for i in range(300):
        parent = roots[i % len(roots)]
        author = actors[(i + 1) % len(actors)]
        posts_svc.create_post(
            session, body=f"Reply {i} to post {parent.id}.", source=author.handle,
            author=author, parent=parent,
        )

    for i in range(200):
        post = roots[i % len(roots)]
        actor = actors[i % len(actors)]
        posts_svc.react(session, post, actor, 1 if i % 3 else -1)

    for i in range(100):
        post = roots[i % len(roots)]
        who = actors[(i + 2) % len(actors)]
        posts_svc.create_post(
            session, body=f"Mentioning @{who.handle} in post {post.id}.",
            source="perf-seed", parent=post,
        )

    projects = []
    for p in range(5):
        project = projects_svc.create_project(session, name=f"Project {p}")
        buckets = list(session.scalars(
            select(Bucket).where(Bucket.project_id == project.id)
        ).all())
        items = []
        for i in range(40):
            bucket = buckets[i % len(buckets)]
            item = projects_svc.create_item(
                session, project, bucket, title=f"Item {p}-{i}",
                body=f"Body {i} #tag{i % 5}", tags=[f"tag{i % 5}"],
                assignee=actors[i % len(actors)],
                priority=projects_svc.PRIORITIES[i % len(projects_svc.PRIORITIES)],
            )
            items.append(item)
        for i in range(0, len(items) - 1, 4):
            try:
                projects_svc.add_dependency(session, items[i], items[i + 1])
            except ValueError:
                pass
        projects.append(project)

    for i in range(40):
        bookmarks_svc.create(
            session, category=f"Category {i % 5}", name=f"Bookmark {i}",
            url=f"https://example.com/{i}", starred=(i % 5 == 0),
        )

    # A shopping board and a todo board -- audit finding d-P2, the newest
    # section (slice 17E/17F) had no perf-harness rows at all, so its query
    # count/response weight had no baseline. Realistic-ish volume: a dozen
    # shopping items across several inferred categories, a todo board with a
    # couple of sections and one level of nesting.
    shopping = lists_svc.create_board(session, name="Perf Groceries", kind="shopping")
    for i, item_name in enumerate([
        "milk", "eggs", "ice cream", "chicken breast", "beer", "bread",
        "rice", "paper towels", "apples", "mystery snack food",
        "cheese", "frozen peas",
    ]):
        lists_svc.add_item(session, shopping, name=item_name)

    todo = lists_svc.create_board(session, name="Perf Projects", kind="todo")
    kitchen = lists_svc.create_section(session, todo, name="Kitchen")
    yard = lists_svc.create_section(session, todo, name="Yard")
    for i in range(6):
        section = kitchen if i % 2 == 0 else yard
        parent = lists_svc.add_item(session, todo, name=f"Todo {i}", section_id=section.id)
        if i % 3 == 0:
            lists_svc.add_item(session, todo, name=f"Sub-todo {i}", parent_id=parent.id)

    session.commit()
    return {
        "notes": len(notes), "posts": len(roots), "actors": len(actors),
        "projects": len(projects),
    }


# ------------------------------------------------------------------------ measure

# One row per page/route this slice cares about (BRIEF_10B section 1). GET
# only -- this measures reads, not the write paths those reads follow.
ROUTES: list[tuple[str, str]] = [
    ("/", "GET /"),
    ("/posts", "GET /posts"),
    ("/posts?sort=hot", "GET /posts?sort=hot"),
    ("/projects", "GET /projects"),
    ("/notes", "GET /notes"),
    ("/bookmarks", "GET /bookmarks"),
    ("/lists", "GET /lists"),
    ("/settings", "GET /settings"),
    ("/ui/posts/pulse", "GET /ui/posts/pulse"),
    ("/ui/notes/pulse", "GET /ui/notes/pulse"),
    ("/ui/search?q=a&kind=all&format=json", "GET /ui/search?q=a&kind=all&format=json"),
    ("/api/v1/posts?limit=50", "GET /api/v1/posts?limit=50"),
]


def _measure(client: TestClient, path: str) -> dict[str, object]:
    client.get(path)  # warm: first hit can pay for a cold page cache, connection setup, etc.

    times: list[float] = []
    n_stmts = 0
    body = b""
    for i in range(5):
        _reset()
        start = time.perf_counter()
        resp = client.get(path)
        elapsed = time.perf_counter() - start
        times.append(elapsed)
        if i == 0:
            n_stmts = _count()
            body = resp.content
    gz = gzip.compress(body, compresslevel=6)
    return {
        "queries": n_stmts,
        "ms": round(statistics.median(times) * 1000, 1),
        "bytes": len(body),
        "gz_bytes": len(gz),
    }


def _measure_with_root(client: TestClient, session) -> None:
    """The two routes that need an id from the seeded data -- named
    separately from ROUTES above because they can't be built as a bare
    string until the seed has run."""
    root = session.scalars(select(Post).where(Post.root_id.is_(None))).first()
    project = session.scalars(select(Project)).first()
    shopping_board = session.scalars(
        select(ListBoard).where(ListBoard.kind == "shopping")
    ).first()
    if root is not None:
        ROUTES.append((f"/posts?post={root.id}", f"GET /posts?post=<root>"))
    if shopping_board is not None:
        ROUTES.append((f"/lists?board={shopping_board.id}", "GET /lists?board=<id>"))
    if project is not None:
        ROUTES.append((f"/projects?project={project.id}", f"GET /projects?project=<id>&view=board"))
        for view in ("list", "gantt", "calendar"):
            ROUTES.append(
                (f"/projects?project={project.id}&view={view}", f"GET /projects?project=<id>&view={view}")
            )
        ROUTES.append(
            (f"/ui/projects/{project.id}/pulse", f"GET /ui/projects/<id>/pulse")
        )
        ROUTES.append(
            (f"/api/v1/projects/{project.id}/board", f"GET /api/v1/projects/<id>/board")
        )


def main() -> None:
    with TestClient(app) as client:
        session = SessionLocal()
        try:
            counts = seed(session)
        finally:
            session.close()
        print(f"seeded: {counts}\n")

        session = SessionLocal()
        try:
            _measure_with_root(client, session)
        finally:
            session.close()

        rows = []
        for path, label in ROUTES:
            try:
                stats = _measure(client, path)
            except Exception as exc:  # noqa: BLE001 -- a broken route shouldn't kill the whole report
                rows.append((label, "ERROR", "-", "-", str(exc)[:60]))
                continue
            rows.append((
                label, stats["queries"], f'{stats["ms"]}ms',
                f'{stats["bytes"]:,}', f'{stats["gz_bytes"]:,}',
            ))

        print("| Route | Queries | Median time | Bytes (raw) | Bytes (gzip) |")
        print("|---|---|---|---|---|")
        for row in rows:
            print("| " + " | ".join(str(c) for c in row) + " |")


if __name__ == "__main__":
    main()
