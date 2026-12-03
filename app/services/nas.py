"""SMB/CIFS access for the Files page.

Why a dependency at all, in a project that hand-rolls its own markdown renderer
to avoid one: SMB2/3 is not a protocol to hand-roll. `smbprotocol` speaks 2.0.2
through 3.1.1, which matters because a modern NAS refuses SMB1 outright and
"works in Finder, not in Life Dash" is the worst failure this feature could
have. Mounting the share in docker-compose instead was the other option and is
wrong here: it needs CAP_SYS_ADMIN on a container that runs unprivileged, and
it wants the credentials at deploy time when they belong in Settings.

Two rules hold this module together.

**All path handling is here.** The routers never join, split or build a path;
they hand this module a relative POSIX path that came from outside and it does
the rest. There is exactly one function that turns outside input into something
SMB will act on, and it refuses anything it cannot prove is safe rather than
repairing it -- a repaired path is how traversal bugs survive review, because
the fix looks like it worked.

**Nothing here may 500.** Same contract as services/weather.py: every failure
is one of the exceptions below, and the Files page renders an error state at
HTTP 200. The sidebar in particular must never touch this module -- it renders
on every page in the app, and an unreachable NAS would take the whole dashboard
down with it.
"""

from __future__ import annotations

import errno
import heapq
import logging
import re
import threading
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, BinaryIO, Iterable, Iterator

log = logging.getLogger("lifedash.nas")


# ------------------------------------------------------------------ failures


class NasError(Exception):
    """Base for everything this module raises. Routers catch exactly this."""


class NasNotConfigured(NasError):
    """No NAS has been set up in Settings yet."""


class NasPathError(NasError):
    """The caller handed us a path we will not act on."""


class NasUnavailable(NasError):
    """The NAS could not be reached, or refused the credentials."""


class NasNotFound(NasError):
    """The path is valid but nothing is there."""


class NasDenied(NasError):
    """The share said no."""


class NasReadOnly(NasDenied):
    """The share allows reading and nothing else.

    Its own class because it is the one denial worth acting on rather than
    just reporting: the page can stop offering to write at all.
    """


# The status codes an SMB server answers with, which is the only reliable way
# to tell what it meant.
#
# smbprotocol puts the raw NTSTATUS on the exception as `.ntstatus`, and maps a
# handful of them to errno -- but ACCESS_DENIED is NOT one of them. A denied
# write arrives as errno 0 with the words:
#
#     [Error 0] [NtStatus 0xc0000022] Unknown NtStatus error returned
#     'STATUS_ACCESS_DENIED': '\\nas\\share\\file'
#
# which contains neither "access denied" nor "permission". This module used to
# match on exactly those two phrases, so every refusal fell through to "couldn't
# reach the NAS" -- and, being classed unreachable, put the whole host into the
# offline cooldown. One denied write on a read-only share took the NAS away.
#
# Confirmed against a real SMB server (impacket, one read-only share and one
# writable) rather than read off a table: tools/smb/README.md says how to run it.
_STATUS_ACCESS_DENIED = 0xC0000022
_STATUS_NETWORK_ACCESS_DENIED = 0xC00000CA     # refused at the share, not the file
_STATUS_MEDIA_WRITE_PROTECTED = 0xC00000A2     # the volume itself is read-only
_STATUS_CANNOT_DELETE = 0xC0000121
_STATUS_SHARING_VIOLATION = 0xC0000043
_STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
_STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
# Servers are not consistent about which "it isn't there" they send: a real
# one answered an open of a missing file with NO_SUCH_FILE and a rename of one
# with the same, where the docs would lead you to expect OBJECT_NAME_NOT_FOUND.
# smbprotocol maps none of these to ENOENT, so all three are named here.
_STATUS_NO_SUCH_FILE = 0xC000000F
_STATUS_NOT_FOUND = 0xC0000225
_STATUS_OBJECT_NAME_COLLISION = 0xC0000035
_STATUS_DIRECTORY_NOT_EMPTY = 0xC0000101
_STATUS_DISK_FULL = 0xC000007F

_DENIED_STATUS = frozenset({
    _STATUS_ACCESS_DENIED, _STATUS_NETWORK_ACCESS_DENIED, _STATUS_CANNOT_DELETE,
})
_WRITE_PROTECTED_STATUS = frozenset({_STATUS_MEDIA_WRITE_PROTECTED})
_MISSING_STATUS = frozenset({
    _STATUS_OBJECT_NAME_NOT_FOUND, _STATUS_OBJECT_PATH_NOT_FOUND,
    _STATUS_NO_SUCH_FILE, _STATUS_NOT_FOUND,
})


# --------------------------------------------------------------- path safety
#
# Every path this module touches comes from outside: a query param, a form
# field, a dropped file's relative path, or a name inside a zip somebody else
# built. They all go through normalize_rel, and it is defensive to the point of
# rudeness.

_MAX_PATH_LEN = 1024
_MAX_COMPONENT_LEN = 255
_MAX_DEPTH = 64

_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# Characters SMB/NTFS itself refuses, plus the control range. ':' matters most:
# on NTFS "file.txt:secret" addresses an alternate data stream, which is a way
# to write bytes that never appear in a directory listing.
_ILLEGAL_CHARS = frozenset('<>:"|?*\\/') | frozenset(chr(c) for c in range(32))

# Windows device names are still special WITH an extension -- "CON.txt" opens
# the console, not a file. Harmless to us and nonsense to every other client of
# the share, so they never get created.
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)


