"""Menu order, and the mark-seen actions the sidebar badges are built from.

Sections are DB rows, so their order is data rather than code -- which is why
reordering lives here and not in a template.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Section


def mark_section_seen(session: Session, section_id: int) -> int:
    """Nothing on a section is 'unread' any more now that the scouting sections
    are gone. Kept as the
    one place a future badge would hook into, and as the endpoint the sidebar's
    mark-seen button already posts to."""
    return 0


def mark_all_seen(session: Session) -> int:
    return 0


def ordered_sections(session: Session) -> list[Section]:
    return list(session.scalars(select(Section).order_by(Section.sort_order, Section.id)).all())


def reorder_sections(session: Session, slugs: list[str]) -> bool:
    """Set menu order from a full list of slugs, front to back.

    Takes the whole order rather than a "moved X to position N" instruction: a
    drag knows the resulting arrangement and nothing else, and rebuilding from
    the result means a dropped or duplicated slug can't leave the menu in a
    state no drag could have produced.

    Anything the caller omitted keeps its relative order and follows on the end,
    so a stale page that doesn't know about a newly added section can't delete
    it from the menu by saving.
    """
    known = {s.slug: s for s in ordered_sections(session)}
    seen: list[str] = []
    for slug in slugs:
        if slug in known and slug not in seen:
            seen.append(slug)
    if not seen:
        return False

    trailing = [slug for slug in known if slug not in seen]
    for i, slug in enumerate(seen + trailing):
        known[slug].sort_order = (i + 1) * 10
    session.flush()
    return True


def move_section(session: Session, slug: str, direction: str) -> bool:
    """Swap a section with its neighbour in menu order.

    Swapping two rows' sort_order (rather than renumbering everything) keeps the
    operation to two writes and can't disturb anything the user didn't touch.
    The list is re-normalised to 10, 20, 30... first so that ties or duplicate
    values from a hand-edited database can't make "up" a no-op.
    """
    sections = ordered_sections(session)
    for i, section in enumerate(sections):
        section.sort_order = (i + 1) * 10

    index = next((i for i, s in enumerate(sections) if s.slug == slug), None)
    if index is None:
        return False

    target = index - 1 if direction == "up" else index + 1
    if target < 0 or target >= len(sections):
        return False   # already at the end; not an error, just nothing to do

    a, b = sections[index], sections[target]
    a.sort_order, b.sort_order = b.sort_order, a.sort_order
    session.flush()
    return True
