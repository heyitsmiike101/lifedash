"""What a real SMB server answers, and what services/nas.py makes of it.

Run tools/smb/server.py first (see the README beside this file), then:

    .venv/bin/python tools/smb/check_readonly.py

Every other test of the Files page runs against an in-memory fake that raises
whatever the fake was told to raise. This one asks a server, which is the only
way to find out what a NAS actually says -- and mistaking one refusal for an
outage is the bug the whole read-only feature came out of.

Reports; asserts nothing. Read the table.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services import nas  # noqa: E402

HOST = "127.0.0.1"
PORT = 4445
USER, PASSWORD = "demo", "secret"


def entry(share: str) -> nas.NasConfig:
    return nas.NasConfig(
        host=HOST, share=share, port=PORT, username=USER, password=PASSWORD,
        entry_id=share.lower(), name=share,
    )


def attempt(label: str, fn) -> None:
    try:
        result = fn()
        print(f"    {label:22} ok           {str(result)[:38]}")
    except nas.NasError as exc:
        print(f"    {label:22} {type(exc).__name__:12} {exc}")
    except Exception as exc:  # noqa: BLE001 -- anything untranslated is a finding
        print(f"    {label:22} !! UNTRANSLATED {type(exc).__name__}: {exc}")


def main() -> int:
    for share in ("RW", "RO"):
        print(f"\n===== \\\\{HOST}\\{share} =====")
        nas.configure([entry(share)])
        nas.use_host(share.lower())

        attempt("list", lambda: [e.name for e in nas.list_dir("")])
        attempt("read a file", lambda: nas.open_read("existing.txt").read()[:12])
        attempt("mkdir", lambda: nas.mkdir("", "check-folder"))
        attempt("write a file", lambda: nas.write_stream("check.txt", [b"x"], overwrite=True))
        attempt("delete", lambda: nas.delete("existing.txt"))

        # The two questions the page actually asks.
        print("    " + "-" * 52)
        attempt("check_writable()", lambda: nas.check_writable(""))
        print(f"    {'read_only()':22} {nas.read_only()}")

        ok, error = nas.probe()
        print(f"    {'probe()':22} ok={ok} error={error}")

        # Tidy up anything the writable side actually created.
        for leftover in ("check-folder", "check.txt"):
            try:
                nas.delete(leftover, permanent=True)
            except nas.NasError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
