"""Slice 17D: the weather badge is always a refresh button, and a page
reload actually refreshes.

The owner, in his own words: "On weather it says 'using cached version'. it
should update to 'click to refresh' when it's ready. The cache and the
click to refresh should say when the cache is from." Then, after 16D shipped
a version of that: "the updated x works good but this should be clickable to
refresh the page. Also it doesn't clear when you manually refresh the page."

Three things changed:

1. weather_cache_badge.html is a `<button>` in all three states (fresh,
   expired, failed) -- a plain `<span>` for "fresh" used to read as dead
   text. Same `hx-post`/`hx-target="this"`/`hx-swap="outerHTML"` throughout.

2. A badge rendered past the TTL carries `hx-trigger="load delay:300ms,
   click"` instead of `hx-trigger="click"` -- `get_weather_assessment` ->
   `fetch_with_cache` (weather.py) answers a page render from the stale row
   on purpose and kicks a background refetch this same request's own badge
   can't see land in time, so a plain browser reload used to repaint the
   identical stale badge forever. `load` gives it one shot at fixing that
   itself, ~300ms after landing in the DOM.

3. `POST /ui/weather/refresh` (weather_refresh_response.html) now replies
   with the badge PLUS out-of-band tails for everything else on the page
   `current_storms` feeds -- the storm cards (wx_storms.html), the Watching
   panel (wx_watching.html), and the storm banner wherever else it's sitting
   (Overview's `#storm-banner-slot`) -- so "refresh the page" is true in
   substance, not just the timestamp. `force_refresh_current_storms` also
   now shares `fetch_with_cache`'s own in-flight marker so a click landing
   mid-background-refresh doesn't fire a second live request at NHC.

Moved here from tests/test_phase171_delete_colour_weather.py, which shipped
the first (span-that-becomes-a-button) version of this badge under 16D --
see that module's own docstring, point 3.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete

from app.models import WeatherCache, utcnow
from app.services import weather
from app.util import ensure_utc

MARK = "p177"


def _seed_cache(session, key, *, age_s, ttl_s=900, payload='{"activeStorms": []}'):
    session.execute(delete(WeatherCache).where(WeatherCache.key == key))
    session.add(WeatherCache(key=key, payload=payload, ttl_s=ttl_s, fetched_at=utcnow() - timedelta(seconds=age_s)))
    session.commit()


def _hx(client, method, url, **kw):
    kw.setdefault("headers", {})["HX-Request"] = "true"
    return getattr(client, method)(url, follow_redirects=False, **kw)


def _fake_assessment(*, cache, **overrides):
    base = {
        "available": True, "stale": False,
        "cache": cache,
        "server_time": utcnow().isoformat(),
        "storms": [], "developments": [], "invests": [], "distant_storms": [],
        "outlook": {"available": False, "stale": False, "graphic": None, "page": None,
                    "basin_label": "", "basin": "atl"},
        "outlooks": [], "active_basins": ["atl"],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {"available": False},
        "allergens": {"available": False, "pollen": None, "air": None, "stale": False},
    }
    base.update(overrides)
    return base


# --------------------------------------------------------- 1 & 2. the badge


def test_cache_badge_info_reports_expired_only_past_the_ttl(session):
    _seed_cache(session, f"{MARK}:a", age_s=100, ttl_s=900)
    info = weather.cache_badge_info(session, f"{MARK}:a")
    assert info["expired"] is False
    assert info["fetched_at"] is not None

    _seed_cache(session, f"{MARK}:a", age_s=1000, ttl_s=900)
    info = weather.cache_badge_info(session, f"{MARK}:a")
    assert info["expired"] is True


def test_cache_badge_info_with_no_row_reports_expired_and_no_time(session):
    info = weather.cache_badge_info(session, f"{MARK}:never-fetched")
    assert info == {"fetched_at": None, "ttl_s": None, "expired": True}


def test_weather_page_shows_a_button_within_the_ttl_with_click_only_trigger(client, monkeypatch):
    cache = {"fetched_at": (utcnow() - timedelta(minutes=5)).isoformat(), "ttl_s": 900, "expired": False}
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=cache),
    )
    html = client.get("/weather").text
    assert "updated" in html and "5m ago" in html
    tag_start = html.rindex("<button", 0, html.index('class="stale-badge weather-cache-badge"'))
    badge = html[tag_start: html.index(">", tag_start) + 1]
    # Fresh (17D): still a real button -- every state is, now -- but only
    # click can do anything about it; there's nothing a page load needs to
    # fix, so no `load` in its trigger.
    assert badge.startswith("<button")
    assert 'hx-trigger="click"' in badge


def test_weather_page_shows_a_load_and_click_trigger_past_the_ttl(client, monkeypatch):
    cache = {"fetched_at": (utcnow() - timedelta(hours=2)).isoformat(), "ttl_s": 900, "expired": True}
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=cache),
    )
    html = client.get("/weather").text
    assert '<button type="button" class="stale-badge weather-cache-badge"' in html
    assert 'hx-post="/ui/weather/refresh"' in html
    assert 'hx-trigger="load delay:300ms, click"' in html
    assert "data from" in html and "2h ago" in html


def test_storm_banner_carries_the_same_badge_wording(client, monkeypatch):
    cache = {"fetched_at": (utcnow() - timedelta(hours=2)).isoformat(), "ttl_s": 900, "expired": True}
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(
            cache=cache, promote=True, overall_threat="high",
            storms=[{"name": "Testine", "classification": "TS", "intensity_kt": 60,
                     "closest_mi": 80, "effective_mi": 40, "lead_hours": 24,
                     "threat_level": "high"}],
        ),
    )
    r = client.get("/ui/weather/banner")
    assert 'hx-post="/ui/weather/refresh"' in r.text
    assert 'hx-trigger="load delay:300ms, click"' in r.text
    assert "data from" in r.text and "2h ago" in r.text


def test_the_local_time_title_is_escaped(client, monkeypatch):
    # local_time renders plain text, but the title attribute still has to
    # survive Jinja's autoescape round-trip without breaking the tag -- a
    # regression here would show up as a quote mark closing the attribute
    # early rather than as a failed assertion, so check the tag parses as
    # one attribute, not that any particular character is missing.
    cache = {"fetched_at": (utcnow() - timedelta(minutes=5)).isoformat(), "ttl_s": 900, "expired": False}
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=cache),
    )
    html = client.get("/weather").text
    tag_start = html.rindex("<button", 0, html.index('class="stale-badge weather-cache-badge"'))
    badge = html[tag_start: html.index(">", tag_start) + 1]
    assert badge.count('title="') == 1
    assert "&#34;" not in badge and '\\"' not in badge


# ---------------------------------------------------- 3. the refresh route


def test_force_refresh_updates_the_row_on_success(session, monkeypatch):
    _seed_cache(session, "current_storms", age_s=2000, ttl_s=900, payload="old")
    monkeypatch.setattr(weather, "_fetch_live", lambda url, headers: '{"activeStorms": []}')
    ok = weather.force_refresh_current_storms(session)
    session.commit()
    assert ok is True
    row = session.get(WeatherCache, "current_storms")
    assert row.payload == '{"activeStorms": []}'
    assert (utcnow() - ensure_utc(row.fetched_at)).total_seconds() < 5


def test_force_refresh_leaves_the_old_row_on_failure(session, monkeypatch):
    _seed_cache(session, "current_storms", age_s=2000, ttl_s=900, payload="old-but-good")

    def _boom(url, headers):
        raise RuntimeError("upstream is down")

    monkeypatch.setattr(weather, "_fetch_live", _boom)
    ok = weather.force_refresh_current_storms(session)
    session.commit()
    assert ok is False
    row = session.get(WeatherCache, "current_storms")
    assert row.payload == "old-but-good"


def test_force_refresh_does_not_double_fetch_while_one_is_in_flight(session, monkeypatch):
    """(17D) A click landing while fetch_with_cache's own background thread
    is already refreshing this exact key must not fire a second live
    request -- it reports success and leaves the in-flight fetch alone."""
    calls = []
    monkeypatch.setattr(weather, "_fetch_live", lambda url, headers: calls.append(1) or '{"activeStorms": []}')
    weather._refresh_in_flight.add("current_storms")
    try:
        ok = weather.force_refresh_current_storms(session)
    finally:
        weather._refresh_in_flight.discard("current_storms")
    assert ok is True
    assert calls == []


def test_refresh_route_updates_the_badge_and_marks_it_click_only_again(client, monkeypatch):
    old_cache = {"fetched_at": (utcnow() - timedelta(hours=2)).isoformat(), "ttl_s": 900, "expired": True}
    new_cache = {"fetched_at": utcnow().isoformat(), "ttl_s": 900, "expired": False}
    monkeypatch.setattr("app.routers.ui.weather_svc.force_refresh_current_storms", lambda session: True)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=new_cache),
    )
    r = _hx(client, "post", "/ui/weather/refresh")
    assert r.status_code == 200
    assert "just now" in r.text or "updated" in r.text
    assert "refresh failed" not in r.text
    assert 'hx-trigger="click"' in r.text  # fresh again -- load would be pointless now
    assert "load delay" not in r.text


def test_refresh_route_reports_failure_and_keeps_the_old_time(client, monkeypatch):
    old_iso = (utcnow() - timedelta(hours=2)).isoformat()
    old_cache = {"fetched_at": old_iso, "ttl_s": 900, "expired": True}
    monkeypatch.setattr("app.routers.ui.weather_svc.force_refresh_current_storms", lambda session: False)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=old_cache),
    )
    r = _hx(client, "post", "/ui/weather/refresh")
    assert r.status_code == 200
    assert "refresh failed" in r.text
    assert "2h ago" in r.text or "2h" in r.text  # the OLD time, still shown
    assert "<button" in r.text  # another try is offered, not a dead end


def test_refresh_route_failure_reply_never_carries_a_load_trigger(client, monkeypatch):
    """(17D bugfix) A failed refresh's own reply is STILL past its TTL --
    `cache.expired` is true -- but giving it `hx-trigger="load delay:300ms,
    click"` anyway would retry itself 300ms after landing via THIS SAME
    outerHTML swap, and again after the next failure, forever, for as long
    as the page stayed open: htmx's `load` fires on any element newly
    inserted into the DOM, not only on a fresh page GET. A failure must stay
    click-only no matter how expired the cache it's reporting on is."""
    old_cache = {"fetched_at": (utcnow() - timedelta(hours=2)).isoformat(), "ttl_s": 900, "expired": True}
    monkeypatch.setattr("app.routers.ui.weather_svc.force_refresh_current_storms", lambda session: False)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=old_cache),
    )
    r = _hx(client, "post", "/ui/weather/refresh")
    assert r.status_code == 200
    assert "refresh failed" in r.text
    assert 'hx-trigger="click"' in r.text
    assert "load delay" not in r.text


