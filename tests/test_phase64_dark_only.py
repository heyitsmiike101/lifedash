"""Life Dash has exactly one palette. It didn't act like it in Edge.

An Edge user with a light OS/browser preference opened the app and saw it
render light, coherently -- not broken CSS, just the wrong theme, everywhere.
Two things caused it, and either alone would have been enough:

  1. base.html declared <meta name="color-scheme" content="dark light">,
     which tells a browser this page supports BOTH schemes and it should
     paint its own canvas, form controls and scrollbars per the user's actual
     preference.
  2. app.css carried, since the very first commit in this repo's history, an
     @media (prefers-color-scheme: light) block that redefined every one of
     --bg/--bg-raised/--bg-card/--border/--text/--text-dim to a light value.
     "no light palette anywhere" -- the working assumption when this bug was
     reported -- turned out to be wrong; there was one, just never reachable
     until a browser with the meta tag's blessing came along to trigger it.

The fix: the meta now says "dark" and only "dark"; the light-mode block in
app.css is gone entirely; :root sets color-scheme: dark as a second line of
defense for UA-rendered bits (checkboxes, scrollbars, native selects) this
stylesheet doesn't otherwise touch; and html gets an explicit
background: var(--bg) so the canvas is painted on purpose rather than by the
accident of CSS background propagation from body.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_dark_only.mjs"

_TEMPLATES_DIR = _ROOT / "app" / "templates"


def _tracked_templates() -> list[Path]:
    # git where there is a repo; a plain glob where there isn't (the Docker
    # test image copies app/ in without .git or a git binary). The glob is a
    # superset of what git would list, which for a "no template says X"
    # sweep only ever makes the check stricter, never quieter.
    try:
        out = subprocess.run(
            ["git", "ls-files", "app/templates"],
            cwd=_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
        ).stdout
        # A template deleted in the working tree is still listed until the
        # deletion is committed; there is nothing in it to check.
        return [_ROOT / line for line in out.splitlines()
                if line.strip() and (_ROOT / line).exists()]
    except (FileNotFoundError, subprocess.CalledProcessError):
        return sorted(_TEMPLATES_DIR.rglob("*.html"))


def test_base_html_declares_dark_and_only_dark():
    text = (_TEMPLATES_DIR / "base.html").read_text()
    assert '<meta name="color-scheme" content="dark">' in text
    assert "dark light" not in text


def test_no_tracked_template_still_says_dark_light():
    for path in _tracked_templates():
        text = path.read_text()
        assert "dark light" not in text, path


def test_manifest_response_never_says_dark_light(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert "dark light" not in r.text
    body = r.json()
    # It already used the dark tokens before this bug and after -- checked,
    # not assumed.
    for key in ("background_color", "theme_color"):
        if key in body:
            assert body[key] == "#0f1115"


def test_app_css_has_no_light_mode_media_query():
    css = (_ROOT / "app" / "static" / "app.css").read_text()
    assert "prefers-color-scheme" not in css


def test_app_css_paints_the_canvas_and_declares_dark_color_scheme():
    css = (_ROOT / "app" / "static" / "app.css").read_text()
    assert "html { background: var(--bg); }" in css
    assert "color-scheme: dark;" in css


# --------------------------------------------------------- real-WebKit proof

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_a_light_preference_browser_still_renders_the_dark_palette(live_app):
    """The regression proof: WebKit with colorScheme 'light' emulates exactly
    what a light-mode Edge reported. Before the fix this body background came
    back rgb(245, 246, 248), the light token -- not a shade off, the other
    palette entirely."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["light"]["bodyBg"] == "rgb(15, 17, 21)"
    assert report["light"]["htmlBg"] == "rgb(15, 17, 21)"
    assert report["light"]["htmlColorScheme"] == "dark"
    # And it matches what an already-dark-preference browser sees -- the
    # point isn't "light looks better now", it's "light and dark look
    # identical, because there is only one theme".
    assert report["light"] == report["dark"]
