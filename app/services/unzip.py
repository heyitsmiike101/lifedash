"""Extracting a zip from the NAS back onto the NAS.

A zip is a file somebody else built, and every limit here exists because the
alternative is that a 40KB download fills the NAS, or that an entry named
"../../../etc/cron.d/x" is written where its name says rather than where the
user clicked.

The archive is copied to a local temp file first rather than read over SMB.
`zipfile` needs seek() to read the central directory, and seeking a network
file object is a round trip per offset -- but more importantly, a local copy is
what makes it possible to validate the ENTIRE archive before writing a single
byte back. Half-extracted is worse than not extracted, because it looks like it
worked.

Extraction runs inside the request. This app has no background job runner and
inventing one for this is a much larger change than the feature is worth, so
the limits are chosen to keep a legitimate archive comfortably inside one
request and to refuse anything that isn't.
"""

from __future__ import annotations

import logging
import os
import stat as stat_mod
import tempfile
import time
import zipfile

from app.config import settings
from app.services import nas

log = logging.getLogger("lifedash.unzip")

MAX_ARCHIVE_BYTES = 512 * 1024 * 1024          # the .zip itself
MAX_ENTRIES = 2_000
MAX_TOTAL_UNCOMPRESSED = 2 * 1024 * 1024 * 1024
MAX_ENTRY_UNCOMPRESSED = 1 * 1024 * 1024 * 1024
# Real text/CSV/log archives hit 20-40:1 routinely and SQL dumps reach 100:1.
# Zip bombs are 1000:1 and up.
MAX_RATIO = 200
# Ratios are meaningless on small files -- a 300-byte file compressing to 1
# byte is 300:1 and completely innocent -- so the check only applies above this.
RATIO_FLOOR = 64 * 1024
TIME_BUDGET_S = 120
CHUNK = 262144

_S_IFLNK = 0o120000
_S_IFREG = 0o100000
_S_IFDIR = 0o040000
_S_IFMT = 0o170000


class UnzipRefused(nas.NasError):
    """The archive is not something we will extract. The message is shown."""