def check_component(part: str) -> str:
    """One path segment, validated. Returns it unchanged or raises."""
    if not part:
        raise NasPathError("empty name")
    if len(part) > _MAX_COMPONENT_LEN:
        raise NasPathError("name is too long")
    if part in (".", ".."):
        raise NasPathError("'.' and '..' are not valid names")
    if _ILLEGAL_CHARS.intersection(part):
        raise NasPathError("name contains a character SMB does not allow")
    # Windows silently strips trailing dots and spaces when it opens a path, so
    # "report.txt " and "report.txt" are the SAME file to the server while being
    # different strings to us. Every check that compares strings -- an overwrite
    # guard, a zip-entry collision check -- is defeated by that mismatch, so the
    # ambiguous spelling is simply never accepted.
    if part != part.rstrip(". "):
        raise NasPathError("name cannot end in a dot or a space")
    if part.split(".", 1)[0].upper() in _RESERVED_NAMES:
        raise NasPathError(f"'{part}' is a reserved device name")
    return part


def normalize_rel(raw: str | None) -> str:
    """Outside-supplied path -> a canonical relative POSIX path, or raise.

    The empty string is legal and means "the configured root".
    """
    text = raw or ""
    # A NUL truncates the path in any C-level consumer underneath us, so a name
    # can claim to be "safe.txt\x00.exe". Refused before anything else looks.
    if "\x00" in text:
        raise NasPathError("path contains a null byte")
    if len(text) > _MAX_PATH_LEN:
        raise NasPathError("path is too long")

    # Both separators mean the same thing here. Treating '\' as an ordinary
    # character would let "a\..\..\b" pass component validation as one segment
    # and then be re-split by the SMB server -- precisely the traversal this
    # function exists to stop.
    text = text.replace("\\", "/")

    if text.startswith("//"):
        raise NasPathError("UNC paths are not accepted")
    if _DRIVE_RE.match(text):
        raise NasPathError("drive-letter paths are not accepted")

    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue  # "a//b" and "a/./b" are just "a/b"
        if part == "..":
            # Deliberately NOT popped. Resolving it makes the result depend on
            # how many components came before, and every traversal bug in this
            # shape of code is a disagreement about that arithmetic. Nothing in
            # the UI ever needs to SEND "..": "up" is computed server-side from
            # the breadcrumb the client was given.
            raise NasPathError("'..' is not allowed in a path")
        parts.append(check_component(part))

    if len(parts) > _MAX_DEPTH:
        raise NasPathError("path is nested too deeply")
    return "/".join(parts)


def parent_of(rel: str) -> str:
    """Server-side "up"."""
    rel = normalize_rel(rel)
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def join_rel(base: str, name: str) -> str:
    """Append one validated component to a validated path."""
    base = normalize_rel(base)
    name = check_component(name)
    return f"{base}/{name}" if base else name


def breadcrumb(rel: str) -> list[dict[str, str]]:
    rel = normalize_rel(rel)
    crumbs = [{"label": "NAS", "path": ""}]
    walked = ""
    for part in (p for p in rel.split("/") if p):
        walked = f"{walked}/{part}" if walked else part
        crumbs.append({"label": part, "path": walked})
    return crumbs


# ------------------------------------------------------------------- entries


@dataclass(frozen=True)
class NasConfig:
    """One place on the network: a host, one share on it, one set of
    credentials. Several of these can be configured at once and each is
    independent -- different boxes, different logins, and one being asleep says
    nothing about the others."""

    host: str
    share: str
    root: str = ""
    username: str = ""
    password: str = ""
    domain: str = ""
    port: int = 445
    # Stable identity, assigned once when the entry is added and never reused.
    # The display name is editable and lives in URLs only as a convenience, so
    # renaming a NAS cannot orphan a pinned folder.
    entry_id: str = ""
    # What the owner calls it. Falls back to the hostname when left blank.
    name: str = ""

    @property
    def label(self) -> str:
        return self.name or self.host

    def unc_root(self) -> str:
        base = rf"\\{self.host}\{self.share}"
        root = normalize_rel(self.root)
        return f"{base}\\{root.replace('/', chr(92))}" if root else base

    def connection_key(self) -> tuple:
        """What actually identifies the SMB SESSION.

        The share is deliberately absent: smbclient registers a session per
        host, and a share is only ever a prefix on a UNC path. Two entries
        pointing at two shares on the same box with the same login therefore
        share one session, and editing a share name does not drop it.
        """
        return (self.host, self.port, self.username, self.password, self.domain)


# Files that exist for a filesystem's own benefit rather than the user's. Hidden
# by default and counted separately -- on a share that has been touched by a Mac
# and a Linux box there is a .DS_Store in literally every folder, and listing it
# next to real files is noise in every single directory.
JUNK_NAMES = frozenset({
    ".ds_store", "thumbs.db", "desktop.ini", ".apdisk", ".localized",
    "$recycle.bin", "system volume information", ".spotlight-v100",
    ".fseventsd", ".temporaryitems", ".trashes", "@eadir",
})


# The formats slice 9D's thumbnailer actually decodes. Kept here, not in
# services/files.py, because NasEntry.is_image below is the one thing every
# template and route asks instead of re-parsing a filename's extension --
# the same reasoning JUNK_NAMES above already follows for "is this hidden".
IMAGE_THUMB_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "gif", "webp"})


@dataclass(frozen=True)
class NasEntry:
    name: str
    rel_path: str
    is_dir: bool
    size: int | None = None
    modified: datetime | None = None
    is_link: bool = False

    @property
    def is_zip(self) -> bool:
        return not self.is_dir and self.name.lower().endswith(".zip")

    @property
    def is_image(self) -> bool:
        if self.is_dir or "." not in self.name:
            return False
        return self.name.rsplit(".", 1)[-1].lower() in IMAGE_THUMB_EXTENSIONS

    @property
    def is_hidden(self) -> bool:
        lowered = self.name.lower()
        return lowered.startswith(".") or lowered in JUNK_NAMES

    @property
    def sort_key(self) -> str:
        return self.name.lower()


# ------------------------------------------------------------------- backend
#
# The seam that makes this testable without a NAS. Everything above is policy;
# the backend does raw I/O and only ever sees paths that have already been
# through normalize_rel.


