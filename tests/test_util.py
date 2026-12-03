"""Regression coverage for the naive/aware datetime footgun: SQLite drops
tzinfo on every round trip, and by the time this was noticed it had already
silently broken two call sites (scoring's freshness component, weather's
cache-age check) with no test catching either until they crashed in the real
deployed app. `relative_time` was a third latent spot -- it wouldn't have
crashed, it would have just silently rendered a wrong "time ago" offset by
the server's local UTC offset, forever, with nothing to catch it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.templating import relative_time
from app.util import ensure_utc


def test_ensure_utc_leaves_aware_datetime_unchanged():
    dt = datetime(2026, 7, 21, 12, 0, tzinfo=UTC)
    assert ensure_utc(dt) is dt


def test_ensure_utc_labels_naive_datetime_as_utc():
    naive = datetime(2026, 7, 21, 12, 0)  # what SQLite hands back after a round trip
    result = ensure_utc(naive)
    assert result.tzinfo is not None
    assert result.utcoffset().total_seconds() == 0
    assert result.replace(tzinfo=None) == naive  # the wall-clock value is untouched


def test_ensure_utc_does_not_shift_the_wall_clock_value():
    """The bug this guards against isn't 'crashes' -- it's a silent WRONG
    conversion if someone 'fixes' this with astimezone() instead of replace()."""
    naive = datetime(2026, 1, 1, 0, 30)
    assert ensure_utc(naive).hour == 0
    assert ensure_utc(naive).minute == 30


def test_relative_time_on_naive_datetime_matches_aware():
    """The actual regression: relative_time(naive_dt_from_db) must agree with
    relative_time(the_same_instant_aware), not silently diverge by the
    server's local UTC offset."""
    aware = datetime.now(UTC) - timedelta(minutes=5)
    naive = aware.replace(tzinfo=None)
    assert relative_time(aware) == relative_time(naive)
    assert relative_time(naive) == "5m ago"


def test_relative_time_buckets():
    now = datetime.now(UTC)
    assert relative_time(now) == "just now"
    assert relative_time(now - timedelta(minutes=30)) == "30m ago"
    assert relative_time(now - timedelta(hours=5)) == "5h ago"
    assert relative_time(now - timedelta(days=3)) == "3d ago"
    assert relative_time(None) == "—"
