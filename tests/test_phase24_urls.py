"""Page URLs are one segment: /notes, not /s/notes.

The whole risk of that change is route shadowing. Starlette matches in
registration order with no static-beats-dynamic precedence, so a bare
"/{slug}" declared anywhere above a literal path silently swallows it -- and
the symptom is not an error, it is a 404 from a section lookup that had no
business running. These tests exist to catch that the next time somebody adds a
route to ui.py without noticing where section_page sits.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import RESERVED_SLUGS, Section


def test_every_section_is_reachable_at_its_bare_slug(client, session):
    for section in session.scalars(select(Section).where(Section.enabled.is_(True))).all():
        if section.kind == "overview":
            continue   # served at "/"
        r = client.get(f"/{section.slug}", follow_redirects=False)
        assert r.status_code in (200, 307), f"/{section.slug} returned {r.status_code}"


def test_the_old_prefixed_urls_are_gone(client):
    for path in ("/s/notes", "/s/weather", "/s/settings"):
        assert client.get(path).status_code == 404, f"{path} still resolves"


@pytest.mark.parametrize("path", ["/favicon.ico", "/api-docs", "/api-docs.md", "/llms.txt"])
def test_literal_paths_are_not_swallowed_by_the_slug_route(client, path):
    """The regression this file exists for. /favicon.ico is the one that bit:
    a browser requests it on every page load without being told to, and
    section_page(slug="favicon.ico") answers a perfectly confident 404."""
    r = client.get(path)
    assert r.status_code == 200, f"{path} was shadowed by /{{slug}}"


def test_the_favicon_is_actually_an_icon_not_a_404_page(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert "section not found" not in r.text
    assert len(r.content) > 0


def test_the_openapi_schema_still_resolves(client):
    """Registered by FastAPI itself before ui.router, so first-match-wins
    already protects it -- asserted anyway, because "already protected" is a
    property of registration order that a refactor can quietly change."""
    assert client.get("/openapi.json").status_code == 200


def test_no_seeded_slug_collides_with_a_reserved_path(client, session):
    slugs = {s.slug for s in session.scalars(select(Section)).all()}
    assert not (slugs & RESERVED_SLUGS), f"reserved slug in use: {slugs & RESERVED_SLUGS}"


def test_unknown_slug_still_404s(client):
    assert client.get("/definitely-not-a-section").status_code == 404


def test_nav_links_point_at_the_bare_slug(client):
    html = client.get("/").text
    assert 'href="/notes"' in html
    assert 'href="/s/' not in html


def test_an_inline_tag_links_to_the_new_notes_url(client):
    """markdown.py builds this href itself, so it does not move when the
    templates do -- it was missed by the first sweep for exactly that reason."""
    from app.services.markdown import render

    assert 'href="/notes?tag=warehouse"' in render("filed under #warehouse")


def test_every_seeded_section_icon_has_a_rule(session):
    """A section whose icon has no CSS rule renders as the fallback dot, which
    looks like a bug and is invisible in every test that only checks status
    codes. Notes shipped that way for a while before anyone noticed."""
    import re
    from pathlib import Path

    css = Path("app/static/app.css").read_text()
    defined = set(re.findall(r'\.nav-icon\[data-icon="([^"]+)"\]', css))
    used = {s.icon for s in session.scalars(select(Section)).all()}
    assert used <= defined, f"no icon rule for: {sorted(used - defined)}"


def test_the_version_the_app_reports_matches_the_package(client):
    """These disagreed for a while -- the package said 0.1.0 while the app
    said 1.3.0 -- and the release got tagged off the wrong one."""
    import tomllib
    from pathlib import Path

    from app.version import APP_VERSION

    declared = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    assert declared == APP_VERSION
    assert client.get("/api/v1/version").json()["version"] == APP_VERSION


def test_no_section_kind_renders_a_blank_page(client, session):
    """Section.kind drives dispatch and used to default to "listings", a kind
    nothing handles any more -- a row created without one would have rendered
    nothing at all rather than the stub that says so."""
    from app.models import Section

    handled = {"overview", "weather", "wrap", "posts", "notes", "files",
               "bookmarks", "projects", "lists", "link", "settings", "docs", "stub"}
    for section in session.scalars(select(Section)).all():
        assert section.kind in handled, f"{section.slug} has unhandled kind {section.kind}"
    assert Section.__table__.c.kind.default.arg in handled
