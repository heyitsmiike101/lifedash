"""Phase 5 gate: location changes land and flow into weather, the Settings page
stays display-only, notification delivery is API-configurable, and the docs
pages render.

The category-edit and query-approval halves of this file left with the scouting
sections in v11.
"""

from __future__ import annotations

from app.models import KVSetting
from app.services import location, notify


# ------------------------------------------------------------------ location


def test_get_location_reflects_seeded_home(client):
    """Against config, not against a literal. This asserted the coordinates
    themselves, which made it a test OF the default rather than of the
    seeding -- so changing the shipped default (it used to be somebody's
    house, which is not a thing to publish) broke it for no reason."""
    from app.config import settings

    r = client.get("/api/v1/settings/location")
    assert r.status_code == 200
    body = r.json()
    assert body["lat"] == settings.home_lat
    assert body["lon"] == settings.home_lon


def test_location_change_flows_into_weather_assessment(client, session, monkeypatch):
    """The gate's other half: a subsequent weather call must use the NEW
    coordinates, not stale ones -- home_coords is resolved fresh every call,
    so this is really confirming no module-level caching crept in."""
    from app.services import weather

    seen_coords = []
    original = weather.assess_track

    def spy(track, home_lat, home_lon, now):
        seen_coords.append((home_lat, home_lon))
        return original(track, home_lat, home_lon, now)

    monkeypatch.setattr(weather, "assess_track", spy)
    monkeypatch.setattr(weather, "fetch_with_cache", lambda *a, **kw: (
        '{"activeStorms": [{"id": "x", "name": "Test", "classification": "TS", '
        '"intensity": "40", "pressure": "1000", "latitudeNumeric": 35.2257, '
        '"longitudeNumeric": -77.9447, "movementDir": 0, "movementSpeed": 5, '
        '"lastUpdate": "2026-07-21T00:00:00.000Z", "forecastAdvisory": {}}]}',
        False, True,
    ))

    client.patch("/api/v1/settings/location", json={"lat": 30.0, "lon": -80.0})
    client.get("/api/v1/weather/current")

    assert seen_coords, "assess_track was never called"
    assert seen_coords[-1] == (30.0, -80.0)


def test_geocode_endpoint_404s_on_unresolvable_zip(client, monkeypatch):
    monkeypatch.setattr(location, "geocode_zip", lambda zip_code: None)
    r = client.get("/api/v1/settings/geocode?zip=00000")
    assert r.status_code == 404


def test_geocode_endpoint_success(client, monkeypatch):
    monkeypatch.setattr(
        location, "geocode_zip",
        lambda zip_code: {"lat": 34.23, "lon": -77.94, "display_name": "Wilmington, NC"},
    )
    r = client.get("/api/v1/settings/geocode?zip=28401")
    assert r.status_code == 200
    assert r.json()["lat"] == 34.23


