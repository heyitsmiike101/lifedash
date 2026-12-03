"""Service worker route protection (slice 1B): the sw.js route at root needs
a reserved slug to prevent a Section from shadowing it.
"""

from __future__ import annotations

from app.models import RESERVED_SLUGS


def test_sw_js_is_in_reserved_slugs():
    """The service worker lives at /sw.js (root level); a section slugged
    "sw.js" would shadow it, so it is in the denylist."""
    assert "sw.js" in RESERVED_SLUGS


def test_service_worker_returns_200_with_javascript_content_type(client):
    """The /sw.js route serves the offline shell with the right content type
    and cache headers (no immutable in Cache-Control to allow updates)."""
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/javascript"
    # Ensure Cache-Control does not carry "immutable" (the service worker can change)
    cache_control = r.headers.get("cache-control", "")
    assert "immutable" not in cache_control
