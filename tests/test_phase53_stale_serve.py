"""Phase 53 gate: fetch_with_cache stops blocking a request on a live fetch
whenever a stale copy exists to answer with instead.

Before this change, a page load touching several expired cache keys paid for
up to eleven sequential outbound HTTP calls -- 5.5s observed, and each one
carries a 10s timeout, so a live NHC/NWS outage turned a page load into
minutes. The fix is stale-while-revalidate: an expired key with something
cached answers from that cache immediately and refreshes itself off the
request thread. Only a key with nothing cached at all (first boot) still
blocks, because there is nothing else it could serve.

These tests never touch the real network -- every fetch is a monkeypatched
`weather._fetch_live`, the one function that actually opens an HTTP
connection, and every URL used is the reserved https://example.invalid so a
test that accidentally skips the monkeypatch fails loudly instead of quietly
phoning NOAA.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from app.models import StormSnapshot, WeatherCache
from app.services import weather

FAKE_URL = "https://example.invalid/fake"


def _expire(session, key: str) -> None:
    """Backdate a cache row's fetched_at so _cache_get reports it expired,
    the same trick test_phase4_weather.py uses for the same reason: TTLs are
    minutes to days, and no test should have to actually wait one out."""
    row = session.get(WeatherCache, key)
    row.fetched_at = datetime.now(UTC) - timedelta(seconds=999_999)
    session.commit()


def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.02) -> bool:
    """Poll a background thread's effect instead of guessing a sleep long
    enough to outlast it -- capped, so a genuine bug fails the test in
    `timeout` seconds rather than hanging the suite."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


# --------------------------------------------------------- synchronous seam


def test_an_expired_cache_answers_the_old_text_and_updates_itself_for_next_time(client, session, monkeypatch):
    """REFRESH_IN_BACKGROUND=False is the test seam: the refresh runs inline,
    on the same call, before fetch_with_cache returns -- but it must still
    hand back the OLD text this call, and only the NEXT read should see the
    refreshed payload. Handing back the new text here would just be the old
    blocking behaviour with extra steps."""
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", False)
    key = "phase53_sync"
    weather._cache_set(session, key, "old text", 900)
    session.commit()
    _expire(session, key)

    calls = []

    def fake_fetch_live(url, headers):
        calls.append(url)
        return "new text"

    monkeypatch.setattr(weather, "_fetch_live", fake_fetch_live)

    text, stale, fresh = weather.fetch_with_cache(session, key, FAKE_URL, 900)
    assert text == "old text"
    assert stale is True
    assert fresh is False
    assert calls == [FAKE_URL]  # the inline refresh did run, just after the answer was decided

    # The refresh wrote through its OWN session_scope (a different connection),
    # so `session`'s identity map has to be told to re-read rather than trust
    # what it already loaded.
    session.expire_all()
    text2, expired2, _over2 = weather._cache_get(session, key)
    assert text2 == "new text"
    assert expired2 is False


def test_a_failed_background_refresh_leaves_the_stale_copy_untouched(client, session, monkeypatch):
    """A refresh failing is not the caller's problem -- it already has an
    answer. Nothing may raise, and the cache must still hold what it held
    before the failed attempt (still expired, still the old payload)."""
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", False)
    key = "phase53_fail"
    weather._cache_set(session, key, "old text", 900)
    session.commit()
    _expire(session, key)

    def boom(url, headers):
        raise httpx.ConnectError("simulated network failure")

    monkeypatch.setattr(weather, "_fetch_live", boom)

    text, stale, fresh = weather.fetch_with_cache(session, key, FAKE_URL, 900)
    assert text == "old text"
    assert stale is True
    assert fresh is False

    session.expire_all()
    text2, expired2, _over2 = weather._cache_get(session, key)
    assert text2 == "old text"
    assert expired2 is True  # nobody refreshed it, so it is exactly as expired as before


