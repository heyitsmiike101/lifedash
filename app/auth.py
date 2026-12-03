"""API key enforcement: one dependency factory, applied per route.

The rule that makes a fresh install still work with zero setup: a resource's
WRITES only require a key once at least one key exists somewhere (or the
legacy env token is configured) -- an install that has never made a key stays
open, which is the LAN-only default this app has always had. READS only
require a key once `api_require_key_for_reads` is explicitly turned on
(default off, flipped on automatically the moment the first key is created --
see services/api_keys.py::create_key).

Slice 5A hardening: WRITES also stay locked once `api_require_key_for_writes`
is on, which happens at the same moment as the reads toggle and, unlike the
"any active key exists" rule above, does NOT reopen just because every key
got revoked -- a write policy that quietly reopens when the last key is
deleted is the bug this half of the slice exists to close. Both toggles live
in Settings -> API keys, right next to each other.

`/api/v1/health` and `/api/v1/version` never go through this -- deploy
tooling polls them and must never be locked out by a key it doesn't carry.
"""

from __future__ import annotations

from typing import Callable

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import get_session
from app.services import api_keys


def require_scope(resource: str, access: str) -> Callable:
    """Dependency factory. `access` is "r" or "w"; `resource` is one of
    services/api_keys.RESOURCES."""
    if resource not in api_keys.RESOURCES:
        raise ValueError(f"unknown resource '{resource}'")
    if access not in ("r", "w"):
        raise ValueError("access must be 'r' or 'w'")

    def dependency(request: Request, session: Session = Depends(get_session)):
        header = request.headers.get("authorization", "")
        bearer = header[7:] if header.lower().startswith("bearer ") else None
        # The actual enforcement decision (which key, if any, and whether
        # this resource/access pair is gated at all right now) lives in
        # services/api_keys.py::resolve_access -- shared verbatim with
        # app/mcp/auth.py so a REST route and an MCP tool asking "am I
        # allowed to do this" always get the same answer from one place.
        key, enforced = api_keys.resolve_access(session, bearer, resource=resource, access=access)

        if not enforced:
            request.state.api_key = key
            request.state.actor = key.actor if key else None
            return key

        if key is None:
            raise HTTPException(401, "api key required")
        if not api_keys.allows(key, resource, access):
            raise HTTPException(403, f"key lacks {resource}:{access}")

        request.state.api_key = key
        request.state.actor = key.actor
        return key

    return dependency


def require_admin_write() -> Callable:
    """A settings PATCH touches home location or notification delivery, both
    of which affect every resource's context (distances, alerts) -- there is
    no single "settings" scope to check, so this asks for `w` on all three
    RESOURCES at once. Whichever is missing first is the one named in the 403,
    same as a single require_scope() call would."""
    per_resource = [require_scope(resource, "w") for resource in api_keys.RESOURCES]

    def dependency(request: Request, session: Session = Depends(get_session)):
        key = None
        for check in per_resource:
            key = check(request, session)
        return key

    return dependency


def require_any_read() -> Callable:
    """"Any read key": for the cross-cutting reads (weather, settings) that
    belong to no one resource. `r` on ANY single resource is enough -- the
    docs promise exactly that -- so a lists-only or posts-only key reads the
    weather too. These routes used to ask for `notes:r` specifically, which
    quietly turned "any read key" into "a notes key"."""

    def dependency(request: Request, session: Session = Depends(get_session)):
        header = request.headers.get("authorization", "")
        bearer = header[7:] if header.lower().startswith("bearer ") else None
        key, enforced = api_keys.resolve_access(session, bearer, resource="notes", access="r")
        if not enforced:
            request.state.api_key = key
            request.state.actor = key.actor if key else None
            return key
        if key is None:
            raise HTTPException(401, "api key required")
        if not any(api_keys.allows(key, r, "r") for r in api_keys.RESOURCES):
            raise HTTPException(403, "key lacks any read scope")
        request.state.api_key = key
        request.state.actor = key.actor
        return key

    return dependency
