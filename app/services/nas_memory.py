"""A NAS made of a dict.

This exists for exactly one reason: nothing about the Files page can be driven
by a real browser without a NAS behind it, and the real backend speaks SMB2/3
over a socket -- there is no way to fake that from outside the process. Every
other page in this app (notes, posts, bookmarks) can be exercised end-to-end
against the real API; Files never could, which is how a broken checkbox and a
broken drag both shipped in the same release with the whole test suite green.

`MemoryBackend` is the seam services/nas.py already has for pytest (see its own
`set_backend`/`add_test_backend`) -- this module does not add a new one, it
lifts the implementation out of tests/fake_nas.py so the APP can wire it too,
under `install_fake_nas` below. tests/fake_nas.py re-exports from here rather
than the other way around, so the one implementation is owned by app code and
tests borrow it, not the reverse.

**`install_fake_nas` is reachable exactly one way: `app.main`'s lifespan,
gated behind `LIFEDASH_FAKE_NAS=1` in the environment, logged loudly when it
fires.** Nothing imports this module at process start otherwise -- the import
itself is lazy, inside that same `if` -- so a production boot with the env var
unset never touches this file at all. That is deliberate: the fastest way for
a fake NAS to end up live in front of the owner's real share is a module-level
import that runs whether or not anyone asked for it.
"""

from __future__ import annotations

import io
import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.services.nas import NasEntry

log = logging.getLogger("lifedash.nas_memory")

DIR = object()


class _WriteHandle(io.BytesIO):
    def __init__(self, backend: "MemoryBackend", rel: str) -> None:
        super().__init__()
        self._backend = backend
        self._rel = rel

    def close(self) -> None:
        if not self.closed:
            self._backend.put(self._rel, self.getvalue())
            self._backend.writes.setdefault(self._rel, 0)
            self._backend.writes[self._rel] += 1
        super().close()


