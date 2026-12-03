"""Idempotent seed. Safe to run on every boot.

Upserts by slug and never clobbers user edits: only *structural* fields (title,
kind, icon) are refreshed on a row that already exists. ``sort_order`` in
particular is user-owned -- Settings lets the menu be rearranged, and a redeploy
must not undo that.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Actor, KVSetting, Section, utcnow
from app.services import actors as actors_svc

log = logging.getLogger("lifedash.bootstrap")


# Which sections a FRESH install pins to the phone bottom bar by default:
# overview and settings always (enforced again in app/routers/ui.py::
# ui_toggle_menu_phone), plus the first FOUR others ordered by sort_order --
# same rule migration v33's own upgrade backfill applies to an existing
# install, so a fresh install and an upgraded one show the same tabs
# (weather, bookmarks, lists, projects) instead of a fresh one shipping every
# section pinned and the phone bar's "More" tab dead until the owner manually
# unpins something in Settings -> Menu options.
SEED_SECTIONS: list[dict[str, Any]] = [
    {"slug": "overview", "title": "Dashboard", "kind": "overview", "icon": "home",
     "sort_order": 10, "mobile_pinned": True},
    {"slug": "weather", "title": "Weather", "kind": "weather", "icon": "storm",
     "sort_order": 20, "pinnable": True, "mobile_pinned": True},
    # Places, as opposed to writing. Above Posts because it is the one page
    # here you open on purpose rather than to read what arrived.
    {"slug": "bookmarks", "title": "Bookmarks", "kind": "bookmarks",
     "icon": "bookmark", "sort_order": 25, "mobile_pinned": True},
    # Kanban boards over the Notes table (see app/services/projects.py) --
    # between Bookmarks and Posts because it's a page you open on purpose,
    # same reasoning as Bookmarks' own placement above.
    {"slug": "projects", "title": "Projects", "kind": "projects",
     "icon": "board", "sort_order": 28, "mobile_pinned": True},
    # Many named shopping/todo lists (slice 17E/17F) -- a place to POST from
    # an agent too eventually, but for now the owner's own: /api/v1/lists, scope
    # "lists". Sits next to Projects for the same "you open this on purpose"
    # reasoning both give above.
    {"slug": "lists", "title": "Lists", "kind": "lists", "icon": "checklist",
     "sort_order": 27, "mobile_pinned": True},
    # The general channel: one feed an agent can post anything to, which is
    # what replaced the three sections that each needed their own schema first.
    # Fifth-by-sort_order and later stay off the bar by default -- behind
    # "More" until the owner pins them himself.
    {"slug": "posts", "title": "Posts", "kind": "posts", "icon": "feed",
     "sort_order": 30, "mobile_pinned": False},
    {"slug": "notes", "title": "Notes", "kind": "notes", "icon": "note",
     "sort_order": 64, "mobile_pinned": False},
    # The NAS, browsable. No API and no agent: the credentials live in
    # Settings and this page talks to the share directly.
    {"slug": "files", "title": "Files", "kind": "files", "icon": "folder",
     "sort_order": 66, "mobile_pinned": False},
    # kind="link" sections (a nav row that is just a link out) remain
    # supported -- the Situation Room entry that used to sit here was retired
    # by request in v1.19 (migration v21 removes the row); adding another
    # external tool is still a POST, not code.
    {"slug": "settings", "title": "Settings", "kind": "settings", "icon": "gear",
     "sort_order": 900, "mobile_pinned": True},
]


def seed(session: Session) -> dict[str, int]:
    counts = {"sections": 0, "settings": 0}

    # --- sections
    sections: dict[str, Section] = {}
    for spec in SEED_SECTIONS:
        row = session.scalar(select(Section).where(Section.slug == spec["slug"]))
        if row is None:
            row = Section(**spec)
            session.add(row)
            counts["sections"] += 1
        else:
            # Refresh structural fields only; user may have toggled `enabled`.
            row.title = spec["title"]
            row.kind = spec["kind"]
            row.icon = spec["icon"]
            row.pinnable = spec.get("pinnable", False)
            # sort_order is NOT refreshed. It became user-owned when Settings
            # got the menu-order controls: re-asserting the seeded value here
            # meant every redeploy silently threw away the order the owner had
            # arranged, and a restart is not a thing they should have to undo.
            # New sections still get their seeded position at creation.
            # config carries a link section's target; refreshed like any other
            # structural field so changing the URL in the seed actually lands.
            if spec.get("config"):
                row.config = spec["config"]
        sections[spec["slug"]] = row
    session.flush()

    # --- runtime settings (env values are first-boot defaults ONLY)
    defaults: dict[str, Any] = {
        "home_lat": settings.home_lat,
        "home_lon": settings.home_lon,
        "home_label": settings.home_label,
        "home_zip": settings.home_zip,
        "default_radius_mi": settings.default_radius_mi,
        "hurricane_promote_at": settings.hurricane_promote_at,
        # How long anything archived -- a note, a removed attachment, a deleted
        # file on the NAS -- is kept before it is purged for good.
        "archive_days": 90,
        # Delivery target for alerts. Self-hosted ntfy.
        "notify_channel": "ntfy",
        "notify_target": "",
        "notify_enabled": False,
    }
    for key, value in defaults.items():
        if session.get(KVSetting, key) is None:
            session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
            counts["settings"] += 1

    # --- the human actor. Named keys need someone to speak as; this is the
    # one identity that always exists, so a fresh install's first API key
    # doesn't have to invent a person first.
    # Its handle is stored in kv_setting['owner_handle']; an install that
    # already has one (or a human actor, via migration 38) keeps it.
    owner_row = session.get(KVSetting, actors_svc.OWNER_KEY)
    if owner_row is None:
        first_human = next(
            (a for a in session.scalars(select(Actor).order_by(Actor.id))
             if not actors_svc.is_agent(a)),
            None,
        )
        if first_human is None:
            name = (settings.owner_name or "").strip() or "Owner"
            first_human = Actor(
                handle=actors_svc.suggest_handle(session, name),
                display_name=name, kind="human",
            )
            session.add(first_human)
        session.add(KVSetting(
            key=actors_svc.OWNER_KEY, value=first_human.handle, updated_at=utcnow(),
        ))
        counts["settings"] += 1
    elif session.scalar(select(Actor).where(Actor.handle == owner_row.value)) is None:
        name = (settings.owner_name or "").strip() or "Owner"
        session.add(Actor(handle=str(owner_row.value), display_name=name, kind="human"))

    session.commit()
    log.info("seed complete: %s", counts)
    return counts
