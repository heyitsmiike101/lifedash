"""Optimistic concurrency for the machine API's note edits.

The UI's autosave sends `base_updated_at` and gets a 409 if the note moved on
(`app/routers/ui.py::_note_moved_on`). `PATCH /api/v1/notes/{id}` and the MCP
`lifedash_notes_update` tool offer the same, OPTIONALLY: a caller that sends
no `base_updated_at` is trusted exactly as before. Both surfaces call
`stale_stamp` so a REST edit and an MCP edit are judged identically.
"""

from __future__ import annotations

from datetime import datetime

from app.models import Note
from app.util import ensure_utc

# Representation drift only (a client that truncates microseconds to
# milliseconds); same ten milliseconds the UI save tolerates. Compared as aware
# datetimes, so "...+00:00", "...Z" and "...+02:00" spellings of one instant
# all agree.
TOLERANCE_SECONDS = 0.01


def stale_stamp(note: Note, base_updated_at: datetime | None) -> str | None:
    """The note's current `updated_at` (ISO, UTC offset) when it differs from
    the caller's `base_updated_at`, else None. A naive `base_updated_at` is
    read as UTC, as every stored timestamp is."""
    if base_updated_at is None:
        return None
    current = ensure_utc(note.updated_at)
    if abs((current - ensure_utc(base_updated_at)).total_seconds()) > TOLERANCE_SECONDS:
        return current.isoformat()
    return None