def test_settings_location_form_geocode_and_save(client, session, monkeypatch):
    monkeypatch.setattr(
        location, "geocode_zip",
        lambda zip_code: {"lat": 27.5, "lon": -81.5, "display_name": "Test City, FL"},
    )
    r = client.post(
        "/ui/settings/location",
        data={"action": "geocode_and_save", "zip": "33801", "lat": "", "lon": "",
              "label": "", "default_radius_mi": "60"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = client.get("/api/v1/settings/location").json()
    assert loc["lat"] == 27.5
    assert loc["label"] == "Test City, FL"
    assert loc["default_radius_mi"] == 60


def test_settings_location_form_geocode_failure_does_not_save(client, monkeypatch):
    monkeypatch.setattr(location, "geocode_zip", lambda zip_code: None)
    before = client.get("/api/v1/settings/location").json()
    r = client.post(
        "/ui/settings/location",
        data={"action": "geocode_and_save", "zip": "00000", "lat": "", "lon": "",
              "label": "", "default_radius_mi": "50"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "location_error" in r.headers["location"]
    after = client.get("/api/v1/settings/location").json()
    assert after == before  # nothing changed



# ---------------------------------------------------------------- settings page


def test_settings_page_is_location_only(client):
    """The dashboard displays what an agent files; it is not a second place to
    configure the agent. Home location is the one exception -- it's a fact about
    the user, not about a search, and it drives distance and hurricane math
    app-wide. Everything else's absence is the assertion."""
    r = client.get("/settings")
    assert r.status_code == 200

    # Location survives -- as an htmx post, since a real form submission from a
    # plain-HTTP page draws the browser's "not secure" interstitial.
    assert 'hx-post="/ui/settings/location"' in r.text
    assert 'method="post"' not in r.text

    assert "/ui/settings/category/" not in r.text
    assert "Searches" not in r.text


def test_removed_settings_routes_are_gone(client):
    """A stale bookmark or a half-migrated template must 404/405, not silently
    hit a route that still mutates something behind the UI's back."""
    for path in (
        "/ui/settings/items/add",
        "/ui/settings/category/kayaks-p5",
        "/ui/settings/queries/1/approve",
        "/ui/settings/notify",
    ):
        r = client.post(path, data={}, follow_redirects=False)
        assert r.status_code == 404, f"{path} still routes ({r.status_code})"


# --------------------------------------------------------------- notifications


def test_quiet_hours_wrap_past_midnight():
    """[22, 7] has to mean 10pm-7am, not "never" -- the naive start <= h < end
    comparison silently suppresses nothing at all for a wrapping range."""
    assert notify._in_quiet_hours([22, 7], 23) is True
    assert notify._in_quiet_hours([22, 7], 3) is True
    assert notify._in_quiet_hours([22, 7], 12) is False
    assert notify._in_quiet_hours([9, 17], 12) is True
    assert notify._in_quiet_hours([9, 17], 20) is False
    assert notify._in_quiet_hours(None, 12) is False
    assert notify._in_quiet_hours([8, 8], 8) is False


def test_notify_records_a_row_even_when_it_cannot_send(client, session):
    """A missing alert has to be diagnosable afterwards. Suppressed is a
    RESULT, not a silence."""
    from app.models import Notification
    from sqlalchemy import select

    notify.notify(session, title="something happened")
    session.commit()

    row = session.scalars(select(Notification)).all()[-1]
    assert row.status == "suppressed"
    assert "not configured" in row.reason


def test_notify_settings_are_configurable_over_the_api(client, session):
    """Delivery used to be settable only through a form on the Settings page.
    That page is display-only now, so the API has to carry it -- otherwise
    removing the form would have left ntfy permanently stuck at whatever value
    happened to be in the database."""
    r = client.patch(
        "/api/v1/settings/notify",
        json={"enabled": True, "target": "http://10.11.12.54:8090/lifedash-deals"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is True
    assert r.json()["target"] == "http://10.11.12.54:8090/lifedash-deals"

    session.expire_all()
    assert session.get(KVSetting, "notify_target").value == (
        "http://10.11.12.54:8090/lifedash-deals"
    )

    # A partial update leaves the other field alone.
    r = client.patch("/api/v1/settings/notify", json={"enabled": False})
    assert r.json()["enabled"] is False
    assert r.json()["target"] == "http://10.11.12.54:8090/lifedash-deals"

    assert client.get("/api/v1/settings/notify").json()["channel"] == "ntfy"


# ------------------------------------------------------------------------ docs


def test_api_docs_html_page(client):
    r = client.get("/api-docs")
    assert r.status_code == 200
    assert "## Posts" in r.text or ">Posts<" in r.text
    assert "/api/v1/posts" in r.text


def test_markdown_to_html_merges_wrapped_lines_into_one_paragraph():
    """Regression: the first version treated every source line (wrapped for
    readability in the markdown SOURCE) as its own separate <p>, rendering as
    a choppy, oddly-double-spaced stack of one-line paragraphs instead of
    normally-flowing prose. Caught by actually looking at the rendered page,
    not by a test -- there wasn't one until now."""
    from app.services.docs_content import markdown_to_html

    md = "This is one\nparagraph that wraps\nacross three source lines.\n\nA second paragraph."
    html = markdown_to_html(md)
    assert html.count("<p>") == 2
    assert "<p>This is one paragraph that wraps across three source lines.</p>" in html
    assert "<p>A second paragraph.</p>" in html


def test_markdown_to_html_merges_multiline_list_items_before_inline_formatting():
    """Deeper version of the same bug, one level down: a list item's indented
    continuation lines must be joined BEFORE bold/code-span regexes run once
    on the whole item -- otherwise a `code span` or **bold** that happens to
    wrap across the line break can never find its closing marker on either
    half, and renders as a stray literal backtick/asterisk. Caught by looking
    at the real rendered docs page: "action: "duplicate"`," showed a bare
    trailing backtick where a code span should have closed cleanly."""
    from app.services.docs_content import markdown_to_html

    md = (
        "- **`POST /listings` is safe to retry.** Idempotency key is `(source,\n"
        "  external_id)`. Re-posting returns `action: \"duplicate\"`,\n"
        "  never a second row.\n"
    )
    html = markdown_to_html(md)
    assert html.count("<li>") == 1
    assert "`" not in html, "a raw backtick leaking through means a code span never closed"
    assert "<code>POST /listings</code>" in html
    assert "<code>(source, external_id)</code>" in html
    # html.escape() turns `"` into `&quot;` -- correct HTML, renders identically
    # in a browser, just not a literal `"` character in the raw markup.
    assert "<code>action: &quot;duplicate&quot;</code>" in html


def test_api_docs_markdown(client):
    r = client.get("/api-docs.md")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    assert "/api/v1/posts" in r.text


def test_llms_txt(client):
    r = client.get("/llms.txt")
    assert r.status_code == 200
    assert "## Endpoints" in r.text


def test_the_docs_no_longer_describe_the_retired_api(client):
    """The docs are what an agent reads cold. A leftover /listings example is
    worse than no docs: it sends a run at an endpoint that 404s.

    /api/v1/manifest used to be on this denylist too, back when it named a
    route that didn't exist -- slice 6F added the real thing (see
    routers/agent.py::manifest), so it belongs in the docs now, not out."""
    text = client.get("/api-docs.md").text
    for gone in ("/api/v1/listings", "/api/v1/categories", "/api/v1/jobs",
                 "/api/v1/queries"):
        assert gone not in text, f"docs still describe {gone}"


def test_docs_are_reachable_from_settings_not_the_sidebar(client):
    """The docs moved out of the nav. /api-docs stays canonical and served --
    only the sidebar row went -- so Settings has to carry the link or the docs
    become unreachable from the UI entirely."""
    settings_page = client.get("/settings")
    assert 'href="/api-docs"' in settings_page.text

    home = client.get("/")
    assert 'href="/api-docs"' not in home.text
    assert "API Docs" not in home.text

    assert client.get("/api-docs").status_code == 200


def test_every_curl_example_in_the_docs_carries_valid_json():
    """These are copied and run by agents, so a mangled example is a broken
    request somewhere else. The research-briefing block used single backslashes
    inside an f-string, which turned its `\\n` escapes into real newlines --
    a raw newline inside a JSON string is a syntax error, so the one example a
    scheduled run would reach for was the one that could not be sent."""
    import json
    import re

    from app.services.docs_content import API_DOCS_MARKDOWN

    payloads = re.findall(r"-d '(\{.*?\})'", API_DOCS_MARKDOWN, re.S)
    assert payloads, "no curl payloads found -- has the format changed?"
    for payload in payloads:
        json.loads(payload)   # raises, naming the offending example


def test_the_docs_call_the_feed_posts_and_keep_the_endpoint(client):
    """Only the page title changed. An agent that reads the docs has to come
    away knowing the path did not move with it."""
    text = client.get("/api-docs.md").text
    assert "## Posts -- the general channel" in text
    assert "/api/v1/posts" in text
