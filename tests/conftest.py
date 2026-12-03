"""Test harness.

The DB path must be set in the environment *before* app.db is imported, because
the engine is created at module import time from settings.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

# Must precede any `app.*` import.
_TMPDIR = tempfile.mkdtemp(prefix="lifedash-test-")
os.environ["LIFEDASH_DB_PATH"] = str(Path(_TMPDIR) / "test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402


# BRIEF_10I item 4: populated only once some test actually requests `client`
# below, and never otherwise -- a plain module-scoped dependency on `client`
# in `_api_enforcement_reset` would force the session-scoped TestClient (and
# the real DB migrate+seed that opens it) into existence for every module,
# including the webkit-only ones its own docstring explains must never touch
# it. Reading this dict instead lets that fixture ask "has anything actually
# created it yet?" without being the thing that creates it.
_client_ref: dict[str, TestClient] = {}


@pytest.fixture(scope="session")
def client():
    """TestClient runs the lifespan, so migrations + seed execute exactly as in prod."""
    with TestClient(app) as c:
        _client_ref["client"] = c
        yield c
        _client_ref.clear()


@pytest.fixture
def session():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture(scope="session")
def db_engine():
    return engine


@pytest.fixture(scope="session", autouse=True)
def _weather_refresh_inline():
    """fetch_with_cache backgrounds its refresh of an expired key by default,
    which is the point in production but is exactly the kind of thread that
    can still be running (or not yet have written the cache) when a test's
    assertions run right after it. Every test in the suite gets the old
    synchronous behaviour instead; tests/test_phase53_stale_serve.py is the
    one place that flips this back to exercise the background path itself."""
    from app.services import weather
    weather.REFRESH_IN_BACKGROUND = False


@pytest.fixture(scope="session", autouse=True)
def _reminder_loop_disabled():
    """The reminder loop (app/services/notes.py::start_reminder_loop) is a
    real ~30s-interval daemon thread once the app's lifespan starts, which
    the `client` fixture below triggers. A thread ticking due_reminders_tick
    against the test database while a test's own assertions run against
    those same rows is exactly the flake _weather_refresh_inline above exists
    to prevent for weather's own background refresh -- so it is off for the
    whole suite. This must run before `client` creates the TestClient (which
    is when the flag is actually read); pytest instantiates same-scope
    autouse fixtures before explicitly-requested ones, which is what makes
    that ordering safe without saying so out loud at every call site.
    Tests that want the tick itself call due_reminders_tick() directly."""
    from app.services import notes
    notes.REMINDER_LOOP_ENABLED = False


@pytest.fixture(autouse=True, scope="module")
def _api_enforcement_reset():
    """Every module gets the API back the way a fresh install has it.

    The suite shares one SQLite file, and app/auth.py's write enforcement asks
    "does ANY active key exist?" -- so a module that mints a key and forgets to
    delete it (or leaves the read/write toggles on) silently 401s every module
    that collects after it. That exact accident has now happened three times
    in one night (6D, 9C, and the first hardening draft), each time costing an
    agent an hour of bisecting ~200 unrelated failures. Cleaning up here, once,
    after each module, is cheaper than asking every future test file to
    remember.

    A module built entirely of the real-browser (tools/webkit) checks never
    touches the `client` fixture -- its own app runs in a separate `live_app`
    subprocess against its OWN scratch database (see e.g.
    test_phase121_webkit_projects_feed.py's `live_app` fixture) -- so if nothing
    else in this pytest invocation has requested `client` yet, THIS shared
    file's tables were never created and there's nothing to reset. That's the
    exact "fresh install" state this fixture already treats as the goal, so a
    missing table here is success, not failure -- worth swallowing rather than
    every solely-webkit module run on its own (or paired with another one
    that also never touches `client`, e.g. two `tools/webkit`-backed modules
    given directly on a pytest command line) failing at teardown for a
    reason that has nothing to do with what it actually tested.

    BRIEF_10I item 4: also clears the shared client's cookie jar. 10G found
    the full host run (as opposed to running one module at a time, which is
    how a slice usually verifies its own work) order-dependent:
    test_phase135_home_today.py's own deep-link tests set a per-device
    `board_filters` cookie (e.g. `due_status=today`) on this SAME shared
    TestClient, and it survives every module boundary afterward -- silently
    hiding items on a later module's project board whenever that module
    reuses a project id (ids are small ints in a fresh scratch DB, so reuse
    across modules is routine, not a bug). Cookies are per-device UI state,
    not API enforcement, but the fix belongs in the same place for the same
    reason: one shared client, one spot that returns it to "fresh install"
    after every module, rather than asking each new test module to remember
    a `client.cookies.clear()` of its own.
    """
    yield
    _reset_shared_state()


def _reset_shared_state() -> None:
    """The actual reset, pulled out of the fixture body so
    tests/test_phase145_backlog_closeout.py can call it directly and assert
    on what it does, rather than only proving it fires by re-running whole
    modules and hoping a failure would have shown up."""
    from sqlalchemy import delete as _delete
    from sqlalchemy.exc import OperationalError

    from app.models import ApiKey, KVSetting

    session = SessionLocal()
    try:
        session.execute(_delete(ApiKey))
        session.execute(
            _delete(KVSetting).where(
                KVSetting.key.in_(["api_require_key_for_reads", "api_require_key_for_writes"])
            )
        )
        session.commit()
    except OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        session.rollback()
    finally:
        session.close()

    _shared_client = _client_ref.get("client")
    if _shared_client is not None:
        _shared_client.cookies.clear()


@pytest.fixture(autouse=True)
def _a_deck_download_is_offline_by_default(monkeypatch):
    """The hurricane model-track feed (app/services/nhc_models.py) downloads a
    gzipped a-deck through `weather._fetch_live_bytes`. A test that runs a
    storm through the real fetch path with only `_fetch_live` or
    `fetch_with_cache` faked would otherwise reach the real NHC FTP host, so
    the bytes fetch fails closed everywhere; tests/test_phase254_spaghetti_models.py
    swaps in its own."""
    import httpx

    from app.services import weather

    def _offline(url, headers):
        raise httpx.ConnectError("a-deck downloads are offline in tests")

    monkeypatch.setattr(weather, "_fetch_live_bytes", _offline)
    # A failed non-blocking cold fetch arms a per-key retry cooldown in a
    # module-level dict; one test's failure must not silence the next test's fetch.
    weather._cold_retry_after.clear()