def temp_dir() -> str:
    """Where a NAS-sized file gets copied to local disk for the duration of
    one request -- next to the database rather than the OS temp dir, so it
    survives on the same volume the rest of this app's persistent state does
    and an ops script that backs up "everything beside the db" catches it
    too. Shared with ui.py's zip-download route, which is the same shape of
    problem the other direction: a batch of NAS files built into an archive
    on disk instead of in memory.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(settings.db_path)), "tmp")
    os.makedirs(path, exist_ok=True)
    return path


def plan_extract(zf: zipfile.ZipFile, dest_rel: str) -> list[tuple[zipfile.ZipInfo, str]]:
    """Validate the whole archive and return (entry, destination) pairs.

    Nothing is written until this returns. An archive that fails on its 900th
    entry must not leave 899 files scattered across the NAS.
    """
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise UnzipRefused(f"that archive has more than {MAX_ENTRIES} entries")

    total = 0
    plan: list[tuple[zipfile.ZipInfo, str]] = []
    seen: set[str] = set()

    for info in infos:
        # Encrypted entries: zipfile can't read them without a password we
        # don't have, and it fails with a confusing RuntimeError halfway in.
        if info.flag_bits & 0x1:
            raise UnzipRefused("that archive is password-protected")

        mode = (info.external_attr >> 16) & 0xFFFF
        fmt = mode & _S_IFMT
        # A symlink entry's "contents" are its target path. A naive extractor
        # writes a real file; a clever one writes a link that can point
        # anywhere, including out of the share. Neither is wanted here.
        if fmt == _S_IFLNK:
            raise UnzipRefused(f"that archive contains a symbolic link ({info.filename})")
        if fmt not in (0, _S_IFREG, _S_IFDIR):
            raise UnzipRefused(f"that archive contains a special file ({info.filename})")

        # Zip-slip. The entry name is attacker-controlled text and gets exactly
        # the same treatment as a path from a query param -- there is no
        # separate, weaker ruleset for "names inside a zip".
        try:
            inside = nas.normalize_rel(info.filename)
        except nas.NasPathError as exc:
            raise UnzipRefused(f"unsafe name in that archive ({info.filename}): {exc}") from exc
        if not inside:
            continue  # a bare "./" entry

        target = f"{dest_rel}/{inside}" if dest_rel else inside

        if info.is_dir():
            plan.append((info, target))
            continue

        size = info.file_size
        if size > MAX_ENTRY_UNCOMPRESSED:
            raise UnzipRefused(
                f"'{inside}' expands to more than {MAX_ENTRY_UNCOMPRESSED // (1024**3)}GB"
            )
        total += size
        if total > MAX_TOTAL_UNCOMPRESSED:
            raise UnzipRefused(
                f"that archive expands to more than {MAX_TOTAL_UNCOMPRESSED // (1024**3)}GB"
            )
        if size > RATIO_FLOOR and info.compress_size > 0:
            ratio = size / info.compress_size
            if ratio > MAX_RATIO:
                raise UnzipRefused(
                    f"'{inside}' compresses {ratio:.0f}:1, which is far outside "
                    "what a real file does"
                )

        # SMB is case-insensitive, so the collision check is too. Two entries
        # for one path is a classic overwrite trick and also just broken.
        lowered = target.lower()
        if lowered in seen:
            raise UnzipRefused(f"that archive contains '{inside}' twice")
        seen.add(lowered)
        plan.append((info, target))

    return plan


def extract(rel: str) -> str:
    """Extract a NAS zip into a new sibling folder named after it.

    Into a folder, not the current directory, because a flat archive of 400
    loose files would otherwise detonate into the folder being browsed. Returns
    the destination path.
    """
    rel = nas.normalize_rel(rel)
    entry = nas.stat(rel)
    if entry.is_dir:
        raise UnzipRefused("that's a folder, not an archive")
    if entry.size is not None and entry.size > MAX_ARCHIVE_BYTES:
        raise UnzipRefused(
            f"that archive is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)}MB -- "
            "unzip it on the NAS itself"
        )

    name = entry.name
    base = name[:-4] if name.lower().endswith(".zip") else name
    dest_rel = nas.join_rel(nas.parent_of(rel), base)
    if nas.exists(dest_rel):
        raise UnzipRefused(f"'{base}' already exists here -- rename or remove it first")

    deadline = time.monotonic() + TIME_BUDGET_S
    created: list[str] = []
    tmp_path = None

    try:
        with tempfile.NamedTemporaryFile(dir=temp_dir(), suffix=".zip", delete=False) as tmp:
            tmp_path = tmp.name
            copied = 0
            for chunk in nas.iter_read(rel, CHUNK):
                copied += len(chunk)
                if copied > MAX_ARCHIVE_BYTES:
                    raise UnzipRefused("that archive is bigger than it said it was")
                tmp.write(chunk)

        with zipfile.ZipFile(tmp_path) as zf:
            plan = plan_extract(zf, dest_rel)
            if not plan:
                raise UnzipRefused("that archive is empty")

            nas.ensure_dir(dest_rel)
            created.append(dest_rel)
            running = 0

            for info, target in plan:
                if time.monotonic() > deadline:
                    raise UnzipRefused("extracting that took too long and was stopped")
                if info.is_dir():
                    nas.ensure_dir(target)
                    created.append(target)
                    continue

                parent = nas.parent_of(target)
                if parent and parent != dest_rel:
                    nas.ensure_dir(parent)

                written = 0
                with zf.open(info, "r") as src:
                    handle = nas.open_write(target, overwrite=False)
                    created.append(target)
                    try:
                        while True:
                            chunk = src.read(CHUNK)
                            if not chunk:
                                break
                            written += len(chunk)
                            # The declared sizes checked in plan_extract are a
                            # cheap pre-filter on a header the archive controls.
                            # THIS is the check that holds: actual bytes out.
                            if (written > MAX_ENTRY_UNCOMPRESSED
                                    or running + written > MAX_TOTAL_UNCOMPRESSED):
                                raise UnzipRefused(
                                    "that archive is larger than it declared"
                                )
                            handle.write(chunk)
                    finally:
                        try:
                            handle.close()
                        except Exception:  # noqa: BLE001
                            pass
                running += written

    except Exception:
        # Best effort, deepest first, so a folder is empty before it's removed.
        for path in reversed(created):
            try:
                nas.delete(path)
            except Exception:  # noqa: BLE001
                log.warning("couldn't clean up %s after a failed extract", path)
        raise
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return dest_rel
