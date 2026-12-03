"""The housekeeping sweeps used to run only when someone happened to open
/notes or /weather -- fine for a house someone opens every day, not fine for
the week nobody clicks Notes and the archive just grows. This slice moves the
guarantee onto the reminder daemon's own thread (see
notes.py::housekeeping_tick and its hourly cadence inside _reminder_loop),
while leaving the opportunistic page-open calls in place.

The one thing worth defending here is that housekeeping_tick() itself does
the work -- not the page routes, which already had their own tests -- so this
calls it directly rather than driving it through a request, the same way
tests/conftest.py's _reminder_loop_disabled fixture steers reminder tests
towards due_reminders_tick() directly instead of the real 30s thread.
"""

from __future__ import annotations

from datetime import timedelta

from app.models import Note, utcnow
from app.services import notes as notes_svc


def test_a_housekeeping_tick_purges_an_expired_archive(session):
    """The archive's own configured grace period (retention_days) is what
    purge_expired_archives enforces; housekeeping_tick just has to be the
    thing that calls it without anyone opening /notes."""
    note = Note(
        title="long gone", body="", archived=True,
        archived_at=utcnow() - timedelta(days=notes_svc.retention_days(session) + 1),
    )
    session.add(note)
    session.commit()
    note_id = note.id

    notes_svc.housekeeping_tick(session)

    assert session.get(Note, note_id) is None


def test_a_housekeeping_tick_leaves_a_fresh_archive_alone(session):
    """The same tick must not turn into a blanket delete of everything
    archived -- only what has actually cleared the retention window."""
    note = Note(title="just archived", body="", archived=True, archived_at=utcnow())
    session.add(note)
    session.commit()
    note_id = note.id

    notes_svc.housekeeping_tick(session)

    row = session.get(Note, note_id)
    assert row is not None
    session.delete(row)
    session.commit()


def test_the_daemon_loop_gate_still_exists_for_tests_to_flip(session):
    """The daemon runs due_reminders_tick every 30s and housekeeping_tick
    every HOUSEKEEPING_TICK_SECONDS on the same thread -- both gated the same
    way behind REMINDER_LOOP_ENABLED, which conftest.py's
    _reminder_loop_disabled fixture turns off for the whole suite. This just
    pins the constant's existence and shape so a refactor that renamed or
    dropped it would fail loudly here instead of only as a slow real-thread
    flake somewhere else."""
    assert notes_svc.HOUSEKEEPING_TICK_SECONDS > notes_svc.REMINDER_TICK_SECONDS
    assert notes_svc.REMINDER_LOOP_ENABLED is False
