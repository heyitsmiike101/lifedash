"""Device name: browsers identify themselves for presence in the UI.

The device name lives in the view cookie with other per-device preferences,
naming the browser holding the session so presence can say WHICH device has
a note open. It is untrusted from the cookie, the same as the rest of the
view preferences -- cleaned, capped, and degraded on shape errors.
"""

from __future__ import annotations

from http.cookies import SimpleCookie

from app.services import device as device_svc


def _cookie_value(client, name):
    """The jar-iteration approach _clear_cookie's own cousin already uses
    elsewhere in this file, rather than `client.cookies.get(name)` -- which
    this TestClient's jar answers empty for even right after a response that
    demonstrably set the cookie (the view it encodes takes effect on the
    very next request). Starlette's Set-Cookie quoting for a value with `{`,
    `"` and `,` in it is Python's own http.cookies scheme (backslash escapes,
    octal for a comma) -- plain urllib.parse.unquote leaves that mangled, so
    this decodes it the same way an actual browser would: through
    http.cookies.SimpleCookie."""
    for cookie in client.cookies.jar:
        if cookie.name == name:
            jar = SimpleCookie()
            jar.load(f"{name}={cookie.value}")
            return jar[name].value
    return None


def _save(client, sections=(), tags="", name=""):
    """Save device preferences and return the response."""
    r = client.post(
        "/ui/settings/device",
        data={
            "hidden_sections": list(sections),
            "hidden_note_tags": tags,
            "device_name": name,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r


# ------------------------------------------------------------------ parsing


def test_an_absent_or_broken_cookie_reads_as_empty_name():
    """The name is client-owned and trivially editable, so it starts empty when
    the cookie is absent or malformed."""
    for raw in (None, "", "not json", "[]", "null"):
        view = device_svc.read(raw)
        assert view["name"] == "", raw


def test_a_non_string_name_in_the_cookie_degrades_to_empty():
    """The cookie is untrusted for shape. A hand-forged integer value becomes
    an empty string like any other shape error."""
    view = device_svc.read('{"hidden_sections": [], "name": 5}')
    assert view["name"] == ""
    assert view["hidden_sections"] == []


def test_a_name_is_trimmed_and_capped_at_40_chars():
    """The display limit is 40 characters. A longer value is trimmed, and
    whitespace-only becomes empty."""
    view = device_svc.read('{"name": "   the kitchen phone   "}')
    assert view["name"] == "the kitchen phone"

    import json
    view = device_svc.read(json.dumps({"name": "a" * 50}))
    assert len(view["name"]) == 40
    assert view["name"] == "a" * 40

    view = device_svc.read('{"name": "   "}')
    assert view["name"] == ""


def test_the_payload_round_trips_name_with_sections_and_tags():
    """The name serializes into the cookie along with the rest. A round-trip
    preserves it, and it's stored only when non-empty."""
    raw = device_svc.serialize(
        ["weather"],
        ["personal"],
        "my laptop"
    )
    view = device_svc.read(raw)
    assert view["hidden_sections"] == ["weather"]
    assert view["hidden_note_tags"] == ["personal"]
    assert view["name"] == "my laptop"


def test_an_empty_name_is_not_stored_in_the_payload():
    """An empty string is the default and doesn't need to be persisted. The
    payload omits it to keep the cookie short."""
    raw = device_svc.serialize([], [], "")
    # Parsing the raw JSON ourselves to avoid the cleaning logic.
    import json
    payload = json.loads(raw)
    assert "name" not in payload


# ---------------------------------------------- settings form and meta tag


def test_device_name_saves_via_post_to_settings_device(client):
    """POST /ui/settings/device with device_name saves it to the cookie."""
    _save(client, name="my phone")

    # Next request carries the cookie.
    r = client.get("/settings")
    assert r.status_code == 200
    # The form input has the value.
    assert 'value="my phone"' in r.text

    # Clean up: clear the cookie so it doesn't affect subsequent tests.
    client.cookies.delete("lifedash_view")


def test_an_old_cookie_without_the_name_key_reads_as_empty(client):
    """Old cookies lack the name key. The template must still render without
    error, and the input starts empty."""
    # Manually set a cookie without name.
    import json
    old_payload = json.dumps({
        "hidden_sections": ["weather"],
        "hidden_note_tags": ["personal"],
    })
    client.cookies.set("lifedash_view", old_payload)

    r = client.get("/settings")
    assert r.status_code == 200
    # The input must be there and empty (or with blank value).
    assert 'name="device_name"' in r.text
    # Jinja dict.get with default empty string works.
    assert 'value=""' in r.text or 'placeholder="the kitchen phone"' in r.text

    # Clear the cookie so it doesn't affect subsequent tests.
    client.cookies.delete("lifedash_view")


def test_the_meta_tag_carries_the_device_name_on_every_page(client):
    """The meta tag is in the base template, so it appears on every page."""
    _save(client, name="living room tablet")

    # Check it's on the home page.
    r = client.get("/")
    assert r.status_code == 200
    assert 'name="device-name"' in r.text
    assert 'content="living room tablet"' in r.text

    # Check it's on the settings page too.
    r = client.get("/settings")
    assert r.status_code == 200
    assert 'name="device-name"' in r.text
    assert 'content="living room tablet"' in r.text

    # Clean up: clear the cookie so it doesn't affect subsequent tests.
    client.cookies.delete("lifedash_view")


def test_a_300_char_name_is_capped_at_40(client):
    """Sanitization happens server-side. A name longer than 40 chars is
    trimmed."""
    long_name = "a" * 300
    _save(client, name=long_name)

    r = client.get("/settings")
    html = r.text
    # The input value is capped.
    capped = "a" * 40
    assert f'value="{capped}"' in html

    # Clean up: clear the cookie so it doesn't affect subsequent tests.
    client.cookies.delete("lifedash_view")


def test_whitespace_only_name_becomes_empty(client):
    """Trimming first, then checking for empty: "   " becomes ""."""
    _save(client, name="   ")

    r = client.get("/settings")
    assert 'value=""' in r.text

    # Clean up: clear the cookie so it doesn't affect subsequent tests.
    client.cookies.delete("lifedash_view")


def test_name_round_trips_while_a_hidden_section_survives_in_the_cookie(client):
    """Both parts of the cookie still serialize and survive a round-trip in
    the COOKIE. Slice 1A removed the "This device -> hidden sections"
    checkboxes from the rendered form (no writer left in the UI since v1.28
    -- see settings.html's own note), so `weather`/`files` no longer show up
    as form fields on /settings; device.read() is what proves the cookie
    itself still carries them intact."""
    _save(client, sections=["weather", "files"], name="upstairs phone")
    view = device_svc.read(_cookie_value(client, "lifedash_view"))
    assert set(view["hidden_sections"]) == {"weather", "files"}

    r = client.get("/settings")
    assert r.status_code == 200
    assert 'name="device_name"' in r.text
    assert 'value="upstairs phone"' in r.text

    # Clean up: clear the cookie so it doesn't affect subsequent tests.
    client.cookies.delete("lifedash_view")