def test_a_never_cached_key_still_blocks_and_returns_the_live_fetch(client, session, monkeypatch):
    """First boot, before anything has ever been fetched: there is no stale
    copy to answer with, so this is the one case that still blocks -- and it
    does so regardless of REFRESH_IN_BACKGROUND, because there is no
    background to run it in, only an answer to produce."""
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", True)
    key = "phase53_first_boot"
    calls = []

    def fake_fetch_live(url, headers):
        calls.append(url)
        return "brand new"

    monkeypatch.setattr(weather, "_fetch_live", fake_fetch_live)

    text, stale, fresh = weather.fetch_with_cache(session, key, FAKE_URL, 900)
    assert text == "brand new"
    assert stale is False
    assert fresh is True
    assert calls == [FAKE_URL]


# ------------------------------------------------------------- real threads


def test_a_backgrounded_refresh_does_not_make_the_request_wait_for_it(client, session, monkeypatch):
    """The actual point of the change: with REFRESH_IN_BACKGROUND=True (the
    production default), fetch_with_cache must return before a slow fetch
    finishes, not after. The fake sleeps 0.5s; the call is asserted well
    under that, then the test polls (capped) for the background thread's
    commit rather than sleeping past its estimated finish time."""
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", True)
    key = "phase53_background"
    weather._cache_set(session, key, "old text", 900)
    session.commit()
    _expire(session, key)

    def slow_fetch_live(url, headers):
        time.sleep(0.5)
        return "new text"

    monkeypatch.setattr(weather, "_fetch_live", slow_fetch_live)

    start = time.monotonic()
    text, stale, fresh = weather.fetch_with_cache(session, key, FAKE_URL, 900)
    elapsed = time.monotonic() - start

    assert text == "old text"
    assert stale is True
    assert fresh is False
    assert elapsed < 0.2, f"fetch_with_cache waited on the background fetch ({elapsed:.3f}s)"

    def _refreshed() -> bool:
        session.expire_all()
        payload, expired, _over = weather._cache_get(session, key)
        return payload == "new text" and not expired

    assert _wait_until(_refreshed), "background refresh never landed in the cache"


def test_two_readers_of_the_same_expired_key_only_trigger_one_refresh(client, session, monkeypatch):
    """The in-flight dedupe set: a page renders several storms that all read
    the shared `current_storms` key, and an expired key must not spawn one
    refresh thread per reader. The fake blocks on an Event so the first
    refresh is still marked in-flight when the second read happens -- proof
    the dedupe check, not luck, is what stops the second thread."""
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", True)
    key = "phase53_dedupe"
    weather._cache_set(session, key, "old text", 900)
    session.commit()
    _expire(session, key)

    release = threading.Event()
    calls = []

    def blocking_fetch_live(url, headers):
        calls.append(url)
        release.wait(timeout=5)
        return "new text"

    monkeypatch.setattr(weather, "_fetch_live", blocking_fetch_live)

    try:
        text1, stale1, fresh1 = weather.fetch_with_cache(session, key, FAKE_URL, 900)
        text2, stale2, fresh2 = weather.fetch_with_cache(session, key, FAKE_URL, 900)

        assert (text1, stale1, fresh1) == ("old text", True, False)
        assert (text2, stale2, fresh2) == ("old text", True, False)

        # The first thread may still be spinning up; give it a moment to
        # record its call before asserting there is only one.
        assert _wait_until(lambda: len(calls) >= 1)
        assert len(calls) == 1, f"expected exactly one live fetch, got {calls}"
    finally:
        release.set()
        # Let the one thread finish and clear its own in-flight marker so it
        # can't bleed into a later test that reuses this key.
        _wait_until(lambda: key not in weather._refresh_in_flight)


# ------------------------------------------------------------ snapshot gate


def test_snapshot_changed_is_true_with_no_prior_snapshot(client, session):
    result = {
        "storm_id": "al992026", "advisory_url": "https://nhc.example/adv1",
        "intensity_kt": 65, "classification": "HU", "lat": 25.0, "lon": -80.0,
    }
    assert weather._snapshot_changed(session, result) is True


