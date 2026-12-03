"""Outbound alerts over ntfy. Best-effort: every path here is wrapped so a
failed or suppressed notification can never roll back whatever triggered it.

Quiet hours are local time and SUPPRESS rather than queue -- an alert delivered
at 3am is noise by the time it is read, and delivering it late is worse than not
delivering it. Every attempt writes a Notification row, sent or not, so a
missing alert is diagnosable afterwards instead of just not having happened.
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import KVSetting, Notification, utcnow

log = logging.getLogger("lifedash.notify")


def _in_quiet_hours(quiet_hours: list | None, hour: int) -> bool:
    if not quiet_hours or len(quiet_hours) != 2:
        return False
    start, end = quiet_hours
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end  # wraps past midnight, e.g. [22, 7]


def in_quiet_hours_now(quiet_hours: list | None, now: datetime | None = None) -> bool:
    """Pure decision logic, no I/O, so the wrap-past-midnight rule is directly
    unit-testable."""
    try:
        local_now = now or datetime.now(ZoneInfo(settings.tz))
    except Exception:  # noqa: BLE001 -- a bad TZ string must degrade, not break the caller
        local_now = now or utcnow()
    return _in_quiet_hours(quiet_hours, local_now.hour)


def send_ntfy(target: str, title: str, body: str, click_url: str | None = None) -> tuple[bool, str | None]:
    """(ok, error). `target` is a full ntfy topic URL, e.g.
    http://ntfy.example.lan:8090/lifedash."""
    try:
        headers = {"Title": title.encode("utf-8"), "Priority": "default"}
        if click_url:
            headers["Click"] = click_url.encode("utf-8")
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(target, content=body.encode("utf-8"), headers=headers)
            resp.raise_for_status()
        return True, None
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _record(session: Session, notification: Notification) -> None:
    """Persist one Notification row in its own SAVEPOINT.

    The row is diagnostic exhaust, not the point of the call -- a caller
    invokes notify() to send an alert (or note why one didn't go out), not to
    get a log row written. So a failure to INSERT it (a drifted table missing
    a column notify() writes to is the concrete case that motivated this --
    see migration v30) must roll back only this SAVEPOINT, not whatever
    transaction the caller is already mid-way through committing. Without the
    nesting, this INSERT shares the outer transaction, and a broken
    notification table takes the caller's own write down with it -- which is
    exactly backwards for something the module docstring already promised was
    best-effort.
    """
    try:
        with session.begin_nested():
            session.add(notification)
            session.flush()
    except Exception as exc:  # noqa: BLE001 -- logging the attempt must never break the caller
        log.warning("failed to record Notification(%r): %s", notification.title, exc)


def notify(
    session: Session, *, title: str, body: str = "", click_url: str | None = None,
    quiet_hours: list | None = None,
) -> None:
    """Best-effort alert. Never raises."""
    try:
        enabled_row = session.get(KVSetting, "notify_enabled")
        target_row = session.get(KVSetting, "notify_target")
        enabled = bool(enabled_row.value) if enabled_row else False
        target = target_row.value if target_row else ""

        reason: str | None = None
        if not enabled or not target:
            reason = "notifications not configured (Settings -> Notifications)"
        elif in_quiet_hours_now(quiet_hours):
            reason = f"quiet hours ({quiet_hours[0]}-{quiet_hours[1]} local)"

        if reason:
            _record(
                session,
                Notification(
                    channel="ntfy", target=target or None, title=title,
                    status="suppressed", reason=reason,
                ),
            )
            return

        ok, error = send_ntfy(target, title[:120], body or title, click_url=click_url)
        _record(
            session,
            Notification(
                channel="ntfy", target=target, title=title[:120], body=body,
                status="sent" if ok else "failed", error=error, attempts=1,
                sent_at=utcnow() if ok else None,
            ),
        )
    except Exception as exc:  # noqa: BLE001 -- an alert must never break its caller
        log.warning("notify failed for %r: %s", title, exc)
