"""Encryption for the handful of secrets this app has to keep.

Right now that is exactly one: the SMB password for the NAS browser. It is
stored encrypted rather than plain because a SQLite file is the most
copy-pasted artefact in this project -- it gets pulled off the volume for
debugging, it rides in backups, and it is the thing most likely to end up
somewhere it wasn't meant to be. Fernet (from `cryptography`, which smbprotocol
already depends on) turns "the database leaked" from "and now they have my NAS
password" into "and now they have a blob".

What this deliberately does NOT claim: by default the key lives beside the
database on the same volume, so anyone who can read the volume can read the
password, and the app has no login in front of it either way. Set
LIFEDASH_SECRET_KEY in the container environment to move the key somewhere the
database isn't -- that is the version worth calling encryption at rest.
"""

from __future__ import annotations

import logging
import os

from app.config import settings

log = logging.getLogger("lifedash.secrets")

KEY_FILENAME = "secret.key"
_ENV_VAR = "LIFEDASH_SECRET_KEY"

_cached = None
_cache_set = False


def _key_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(settings.db_path)), KEY_FILENAME)


def _load_or_create_key() -> bytes | None:
    from_env = os.environ.get(_ENV_VAR, "").strip()
    if from_env:
        return from_env.encode()

    path = _key_path()
    try:
        with open(path, "rb") as fh:
            key = fh.read().strip()
        if key:
            return key
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("could not read %s: %s", path, exc)
        return None

    try:
        from cryptography.fernet import Fernet
    except ImportError:
        log.warning("cryptography is not installed; secrets cannot be stored")
        return None

    key = Fernet.generate_key()
    try:
        # O_EXCL rather than open("wb"): if two workers boot at once, both would
        # generate a key and the loser's would overwrite the winner's, silently
        # orphaning anything already encrypted with it. 0600 because this file
        # is the whole secret.
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(key)
    except FileExistsError:
        with open(path, "rb") as fh:
            return fh.read().strip()
    except OSError as exc:
        log.warning("could not write %s: %s", path, exc)
        return None
    return key


def _fernet():
    global _cached, _cache_set
    if _cache_set:
        return _cached
    key = _load_or_create_key()
    if key is None:
        _cached = None
    else:
        try:
            from cryptography.fernet import Fernet

            _cached = Fernet(key)
        except Exception as exc:  # noqa: BLE001 -- a malformed key is not fatal
            log.warning("secret key is unusable: %s", exc)
            _cached = None
    _cache_set = True
    return _cached


def reset_cache() -> None:
    """Tests only. The Fernet instance is process-global and the key path is
    derived from settings, which a test may point somewhere else."""
    global _cached, _cache_set
    _cached, _cache_set = None, False


def available() -> bool:
    """Whether encrypt/decrypt can do anything at all.

    Surfaced in Settings so a password field that could never be read back says
    so, rather than silently accepting one and losing it.
    """
    return _fernet() is not None


def encrypt(plaintext: str) -> str | None:
    """Plaintext -> a Fernet token, or None if there is no key.

    Callers treat None as "refuse the write", never as "store it plain".
    """
    if not plaintext:
        return None
    f = _fernet()
    if f is None:
        return None
    return f.encrypt(plaintext.encode()).decode()


def decrypt(token: str | None) -> str | None:
    """Token -> plaintext, or None for anything that does not decrypt.

    A rotated or lost key lands here as None, which the NAS layer reports as
    "credentials need to be re-entered" -- not as an exception, and certainly
    not as a connection attempt with a garbage password that would walk the
    account straight into the NAS's own lockout.
    """
    if not token:
        return None
    f = _fernet()
    if f is None:
        return None
    try:
        return f.decrypt(token.encode()).decode()
    except Exception:  # noqa: BLE001 -- InvalidToken and friends
        log.warning("stored secret did not decrypt; the key may have changed")
        return None
