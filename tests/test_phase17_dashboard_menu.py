"""Phase 17 gate: menu ordering, the Dashboard composite, and allergens.

The property that matters most: the Dashboard is composed FROM the sections, in
their order, so reordering the menu reorders the page and a new section appears
with no template edit. If that ever regresses into a hardcoded running order,
the setting silently stops meaning anything.
"""

from __future__ import annotations

from sqlalchemy import select

from app.models import Section
from app.services import weather
from app.services.overview import move_section, ordered_sections


def _order(client):
    """Sidebar order as it actually renders, by slug.

    As of slice 18A a fresh install's phone bar already has an overflow
    (see test_phase176_phone_menu.py) -- an unpinned section's own row
    renders TWICE (the always-present main-list copy app.css hides on a
    phone, plus a second copy nested inside the trailing "More" `<details>`,
    itself inside the SAME `<ul id="nav-list">`; see
    partials/nav_list.html's own `render()` macro). `html.index("</ul>")`
    alone would stop at the nested `nav-more-menu`'s own closing tag, and a
    plain `findall` would then report the More copies too, right after
    `settings` -- deduping by first occurrence recovers the single, real
    menu order (settings still last) regardless of whether anything is
    currently unpinned.
    """
    import re
    html = client.get("/").text
    nav = html[html.index('class="nav-list"'):html.index("</ul>")]
    return list(dict.fromkeys(re.findall(r'data-slug="([^"]+)"', nav)))


# --------------------------------------------------------------- menu order


def test_settings_is_last_in_the_menu(client):
    order = _order(client)
    assert order[-1] == "settings"


def test_settings_is_pinned_to_the_foot_of_the_rail(client):
    """Last in the list isn't the same as at the bottom of the sidebar -- it was
    sitting with the content sections and a gap beneath it."""
    html = client.get("/").text
    settings_li = html[html.rindex("<li", 0, html.index('data-slug="settings"')):]
    assert "is-bottom" in settings_li[:200]


def test_the_homepage_is_not_in_the_sidebar(client, session):
    """The row still exists -- Settings' menu order is built from it -- but the
    rail lists the pages it summarises, and the title at the top is the way
    back to it, the way it is on every site."""
    row = session.scalar(select(Section).where(Section.slug == "overview"))
    assert row is not None

    html = client.get("/notes").text
    rail = html[html.index('class="sidebar"'):html.index("</nav>")]
    assert 'data-slug="overview"' not in rail
    assert 'data-slug="notes"' in rail
    assert '<div class="brand"><a href="/">' in html


def test_moving_a_section_changes_the_sidebar(client, session):
    before = _order(client)
    weather_at = before.index("weather")

    client.post("/ui/settings/menu/weather/move", data={"direction": "down"},
                follow_redirects=False)
    after = _order(client)
    assert after.index("weather") == weather_at + 1

    client.post("/ui/settings/menu/weather/move", data={"direction": "up"},
                follow_redirects=False)
    assert _order(client) == before


def test_moving_past_the_end_is_a_no_op_not_an_error(client, session):
    first = ordered_sections(session)[0].slug
    assert move_section(session, first, "up") is False
    session.commit()
    assert ordered_sections(session)[0].slug == first


def test_moving_an_unknown_section_is_false(client, session):
    assert move_section(session, "not-a-section", "down") is False


def test_bad_direction_is_422(client):
    r = client.post("/ui/settings/menu/weather/move", data={"direction": "sideways"})
    assert r.status_code == 422


def test_settings_page_lists_the_menu(client):
    r = client.get("/settings")
    assert "Menu options" in r.text
    assert "/ui/settings/menu/weather/move" in r.text


# ----------------------------------------------------------------- dashboard


def test_dashboard_panels_follow_the_menu_order(client, session):
    """The setting has to actually mean something on this page, not just the
    sidebar -- otherwise reordering is half a feature."""
    html = client.get("/").text
    assert html.index("Weather") < html.index("Posts")

    # Weather -> Bookmarks -> Lists (slice 17F) -> Projects -> Posts: four
    # downs now clears Posts, one more than before Lists sat between
    # Bookmarks and Projects.
    for _ in range(4):
        client.post("/ui/settings/menu/weather/move", data={"direction": "down"},
                    follow_redirects=False)
    reordered = client.get("/").text
    assert reordered.index("Posts") < reordered.index("Weather")

    for _ in range(4):
        client.post("/ui/settings/menu/weather/move", data={"direction": "up"},
                    follow_redirects=False)