class _SmbBackend:
    def __init__(self, cfg: NasConfig) -> None:
        # Imported lazily, and inside the class, so this module imports cleanly
        # with no SMB library installed -- which keeps the test suite runnable
        # against an in-memory backend and keeps an import error from taking
        # down the whole app at boot.
        import smbclient

        self._smbclient = smbclient
        self._cfg = cfg
        # Every call carries the port, not just the session registration.
        # smbclient keys its connection cache on "host:port" and defaults each
        # OPERATION to 445 -- so a session registered on any other port was
        # never found again, and the whole Files page answered "connection
        # refused" for a NAS the Settings page had just tested successfully.
        self._at = {"port": cfg.port}
        smbclient.ClientConfig(username=cfg.username or None, password=cfg.password or None)
        smbclient.register_session(
            cfg.host,
            username=cfg.username or None,
            password=cfg.password or None,
            port=cfg.port,
            # The default is 60s. A NAS that is asleep or gone would otherwise
            # pin a threadpool thread for a full minute per request, and there
            # is one uvicorn worker.
            connection_timeout=6,
        )

    def _unc(self, rel: str) -> str:
        rel = normalize_rel(rel)
        # Resolved per call rather than stored: configure() updates _cfg in
        # place when a root or share is edited without the connection changing,
        # and a cached string would keep answering from the old one.
        root = self._cfg.unc_root().rstrip("\\")
        if not rel:
            return root
        path = root + "\\" + rel.replace("/", "\\")
        # Unreachable given normalize_rel. It stays because it is the assertion
        # that actually fires if someone later "simplifies" normalize_rel.
        if not path.startswith(root + "\\"):
            raise NasPathError("path escapes the configured root")
        return path

    def scandir(self, rel: str) -> list[NasEntry]:
        out: list[NasEntry] = []
        for item in self._smbclient.scandir(self._unc(rel), **self._at):
            child = f"{rel}/{item.name}" if rel else item.name
            try:
                # Our own stat, not the directory entry's. SMBDirEntry.stat()
                # opens its own connection and has no way to be told which
                # PORT -- it always goes to 445 -- so on any other port every
                # listing died one entry in, reporting "nothing is listening
                # for SMB on that host" about a host it had just listed. It is
                # a round trip either way; this one goes to the right place.
                #
                # follow_symlinks=False everywhere: a Samba share with
                # `wide links = yes` will happily resolve a link pointing at
                # /etc, and no amount of client-side path checking catches an
                # escape that happens server-side after our path was valid.
                out.append(self.stat(child))
            except OSError as exc:  # one unreadable entry must not kill the listing
                log.debug("skipping %s: %s", item.name, exc)
        return out

    def stat(self, rel: str) -> NasEntry:
        import stat as stat_mod

        st = self._smbclient.stat(self._unc(rel), follow_symlinks=False, **self._at)
        name = rel.rsplit("/", 1)[-1] if rel else ""
        is_dir = stat_mod.S_ISDIR(st.st_mode)
        return NasEntry(
            name=name, rel_path=rel, is_dir=is_dir,
            size=None if is_dir else st.st_size,
            modified=datetime.fromtimestamp(st.st_mtime),
            is_link=bool(getattr(st, "st_reparse_tag", 0)),
        )

    def open_read(self, rel: str) -> BinaryIO:
        return self._smbclient.open_file(self._unc(rel), mode="rb", **self._at)

    def open_write(self, rel: str, *, overwrite: bool) -> BinaryIO:
        return self._smbclient.open_file(
            self._unc(rel), mode="wb" if overwrite else "xb", **self._at)

    def makedirs(self, rel: str) -> None:
        self._smbclient.makedirs(self._unc(rel), exist_ok=True, **self._at)

    def rename(self, rel: str, target: str) -> None:
        self._smbclient.rename(self._unc(rel), self._unc(target), **self._at)

    def remove(self, rel: str, *, is_dir: bool) -> None:
        if is_dir:
            self._smbclient.rmdir(self._unc(rel), **self._at)
        else:
            self._smbclient.remove(self._unc(rel), **self._at)

    def can_write(self, rel: str) -> bool:
        """Ask the server whether this folder takes writes, by trying one.

        There is no way to ASK. SMB carries the answer in the tree-connect
        response's maximal_access, and smbprotocol reads that field and throws
        it away; opening the directory handle with FILE_ADD_FILE looked like
        the side-effect-free substitute and is not one -- against a real server
        it is refused on a perfectly writable share, so a page built on it
        would call every share read-only.

        So: make a directory and remove it again. It is the same operation the
        New folder button performs, which is exactly the point -- what is
        being reported is what the user is about to be allowed or refused. The
        name says where it came from in case a crash between the two steps
        ever leaves one behind.
        """
        probe = join_rel(rel, f".lifedash-write-check-{int(time.time())}")
        self.makedirs(probe)
        try:
            self.remove(probe, is_dir=True)
        except Exception as exc:  # noqa: BLE001 -- it answered the question already
            log.warning("left a write probe behind at %s: %s", probe, exc)
        return True

    def exists(self, rel: str) -> bool:
        try:
            self._smbclient.stat(self._unc(rel), follow_symlinks=False, **self._at)
            return True
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        try:
            self._smbclient.delete_session(self._cfg.host, port=self._cfg.port)
        except Exception:  # noqa: BLE001 -- best effort
            pass


# ------------------------------------------------------------------ lifecycle

_lock = threading.Lock()
# Every configured place, keyed by entry id, in the order Settings lists them.
# The first is the default -- the one a request that names no host is answered
# from. Dicts keep insertion order, which is what makes "first" meaningful.
_entries: dict[str, NasConfig] = {}
# Lazily built, one per entry. Keyed the same way, so a box that is asleep gets
# its own error and its own cooldown and says nothing about the others.
_backends: dict[str, Any] = {}
_errors: dict[str, str] = {}
_cooldowns: dict[str, float] = {}

