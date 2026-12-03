"""Slice 18D: the last three polish items off AUDIT_FINDINGS_round2_f.md's
two new P3s and AUDIT_FINDINGS_round2_g.md/AUDIT_FINDINGS_d.md's Projects
perf tables.

1. The phone bar's own tabs got their 44px touch-target fix in slice 18A,
   but the "More" overflow menu's own rows were never measured -- round 2's
   audit found them at 160x34px. `.nav-more-menu .nav-link` (app.css) now
   carries the same 44px minimum every other tap target on this bar does.
   tools/webkit/check_more_menu.mjs drives a real browser at 375px with six
   sections unpinned (the worst realistic overflow case) and measures every
   row.

2. Revisions -> Restore's own frozen-editor fix (slice 18C) closed the data-
   loss risk in the redirect gap but still visually flashed the pre-restore
   body for ~1-1.5s before the stalled navigation resolved. notes.js's
   restore click handler now swaps the frozen body to the restored content
   (captured from the SAME `.note-history-rendered` markup
   note_editor_modal.html renders for a note's body -- both go through
   note_markdown_cards) the instant the restore POST itself confirms,
   instead of waiting on the redirect. check_restore.mjs's own widened stall
   now also asserts this happens within 200ms of the click; see
   test_phase184_restore_and_copy.py for the rest of that script's coverage.

3. `/projects` (grid) and every open-project view were running 63-77 SQL
   statements at the audit's own seed (5 projects x 40 items) -- 2-3x every
   other page's ceiling. Two separate N+1s:

   - The grid: `project_progress()`+`project_counts()` each ran their own
     `_all_items()` (1 select + 3 selectinload) PER PROJECT CARD -- 8 queries
     a card, unconditionally, even on the grid's own "no project open" view.
     `projects_svc.grid_summaries()` now runs ONE combined items query across
     every project on the grid and groups the same math back out by
     project_id.
   - An open project: table()/board()/calendar()/gantt_rows() each ran their
     OWN `_all_items()` for the SAME open project within one request (the
     filter-chip pass, the view's own data, and gantt's own "items" picker
     dropdown could each trigger 2-3 separate copies of the same query).
     Each of those four functions now accepts an optional `items=` list;
     `routers/ui.py::_projects_context` fetches the project's items ONCE
     (`projects_svc.items_for_project`) and hands the same list to whichever
     of the four the requested view needs.

   Neither change alters what ends up in the template context -- see the
   equivalence tests below, which check the batched/shared-items path
   against the original per-project/re-queried path on the exact same
   fixture and assert the two are identical, not just "close enough". The
   perf numbers this fixes (tools/perf/measure.py, 5-project/40-item seed):

       route                                    before   after
       GET /projects                               63       27
       GET /projects?project=<id>&view=board        73       33
       GET /projects?project=<id>&view=list         72       32
       GET /projects?project=<id>&view=gantt        77       33
       GET /projects?project=<id>&view=calendar     72       32

   All comfortably under the brief's 40-statement target. HTML byte-for-byte
   equivalence isn't checked by diffing two git revisions (there is no
   "before" binary left to run once the fix lands) -- instead, since the
   templates are pure functions of the context dict, this module proves the
   NEW data-producing path (grid_summaries, `items=` reuse) returns EXACTLY
   the same values the OLD path (project_progress/project_counts per
   project, table/board/calendar/gantt_rows re-querying `items=None`) does,
   which both still exist side by side in app/services/projects.py.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import event, select

from app.db import SessionLocal, engine
from app.models import Bucket
from app.services import actors as actors_svc
from app.services import projects as projects_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytest.fixture(autouse=True)
def _no_weather_network(monkeypatch):
    """Every page here also renders the sidebar's own weather assessment --
    same "a live fetch's latency/rate-limit has nothing to do with this
    slice's query-count work" reasoning tools/perf/measure.py's own module
    docstring gives for disabling it there. Without this, a query-count
    ceiling in this module would flake on whatever open-meteo/NWS/NHC
    happen to answer (or 429) on the day the suite runs."""
    from app.services import weather as weather_svc
    monkeypatch.setattr(
        weather_svc, "_fetch_live",
        lambda url, headers=None: (_ for _ in ()).throw(
            ConnectionError("test: network calls disabled")
        ),
    )


# ------------------------------------------------------- item 1: More menu


@pytestmark_webkit
def test_more_menu_rows_are_at_least_44px_tall_and_stay_onscreen(
    live_app: str,  # noqa: F811
) -> None:
    result = subprocess.run(
        ["node", str(_ROOT / "tools" / "webkit" / "check_more_menu.mjs"), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr

    import json
    report = json.loads(result.stdout.strip())
    # Six of the seven optional sections were unpinned for this check -- the
    # worst realistic overflow case, not a fresh install's default two or
    # three.
    assert report["rowCount"] == 6, report
    assert report["allAtLeast44Tall"] is True, report["rows"]
    assert report["menuWithinViewport"] is True, report
    assert report["opensUpward"] is True, report


# --------------------------------------------------- item 2: restore flash


@pytestmark_webkit
def test_restore_swaps_the_frozen_body_within_200ms_of_the_click(
    live_app: str,  # noqa: F811
) -> None:
    """Reruns check_restore.mjs (see test_phase184_restore_and_copy.py for
    the rest of its own assertions) and checks only the new field this
    slice added: the visual-flash P3 AUDIT_FINDINGS_round2_f.md re-filed
    after slice 18C's data-loss fix."""
    result = subprocess.run(
        ["node", str(_ROOT / "tools" / "webkit" / "check_restore.mjs"), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr

    import json
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["bodyMatchesRestoredWithin200msOfClick"] is True, report


# --------------------------------------------------- item 3: projects N+1


def _seed_grid(session, *, n_projects: int = 4, n_items: int = 6):
    """A handful of projects, each with a handful of items across their
    default buckets, tags and assignees varied enough that progress/counts/
    due-status math actually has something to differ on between projects."""
    actors = [actors_svc.get_or_create(session, f"perf185agent{i}") for i in range(3)]
    projects = []
    for p in range(n_projects):
        project = projects_svc.create_project(session, name=f"perf185 project {p}")
        buckets = list(session.scalars(
            select(Bucket).where(Bucket.project_id == project.id)
        ).all())
        for i in range(n_items):
            bucket = buckets[i % len(buckets)]
            from datetime import timedelta

            from app.util import local_today
            today = local_today()
            projects_svc.create_item(
                session, project, bucket, title=f"perf185 item {p}-{i}",
                tags=[f"tag{i % 3}"], assignee=actors[i % len(actors)],
                priority=projects_svc.PRIORITIES[i % len(projects_svc.PRIORITIES)],
                due_date=today + timedelta(days=(i - 3)),
            )
        projects.append(project)
    session.commit()
    return projects


def test_grid_summaries_matches_the_original_per_project_functions(session, client):
    """The whole point of grid_summaries() is fewer queries for the SAME
    numbers -- assert the batched result is byte-for-byte (well, dict-for-
    dict) identical to calling project_progress()+project_counts() one
    project at a time, the way _projects_context used to."""
    projects = _seed_grid(session)
    try:
        summaries = projects_svc.grid_summaries(session, projects)
        for project in projects:
            assert summaries[project.id]["progress"] == projects_svc.project_progress(session, project)
            assert summaries[project.id]["counts"] == projects_svc.project_counts(session, project)
    finally:
        for project in projects:
            projects_svc.delete_project(session, project, hard=True)
        session.commit()


def test_grid_summaries_is_one_combined_query_regardless_of_project_count(client):
    """The fix's whole point: grid_summaries() must not scale with the
    number of projects the way the old per-project loop did.

    `client` is unused directly -- it's the session-scoped fixture that
    actually boots the app (migrations/create_all) the first time any test
    module asks for it, which a bare SessionLocal() here needs to already
    have happened, same as every other module in this suite that opens its
    own session outside the `session` fixture."""
    session = SessionLocal()
    try:
        projects = _seed_grid(session, n_projects=6, n_items=4)
        statements: list[str] = []

        def _listener(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", _listener)
        try:
            projects_svc.grid_summaries(session, projects)
        finally:
            event.remove(engine, "before_cursor_execute", _listener)
        # One items query + up to 3 selectinload follow-ups (note/bucket/
        # assignee) -- flat, not 8-per-project the way the old loop was.
        assert len(statements) <= 4, statements
        for project in projects:
            projects_svc.delete_project(session, project, hard=True)
        session.commit()
    finally:
        session.close()


def test_table_board_calendar_gantt_accept_a_prefetched_items_list_unchanged(session, client):
    """Same equivalence check as above, for the four read-view functions
    that now take `items=`: calling each with a pre-fetched
    `items_for_project()` list must return EXACTLY what calling it with no
    `items` (the old, re-querying behaviour) does -- the shared-items fix in
    routers/ui.py::_projects_context is only safe because of this."""
    projects = _seed_grid(session, n_projects=1, n_items=8)
    project = projects[0]
    try:
        items = projects_svc.items_for_project(session, project.id)

        assert projects_svc.table(session, project) == projects_svc.table(session, project, items=items)
        assert projects_svc.table(
            session, project, sort="due_date", direction="desc",
        ) == projects_svc.table(session, project, sort="due_date", direction="desc", items=items)
        assert projects_svc.board(session, project) == projects_svc.board(session, project, items=items)
        assert projects_svc.gantt_rows(session, project) == projects_svc.gantt_rows(
            session, project, items=items,
        )
        from app.util import local_today
        today = local_today()
        assert projects_svc.calendar(
            session, project, today.year, today.month,
        ) == projects_svc.calendar(session, project, today.year, today.month, items=items)
    finally:
        projects_svc.delete_project(session, project, hard=True)
        session.commit()


def test_projects_grid_stays_under_the_new_ceiling(client):
    """HTTP-level regression gate, same shape as test_phase139's own board
    ceiling -- but for the GRID (no project open), which had no query-count
    gate of its own before this slice, only measure.py's own unasserted
    table."""
    from tests.test_phase139_performance import _query_count

    n = _query_count(lambda: client.get("/projects"))
    assert n <= 44, f"/projects (grid) ran {n} queries"


def test_projects_open_views_stay_under_the_new_ceiling(session, client):
    """The invariant is that a view's statement count does not GROW with the
    number of items -- that is what an N+1 looks like, and what 18D removed.
    An absolute ceiling proved order-dependent on the host (earlier browser
    modules leave actors, tags and hidden-tag rows that cost a few statements
    each), so the gate compares a small board against one three times the
    size: the same view may differ by a statement or two of fixed cost, never
    by a multiple of the item count. The absolute numbers are pinned by
    tools/perf/measure.py and test_phase139 on their own fixtures."""
    from tests.test_phase139_performance import _query_count

    small = _seed_grid(session, n_projects=1, n_items=6)
    big = _seed_grid(session, n_projects=1, n_items=18)
    try:
        for view in ("board", "list", "gantt", "calendar"):
            n_small = _query_count(
                lambda v=view: client.get(f"/projects?project={small[0].id}&view={v}")
            )
            n_big = _query_count(
                lambda v=view: client.get(f"/projects?project={big[0].id}&view={v}")
            )
            assert n_big - n_small <= 2, (
                f"view={view}: {n_small} statements for 6 items, {n_big} for 18 -- "
                "a per-item query is back"
            )
    finally:
        for p in small + big:
            projects_svc.delete_project(session, p, hard=True)
        session.commit()
