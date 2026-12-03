"""Phase 161: fold API keys into People & agents, and give the device name a
Save button (slice 14D, from the owner's own feedback note, #47).

Two unrelated-looking complaints landed together because both are about
Settings reading as confusing rather than broken:

1. "API Keys page has a bunch of UI alignment issues... API keys should be
   linked to people and agents. Not standalone." The data model already
   agreed with him -- an ApiKey is bound to exactly one Actor
   (services/api_keys.py) -- so a standalone table listing the same
   relationship from the other end was the redundancy, not a feature. This
   module proves the fold-in kept what the old panel could do (create with
   per-resource scopes, the plaintext shown exactly once, revoke) while
   attaching a key to its own actor's row rather than a second table you
   had to cross-reference by handle. (Slice 15B then replaced the table
   with one list and one form -- tests/test_phase164_identity_panel.py --
   and the assertions here were trimmed to what is still true.)

2. "If the device name is changed in the side bar, a save button should pop
   up. Right now it auto saves but it only saves if you click another item."
   The save was invisible AND bound to blur -- typing a name and simply
   stopping left it unsaved with no sign either way. This module proves the
   settings page's own device-name field now renders an explicit Save
   control and that saving it doesn't clobber the rest of the device cookie
   (two earlier slices did exactly that by hand-building the cookie payload
   instead of using device_svc.serialize_view).

test_phase108_api_keys.py is deliberately NOT touched by this slice and must
keep passing unchanged -- nothing here may alter auth/scope behaviour, only
where the same keys are displayed and how a key attaches to an actor.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import device as device_svc


# Same cleanup convention every api-keys-touching module in this suite uses
# (see test_phase108_api_keys.py's own module docstring): the `client`
# fixture shares one database across the whole suite, so a key or a flipped
# enforcement toggle left behind here would lock some OTHER module's
# unauthenticated `/api/v1` calls out from under it.
@pytest.fixture(autouse=True)
def _clean_keys(session):
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    yield
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


def _create_key(client, *, handle="keyholder", name="key", notes=None, posts=None):
    """Drives the real Settings route, same as test_phase108's own helper --
    the route the identity form's own Create key / Regenerate posts to
    (slice 15B), still answering the older key form's fields too."""
    data = {"name": name, "actor_handle": handle, "actor_display_name": handle.title()}
    for resource, value in (("notes", notes), ("posts", posts)):
        if value and "r" in value:
            data[f"{resource}_r"] = "1"
        if value and "w" in value:
            data[f"{resource}_w"] = "1"
    r = client.post("/ui/settings/api-keys", data=data, follow_redirects=False)
    assert r.status_code == 200, r.text
    match = re.search(r'id="api-key-plaintext" value="([^"]+)"', r.text)
    assert match, r.text
    return match.group(1)


# --------------------------------------------------------- one identity panel
#
# Slice 15B rewrote this panel again -- one list, one form, see
# tests/test_phase164_identity_panel.py -- so the assertions here are the
# ones 14D established that are still true in that shape: no standalone
# keys table, a key attached to its own identity's row, the plaintext once
# and never again, revoke stops a key. What 14D asserted about nested key
# rows, the revoked fold and the "no key" marker went with the table they
# described.


def test_there_is_no_separate_standalone_keys_table(client):
    html = client.get("/settings").text
    assert 'id="api-keys-panel"' in html  # the old anchor still exists...
    # ...but not as its own settings-panel section any more, and the
    # standalone table markup it used to own is gone from the page.
    assert '<h2>API keys</h2>' not in html
    assert 'id="api-keys-table"' not in html


def test_the_identity_panel_carries_every_actor_and_the_scope_toggles(client):
    html = client.get("/settings").text
    assert '<h2>People &amp; agents</h2>' in html
    assert 'id="agents-table"' in html
    assert 'hx-post="/ui/settings/api-keys/require-reads"' in html
    assert 'hx-post="/ui/settings/api-keys/require-writes"' in html
    assert 'hx-get="/ui/settings/actors/form"' in html  # "Add someone"


def test_a_created_keys_prefix_renders_on_its_own_actors_row(client):
    _create_key(client, handle="nestedkey", name="nested-key", notes="rw", posts="r")
    html = client.get("/settings").text
    row = re.search(r'<div class="identity-row"(?:(?!identity-row").)*@nestedkey<(?:(?!identity-row").)*', html, re.DOTALL)
    assert row, html
    assert "ldk_" in row.group(0)


def test_the_plaintext_is_shown_exactly_once_and_never_again(client):
    plaintext = _create_key(client, handle="onceonly", name="once-key", posts="r")
    # Not on the very reply that revealed it (it's there once, deliberately),
    # but never again after that on a fresh GET of the page.
    html = client.get("/settings").text
    assert plaintext not in html
    assert "ldk_" in html  # the prefix, not the plaintext, still shows