# How long an unreachable NAS stays "known unreachable". Without it, every Files
# request pays the 6s connect timeout and a user hitting refresh queues up
# threadpool threads behind a box that isn't answering.
COOLDOWN_S = 15.0


# What each entry has told us about writing. Absent means "never asked".
# Per entry for the same reason the errors and cooldowns are: one box being
# read-only says nothing about the other three.
_writable: dict[str, bool] = {}


def _drop(entry_id: str) -> None:
    """Close and forget one entry's backend. Caller holds _lock."""
    backend = _backends.pop(entry_id, None)
    if backend is not None:
        try:
            backend.close()
        except Exception:  # noqa: BLE001
            pass
    _errors.pop(entry_id, None)
    _cooldowns.pop(entry_id, None)
    # And what it told us about writing. This runs when Settings edits a host,
    # which is exactly when a permission may have been fixed -- keeping the old
    # verdict would leave the page insisting the share is read-only.
    _writable.pop(entry_id, None)


def set_backend(backend: Any, cfg: NasConfig | None = None) -> None:
    """Tests only. Production goes through configure().

    Registers ONE entry and makes it the whole registry, which is what a test
    that only cares about path handling wants.
    """
    global _entries, _backends
    with _lock:
        _errors.clear()
        _cooldowns.clear()
        # Including what was learned about writing: entry ids are reused, and a
        # read-only verdict left behind would be answered for the next NAS.
        _writable.clear()
        if backend is None and cfg is None:
            _entries, _backends = {}, {}
            return
        cfg = cfg or NasConfig(host="test", share="test")
        if not cfg.entry_id:
            cfg = replace(cfg, entry_id="test")
        _entries = {cfg.entry_id: cfg}
        _backends = {cfg.entry_id: backend} if backend is not None else {}


def add_test_backend(backend: Any, cfg: NasConfig) -> None:
    """Tests only. Registers one more entry alongside whatever is there."""
    with _lock:
        _entries[cfg.entry_id] = cfg
        if backend is not None:
            _backends[cfg.entry_id] = backend


def configure(entries: list[NasConfig] | None) -> None:
    """Point the module at the configured NAS hosts, in order.

    Safe to call on every request: NasConfig is a frozen dataclass, so an
    unchanged list is value-equal and does nothing.

    Only a change to the CONNECTION drops a session. Editing a display name, a
    root folder, or the share keeps it -- a share is a path prefix, not a login,
    and reconnecting because someone fixed a typo in a label would be a stall
    with nothing behind it.
    """
    global _entries
    incoming = {cfg.entry_id: cfg for cfg in (entries or [])}
    with _lock:
        if incoming == _entries:
            return
        for entry_id in list(_backends):
            was, now = _entries.get(entry_id), incoming.get(entry_id)
            if now is None or was is None or was.connection_key() != now.connection_key():
                _drop(entry_id)
            else:
                # Same login, edited details: keep the session, move it over.
                _backends[entry_id]._cfg = now
        for entry_id in list(_errors) + list(_cooldowns):
            if entry_id not in incoming:
                _errors.pop(entry_id, None)
                _cooldowns.pop(entry_id, None)
        _entries = incoming


# Which host this request is browsing. A ContextVar rather than a module global
# because sync routes run in a threadpool: two requests genuinely overlap, and
# a global would let one of them be answered from the other's NAS -- a
# wrong-listing bug that would look like the NAS misbehaving.
_entry_ctx: ContextVar[str | None] = ContextVar("nas_entry", default=None)


def default_entry_id() -> str | None:
    return next(iter(_entries), None)


def active_entry_id() -> str | None:
    """The entry this request is using, or the default when it named none."""
    entry_id = _entry_ctx.get()
    if entry_id and entry_id in _entries:
        return entry_id
    return default_entry_id()


def active_config() -> NasConfig | None:
    entry_id = active_entry_id()
    return _entries.get(entry_id) if entry_id else None


def resolve(ident: str | None) -> str | None:
    """An entry id, a display name, or a share name -> the entry id, or None.

    Names and shares are accepted because they are what appears in a URL a
    person might type or keep: `?host=nas1` should mean what it looks like,
    and `?share=Shared` is what every link in this app said before there
    was more than one host to choose between.
    """
    if not ident:
        return None
    if ident in _entries:
        return ident
    for entry_id, cfg in _entries.items():
        if cfg.label == ident:
            return entry_id
    for entry_id, cfg in _entries.items():
        if cfg.share == ident:
            return entry_id
    return None


def use_host(ident: str | None) -> str | None:
    """Choose the NAS for the rest of this request.

    An unknown name is refused rather than passed through to a UNC path: it
    comes off a query string, and "browse whatever the caller typed" is how a
    path-safety story acquires a second front door.
    """
    if not ident:
        _entry_ctx.set(None)
        return None
    entry_id = resolve(ident)
    if entry_id is None:
        raise NasPathError(f"'{ident}' isn't one of the configured NAS hosts")
    _entry_ctx.set(entry_id)
    return entry_id


def hosts() -> tuple[NasConfig, ...]:
    return tuple(_entries.values())


def _require_backend():
    entry_id = active_entry_id()
    if entry_id is None:
        raise NasNotConfigured("no NAS is set up yet -- add one in Settings")
    backend = _backends.get(entry_id)
    if backend is not None:
        return backend
    if time.monotonic() < _cooldowns.get(entry_id, 0.0):
        raise NasUnavailable(_errors.get(entry_id) or "the NAS isn't answering")
    with _lock:
        backend = _backends.get(entry_id)
        if backend is not None:
            return backend
        cfg = _entries.get(entry_id)
        if cfg is None:
            raise NasNotConfigured("no NAS is set up yet -- add one in Settings")
        try:
            _backends[entry_id] = _SmbBackend(cfg)
        except Exception as exc:  # noqa: BLE001
            _errors[entry_id] = _human_error(exc)
            _cooldowns[entry_id] = time.monotonic() + COOLDOWN_S
            log.warning("NAS connect failed (%s): %s", cfg.label, exc)
            raise NasUnavailable(_errors[entry_id]) from exc
    return _backends[entry_id]


