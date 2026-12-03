"""Ask a fileshare host what shares it has.

Why this file exists at all: `smbclient` refuses any path that is not
``\\\\server\\share`` -- it has no concept of "list the shares" -- because
enumerating them is not an SMB file operation. It is a DCE/RPC call
(``NetrShareEnum``, opnum 15 of the srvsvc interface) made over a named pipe
that happens to be reached through SMB. The SMB half is still smbprotocol's
job; only the RPC on top of it is here.

That is a deliberate exception to "don't hand-roll a protocol". The alternative
was a second SMB stack in the app (impacket, pysmb) purely to call one method,
and this is one request and one reply with a fixed shape -- roughly the size of
the parser this app already has for markdown.

Nothing here is load-bearing. When it fails -- a host that refuses IPC$, a
credential that cannot see the pipe, a server that answers something we do not
recognise -- the caller gets an empty list and the share stays a box you type
into, which is what it was before this existed.
"""

from __future__ import annotations

import logging
import struct
import uuid
from dataclasses import dataclass

log = logging.getLogger("lifedash.nas")

# The two interfaces this call needs, as GUIDs in the little-endian form the
# wire uses. srvsvc is the service; NDR32 is how its arguments are encoded.
_SRVSVC = uuid.UUID("4b324fc8-1670-01d3-1278-5a47bf6ee188").bytes_le
_NDR32 = uuid.UUID("8a885d04-1ceb-11c9-9fe8-08002b104860").bytes_le

_PTYPE_REQUEST = 0
_PTYPE_BIND = 11
_PTYPE_BIND_ACK = 12
_PTYPE_RESPONSE = 2
_PFC_FIRST = 0x01
_PFC_LAST = 0x02
_OPNUM_NETRSHAREENUM = 15

# A share's type is a bitfield: the low bits say what KIND it is, and the top
# bit marks the administrative ones (C$, ADMIN$, IPC$) that exist for the
# operating system rather than for a person.
_STYPE_MASK = 0x0FFFFFFF
_STYPE_DISKTREE = 0
_STYPE_SPECIAL = 0x80000000

# A ceiling on the reply. A host with more shares than this is not a host
# somebody is picking a share from by eye.
_MAX_REPLY = 1024 * 1024
_MAX_SHARES = 512


@dataclass(frozen=True)
class Share:
    name: str
    comment: str


def _bind_pdu() -> bytes:
    context = (
        struct.pack("<HBB", 0, 1, 0)            # context id, one transfer syntax
        + _SRVSVC + struct.pack("<HH", 3, 0)    # srvsvc v3.0
        + _NDR32 + struct.pack("<I", 2)         # NDR32 v2.0
    )
    body = struct.pack("<HHI", 4280, 4280, 0) + struct.pack("<B3x", 1) + context
    return _header(_PTYPE_BIND, 16 + len(body), call_id=1) + body


def _header(ptype: int, frag_length: int, call_id: int) -> bytes:
    return struct.pack(
        "<BBBB4sHHI",
        5, 0,                    # RPC version 5.0
        ptype,
        _PFC_FIRST | _PFC_LAST,
        b"\x10\x00\x00\x00",     # little-endian, ASCII, IEEE float
        frag_length,
        0,                       # no authentication
        call_id,
    )


def _ndr_string(text: str) -> bytes:
    """A conformant varying string: three counts, the characters, then padding
    back to a 4-byte boundary."""
    count = len(text) + 1        # NDR counts the terminator
    out = struct.pack("<III", count, 0, count) + (text + "\0").encode("utf-16-le")
    return out + b"\x00" * (-len(out) % 4)


def _read_ndr_string(buf: bytes, off: int) -> tuple[str, int]:
    _max_count, _offset, actual = struct.unpack_from("<III", buf, off)
    off += 12
    if actual > len(buf):
        raise ValueError("string longer than the reply that contains it")
    text = buf[off:off + actual * 2].decode("utf-16-le", "replace").rstrip("\0")
    off += actual * 2
    return text, off + (-off % 4)