def test_revoke_still_works_and_the_key_stops_authenticating(client):
    plaintext = _create_key(client, handle="revokable", name="revokable-key", posts="w")
    key = session_key(client, "revokable-key")
    r = client.post(f"/ui/settings/api-keys/{key.id}/revoke", follow_redirects=False)
    assert r.status_code == 200
    assert "agents-table" in r.text or "identity-list" in r.text

    r = client.post(
        "/api/v1/posts", json={"body": "should be refused now"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 401


def session_key(client, name: str) -> ApiKey:
    """Small local helper -- these tests don't take a `session` fixture on
    every test (some only need `client`), so this opens its own short-lived
    one rather than widening every signature just to look a key up by name."""
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        key = s.scalar(select(ApiKey).where(ApiKey.name == name).order_by(ApiKey.id.desc()))
        assert key is not None, name
        s.expunge(key)
        return key
    finally:
        s.close()


# ----------------------------------------------------------------- the colour


def test_the_colour_picker_renders_the_avatar_it_controls(client):
    """The owner: "I don't understand what the color is for... I can see why that
    would be helpful but it's not apparent." The fix is the literal avatar
    rendered right next to the picker, plus a one-line hint in the panel's
    own voice -- not a new meaning invented for the colour."""
    # The form is fetched into the page on Edit / Add someone (slice 15B),
    # so the picker lives in that partial rather than the first paint.
    html = client.get("/ui/settings/actors/form").text
    assert 'data-color-preview' in html
    assert "avatar" in html.lower()


# --------------------------------------------------------------- device name


def test_the_device_name_field_renders_a_save_control(client):
    html = client.get("/settings").text
    device_panel = html[html.index('data-tab-panel="device"'):]
    assert 'id="device-name-input"' in device_panel
    assert 'id="device-name-save"' in device_panel
    # Hidden until dirty -- app.js decides that at runtime, but the server
    # must render it starting hidden so a client with JS disabled never sees
    # a Save button it has no way to wire up.
    assert re.search(r'id="device-name-save"[^>]*\bhidden\b', device_panel)


def _cookie_value(client, name):
    """Read a cookie straight from the jar, decoded through http.cookies --
    same trick test_phase130_board_filters.py's own helper uses:
    `client.cookies.get(name)` answers mangled for a JSON value carrying `{`,
    `"` and `,`, which every payload this cookie holds does."""
    from http.cookies import SimpleCookie

    for cookie in client.cookies.jar:
        if cookie.name == name:
            jar = SimpleCookie()
            jar.load(f"{name}={cookie.value}")
            return jar[name].value
    return None


def test_saving_the_device_name_does_not_touch_hidden_note_tags(client):
    """The exact bug class device_svc.serialize_view exists to prevent: a
    route that rebuilds the cookie by hand and forgets a field silently wipes
    it. Set a hidden tag through the full form, then save just the name
    through the field-level route (relying on `client`'s own persistent
    cookie jar to carry the cookie from one call to the next, same as a real
    browser would), and confirm the tag survived."""
    r = client.post(
        "/ui/settings/device",
        data={"device_name": "Original Name", "hidden_note_tags": "secret-tag"},
        headers={"HX-Request": "true"}, follow_redirects=False,
    )
    assert r.status_code in (200, 204)
    assert _cookie_value(client, device_svc.COOKIE_NAME)

    r = client.post(
        "/ui/settings/device/name", data={"name": "Renamed"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert r.text.strip() == "Renamed"

    view = device_svc.read(_cookie_value(client, device_svc.COOKIE_NAME))
    assert view["name"] == "Renamed"
    assert view["hidden_note_tags"] == ["secret-tag"]


def test_the_device_route_still_posts_over_htmx_not_a_real_form(client):
    html = client.get("/settings").text
    assert 'hx-post="/ui/settings/device"' in html
    assert '<form method="post"' not in html.lower()


# ================================================================= real webkit
#
# Same shape as every other *_webkit_* module in this repo (see
# test_phase155_polish.py's own comment): a real server on a scratch DB, a
# real WebKit, and this module owning the assertions over the JSON the check
# prints. Neither the button appearing on a real keystroke nor "did the name
# survive a reload" can be proven from rendered HTML alone.

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_settings_identity.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-14d") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def report(live_app, tmp_path_factory):
    out = tmp_path_factory.mktemp("settings-identity-14d-shots")
    result = subprocess.run(
        ["node", str(_CHECK), live_app, str(out)],
        capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_save_button_is_hidden_until_the_name_is_actually_dirty(report):
    assert report["saveHiddenBeforeEdit"] is True, report
    assert report["saveVisibleAfterEdit"] is True, report


def test_saving_hides_the_button_again_and_confirms_with_a_toast(report):
    assert report["saveHiddenAfterSave"] is True, report
    assert report["toastShown"] is True, report


def test_the_saved_name_survives_a_reload(report):
    assert "WebKit Check" in report["nameSurvivedReload"], report


def test_the_identity_panel_does_not_overflow_horizontally_at_375(report):
    m = report["mobile"]
    assert m["bodyScrollWidth"] <= m["innerWidth"], m


def test_the_webkit_screenshots_were_written(report):
    for key in (
        "screenshot1280Dirty", "screenshot1280Identity", "screenshot375Identity",
    ):
        assert Path(report[key]).exists(), key