def _human_error(exc: Exception) -> str:
    """A sentence for the error pane. The original goes to the log.

    Only ever reached for failures that are genuinely about REACHING the NAS --
    _translate answers anything the server itself refused, and does it by status
    code. A refusal must never end up here: it would read as "couldn't reach the
    NAS" and, worse, be treated as unreachable.
    """
    text = str(exc).lower()
    if "logon" in text or "password" in text or "credential" in text or "access denied" in text:
        return "that login was refused -- check the username and password"
    if "timed out" in text or "timeout" in text:
        return "the NAS didn't answer in time -- is it awake and on this network?"
    if "name or service" in text or "getaddrinfo" in text or "resolve" in text:
        return "that hostname doesn't resolve -- try the NAS's IP address"
    if "refused" in text:
        return "nothing is listening for SMB on that host"
    if "no such file" in text or "not found" in text:
        return "that share doesn't exist on the NAS"
    return "couldn't reach the NAS"


def _translate(exc: Exception) -> NasError:
    """What the server said, in a sentence -- by status code first.

    Order matters: the code is asked before the words, because the words are
    the library's and change between versions while the status is the wire
    protocol's. The text matching that remains is the fallback for the
    in-memory backend used in tests and for anything that is not an SMB error
    at all.
    """
    if isinstance(exc, NasError):
        return exc

    status = getattr(exc, "ntstatus", None)
    code = getattr(exc, "errno", None) or None      # smbprotocol uses 0 for "no errno"

    if status in _WRITE_PROTECTED_STATUS or code == errno.EROFS:
        return NasReadOnly("this share is read-only -- nothing here can be changed")
    if status in _DENIED_STATUS or code in (errno.EACCES, errno.EPERM):
        return NasDenied(
            "the NAS refused that -- this login can read here but not change anything"
        )
    if status in _MISSING_STATUS or code == errno.ENOENT:
        return NasNotFound("that file or folder isn't there any more")
    if status == _STATUS_OBJECT_NAME_COLLISION or code == errno.EEXIST:
        return NasError("something with that name is already there")
    if status == _STATUS_DIRECTORY_NOT_EMPTY or code == errno.ENOTEMPTY:
        return NasError("that folder still has things in it")
    if status == _STATUS_DISK_FULL or code == errno.ENOSPC:
        return NasError("the NAS is out of space")
    if status == _STATUS_SHARING_VIOLATION:
        return NasDenied("something else on the network has that file open")

    text = str(exc).lower()
    if "no such file" in text or "not found" in text or "object_name_not_found" in text:
        return NasNotFound("that file or folder isn't there any more")
    if "read-only" in text or "read only" in text:
        return NasReadOnly("this share is read-only -- nothing here can be changed")
    if "access denied" in text or "denied" in text or "permission" in text:
        return NasDenied(
            "the NAS refused that -- this login can read here but not change anything"
        )
    if "exists" in text:
        return NasError("something with that name is already there")
    return NasUnavailable(_human_error(exc))


def _call(method: str, *args, **kwargs):
    """Every public function goes through here, so translation and the
    unreachable-cooldown live in exactly one place."""
    entry_id = active_entry_id()
    backend = _require_backend()
    try:
        return getattr(backend, method)(*args, **kwargs)
    except NasError:
        raise
    except Exception as exc:  # noqa: BLE001
        translated = _translate(exc)
        if isinstance(translated, NasUnavailable) and entry_id:
            _errors[entry_id] = str(translated)
            _cooldowns[entry_id] = time.monotonic() + COOLDOWN_S
        # A refusal is the one failure worth learning from: if the whole share
        # is read-only, the page can stop offering buttons that cannot work.
        # Only asked once per entry, and never from inside the probe itself.
        if (isinstance(translated, NasDenied) and entry_id
                and method != "can_write" and entry_id not in _writable):
            try:
                check_writable("")
            except NasError:
                pass
        raise translated from exc


# --------------------------------------------------------------------- public


def is_configured() -> bool:
    return bool(_entries)


def probe(ident: str | None = None) -> tuple[bool, str | None]:
    """(ok, error) for ONE host. Used by the Settings "Test" button.

    Tests the host it was asked about rather than whichever one happens to be
    default: a list of four is exactly where "it works" about the wrong box is
    most misleading.
    """
    token = _entry_ctx.set(_entry_ctx.get())
    try:
        if ident is not None:
            use_host(ident)
        list_dir("")
        # Reading works. Whether WRITING does is the other half of "is this
        # set up correctly", and Test is where a probe's side effect belongs.
        try:
            check_writable("")
        except NasError:
            pass
        return True, None
    except NasError as exc:
        return False, str(exc)
    finally:
        _entry_ctx.reset(token)


def read_only(ident: str | None = None) -> bool:
    """Has this entry refused a write? False until something proves otherwise.

    Deliberately not a probe: the page asks this on every render, and a probe
    writes. It answers from what the NAS has already said -- either to
    check_writable() when the user pressed Test, or to a write the user
    actually attempted.
    """
    entry_id = resolve(ident) if ident is not None else active_entry_id()
    return entry_id is not None and _writable.get(entry_id) is False


def check_writable(rel: str = "") -> bool:
    """Ask the NAS whether it takes writes here, and remember the answer.

    This one really does write -- a directory, immediately removed. There is no
    passive way to find out (see _SmbBackend.can_write), and the cost of not
    knowing is a page full of buttons that all fail. Called where a side effect
    is expected: the Test button in Settings, and once after a write has been
    refused, to tell "this whole share is read-only" apart from "not that
    particular file".
    """
    entry_id = active_entry_id()
    if not hasattr(_require_backend(), "can_write"):
        return True     # nothing said no; claiming read-only would be a guess
    try:
        _call("can_write", normalize_rel(rel))
        answer = True
    except (NasDenied, NasReadOnly):
        answer = False
    if entry_id:
        _writable[entry_id] = answer
    return answer