def test_the_homepage_shows_the_latest_posts(client):
    """A summary, not the feed: the title and a way in to its thread. The body
    belongs on the page that is for reading it."""
    client.post("/api/v1/posts", json={
        "title": "Dashboard headline test",
        "body": "A gap worth surfacing",
        "tags": ["research-run", "msp"],
        "source": "dailywrap-scout",
        "external_id": "wrap:msp:2026-10-01",
    })
    html = client.get("/").text
    assert "Dashboard headline test" in html
    assert 'href="/posts?post=' in html


def test_the_homepage_has_no_card_for_furniture(client, session):
    """A card per section would mean a card for Settings and for a link out."""
    html = client.get("/").text
    assert 'href="/settings"' in html          # sidebar
    body = html[html.index('class="main"'):]
    assert "home-card" in body
    assert "Situation Room</a>" not in body
    assert ">Settings</a>" not in body


# ----------------------------------------------------------------- allergens


def test_pollen_and_aqi_bands_are_named_not_just_numbered():
    assert weather.pollen_level(2.0) == "Low"
    assert weather.pollen_level(2.7) == "Low-Medium"
    assert weather.pollen_level(11.5) == "High"
    assert weather.pollen_level(None) is None

    assert weather.aqi_level(40) == "Good"
    assert weather.aqi_level(58) == "Moderate"
    assert weather.aqi_level(9999) == "Hazardous"


def test_parse_pollen_reads_todays_index_and_triggers():
    payload = """{"Location": {"DisplayLocation": "Wilmington, NC", "periods": [
        {"Type": "Yesterday", "Index": 2.4, "Triggers": []},
        {"Type": "Today", "Index": 2.7, "Triggers": [{"Name": "Ragweed"}, {"Name": "Grasses"}]},
        {"Type": "Tomorrow", "Index": 3.0, "Triggers": []}]}}"""
    out = weather.parse_pollen(payload)
    assert out["index"] == 2.7
    assert out["level"] == "Low-Medium"
    assert out["triggers"] == ["Ragweed", "Grasses"]
    # Tomorrow is what makes it actionable.
    assert out["tomorrow_index"] == 3.0


def test_parse_pollen_degrades_on_junk():
    """It's an unofficial endpoint -- it can change shape or start returning an
    error page at any time, and that must not take the weather page with it."""
    assert weather.parse_pollen(None) is None
    assert weather.parse_pollen("") is None
    assert weather.parse_pollen("<html>nope</html>") is None
    assert weather.parse_pollen('{"Location": {"periods": []}}') is None


def test_allergens_survive_both_sources_failing(client, session, monkeypatch):
    monkeypatch.setattr(weather, "fetch_with_cache", lambda *a, **kw: (None, True, False))
    out = weather.fetch_allergens(session, 34.23, -77.94, "28401")
    assert out["available"] is False
    assert out["pollen"] is None and out["air"] is None


def test_allergens_work_without_a_zip(client, session, monkeypatch):
    """A peeked location may have no ZIP. AQI is lat/lon based, so it still
    answers; pollen simply isn't offered rather than showing home's."""
    def fake(sess, key, url, ttl, headers=None):
        if "air_quality" in key:
            return '{"current": {"us_aqi": 42, "pm2_5": 5.0, "pm10": 9.0}}', False, True
        raise AssertionError("pollen should not be fetched without a zip")

    monkeypatch.setattr(weather, "fetch_with_cache", fake)
    out = weather.fetch_allergens(session, 34.23, -77.94, None)
    assert out["available"] is True
    assert out["air"]["aqi"] == 42
    assert out["air"]["level"] == "Good"
    assert out["pollen"] is None


def test_weather_page_renders_the_allergen_panel(client, monkeypatch):
    fake = {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [],
                       "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {"available": True, "stale": False, "current": None, "days": []},
        "allergens": {
            "available": True, "stale": False,
            "pollen": {"index": 2.7, "level": "Low-Medium", "triggers": ["Ragweed"],
                       "tomorrow_index": 3.0, "tomorrow_level": "Low-Medium",
                       "place": "Wilmington, NC"},
            "air": {"aqi": 58, "level": "Moderate", "pm2_5": 10.1, "pm10": 11.5},
        },
    }
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: fake)
    r = client.get("/weather")
    assert "Allergens" in r.text
    assert "Low-Medium" in r.text
    assert "Ragweed" in r.text
    assert "58" in r.text and "Moderate" in r.text


# --------------------------------------------- dashboard = the real pages


def test_the_homepage_summarises_the_weather_rather_than_repeating_it(client):
    """It used to render the whole weather body, which made the homepage a
    second copy of the page you were about to open. Now: what it is doing
    outside, and a way through to the rest."""
    home = client.get("/").text
    page = client.get("/weather").text
    for marker in ("Next 24 hours", "Next 7 days", "wx-hours", "wx-days"):
        assert marker in page
        assert marker not in home, f"the homepage is still repeating {marker}"
    assert 'href="/weather"' in home


