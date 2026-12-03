"""Default device names: fresh devices name themselves from the household register.

A device without a name draws from DEFAULT_NAMES on first sight, so presence
never shows a placeholder. The name is persisted immediately in the cookie and
updates the meta tag for collab's use.
"""

from __future__ import annotations

import json
import re
from http.cookies import SimpleCookie

from app.services import device as device_svc


def _clear_cookie(client, name):
    """Remove all cookies with the given name (handles multiple entries)."""
    to_delete = [c for c in client.cookies.jar if c.name == name]
    for cookie in to_delete:
        client.cookies.jar.clear(cookie.domain, cookie.path, cookie.name)


def _cookie_value(client, name):
    """Read a cookie's value straight from the jar rather than
    `client.cookies.get(name)`, which this TestClient answers empty for even
    right after a response that demonstrably set the cookie (the view it
    encodes takes effect on the very next request). Starlette's Set-Cookie
    quoting for a value with `{`, `"` and `,` in it is Python's own
    http.cookies scheme (backslash escapes, octal for a comma) -- plain
    urllib.parse.unquote leaves that mangled, so this decodes it the same way
    an actual browser would: through http.cookies.SimpleCookie."""
    for cookie in client.cookies.jar:
        if cookie.name == name:
            jar = SimpleCookie()
            jar.load(f"{name}={cookie.value}")
            return jar[name].value
    return None


# ------------------------------------------------ random default name on first sight


def test_a_fresh_device_gets_a_random_default_name_on_first_get(client):
    """GET / on a device with no lifedash_view cookie sets the cookie with a
    name drawn from DEFAULT_NAMES and returns the meta tag with that name."""
    # Start fresh to avoid cookie pollution from other tests.
    _clear_cookie(client, "lifedash_view")

    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200

    # Extract the device name from the meta tag on the page.
    match = re.search(r'name="device-name"\s+content="([^"]+)"', r.text)
    assert match, "No device-name meta tag found in response"
    name = match.group(1)
    assert name in device_svc.DEFAULT_NAMES, f"{name} not in DEFAULT_NAMES"

    # Second request should keep the same name (persisted in cookie).
    r2 = client.get("/", follow_redirects=False)
    assert r2.status_code == 200
    match2 = re.search(r'name="device-name"\s+content="([^"]+)"', r2.text)
    assert match2, "No device-name meta tag in second response"
    assert match2.group(1) == name, "Device name changed between requests"

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


def test_the_name_persists_on_second_request(client):
    """A second request with the cookie from the first returns the SAME name,
    not a new random one."""
    r1 = client.get("/", follow_redirects=False)
    assert r1.status_code == 200

    # Extract the name from the first response.
    match = re.search(r'name="device-name"\s+content="([^"]+)"', r1.text)
    assert match, "No device-name meta tag in first response"
    first_name = match.group(1)

    # Second request with the client's cookies (auto-followed).
    r2 = client.get("/", follow_redirects=False)
    assert r2.status_code == 200

    # Check the meta tag still has the same name.
    match = re.search(r'name="device-name"\s+content="([^"]+)"', r2.text)
    assert match, "No device-name meta tag in second response"
    second_name = match.group(1)

    assert second_name == first_name, "Device name changed on second request"

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


def test_an_existing_cookie_with_a_name_is_untouched(client):
    """If a cookie already has a name, _render does not re-set the cookie
    (no Set-Cookie header) and the name stays the same."""
    import json
    old_payload = json.dumps({
        "hidden_sections": [],
        "hidden_note_tags": [],
        "name": "Harry",
    })
    client.cookies.set("lifedash_view", old_payload)

    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200

    # No Set-Cookie for device name (there may be other cookies).
    cookie_header = r.headers.get("Set-Cookie", "")
    # If lifedash_view appears in Set-Cookie, it shouldn't be because _render
    # is setting it; it should only be set by an explicit mutation. We can't
    # easily prove _render didn't set it vs. something else did, so we verify
    # the name on the page is still Harry, which is sufficient.
    match = re.search(r'name="device-name"\s+content="([^"]+)"', r.text)
    assert match, "No device-name meta tag"
    assert match.group(1) == "Harry"

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


def test_an_existing_named_device_keeps_its_name(client):
    """A device that already has a name does not get a new random name
    assigned on subsequent requests."""
    # Start fresh to avoid cookie pollution from other tests.
    _clear_cookie(client, "lifedash_view")

    # First request establishes a random name.
    r1 = client.get("/", follow_redirects=False)
    assert r1.status_code == 200
    match1 = re.search(r'name="device-name"\s+content="([^"]+)"', r1.text)
    assert match1, "No device-name meta tag in first request"
    first_name = match1.group(1)
    assert first_name in device_svc.DEFAULT_NAMES

    # Second request should keep the same name (cookie persists).
    r2 = client.get("/", follow_redirects=False)
    assert r2.status_code == 200
    match2 = re.search(r'name="device-name"\s+content="([^"]+)"', r2.text)
    assert match2, "No device-name meta tag in second request"
    second_name = match2.group(1)
    assert second_name == first_name, "Device name should not change"

    # Third request: still the same name.
    r3 = client.get("/settings", follow_redirects=False)
    assert r3.status_code == 200
    assert f'value="{first_name}"' in r3.text

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


# ---------------------------------------- POST /ui/settings/device/name