def list_shares(cfg: NasConfig) -> tuple[list[tuple[str, str]], str | None]:
    """(shares, error) for one host. Never raises.

    Best effort by design: plenty of hosts refuse to enumerate, and the answer
    to that is a share you type rather than a page that will not let you
    continue. The error comes back as a sentence for the same reason every
    other failure here does -- so Settings can say what happened.
    """
    from app.services import smb_enum

    try:
        found = smb_enum.list_shares(
            cfg.host, cfg.port, cfg.username, cfg.password, timeout=8,
        )
    except Exception as exc:  # noqa: BLE001 -- one sentence, whatever went wrong
        log.info("share enumeration failed for %s: %s", cfg.host, exc)
        return [], _human_error(exc)
    return [(s.name, s.comment) for s in found], None


SORT_KEYS = ("name", "mtime", "size")
SORT_DIRS = ("asc", "desc")

_SORT_KEY_FNS = {
    "name": lambda e: e.sort_key,   # already lowered -- case-insensitive by construction
    "mtime": lambda e: e.modified or datetime.min,
    "size": lambda e: e.size if e.size is not None else -1,
}


def sort_entries(
    entries: Iterable[NasEntry], *, sort: str = "name", direction: str = "asc",
) -> list[NasEntry]:
    """Order a listing the way a file manager does.

    Directories are always grouped ahead of files -- flipping the direction
    toggle changes what order the FILES come in, never whether a folder counts
    as one. The two groups are sorted independently (rather than sorting the
    whole list once with `not is_dir` folded into the key) precisely so that
    invariant survives `reverse=True`: reversing a single combined sort would
    put files ahead of folders on a "desc" click, which is not what "reverse
    the direction" means to anyone using a file manager.
    """
    key_fn = _SORT_KEY_FNS.get(sort, _SORT_KEY_FNS["name"])
    reverse = direction == "desc"
    dirs = sorted((e for e in entries if e.is_dir), key=key_fn, reverse=reverse)
    files = sorted((e for e in entries if not e.is_dir), key=key_fn, reverse=reverse)
    return dirs + files


def list_dir(rel: str, *, sort: str = "name", direction: str = "asc") -> list[NasEntry]:
    rel = normalize_rel(rel)
    entries = _call("scandir", rel)
    return sort_entries(entries, sort=sort, direction=direction)


# ---------------------------------------------------------------- recent files
#
# "Recent" is a bounded breadth-first walk, not a crawl: there is no SMB call
# that answers "what changed lately" on its own, only scandir, folder by
# folder, and a share can hold far more of those than one request should ever
# open. Breadth-first on purpose -- a depth-first walk would spend the whole
# budget exhausting the first folder it found and could miss a newer file one
# level up in a sibling the walk never reached.

RECENT_LIMIT = 20
# ~2,000 entries covers a few hundred ordinary folders -- generous for "what
# did I just touch" while staying well short of what one request should spend
# opening directory after directory on a share that turns out to be huge.
RECENT_ENTRY_BUDGET = 2000
# Each directory costs a full SMB round trip, and a slow or half-asleep NAS is
# exactly the case this budget exists for. 4s reads as thorough on a healthy
# LAN and stops the request from stalling on one that isn't.
RECENT_TIME_BUDGET_S = 4.0


def find_recent(
    rel: str, *, limit: int = RECENT_LIMIT,
    entry_budget: int = RECENT_ENTRY_BUDGET,
    time_budget_s: float = RECENT_TIME_BUDGET_S,
) -> dict[str, Any]:
    """The `limit` most recently modified FILES under rel's subtree, newest
    first, as {"entries", "truncated", "examined", "root"}.

    Bounded two ways, whichever is hit first -- entries examined and wall
    clock -- because the cost here is per ROUND TRIP, not per entry: a folder
    with a few hundred files over a slow link can blow the clock long before
    the count does, and a tree full of small directories can do the opposite.
    When a budget stops the walk short, `truncated` says so: this repo's rule
    is that a cap is admitted, never hidden behind results that merely look
    complete.

    Hidden and junk entries are left out, mirroring the plain listing's
    default (`.file-entry.is-hidden { display: none }` in app.css) -- a
    `.DS_Store` is not a "recently modified file" and this view has no
    show-hidden checkbox to reveal them anyway. A reparse point is never
    followed, same reasoning as `_SmbBackend.stat`'s `follow_symlinks=False`.
    The trash folder is skipped outright, itself and everything under it.
    """
    root = normalize_rel(rel)
    deadline = time.monotonic() + time_budget_s
    examined = 0
    truncated = False
    heap: list[tuple[float, int, NasEntry]] = []
    counter = 0
    queue: deque[str] = deque([root])
    root_scanned = False

    while queue:
        if examined >= entry_budget or time.monotonic() >= deadline:
            truncated = True
            break
        current = queue.popleft()
        try:
            children = _call("scandir", current)
        except NasError:
            # The starting folder failing is a real error -- same as any other
            # listing -- so the caller's error pane can say so. A folder found
            # DURING the walk failing (permission, or it vanished mid-walk) is
            # not: the walk just moves on to what is left in the queue.
            if not root_scanned:
                raise
            continue
        root_scanned = True

        for entry in children:
            if examined >= entry_budget or time.monotonic() >= deadline:
                truncated = True
                break
            examined += 1
            if entry.is_hidden or entry.is_link:
                continue
            if entry.rel_path == TRASH_DIR or entry.rel_path.startswith(TRASH_DIR + "/"):
                continue
            if entry.is_dir:
                queue.append(entry.rel_path)
                continue
            counter += 1   # tiebreaker so two equal mtimes never compare NasEntry objects
            mtime = entry.modified.timestamp() if entry.modified else 0.0
            heapq.heappush(heap, (mtime, counter, entry))
            if len(heap) > limit:
                heapq.heappop(heap)
        else:
            continue
        break

    ordered = [item[2] for item in sorted(heap, key=lambda item: item[0], reverse=True)]
    return {"entries": ordered, "truncated": truncated, "examined": examined, "root": root}


