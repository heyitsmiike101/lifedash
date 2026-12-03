"""A NAS made of a dict.

Substituted behind the seam in services/nas.py, so route tests exercise the
REAL router, the real normalize_rel and the real policy -- only the wire is
fake. A traversal that slipped past validation therefore fails a route test,
not just a unit test.

It implements SMB's semantics rather than POSIX's on purpose: lookups are
case-insensitive, and anything containing a backslash, a "..", or a null byte
raises loudly instead of quietly succeeding. If a bug ever gets a path this far,
the test should explode rather than pass.

The implementation itself lives in app/services/nas_memory.py now, not here --
that is what lets app.main's lifespan wire the SAME fake behind
LIFEDASH_FAKE_NAS=1 for the real-WebKit checks under tools/webkit/, which have
no other way to drive the Files page without a real SMB share on the LAN. This
module just re-exports it, so every existing `from tests.fake_nas import DIR,
MemoryBackend` keeps working unchanged.
"""

from __future__ import annotations

from app.services.nas_memory import DIR, MemoryBackend

__all__ = ["DIR", "MemoryBackend"]