def test_dashboard_ids_are_unique_per_section(client):
    """Two sections rendering the same partial on one page must not share an
    id, or every htmx target after the first is unaddressable."""
    import re
    html = client.get("/").text
    ids = re.findall(r'\sid="([^"]+)"', html)
    dupes = {i for i in ids if ids.count(i) > 1}
    assert not dupes, f"duplicate ids on the dashboard: {sorted(dupes)}"


def test_dashboard_keeps_the_polling_storm_banner(client):
    """The weather page never had it, so combining the pages would drop the one
    element that refreshes itself while a dashboard sits open all day."""
    html = client.get("/").text
    assert 'hx-get="/ui/weather/banner"' in html
    assert 'hx-trigger="every 300s"' in html


def test_every_card_is_a_way_into_its_page(client):
    html = client.get("/").text
    body = html[html.index('class="main"'):]
    # The right-hand cards link to their pages; the feed's rows link straight
    # to the items (test_phase256_home_feed.py).
    for slug in ("weather", "bookmarks"):
        assert f'href="/{slug}"' in body, f"no way through to {slug}"


def test_no_page_leaks_content_out_of_the_shell(client):
    """An unbalanced tag in a shared partial closes .main early and everything
    after it becomes a child of <body> -- which then renders underneath the
    fixed sidebar. It looks like a CSS problem and isn't. Counting tags catches
    it on every page at once, which reading templates does not.
    """
    for path in ("/", "/weather", "/posts", "/notes", "/settings"):
        html = client.get(path).text
        body = html[html.index("<body>"):html.index("</body>")]
        opens = body.count("<div")
        closes = body.count("</div>")
        assert opens == closes, f"{path}: {opens} <div> vs {closes} </div>"

        sections_open = body.count("<section")
        sections_closed = body.count("</section>")
        assert sections_open == sections_closed, f"{path}: unbalanced <section>"


def test_the_posts_body_carries_no_page_header_of_its_own(client):
    """It's shared between the Dashboard panel and the page, so the header
    (title, search box) belongs to whichever page hosts it. Dragging the
    header's tail into the partial is exactly what unbalanced the tags the
    test above counts. Was written for wrap_body.html; posts_body.html is the
    shared partial that outlived it.
    """
    client.post("/api/v1/posts", json={"body": "something to render"})
    dash = client.get("/").text
    page = client.get("/posts").text
    assert dash.count("section-search") == 0
    assert page.count("section-search") == 1


# ------------------------------------------------------- drag-to-reorder


def test_saving_a_whole_order_reorders_the_menu(client, session):
    """A drag knows the arrangement it produced, so that's what it posts."""
    before = _order(client)
    reversed_order = list(reversed(before))

    r = client.post("/ui/settings/menu/order",
                    data={"slugs": ",".join(reversed_order)}, follow_redirects=False)
    assert r.status_code == 303
    assert _order(client) == reversed_order

    client.post("/ui/settings/menu/order",
                data={"slugs": ",".join(before)}, follow_redirects=False)
    assert _order(client) == before


def test_an_omitted_section_keeps_its_place_instead_of_vanishing(client, session):
    """A page open since before a section existed would otherwise delete it from
    the menu just by saving a drag."""
    before = _order(client)
    partial = [s for s in before if s != "settings"]

    client.post("/ui/settings/menu/order",
                data={"slugs": ",".join(partial)}, follow_redirects=False)
    after = _order(client)
    assert set(after) == set(before), "a section disappeared from the menu"
    assert after[-1] == "settings", "the omitted one should trail, not be dropped"

    client.post("/ui/settings/menu/order",
                data={"slugs": ",".join(before)}, follow_redirects=False)


def test_unknown_and_duplicate_slugs_are_ignored(client, session):
    from app.services.overview import reorder_sections

    before = _order(client)
    assert reorder_sections(session, ["weather", "weather", "not-a-section"]) is True
    session.commit()
    after = _order(client)
    assert after[0] == "weather"
    assert set(after) == set(before)

    client.post("/ui/settings/menu/order",
                data={"slugs": ",".join(before)}, follow_redirects=False)


def test_an_order_with_nothing_recognisable_is_rejected(client):
    r = client.post("/ui/settings/menu/order", data={"slugs": "nope,also-nope"})
    assert r.status_code == 422


def test_the_settings_rows_are_draggable_and_keep_their_arrows(client):
    """Drag is the new path, not the only one: HTML5 drag never fires on touch
    and a handle is invisible to a keyboard, so the arrows stay."""
    html = client.get("/settings").text
    assert 'draggable="true"' in html
    assert 'data-slug="weather"' in html
    assert "/ui/settings/menu/weather/move" in html