class MemoryBackend:
    def __init__(self, tree: dict | None = None, *, read_only: bool = False) -> None:
        # A read-only share refuses every write the way a real one does: with
        # the errno an SMB ACCESS_DENIED carries. The tree is still built, so
        # a read-only fake has contents to browse.
        self.read_only = False
        self.files: dict[str, object] = {}
        # SMB is case-INSENSITIVE for lookup but case-PRESERVING for storage,
        # so the key is folded and the display name is kept beside it. A fake
        # that lowercased both would hide a real bug and invent a fake one.
        self.names: dict[str, str] = {}
        # Everything defaults to one fixed instant (below) unless a test cares
        # about ordering by modified time -- sort-by-mtime and the Recent walk
        # both need entries that actually differ, which put()'s `modified=`
        # kwarg exists to set.
        self.modified: dict[str, datetime] = {}
        self.calls: list[tuple[str, str]] = []
        self.writes: dict[str, int] = {}
        self.fail_with: Exception | None = None
        for path, value in (tree or {}).items():
            self.put(path, value)
        self.read_only = read_only

    # SMB is case-insensitive, so the fake is too -- a check that compares
    # paths case-sensitively must not pass here and fail on the real thing.
    @staticmethod
    def _key(rel: str) -> str:
        return rel.lower()

    _WRITES = frozenset({"open_write", "makedirs", "rename", "remove"})

    def _guard(self, rel: str, op: str) -> None:
        self.calls.append((op, rel))
        if self.fail_with is not None:
            raise self.fail_with
        if self.read_only and op in self._WRITES:
            # PermissionError carries errno EACCES, which is one of the things
            # nas._translate reads. The SMB path arrives as an NTSTATUS
            # instead; both have to land on the same answer.
            raise PermissionError(13, "Permission denied", rel)
        if "\\" in rel or "\x00" in rel:
            raise AssertionError(f"unsafe path reached the backend: {rel!r}")
        for part in rel.split("/"):
            if part in ("..", "."):
                raise AssertionError(f"unsafe path reached the backend: {rel!r}")

    # ------------------------------------------------------------- read side

    def scandir(self, rel: str) -> list[NasEntry]:
        self._guard(rel, "scandir")
        prefix = f"{self._key(rel)}/" if rel else ""
        if rel and self.files.get(self._key(rel)) is not DIR:
            raise FileNotFoundError(f"no such directory: {rel}")

        seen: dict[str, NasEntry] = {}
        for key, value in self.files.items():
            if not key.startswith(prefix) or key == self._key(rel):
                continue
            remainder = key[len(prefix):]
            if not remainder:
                continue
            folded = remainder.split("/", 1)[0]
            nested = "/" in remainder
            child_rel = f"{rel}/{folded}" if rel else folded
            # names maps a folded path to the ORIGINAL full path; the display
            # name is its last component.
            name = self.names.get(self._key(child_rel), folded).rsplit("/", 1)[-1]
            child_rel = f"{rel}/{name}" if rel else name
            if folded in seen:
                continue
            is_dir = nested or self.files.get(self._key(child_rel)) is DIR
            seen[folded] = NasEntry(
                name=name, rel_path=child_rel, is_dir=is_dir,
                size=None if is_dir else len(value if isinstance(value, bytes) else b""),
                modified=self.modified.get(self._key(child_rel), datetime(2026, 8, 12, 12, 0, 0)),
            )
        return list(seen.values())

    def stat(self, rel: str) -> NasEntry:
        self._guard(rel, "stat")
        value = self.files.get(self._key(rel))
        if value is None:
            raise FileNotFoundError(f"no such file: {rel}")
        is_dir = value is DIR
        return NasEntry(
            name=rel.rsplit("/", 1)[-1], rel_path=rel, is_dir=is_dir,
            size=None if is_dir else len(value),
            modified=self.modified.get(self._key(rel), datetime(2026, 8, 12, 12, 0, 0)),
        )

    def exists(self, rel: str) -> bool:
        self._guard(rel, "exists")
        return self._key(rel) in self.files

    def open_read(self, rel: str):
        self._guard(rel, "open_read")
        value = self.files.get(self._key(rel))
        if value is None or value is DIR:
            raise FileNotFoundError(f"no such file: {rel}")
        return io.BytesIO(value)

    # ------------------------------------------------------------ write side

    def open_write(self, rel: str, *, overwrite: bool):
        self._guard(rel, "open_write")
        if not overwrite and self._key(rel) in self.files:
            raise FileExistsError(f"already exists: {rel}")
        return _WriteHandle(self, rel)

    def makedirs(self, rel: str) -> None:
        self._guard(rel, "makedirs")
        walked = ""
        for part in rel.split("/"):
            walked = f"{walked}/{part}" if walked else part
            if self._key(walked) not in self.files:
                self.put(walked, DIR)

    def rename(self, rel: str, target: str) -> None:
        self._guard(rel, "rename")
        self._guard(target, "rename")
        old, new = self._key(rel), self._key(target)
        if old not in self.files:
            raise FileNotFoundError(f"no such file: {rel}")
        for key in [k for k in self.files if k == old or k.startswith(old + "/")]:
            moved = new + key[len(old):]
            self.files[moved] = self.files.pop(key)
            self.names[moved] = target + self.names.pop(key, "")[len(rel):]

    def remove(self, rel: str, *, is_dir: bool) -> None:
        self._guard(rel, "remove")
        key = self._key(rel)
        if key not in self.files:
            raise FileNotFoundError(f"no such file: {rel}")
        if is_dir and any(k.startswith(key + "/") for k in self.files):
            raise OSError(f"directory not empty: {rel}")
        del self.files[key]
        self.names.pop(key, None)

    def can_write(self, rel: str) -> bool:
        """Same shape as the real backend's: make a directory, remove it."""
        probe = f"{rel}/.lifedash-write-check" if rel else ".lifedash-write-check"
        self.makedirs(probe)
        self.remove(probe, is_dir=True)
        return True

    def close(self) -> None:
        pass

    # ------------------------------------------------------------ test helpers

    def put(self, rel: str, data, *, modified: datetime | None = None) -> None:  # noqa: ANN001
        self.files[self._key(rel)] = data
        self.names[self._key(rel)] = rel
        if modified is not None:
            self.modified[self._key(rel)] = modified

    def paths(self) -> set[str]:
        return set(self.files)


# ------------------------------------------------------------- app wiring
#
# Everything below here is what app.main's lifespan calls, and only when
# LIFEDASH_FAKE_NAS=1 is set. It is the one caller: nothing in the request
# path ever reaches for this.


