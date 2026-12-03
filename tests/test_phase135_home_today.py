"""Phase 135 (trimmed): what survives of the Today card / rearrangeable cards.

The homepage no longer has a Today card or draggable/collapsible cards (it is
a last-opened feed beside weather + bookmarks, see test_phase256_home_feed.py),
so everything that tested those is gone. What stays is the Projects side of
it: `/projects?due_status=today`, still a real filter and a real deep link.
This module also stays because test_phase145_backlog_closeout.py re-runs it
in a fresh process to prove the order-independence of its shared-DB cleanup.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete

from app.models import ApiKey, InboxItem, Mention, Note, Project, Reaction, utcnow
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import device as device_svc
from app.services import notes as notes_svc
from app.services import projects as projects_svc
from app.util import local_today

# Every project/note this module creates carries this in its title/body, so
# teardown can find and remove exactly them -- one shared session-scoped
# database (see conftest.py) means anything left behind bleeds into whatever
# test file runs next, the same isolation rule test_phase130_board_filters.py
# and test_phase110_feed_ui.py's own cleanup fixtures already document.
_MARK = "9ftoday"


@pytest.fixture(scope="module", autouse=True)
def _schema_ready(client):
    """Same belt-and-braces as test_phase130_board_filters.py's own fixture
    of this name: forces the session-scoped `client` fixture (the one that
    actually runs the app's lifespan and therefore create_all) to fire
    before any `session`-only test below tries to touch a table."""
    return None


@pytest.fixture(autouse=True)
def _clean_slate(session):
    """Session-scoped `client`/`session` fixtures mean every write here
    would otherwise bleed into the next test (or the next file) -- same
    convention test_phase110_feed_ui.py's own `_clean_feed` follows, widened
    to the Projects/Notes rows this module's own helpers create.

    ALL Project rows, not just ones this module made: same blunt rule
    test_phase130_board_filters.py's own `_empty_boards` fixture already
    follows (`delete(Project)`, no name filter) -- the Today card sums due
    dates across EVERY board, so a leftover row from a file that (like
    test_phase116_projects_ui.py's own fixture, by its own admission) only
    cleans up BEFORE each of its tests, never after the last one, would
    otherwise leak a stray "overdue" into a test here that expects none.
    Notes carrying a still-pending reminder get the same treatment, cleared
    rather than deleted (a note itself might be someone else's fixture data,
    but a bare reminder is this module's own concern alone).

    The ApiKey delete + both require-key toggles reset to False are
    test_phase108_api_keys.py's own `_clean_keys` fixture, verbatim: minting
    a key (see _agent_key below) flips BOTH toggles on the instant the
    api_key table was otherwise empty, and revoking/deleting the key again
    never flips the writes toggle back off on its own (that's the whole
    point of the toggle) -- skip this and every file that runs after this
    one starts demanding a bearer key from routes that have never needed
    one before."""
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Project))
        session.execute(delete(ApiKey))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        for note in session.query(Note).filter(
            Note.remind_at.isnot(None), Note.remind_sent_at.is_(None),
        ).all():
            note.remind_at = None
        for note in session.query(Note).filter(Note.body.like(f"%{_MARK}%")).all():
            session.delete(note)
        session.commit()
    _reset()
    yield
    _reset()


def _today():
    """The app's own notion of today, not the test runner's clock or UTC's:
    due_soon()/overdue()/_due_status() in services/projects.py (and the Today
    card in ui.py) all draw "today" from app.util.local_today(), which
    resolves in the display timezone (settings.tz, default America/New_York)
    -- not utcnow().date(). Between roughly 20:00 and 24:00 Eastern, UTC has
    already rolled over to tomorrow while local_today() has not, so seeding
    "due today" with utcnow().date() at that hour produced an item the app
    itself considers due TOMORROW, and the assertions below saw "Tomorrow"
    where they expected "1 due today". Matching the app's own clock here is
    what keeps this module's evening runs honest instead of order/time
    dependent."""
    return local_today()


def _agent_key(session, handle):
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title())
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{handle}-key", actor=actor, scopes={"posts": "rw"},
    )
    # Committed here (unlike test_phase110_feed_ui.py's own _agent_key,
    # which leaves this to the caller): the very next thing every caller
    # below does is a client.post() against a DIFFERENT connection, and an
    # uncommitted actor/key row on THIS one is a write lock WAL only lets
    # one connection hold at a time -- left open, that write blocks the
    # app's own insert until PRAGMA busy_timeout gives up and it 500s.
    session.commit()
    return actor, plaintext


def _mkproject(session, name="Today"):
    project = projects_svc.create_project(session, name=f"{name} {_MARK}")
    session.commit()
    return project


def _bucket(project, name="Backlog"):
    return next(b for b in project.buckets if b.name == name)


def _seed_item(session, project, *, body="", **kwargs):
    item = projects_svc.create_item(session, project, _bucket(project), body=f"{body} {_MARK}", **kwargs)
    session.commit()
    return item


def _note_with_reminder(session, body, remind_at, title=""):
    note = notes_svc.create_note(session, body=f"{body} {_MARK}", title=title)
    notes_svc.update_note(session, note, remind_at=remind_at)
    session.commit()
    return note


def _cookie_value(client, name="lifedash_view"):
    from http.cookies import SimpleCookie

    for cookie in client.cookies.jar:
        if cookie.name == name:
            jar = SimpleCookie()
            jar.load(f"{name}={cookie.value}")
            return jar[name].value
    return None


def _prime_device_name(client):
    """Several cookie-writing routes in ui.py skip the write when this
    device has no name yet (see ui_set_gantt_mode's own comment on why) --
    a plain GET mints one via _render's own random-name branch."""
    client.get("/")


# -------------------------------------------------------- due_status=today


def test_due_status_today_filters_the_board(session):
    project = _mkproject(session)
    today_item = _seed_item(session, project, title="A", due_date=_today())
    _seed_item(session, project, title="B", due_date=_today() + timedelta(days=2))

    rows = projects_svc.table(session, project, filters={"due": "today"})
    assert {r["id"] for r in rows} == {today_item.id}


def test_due_status_today_deep_link_renders_the_board(client, session):
    project = _mkproject(session)
    _seed_item(session, project, title="A", due_date=_today())

    r = client.get(f"/projects?project={project.id}&due_status=today")
    assert r.status_code == 200
    assert "A" in r.text