def _enum_request(server: str) -> bytes:
    """NetrShareEnum at level 1: name, type and comment for each share.

    The referent ids (0x00020000 and friends) are arbitrary non-zero handles
    for the pointers in the argument list; NDR only cares that a pointer which
    is present is not zero.
    """
    stub = struct.pack("<I", 0x00020000) + _ndr_string(f"\\\\{server}")
    stub += struct.pack("<I", 1)                 # Level 1
    stub += struct.pack("<I", 1)                 # the union picks level 1 too
    stub += struct.pack("<I", 0x00020004)        # -> an empty container
    stub += struct.pack("<II", 0, 0)             # nothing read yet, no buffer
    stub += struct.pack("<I", 0xFFFFFFFF)        # no limit on the reply size
    stub += struct.pack("<II", 0x00020008, 0)    # resume handle, starting at 0
    head = _header(_PTYPE_REQUEST, 24 + len(stub), call_id=2)
    return head + struct.pack("<IHH", len(stub), 0, _OPNUM_NETRSHAREENUM) + stub


def _read_pdu(pipe) -> bytes:
    """One reply, however many fragments the server sends it in."""
    body = b""
    total = 0
    while True:
        chunk = bytes(pipe.read(0, 65535))
        if not chunk or len(chunk) < 24:
            raise ValueError("the pipe closed mid-reply")
        total += len(chunk)
        if total > _MAX_REPLY:
            raise ValueError("reply is implausibly large")
        ptype, flags = chunk[2], chunk[3]
        if ptype != _PTYPE_RESPONSE:
            raise ValueError(f"expected a response, got packet type {ptype}")
        body += chunk[24:]
        if flags & _PFC_LAST:
            return body


def _parse_shares(stub: bytes) -> list[Share]:
    off = 0
    _level, _switch, _container, entries, _buffer = struct.unpack_from("<IIIII", stub, off)
    off += 20
    if entries > _MAX_SHARES:
        raise ValueError(f"{entries} shares is more than this can be")
    _max_count, = struct.unpack_from("<I", stub, off)
    off += 4

    # Every fixed-size record first, then all their strings, in the same order:
    # that is what NDR means by a deferred pointer.
    types: list[int] = []
    for _ in range(entries):
        _name_ptr, share_type, _comment_ptr = struct.unpack_from("<III", stub, off)
        off += 12
        types.append(share_type)

    shares: list[Share] = []
    for share_type in types:
        name, off = _read_ndr_string(stub, off)
        comment, off = _read_ndr_string(stub, off)
        if share_type & _STYPE_SPECIAL:
            continue                                   # IPC$, C$, ADMIN$
        if (share_type & _STYPE_MASK) != _STYPE_DISKTREE:
            continue                                   # printers and the like
        if name:
            shares.append(Share(name=name, comment=comment))
    return shares


def list_shares(host: str, port: int, username: str, password: str, timeout: int = 8) -> list[Share]:
    """Every browsable share on `host`, or an empty list.

    Its own connection, not the pooled one: this is asked while somebody is
    typing credentials that have not been saved, and may be for a host the app
    has never talked to.
    """
    # Imported here, like everything else that touches SMB in this app, so the
    # module imports cleanly with no SMB library installed.
    from smbprotocol.connection import Connection
    from smbprotocol.open import (
        CreateDisposition, CreateOptions, FilePipePrinterAccessMask,
        ImpersonationLevel, Open, ShareAccess,
    )
    from smbprotocol.session import Session
    from smbprotocol.tree import TreeConnect

    connection = Connection(uuid.uuid4(), host, port)
    connection.connect(timeout=timeout)
    try:
        session = Session(connection, username=username or None, password=password or None)
        session.connect()
        tree = TreeConnect(session, rf"\\{host}\IPC$")
        tree.connect()

        pipe = Open(tree, "srvsvc")
        pipe.create(
            ImpersonationLevel.Impersonation,
            FilePipePrinterAccessMask.GENERIC_READ | FilePipePrinterAccessMask.GENERIC_WRITE,
            0,
            ShareAccess.FILE_SHARE_READ | ShareAccess.FILE_SHARE_WRITE,
            CreateDisposition.FILE_OPEN,
            CreateOptions.FILE_NON_DIRECTORY_FILE,
        )
        try:
            pipe.write(_bind_pdu(), 0)
            ack = bytes(pipe.read(0, 4096))
            if len(ack) < 4 or ack[2] != _PTYPE_BIND_ACK:
                raise ValueError("the host would not bind to srvsvc")

            pipe.write(_enum_request(host), 0)
            return _parse_shares(_read_pdu(pipe))
        finally:
            try:
                pipe.close()
            except Exception:  # noqa: BLE001 -- best effort
                pass
    finally:
        try:
            connection.disconnect(True)
        except Exception:  # noqa: BLE001
            pass
