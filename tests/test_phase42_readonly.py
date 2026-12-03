"""A read-only share: saying so, and saying it correctly.

The bug underneath all of this was one line. `_translate` decided what an SMB
failure meant by looking for the words "access denied" or "permission" in the
exception -- and smbprotocol's access-denied exception contains neither. It
arrives as errno 0 with the text:

    [Error 0] [NtStatus 0xc0000022] Unknown NtStatus error returned
    'STATUS_ACCESS_DENIED': '\\nas\\share\\file'

So every refusal fell through to "couldn't reach the NAS", and -- because that
answer is the *unreachable* one -- also put the host into the offline cooldown.
One denied write on a read-only share took the whole NAS off the page.

The status codes below are the ones a real SMB server returned, captured from
impacket serving one read-only share and one writable one; tools/smb/README.md
says how to run it. The end-to-end behaviour against that server is checked by
tools/smb/check_readonly.py.
"""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from app.models import KVSetting
from app.services import files as files_svc
from app.services import nas
from tests.fake_nas import DIR, MemoryBackend

pytest.importorskip("smbprotocol")
from smbprotocol.exceptions import SMBOSError  # noqa: E402

STATUS_ACCESS_DENIED = 0xC0000022
STATUS_NETWORK_ACCESS_DENIED = 0xC00000CA
STATUS_MEDIA_WRITE_PROTECTED = 0xC00000A2
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_NO_SUCH_FILE = 0xC000000F
STATUS_DIRECTORY_NOT_EMPTY = 0xC0000101
STATUS_DISK_FULL = 0xC000007F


# ------------------------------------------------------ what the server said


def test_a_denied_write_is_a_refusal_not_an_outage() -> None:
    """The whole bug in one assertion."""
    translated = nas._translate(SMBOSError(STATUS_ACCESS_DENIED, r"\\nas\share\f"))
    assert isinstance(translated, nas.NasDenied)
    assert not isinstance(translated, nas.NasUnavailable)
    # And it must not be described as a network problem, which is what sent
    # people looking at the NAS instead of at its permissions.
    assert "reach" not in str(translated)


@pytest.mark.parametrize(("status", "expected"), [
    (STATUS_ACCESS_DENIED, nas.NasDenied),
    (STATUS_NETWORK_ACCESS_DENIED, nas.NasDenied),
    (STATUS_MEDIA_WRITE_PROTECTED, nas.NasReadOnly),
    (STATUS_OBJECT_NAME_NOT_FOUND, nas.NasNotFound),
    # A real server answered an open of a missing file with this one, not with
    # OBJECT_NAME_NOT_FOUND -- and it too became "couldn't reach the NAS".
    (STATUS_NO_SUCH_FILE, nas.NasNotFound),
])
def test_each_status_gets_its_own_answer(status: int, expected: type) -> None:
    assert isinstance(nas._translate(SMBOSError(status, r"\\nas\share\f")), expected)


@pytest.mark.parametrize(("status", "words"), [
    (STATUS_DIRECTORY_NOT_EMPTY, "still has things in it"),
    (STATUS_DISK_FULL, "out of space"),
])
def test_the_sentence_says_what_to_do_about_it(status: int, words: str) -> None:
    assert words in str(nas._translate(SMBOSError(status, r"\\nas\share\f")))


def test_a_posix_permission_error_lands_in_the_same_place() -> None:
    """The in-memory backend raises these, and a local filesystem would too."""
    assert isinstance(nas._translate(PermissionError(errno.EACCES, "nope")), nas.NasDenied)
    assert isinstance(nas._translate(OSError(errno.EROFS, "read-only")), nas.NasReadOnly)


def test_a_real_outage_is_still_an_outage() -> None:
    """The fallback has to keep working, or this fix trades one lie for another."""
    assert isinstance(nas._translate(TimeoutError("timed out")), nas.NasUnavailable)
    assert isinstance(nas._translate(OSError("connection refused")), nas.NasUnavailable)


# ------------------------------------------------------------- the page says


def _forget(session) -> None:
    """The DB outlives one test, so a host added here has to be taken away."""
    nas.set_backend(None)
    for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY, files_svc.SHORTCUTS_KEY):
        row = session.get(KVSetting, key)
        if row is not None:
            session.delete(row)
    session.commit()


