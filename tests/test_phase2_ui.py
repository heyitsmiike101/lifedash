"""Phase 2 gate: the shell renders and every nav entry resolves.

The review loop this file used to cover (verdict -> card + OOB badge, undo,
pagination, filters) left with the scouting sections in v11.
"""

from __future__ import annotations

from sqlalchemy import select

from app.models import Section


# --------------------------------------------------------------------- shell


def test_overview_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Life Dash" in r.text
    assert "home-card" in r.text
    assert 'href="/notes"' in r.text
    assert 'href="/posts"' in r.text


def test_every_nav_entry_resolves(client, session):
    """A sidebar link that 404s is the one breakage a user notices immediately.
    Driven off the actual Section rows rather than a hardcoded list, so a
    section added later is covered without touching this test."""
    for section in session.scalars(select(Section).where(Section.enabled.is_(True))).all():
        if section.kind in ("overview", "link"):
            continue   # "/" and an external redirect, neither is a page here
        r = client.get(f"/{section.slug}", follow_redirects=False)
        assert r.status_code in (200, 307), f"{section.slug} returned {r.status_code}"


def test_unknown_section_404s(client):
    assert client.get("/does-not-exist").status_code == 404


def test_the_retired_sections_are_gone(client):
    for slug in ("shopping", "realestate", "jobs"):
        assert client.get(f"/{slug}").status_code == 404


def test_no_inline_onclick_handlers(client):
    """Regression: an earlier draft built onclick="...{{ x|tojson }}..." handlers.
    tojson emits raw double-quoted JSON meant for <script> bodies -- embedded in
    a double-quoted HTML attribute, its first quote closes the attribute early
    and corrupts the rest of the tag. It only ever showed up as a browser
    console SyntaxError, so check the markup shape directly."""
    for path in ("/", "/notes", "/settings", "/posts"):
        assert "onclick=" not in client.get(path).text, path
