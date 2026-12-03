# A real SMB server, for the Files page

Everything about Files is tested against an in-memory fake. That fake cannot
tell you what a NAS actually *says* when it refuses — and getting that wrong
was the bug this directory exists because of: `nas._translate` decided what a
failure meant by looking for the words "access denied", which smbprotocol's
access-denied exception does not contain. Every refusal read as "couldn't reach
the NAS", and, being classed unreachable, started the offline cooldown. One
denied write took the whole NAS off the page.

So: a real server, two shares, one of them read-only.

```bash
python3 -m venv /tmp/smbvenv && /tmp/smbvenv/bin/pip install impacket
mkdir -p /tmp/smbshares/rw /tmp/smbshares/ro
echo hello > /tmp/smbshares/ro/existing.txt
/tmp/smbvenv/bin/python tools/smb/server.py /tmp/smbshares
```

It listens on **127.0.0.1:4445** — 445 needs root — with one login,
`demo` / `secret`, and serves `RW` (writable) and `RO` (read-only).

Then, from the project venv:

```bash
.venv/bin/python tools/smb/check_readonly.py
```

which reports what the server answered for a listing, a read, and each kind of
write on both shares, and what `services/nas.py` turned each answer into.

Two things this server taught us that no table would have:

- A denied write is `STATUS_ACCESS_DENIED` (0xC0000022) with **errno 0** and
  the text `Unknown NtStatus error returned 'STATUS_ACCESS_DENIED'`.
- Opening the directory handle with `FILE_ADD_FILE` — which looked like a
  side-effect-free way to ask whether a share is writable — is **refused on a
  writable share too**. A read-only badge built on it would have been wrong
  everywhere. `can_write` makes a directory and removes it instead.

impacket is a development dependency and deliberately not in `pyproject.toml`:
nothing that ships imports it.