def _fake_image_bytes(fmt: str, color: tuple[int, int, int]) -> bytes:
    """A real, tiny, decodable image -- not the placeholder strings the rest
    of this seed tree uses for files nothing ever actually opens.

    Slice 9D's thumbnail route (`/ui/files/thumb`) genuinely decodes and
    re-encodes whatever bytes are here, so a fixture that just says "jpeg
    bytes" would make every thumbnail in a webkit run (and in the screenshots
    that document this feature) fall back to the generic icon -- which proves
    nothing about the feature it exists to show off. Falls back to a fixed
    placeholder if Pillow is ever unavailable at import time, so a broken
    environment degrades to "no thumbnail" rather than failing to boot the
    fake NAS at all.
    """
    try:
        import io

        from PIL import Image

        out = io.BytesIO()
        Image.new("RGB", (64, 64), color).save(out, format=fmt)
        return out.getvalue()
    except Exception:  # noqa: BLE001 -- see docstring: degrade, don't crash boot
        return b"not a real image"


def _seed_tree(backend: MemoryBackend) -> None:
    """A few folders, nested a couple of levels, with spread-out modified
    times -- enough for a sort chip to visibly reorder rows and for Recent's
    walk to have more than one folder to cross."""
    base = datetime(2026, 8, 1, 12, 0, 0)
    backend.put("Reports", DIR)
    backend.put("Reports/q1.pdf", b"pdf bytes, quarter one", modified=base)
    backend.put(
        "Reports/q2.pdf", b"pdf bytes, quarter two, a fair bit longer than q1",
        modified=base + timedelta(days=5),
    )
    backend.put("Reports/Archive", DIR)
    backend.put(
        "Reports/Archive/old-notes.txt", b"old notes", modified=base - timedelta(days=30)
    )
    backend.put("Photos", DIR)
    backend.put(
        "Photos/beach.jpg", _fake_image_bytes("JPEG", (240, 200, 120)),
        modified=base + timedelta(days=10),
    )
    backend.put(
        "Photos/mountain.png", _fake_image_bytes("PNG", (90, 110, 160)),
        modified=base + timedelta(days=12),
    )
    backend.put("Inbox", DIR)
    backend.put(
        "Inbox/todo.txt", b"- [ ] pack\n- [ ] go", modified=base + timedelta(days=15)
    )
    backend.put(
        "readme.md", b"# fake nas\n\nseed data for the webkit checks",
        modified=base + timedelta(days=1),
    )


def install_fake_nas(session: Session) -> None:
    """Wire a memory-backed NAS as the Files page's one configured host.

    Goes through the exact same front door Settings does -- `files_svc.save_host`
    followed by `nas.set_backend` with the config `files_svc.load_config` hands
    back -- so a request's normal `files_svc.apply_config(session)` on every
    Files route reads back an equal `NasConfig` from the DB and no-ops (see
    `nas.configure`'s value-equality check) instead of tearing this backend
    down and trying to dial a real SMB host named "fake-nas.local".
    """
    from app.services import files as files_svc
    from app.services import nas

    backend = MemoryBackend()
    _seed_tree(backend)

    # Idempotent across restarts: the entry this wrote on the FIRST boot is a
    # real row in kv_setting, and save_host refuses a second host with the
    # same label -- which made every boot after the first fail at startup
    # with "there is already a NAS called 'Fake NAS'". Editing the existing
    # entry in place (save_host takes entry_id for exactly that) keeps one
    # row and keeps the front-door path the docstring describes.
    existing = next(
        (c.entry_id for c in files_svc.load_config(session) if c.name == "Fake NAS"), None,
    )
    entry_id = files_svc.save_host(
        session,
        entry_id=existing or "",
        name="Fake NAS", host="fake-nas.local", share="fake",
        root="", username="fake", domain="", port=445, default_path="",
        password="fake-nas-password",
    )
    cfg = next(c for c in files_svc.load_config(session) if c.entry_id == entry_id)
    nas.set_backend(backend, cfg)
    log.warning("fake NAS installed (%s entries) for LIFEDASH_FAKE_NAS=1", len(backend.files))