# ------------------------------------------------------------------ by name
#
# The command palette's "Files" group (slice 5A): same shape as find_recent
# above -- a bounded breadth-first walk, never a crawl -- but matching on NAME
# rather than sorting by mtime. Shares find_recent's budgets rather than its
# own: the palette fires on every keystroke, and a search that could run
# twice as long as the page it sits next to would be the wrong kind of
# thorough for that.


def find_by_name(
    rel: str, query: str, *, limit: int = RECENT_LIMIT,
    entry_budget: int = RECENT_ENTRY_BUDGET,
    time_budget_s: float = RECENT_TIME_BUDGET_S,
) -> dict[str, Any]:
    """Every file or folder under `rel` whose name contains `query`
    (case-insensitive), breadth-first order, up to `limit` matches -- bounded
    the same two ways as find_recent (entries examined, wall clock), for the
    same reason: the cost is per directory round trip, not per match found.

    Hidden/junk entries, symlinks and the trash folder are skipped, exactly
    as find_recent skips them -- a `.DS_Store` is not a search result the
    palette should ever be able to surface.
    """
    root = normalize_rel(rel)
    needle = (query or "").strip().lower()
    deadline = time.monotonic() + time_budget_s
    examined = 0
    truncated = False
    matches: list[NasEntry] = []
    queue: deque[str] = deque([root])
    root_scanned = False

    while queue and needle:
        if examined >= entry_budget or time.monotonic() >= deadline or len(matches) >= limit:
            truncated = truncated or bool(queue)
            break
        current = queue.popleft()
        try:
            children = _call("scandir", current)
        except NasError:
            if not root_scanned:
                raise
            continue
        root_scanned = True

        for entry in children:
            if examined >= entry_budget or time.monotonic() >= deadline:
                truncated = True
                break
            examined += 1
            if entry.is_hidden or entry.is_link:
                continue
            if entry.rel_path == TRASH_DIR or entry.rel_path.startswith(TRASH_DIR + "/"):
                continue
            if needle in entry.name.lower():
                matches.append(entry)
                # Hitting the cap is truncation too, same as running out of
                # budget: there may be a match still sitting in the queue
                # that this walk never got to look at, and the caller's own
                # "…more" link (search_results.html's Files group) has to
                # say so rather than imply these are the only ones.
                if len(matches) >= limit:
                    truncated = True
                    break
            if entry.is_dir:
                queue.append(entry.rel_path)
        else:
            continue
        break

    return {"entries": matches, "truncated": truncated, "examined": examined, "root": root}


def stat(rel: str) -> NasEntry:
    return _call("stat", normalize_rel(rel))


def exists(rel: str) -> bool:
    try:
        return bool(_call("exists", normalize_rel(rel)))
    except NasError:
        return False


def open_read(rel: str) -> BinaryIO:
    return _call("open_read", normalize_rel(rel))


def iter_read(rel: str, chunk: int = 262144) -> Iterator[bytes]:
    handle = open_read(rel)
    try:
        while True:
            data = handle.read(chunk)
            if not data:
                return
            yield data
    finally:
        try:
            handle.close()
        except Exception:  # noqa: BLE001
            pass


def open_write(rel: str, *, overwrite: bool = False) -> BinaryIO:
    return _call("open_write", normalize_rel(rel), overwrite=overwrite)


def write_stream(rel: str, chunks: Iterable[bytes], *, overwrite: bool = False) -> int:
    handle = open_write(rel, overwrite=overwrite)
    written = 0
    try:
        for chunk in chunks:
            handle.write(chunk)
            written += len(chunk)
    finally:
        try:
            handle.close()
        except Exception:  # noqa: BLE001
            pass
    return written


def ensure_dir(rel: str) -> None:
    rel = normalize_rel(rel)
    if rel:
        _call("makedirs", rel)


def mkdir(rel_parent: str, name: str) -> str:
    target = join_rel(rel_parent, name)
    if exists(target):
        raise NasError(f"'{name}' already exists here")
    _call("makedirs", target)
    return target


def new_file(rel_parent: str, name: str) -> str:
    """Create an empty file. Never overwrites: this is reached from a "new text
    file" menu item, where silently truncating a file that already had that
    name would be the worst possible reading of the request."""
    if not name.strip():
        raise NasError("give the file a name")
    # A name with no extension gets .txt, since that is the menu item people
    # arrived from. One that already has any extension is left exactly alone --
    # "notes.md" is not a request for "notes.md.txt".
    name = name.strip()
    if "." not in name.strip("."):
        name += ".txt"
    target = join_rel(rel_parent, name)
    if exists(target):
        raise NasError(f"'{name}' already exists here")
    write_stream(target, [b""])
    return target


def rename(rel: str, new_name: str) -> str:
    """Rename WITHIN the same folder. Deliberately not a move: a two-path
    signature is a second place to get path safety wrong, for a feature nothing
    asked for."""
    rel = normalize_rel(rel)
    if not rel:
        raise NasPathError("the root folder can't be renamed")
    target = join_rel(parent_of(rel), new_name)
    if target == rel:
        return rel
    if exists(target):
        raise NasError(f"'{new_name}' already exists here")
    _call("rename", rel, target)
    return target