@pytest.fixture
def read_only_nas(client, session):
    backend = MemoryBackend({"Photos": DIR, "Photos/a.jpg": b"x"}, read_only=True)
    files_svc.save_host(
        session, name="Locked NAS", host="ro.test", share="media", root="",
        username="reader", domain="", port=445, default_path="", password="pw",
    )
    session.commit()
    cfgs = files_svc.load_config(session)
    nas.set_backend(backend, cfgs[0])
    yield backend
    _forget(session)


@pytest.fixture
def writable_nas(client, session):
    backend = MemoryBackend({"Photos": DIR})
    files_svc.save_host(
        session, name="Open NAS", host="rw.test", share="media", root="",
        username="writer", domain="", port=445, default_path="", password="pw",
    )
    session.commit()
    cfgs = files_svc.load_config(session)
    nas.set_backend(backend, cfgs[0])
    yield backend
    _forget(session)


def test_a_read_only_share_is_still_fully_browsable(client, read_only_nas) -> None:
    """The point of the feature is reading. Refusing writes must not cost that."""
    page = client.get("/ui/files/list?path=")
    assert page.status_code == 200
    assert "Photos" in page.text


def test_the_page_says_read_only_once_the_nas_has_said_so(client, read_only_nas) -> None:
    # Nothing has been attempted yet, so nothing is claimed.
    assert "Read-only" not in client.get("/ui/files/list?path=").text

    # A write is refused -- with a sentence about permissions, not about the
    # network -- and the page comes back knowing.
    made = client.post("/ui/files/mkdir", data={"path": "", "name": "New"},
                       headers={"HX-Request": "true"})
    assert made.status_code == 200
    assert "refused" in made.text
    assert "couldn't reach" not in made.text
    assert "Read-only" in made.text

    # And it keeps knowing, without being asked again.
    assert "Read-only" in client.get("/ui/files/list?path=").text


def test_the_write_controls_are_gone_rather_than_left_to_fail(client, read_only_nas) -> None:
    client.post("/ui/files/mkdir", data={"path": "", "name": "New"},
                headers={"HX-Request": "true"})
    page = client.get("/ui/files/list?path=").text
    assert "data-files-read-only" in page      # the drop and the context menu read this
    assert "data-files-upload" not in page
    assert "data-files-new-folder" not in page


def test_a_writable_share_keeps_all_of_them(client, writable_nas) -> None:
    page = client.get("/ui/files/list?path=").text
    assert "Read-only" not in page
    assert "data-files-read-only" not in page
    assert "data-files-upload" in page
    assert "data-files-new-folder" in page


def test_a_refusal_does_not_take_the_nas_offline(client, read_only_nas) -> None:
    """It used to: the refusal was classed unreachable, which started the
    cooldown, so the next page load said the NAS was gone."""
    client.post("/ui/files/mkdir", data={"path": "", "name": "New"},
                headers={"HX-Request": "true"})
    after = client.get("/ui/files/list?path=")
    assert "Photos" in after.text
    assert "couldn't reach the NAS" not in after.text


# ------------------------------------------------------------------- probing


def test_test_connection_finds_out_before_anything_is_attempted(read_only_nas) -> None:
    ok, error = nas.probe()
    assert ok is True and error is None       # reading is fine
    assert nas.read_only() is True            # and it now knows writing is not


def test_the_probe_leaves_nothing_behind(writable_nas) -> None:
    before = writable_nas.paths()
    assert nas.check_writable("") is True
    assert writable_nas.paths() == before
    assert nas.read_only() is False


def test_a_backend_that_cannot_be_asked_is_not_called_read_only(writable_nas) -> None:
    """Claiming read-only on a guess would hide buttons that work."""
    delattr(type(writable_nas), "can_write") if False else None
    class Mute:                                    # no can_write at all
        def scandir(self, rel): return []
    nas.set_backend(Mute(), nas.active_config())
    assert nas.check_writable("") is True
    assert nas.read_only() is False


# ------------------------------------------------------------- the port bug


def test_every_call_carries_the_port_it_was_configured_with() -> None:
    """smbclient caches connections under "host:port" and defaults each
    OPERATION to 445, so a session registered on any other port was never
    found again -- every listing reconnected to 445 and failed there."""
    source = Path("app/services/nas.py").read_text()
    backend = source[source.index("class _SmbBackend") : source.index("# ---", source.index("class _SmbBackend"))]
    for call in ("scandir(", "makedirs(", "rename(", "rmdir(", "remove("):
        used = backend[backend.index("self._smbclient." + call) :][:200]
        assert "self._at" in used, f"{call} does not pass the port"