def test_refresh_route_reply_carries_oob_tails_for_storms_and_watching_and_banner(client, monkeypatch):
    old_cache = {"fetched_at": (utcnow() - timedelta(hours=2)).isoformat(), "ttl_s": 900, "expired": True}
    monkeypatch.setattr("app.routers.ui.weather_svc.force_refresh_current_storms", lambda session: True)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(
            cache=old_cache, promote=True, overall_threat="high",
            storms=[{"name": "Testine", "classification": "TS", "intensity_kt": 60,
                     "closest_mi": 80, "effective_mi": 40, "lead_hours": 24,
                     "threat_level": "high"}],
            developments=[{"name": "Invest 90L", "storm_id": "90L", "threat_level": "low",
                           "saffir": None, "classification": None, "closest_mi": None,
                           "lead_hours": None, "advisory_url": None, "basin_label": ""}],
        ),
    )
    r = _hx(client, "post", "/ui/weather/refresh")
    assert r.status_code == 200
    # The storm card, out-of-band.
    assert 'id="wx-storms"' in r.text
    assert "Testine" in r.text
    # The Watching panel, out-of-band.
    assert 'id="wx-watching"' in r.text
    assert "Invest 90L" in r.text
    assert 'hx-swap-oob="true"' in r.text
    # The storm banner slot, out-of-band with an innerHTML swap so Overview's
    # own hx-get/hx-trigger poll on that div survives the swap.
    assert 'id="storm-banner-slot" hx-swap-oob="innerHTML"' in r.text
    assert "storm-banner" in r.text


def test_refresh_route_reply_clears_watching_panel_when_nothing_is_left_to_watch(client, monkeypatch):
    new_cache = {"fetched_at": utcnow().isoformat(), "ttl_s": 900, "expired": False}
    monkeypatch.setattr("app.routers.ui.weather_svc.force_refresh_current_storms", lambda session: True)
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_assessment(cache=new_cache),
    )
    r = _hx(client, "post", "/ui/weather/refresh")
    assert r.status_code == 200
    assert 'id="wx-watching" hx-swap-oob="true" hidden' in r.text