def test_snapshot_changed_is_false_for_an_identical_repeat(client, session):
    """This is the whole point of Change 2: with fetch_with_cache now almost
    always answering from cache, get_weather_assessment runs on nearly every
    page view -- so identical content, seen twice, must not double-write."""
    result = {
        "storm_id": "al992026", "advisory_url": "https://nhc.example/adv1",
        "intensity_kt": 65, "classification": "HU", "lat": 25.0, "lon": -80.0,
    }
    session.add(StormSnapshot(
        storm_id=result["storm_id"], name="Testicane",
        classification=result["classification"], intensity_kt=result["intensity_kt"],
        lat=result["lat"], lon=result["lon"], advisory_url=result["advisory_url"],
        threat_level="none",
    ))
    session.commit()

    assert weather._snapshot_changed(session, result) is False


def test_snapshot_changed_is_true_when_intensity_moved(client, session):
    result = {
        "storm_id": "al992027", "advisory_url": "https://nhc.example/adv2",
        "intensity_kt": 70, "classification": "HU", "lat": 26.0, "lon": -81.0,
    }
    session.add(StormSnapshot(
        storm_id=result["storm_id"], name="Testicane II",
        classification=result["classification"], intensity_kt=80,
        lat=result["lat"], lon=result["lon"], advisory_url=result["advisory_url"],
        threat_level="none",
    ))
    session.commit()

    # Same advisory URL, same position -- only intensity moved, and that
    # alone must be enough to count as changed.
    assert weather._snapshot_changed(session, result) is True


# -------------------------------------------------------------- compression


def test_gzip_middleware_pins_compresslevel_to_6():
    """level 9 (starlette's default) costs roughly double the CPU of level 6
    for about 2% smaller output -- not worth it on a LAN. Reads the source
    rather than introspecting the live middleware stack because Starlette
    does not expose the constructor kwargs it was added with.

    Slice 11A wrapped the direct `GZipMiddleware` registration in
    `_GZipExceptMcp` (a thin ASGI middleware that skips compression for
    `/mcp` -- Streamable HTTP's SSE responses must not be buffered) --
    `compresslevel`/`minimum_size` now arrive as `**gzip_kwargs` threaded
    through to a real `GZipMiddleware(app, **gzip_kwargs)` built INSIDE that
    wrapper's own `__init__`, rather than passed to `add_middleware` at the
    call site this test used to grep for."""
    main_py = Path(__file__).resolve().parent.parent / "app" / "main.py"
    source = main_py.read_text()
    call_line = next(
        line for line in source.splitlines() if "add_middleware(_GZipExceptMcp" in line
    )
    assert "compresslevel=6" in call_line


def test_a_routine_expiry_does_not_light_the_stale_badges(client, session, monkeypatch):
    """Five templates hang "using cached data" off this flag. It has to keep
    meaning "the source is unreachable" -- a badge that also fired during
    every routine background refresh would train everyone to ignore the one
    that matters. Ordinarily expired: not stale. A full TTL past expiry --
    a whole refresh cycle has evidently failed -- stale."""
    from datetime import timedelta

    from app.models import WeatherCache, utcnow

    monkeypatch.setattr(weather, "_fetch_live", lambda url, headers: (_ for _ in ()).throw(RuntimeError("down")))

    key = "phase53:badge"
    session.merge(WeatherCache(key=key, payload="old", ttl_s=300,
                               fetched_at=utcnow() - timedelta(seconds=400)))
    session.commit()
    _, stale, _ = weather.fetch_with_cache(session, key, "https://example.invalid", 300)
    assert stale is False, "expired by 100s of a 300s TTL: the refresh is in flight, not failing"

    session.merge(WeatherCache(key=key, payload="old", ttl_s=300,
                               fetched_at=utcnow() - timedelta(seconds=700)))
    session.commit()
    _, stale, _ = weather.fetch_with_cache(session, key, "https://example.invalid", 300)
    assert stale is True, "expired by more than a full TTL: refreshes are failing, say so"