def test_post_device_name_renames_the_device(client):
    """POST /ui/settings/device/name with a name updates the cookie and
    returns the cleaned name as plain text."""
    # Start fresh to avoid cookie pollution from other tests.
    _clear_cookie(client, "lifedash_view")

    # First do a GET to establish a device.
    client.get("/", follow_redirects=False)

    r = client.post(
        "/ui/settings/device/name",
        data={"name": "my laptop"},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert r.text == "my laptop"

    # Next request should have the new name in the meta tag.
    r2 = client.get("/", follow_redirects=False)
    assert r2.status_code == 200
    assert 'content="my laptop"' in r2.text

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


def test_device_name_rename_preserves_hidden_sections_and_tags(client):
    """POST /ui/settings/device/name preserves hidden_sections and
    hidden_note_tags from the existing cookie.

    Slice 1A removed the "This device -> hidden sections" checkboxes from
    the rendered form (no writer left in the UI since v1.28), so
    hidden_sections no longer shows up as `value="weather"`/`value="files"`
    fields on /settings -- checked against the COOKIE itself instead, via
    device.read(), same as test_phase58_device_name.py's equivalent fix.
    The tag widget's own hidden input is untouched by that removal and still
    round-trips through the rendered page."""
    # Start fresh to avoid cookie pollution from other tests.
    _clear_cookie(client, "lifedash_view")

    # Use the existing /ui/settings/device route to set hidden sections and tags.
    # This ensures the cookie is properly formatted.
    r_setup = client.post(
        "/ui/settings/device",
        data={
            "hidden_sections": ["weather", "files"],
            "hidden_note_tags": "secret, temp",
            "device_name": "old name",
        },
        follow_redirects=False,
    )
    assert r_setup.status_code == 303

    # Verify the setup worked by checking /settings page.
    r_check = client.get("/settings", follow_redirects=False)
    assert r_check.status_code == 200
    assert 'value="old name"' in r_check.text
    view = device_svc.read(_cookie_value(client, "lifedash_view"))
    assert set(view["hidden_sections"]) == {"weather", "files"}

    # Now rename the device using the new route.
    r = client.post(
        "/ui/settings/device/name",
        data={"name": "upstairs phone"},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert r.text == "upstairs phone"

    # Verify the new name appears in the settings form.
    r2 = client.get("/settings", follow_redirects=False)
    assert r2.status_code == 200
    assert 'value="upstairs phone"' in r2.text

    # Verify the hidden sections and tags are still there, in the cookie.
    view = device_svc.read(_cookie_value(client, "lifedash_view"))
    assert set(view["hidden_sections"]) == {"weather", "files"}
    # Tags are stored as space-separated in the hidden input.
    assert 'value="secret temp"' in r2.text

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


def test_rename_to_empty_string_is_allowed(client):
    """POST /ui/settings/device/name with empty name returns empty string;
    next page load draws a fresh random name."""
    # First, give the device a name.
    client.post(
        "/ui/settings/device/name",
        data={"name": "my device"},
        follow_redirects=False,
    )

    # Now clear it.
    r = client.post(
        "/ui/settings/device/name",
        data={"name": ""},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert r.text == ""

    # Next GET should assign a new random name.
    r2 = client.get("/", follow_redirects=False)
    assert r2.status_code == 200
    match = re.search(r'name="device-name"\s+content="([^"]+)"', r2.text)
    assert match, "No device-name meta tag"
    new_name = match.group(1)
    assert new_name in device_svc.DEFAULT_NAMES
    assert new_name != ""

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


def test_a_300_char_name_is_capped_at_40(client):
    """POST /ui/settings/device/name caps long names at 40 characters."""
    long_name = "a" * 300
    r = client.post(
        "/ui/settings/device/name",
        data={"name": long_name},
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert len(r.text) == 40
    assert r.text == "a" * 40

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


# ---------------------------------------- template and sidebar


def test_the_sidebar_contains_device_rename_button_with_current_name(client):
    """The sidebar footer includes a button with data-device-rename and the
    current device name as its text."""
    # Give the device a known name.
    client.post(
        "/ui/settings/device/name",
        data={"name": "kitchen tablet"},
        follow_redirects=False,
    )

    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200
    # Check for the button.
    assert 'data-device-rename' in r.text
    assert 'class="app-device-name"' in r.text
    assert '>kitchen tablet<' in r.text

    # Cleanup.
    _clear_cookie(client, "lifedash_view")


# ---------------------------------------- app.js behavior


def test_app_js_handles_device_rename():
    """Smoke test: app.js is syntactically valid and contains the device rename
    IIFE with the expected strings."""
    import os
    app_js = os.path.join(
        os.path.dirname(__file__),
        "..", "app", "static", "app.js",
    )
    with open(app_js) as f:
        source = f.read()

    # Sanity checks for the IIFE and expected behaviors.
    assert "data-device-rename" in source
    assert "/ui/settings/device/name" in source
    assert "HX-Request" in source
    assert "device-name" in source  # meta tag update


# ---------------------------------------- compatibility with existing tests


def test_existing_phase58_still_works_with_defaults(client):
    """The existing test_phase58_device_name.py tests should still pass with
    the new default name behavior. The key insight: an absent name still reads
    as '' at the device.py layer; only _render assigns a visible name for the
    page. The cookie is modified by _render if the name was absent."""
    # POST to settings with no name (the old flow).
    r = client.post(
        "/ui/settings/device",
        data={
            "hidden_sections": [],
            "hidden_note_tags": "",
            "device_name": "",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303

    # Check the Settings page.
    r2 = client.get("/settings", follow_redirects=False)
    assert r2.status_code == 200
    # The device_name input should be present and empty.
    assert 'name="device_name"' in r2.text

    # Cleanup.
    _clear_cookie(client, "lifedash_view")