def move(rel_src: str, dest_dir: str) -> str:
    """Move a file or folder into a different folder, keeping its name.

    Two separately-normalized paths ARE the two-path signature `rename()`
    above says nothing asked for -- this is the something that asked for it.
    `dest_dir` names a DIRECTORY, never a full destination path: this function
    is the one place that composes destination-dir + source-basename into a
    target, which is what keeps a router from ever joining a path itself.

    Cross-directory moves reuse the same smbclient.rename() call `delete()`
    already relies on to relocate an entry into TRASH_DIR -- including whole
    directories, which that trash move has done in production since v1.x.
    Nothing here is file-only.
    """
    rel_src = normalize_rel(rel_src)
    dest_dir = normalize_rel(dest_dir)
    if not rel_src:
        raise NasPathError("the root folder can't be moved")

    entry = stat(rel_src)  # NasNotFound if it isn't there any more
    name = rel_src.rsplit("/", 1)[-1]

    # A directory dropped on itself, or on one of its own children, would ask
    # the NAS to relocate a folder underneath the very path being relocated.
    # Caught here rather than left to the server: a real one might well
    # "succeed" by silently corrupting the tree instead of refusing.
    if entry.is_dir and (dest_dir == rel_src or dest_dir.startswith(rel_src + "/")):
        raise NasPathError("can't move a folder into itself")

    # Dropping something back onto the folder it is already in is a no-op,
    # not an error a person did anything wrong to cause -- refused politely
    # rather than silently doing nothing, which from a dropped row's
    # perspective is indistinguishable from the drop being lost.
    if dest_dir == parent_of(rel_src):
        raise NasError("that's already where it is")

    if dest_dir:
        try:
            dest_entry = stat(dest_dir)
        except NasNotFound:
            raise NasPathError("that destination folder doesn't exist") from None
        if not dest_entry.is_dir:
            raise NasPathError("that destination isn't a folder")

    target = join_rel(dest_dir, name)
    if exists(target):
        raise NasError(f"'{name}' already exists there")

    _call("rename", rel_src, target)
    return target


# SMB has no recycle bin. Every other destructive thing in this app is
# reversible for 30 days (a note archives, a post archives), and delete was the
# one control that wasn't -- on a share holding the only copy of things.
TRASH_DIR = ".lifedash-trash"
# Fallback only. The live value is kv_setting["archive_days"] and the caller
# passes it in -- this module has no session and no business reading settings.
TRASH_DAYS = 90


def _trash_name(rel: str) -> str:
    """Where `rel` goes when it is deleted.

    The date leads so a purge can read the age off the NAME rather than trust a
    modified time, which SMB updates on a move. The original path follows with
    separators flattened, so a file is still identifiable in the trash and two
    files called report.pdf from different folders don't collide.
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    flat = rel.replace("/", "~")[:180]
    return f"{TRASH_DIR}/{stamp}__{flat}"


def delete(rel: str, *, permanent: bool = False) -> str | None:
    """Move to the trash and return where it went, or delete outright.

    `permanent` is for emptying the trash itself: without it, deleting
    something already IN the trash would move it deeper into the trash forever.
    """
    rel = normalize_rel(rel)
    if not rel:
        raise NasPathError("the root folder can't be deleted")
    entry = stat(rel)

    if not permanent and not rel.startswith(TRASH_DIR + "/") and rel != TRASH_DIR:
        ensure_dir(TRASH_DIR)
        target = _trash_name(rel)
        _call("rename", rel, target)
        return target

    if entry.is_dir:
        _delete_tree(rel)
    else:
        _call("remove", rel, is_dir=False)
    return None


def restore_from_trash(rel: str) -> str:
    """Move a trashed entry back to where it came from. Returns the new path.

    The original path is recoverable because _trash_name encoded it; a trash
    you cannot restore from is just a slower delete.
    """
    rel = normalize_rel(rel)
    if not rel.startswith(TRASH_DIR + "/"):
        raise NasPathError("that isn't in the trash")

    name = rel.split("/", 1)[1]
    _, _, flat = name.partition("__")
    if not flat:
        raise NasPathError("that trash entry has no original path recorded")

    original = normalize_rel(flat.replace("~", "/"))
    if exists(original):
        raise NasError(
            f"'{original}' already exists again -- rename that first"
        )
    parent = parent_of(original)
    if parent:
        ensure_dir(parent)
    _call("rename", rel, original)
    return original


def purge_trash(days: int | None = None) -> int:
    """Delete trash entries older than `days`. Returns how many went.

    Opportunistic -- this app runs no cron, so it is called when the Files page
    is opened, the same way expired note archives are purged when Notes is.
    Never raises: a failure here must not take the page down.
    """
    cutoff = datetime.now() - timedelta(days=days if days is not None else TRASH_DAYS)
    removed = 0
    try:
        entries = list_dir(TRASH_DIR)
    except NasError:
        return 0   # no trash yet, or the NAS is unreachable; neither is an error

    for entry in entries:
        stamp = entry.name.split("__", 1)[0]
        try:
            when = datetime.strptime(stamp, "%Y%m%d-%H%M%S")
        except ValueError:
            continue   # not one of ours; leave it alone
        if when >= cutoff:
            continue
        try:
            delete(entry.rel_path, permanent=True)
            removed += 1
        except NasError as exc:
            log.warning("could not purge %s: %s", entry.rel_path, exc)
    return removed


# A folder delete has to empty itself first -- SMB rmdir refuses a non-empty
# directory. Depth-limited because a symlink loop on the NAS side would
# otherwise recurse until the stack gives out, and a link is never followed.
_MAX_DELETE_DEPTH = 32


def _delete_tree(rel: str, depth: int = 0) -> None:
    if depth > _MAX_DELETE_DEPTH:
        raise NasError("that folder is nested too deeply to delete from here")
    for entry in list_dir(rel):
        if entry.is_link:
            _call("remove", entry.rel_path, is_dir=False)
        elif entry.is_dir:
            _delete_tree(entry.rel_path, depth + 1)
        else:
            _call("remove", entry.rel_path, is_dir=False)
    _call("remove", rel, is_dir=True)
