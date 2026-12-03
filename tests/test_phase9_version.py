"""Auto-refresh + version identity: a build endpoint the client polls, the
build stamped into every page so a stale tab can detect a redeploy, and the
visible version / "updated by AI" status line.
"""

from __future__ import annotations

from app.version import APP_VERSION, BUILD_ID, UPDATED_BY


def test_version_endpoint_reports_build_identity(client):
    r = client.get("/api/v1/version")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == APP_VERSION
    assert body["build"] == BUILD_ID
    assert body["updated_by"] == UPDATED_BY
    assert body["built_at"]  # ISO timestamp of the last deploy


def test_pages_stamp_the_current_build_for_the_watcher(client):
    r = client.get("/")
    assert r.status_code == 200
    # The watcher compares this against /api/v1/version to decide when to reload.
    assert f'<meta name="app-build" content="{BUILD_ID}">' in r.text
    assert "version-watch.js" in r.text


def test_static_assets_are_cache_busted_with_the_build(client):
    r = client.get("/")
    # A reload after deploy must refetch CSS/JS, not serve stale cached copies.
    assert f"app.css?v={BUILD_ID}" in r.text
    assert f"version-watch.js?v={BUILD_ID}" in r.text


def test_sidebar_shows_which_build_and_how_old(client):
    """It used to say "updated by AI" beside a green dot as well. That was
    asked to go -- what is useful in a sidebar footer is which build you are
    looking at and how long ago it landed, not who wrote it. The claim itself
    still exists where it is a fact somebody might need: /api/v1/version."""
    r = client.get("/")
    assert f"v{APP_VERSION}" in r.text
    assert "updated by AI" not in r.text


def test_version_watch_script_is_served(client):
    r = client.get("/static/version-watch.js")
    assert r.status_code == 200
    assert "app-build" in r.text
    assert "location.reload" in r.text


def test_sidebar_footer_updated_ago_carries_a_timestamp_for_the_watcher(client):
    """Slice 9G: the "updated N ago" text (sidebar footer) used to be
    rendered once, server-side, and never touched again -- a tab left open
    past the minute it stopped being true just kept showing the old number.
    data-built-at is what version-watch.js's own poll tick recomputes it
    from client-side, without a second timer or a second network call."""
    r = client.get("/")
    assert 'class="app-updated-ago"' in r.text
    assert "data-built-at=" in r.text


def test_version_watch_js_re_ticks_the_sidebar_footer_on_its_existing_poll():
    """Same interval that already exists to catch a redeploy (setInterval,
    CHECK_MS) drives this too -- not a second timer -- and it runs once
    immediately on load so the text is never stuck on whatever the server
    happened to render even before the first minute is up."""
    js = (
        __import__("pathlib").Path(__file__).resolve().parent.parent
        / "app" / "static" / "version-watch.js"
    ).read_text(encoding="utf-8")
    assert "data-built-at" in js
    assert "app-updated-ago" in js
    assert js.count("setInterval(") == 1
    # tickBuildAge runs both inside the interval's own callback and once
    # up front, not two separate setInterval calls.
    assert "tickBuildAge()" in js
    interval_at = js.index("setInterval(")
    assert "tickBuildAge();" in js[:interval_at]


# ------------------------------------------------------------------ favicon


def test_favicon_link_tags_are_present(client):
    """Root paths now, and the .ico declared first -- see
    tests/test_phase30_icons.py for why that one matters."""
    r = client.get("/")
    assert '<link rel="icon" href="/favicon.ico"' in r.text
    assert 'href="/favicon.svg" type="image/svg+xml"' in r.text
    assert 'rel="apple-touch-icon" href="/apple-touch-icon.png"' in r.text


def test_favicon_assets_are_served(client):
    for path in ("/static/favicon.svg", "/static/favicon-32.png",
                 "/static/apple-touch-icon.png"):
        assert client.get(path).status_code == 200, path


def test_the_well_known_favicon_ico_path_is_served_too(client):
    """Some tools check /favicon.ico directly, ignoring the <link> tags
    entirely -- those only cover it under /static, which this path isn't."""
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert r.headers["content-type"] in ("image/vnd.microsoft.icon", "image/x-icon")
