"""The fileshare login: ask the host what shares it has, then pick one.

The share used to be a name you had to remember and type exactly. The host
knows it, so Test connection asks -- over srvsvc's NetrShareEnum, which is
hand-rolled in services/smb_enum.py because listing shares is not an SMB file
operation and smbclient has no idea it exists.

Everything here is about that call being wrong safely: a reply that lies about
its own size, a host that will not answer at all, a login that is refused. None
of those may take the page down, and all of them have to leave the share as a
box you can type into.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

from app.services import nas
from app.services import smb_enum

SETTINGS = Path("app/templates/settings.html").read_text()
PROBE = Path("app/templates/partials/nas_probe.html").read_text()


def _reply(entries: list[tuple[str, int, str]]) -> bytes:
    """A NetrShareEnum level-1 reply, built the way a server builds one: every
    fixed-size record first, then all of their strings."""
    out = struct.pack("<IIIII", 1, 1, 0x20000, len(entries), 0x20004)
    out += struct.pack("<I", len(entries))            # conformant array count
    for _name, share_type, _comment in entries:
        out += struct.pack("<III", 0x20008, share_type, 0x2000C)
    for name, _share_type, comment in entries:
        out += smb_enum._ndr_string(name)
        out += smb_enum._ndr_string(comment)
    return out


# ------------------------------------------------------------- the RPC itself


def test_the_bind_asks_for_srvsvc_over_ndr():
    pdu = smb_enum._bind_pdu()
    assert pdu[0] == 5 and pdu[1] == 0          # RPC 5.0
    assert pdu[2] == smb_enum._PTYPE_BIND
    assert smb_enum._SRVSVC in pdu
    assert smb_enum._NDR32 in pdu
    # frag_length has to match what was actually built, or the server hangs
    # waiting for a fragment that never comes.
    assert struct.unpack_from("<H", pdu, 8)[0] == len(pdu)


def test_the_request_calls_netrshareenum():
    stub = smb_enum._enum_request("nas.test")
    assert stub[2] == smb_enum._PTYPE_REQUEST
    assert struct.unpack_from("<H", stub, 22)[0] == smb_enum._OPNUM_NETRSHAREENUM
    assert struct.unpack_from("<H", stub, 8)[0] == len(stub)
    assert "\\\\nas.test".encode("utf-16-le") in stub


def test_a_string_round_trips_through_ndr():
    for text in ("", "Shared", "Public Share", "ünïcødé"):
        buf = smb_enum._ndr_string(text)
        assert len(buf) % 4 == 0, "NDR pads every string to a 4-byte boundary"
        assert smb_enum._read_ndr_string(buf, 0)[0] == text


def test_the_shares_come_back_named():
    shares = smb_enum._parse_shares(_reply([
        ("Shared", 0, ""),
        ("web", 0, "System default shared folder"),
    ]))
    assert [(s.name, s.comment) for s in shares] == [
        ("Shared", ""), ("web", "System default shared folder"),
    ]


def test_the_administrative_shares_are_left_out():
    """IPC$, C$ and ADMIN$ exist for the operating system, not for a person --
    and offering one as a place to browse is offering a dead end."""
    shares = smb_enum._parse_shares(_reply([
        ("Shared", 0, ""),
        ("IPC$", 3 | 0x80000000, "IPC Service"),
        ("C$", 0 | 0x80000000, "Default share"),
        ("HP LaserJet", 1, "a printer"),
    ]))
    assert [s.name for s in shares] == ["Shared"]


def test_a_reply_that_claims_too_many_shares_is_refused():
    """The count comes off the wire, and it decides how many records get read.
    A believed one is a loop over whatever follows in memory."""
    bad = struct.pack("<IIIII", 1, 1, 0x20000, 10_000_000, 0x20004) + struct.pack("<I", 0)
    with pytest.raises(ValueError, match="more than this can be"):
        smb_enum._parse_shares(bad)


def test_a_string_longer_than_its_own_reply_is_refused():
    buf = struct.pack("<IIIII", 1, 1, 0x20000, 1, 0x20004) + struct.pack("<I", 1)
    buf += struct.pack("<III", 0x20008, 0, 0x2000C)
    buf += struct.pack("<III", 99999, 0, 99999)      # a string bigger than the buffer
    with pytest.raises(ValueError, match="longer than the reply"):
        smb_enum._parse_shares(buf)


def test_listing_never_raises_at_the_service_boundary(monkeypatch):
    """Same contract as the rest of this module: a sentence, never a stack."""
    def explode(*a, **k):
        raise OSError("no route to host")

    monkeypatch.setattr(smb_enum, "list_shares", explode)
    shares, error = nas.list_shares(nas.NasConfig(host="nowhere", share=""))
    assert shares == []
    assert isinstance(error, str) and error


# --------------------------------------------------------------- the form


def _probe(client, **fields):
    body = {"entry_id": "", "host": "", "username": "", "password": "",
            "share": "", "root": "", "port": 445}
    body.update(fields)
    return client.post("/ui/settings/nas/test", data=body, headers={"HX-Request": "true"})


def test_testing_lists_the_shares(client, monkeypatch):
    monkeypatch.setattr(nas, "list_shares",
                        lambda cfg: ([("Shared", ""), ("Public Share", "shared")], None))
    r = _probe(client, host="nas.test", username="lifedash", password="pw")
    assert r.status_code == 200
    assert "2 shares to choose from" in r.text
    assert re.findall(r'<option value="([^"]+)"', r.text) == ["Shared", "Public Share"]
    assert 'list="nas-shares-new"' in r.text


def test_the_share_is_still_a_box_you_can_type_in(client, monkeypatch):
    """A <select> would be a dead end on any host that will not enumerate, and
    that is exactly the case this has to survive."""
    monkeypatch.setattr(nas, "list_shares", lambda cfg: ([], "nothing doing"))
    r = _probe(client, host="nas.test", username="u", password="p", share="media")
    assert '<select' not in r.text
    assert 'name="share"' in r.text
    assert 'value="media"' in r.text, "what was already typed has to survive the test"


def test_testing_does_not_need_a_share(client, monkeypatch):
    """Needing one would mean typing the answer to the question being asked."""
    monkeypatch.setattr(nas, "list_shares", lambda cfg: ([("media", "")], None))
    assert _probe(client, host="nas.test", username="u", password="p").status_code == 200


def test_testing_needs_a_host(client):
    assert "Enter a host" in _probe(client, username="u", password="p").text


def test_a_refused_login_says_so(client, monkeypatch):
    monkeypatch.setattr(nas, "list_shares", lambda cfg: ([], "that login was refused"))
    r = _probe(client, host="nas.test", username="u", password="wrong")
    assert "refused" in r.text
    assert "shares to choose from" not in r.text


def test_the_probe_never_echoes_the_password(client, monkeypatch):
    monkeypatch.setattr(nas, "list_shares", lambda cfg: ([("media", "")], None))
    r = _probe(client, host="nas.test", username="u", password="s3cr3t-sentinel")
    assert "s3cr3t-sentinel" not in r.text


# ------------------------------------------------------------ the order


def test_the_form_asks_in_the_order_you_find_out():
    """Name, where it is, how to get in -- then, and only then, what to mount."""
    macro = SETTINGS[SETTINGS.index("{% macro nas_fields"):SETTINGS.index("{% endmacro %}")]
    order = re.findall(r'name="(name|host|username|password|root|default_path)"', macro)
    assert order[:4] == ["name", "host", "username", "password"]
    assert macro.index("nas/test") < macro.index("nas_probe.html"), \
        "the test has to come before the share it fills in"
    assert macro.index("nas_probe.html") < macro.index('name="root"'), \
        "the folder comes after the share it sits inside"


def test_the_folder_fields_say_they_are_optional():
    macro = SETTINGS[SETTINGS.index("{% macro nas_fields"):SETTINGS.index("{% endmacro %}")]
    assert macro.count("field-optional") == 2


def test_the_panel_is_called_what_it_is():
    assert "<h2>Fileshare login</h2>" in SETTINGS
    assert "<h2>NAS</h2>" not in SETTINGS
