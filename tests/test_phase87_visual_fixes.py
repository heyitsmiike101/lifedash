"""Three more owner reports about how things look, not what they do.

1. "When a note is opened on mobile, it's not snapping left and right sides."
   Reproduced with the real-WebKit harness (tools/webkit/check_mobile.mjs) at
   375x812 -- a plain portrait phone -- and it was already edge to edge there;
   the actual shortfall only showed up once the same panel was measured at
   phone widths ABOVE 640px, which is every iPhone's LANDSCAPE orientation
   (667-932px wide, per Apple's published viewport table) and any Android
   phone turned sideways. `.note-modal-backdrop`/`.note-modal-panel`'s phone
   rules lived behind `@media (max-width: 640px)` alone, so a phone lying flat
   fell through to the desktop rule (`width: min(1336px, 100%)`) and kept the
   backdrop's 16px gutter on both edges -- not a big gap, but a real one, and
   exactly "not snapping to the sides." No genuine tablet is short enough to
   trip the added `(max-height: 480px)` OR-condition by accident: the
   shortest common tablet edge (a 7" tablet, or an iPad in landscape) still
   clears 600px, well above where every phone tops out lying down (~430px).

   The old pin here only ever checked the panel's HEIGHT against
   window.visualViewport (see test_phase38_webkit_enter.py's
   `panelMatchesVisibleViewport`); nothing pinned the left/right edges at
   all, so there was no "old assertion that pinned the gapped layout" to
   correct -- the gap in the phone-landscape case was simply never checked
   for. This file adds that check.

2. "Remind me button should be the same shape as duplicate and save as
   template." Those two are `btn btn-secondary`; Remind me was a `chip` (a
   pill, smaller padding, no border-box height match). It now wears
   `btn btn-secondary` too, in note_editor_modal.html, with its own
   `.note-modal-remind.is-active` rule in app.css standing in for the
   `.chip.is-active` rule it no longer participates in -- the "reminder is
   set" state still lights the button, just in the new shape.

3. "Humidity and wind overlap a bit in weather. Please move humidity to the
   right of conditions. <- This is still an issue." Phase 83 already moved
   humidity out of its own pill and into the condition line in
   weather_hero.html (`Partly Cloudy · 71% humidity`), pinned by
   test_phase83's test_weather_hero_orders_humidity_after_conditions.

   Re-investigated end to end for this report: grepped every template that
   renders humidity (weather_hero.html, hourly_forecast.html, and the unused
   daily_forecast_strip.html -- confirmed unused, see below) and measured the
   two places humidity and wind actually appear near each other --
   .wx-hero-humidity/.wx-pill in weather_hero.html and .wx-hour-hum/
   .wx-hour-wind in hourly_forecast.html -- against the LIVE box's real
   weather data (http://10.11.12.129:8080/weather, read-only GETs) in real
   WebKit at width 320-1280px and at up to 1.6x font scale. The live box is
   running this exact app.css byte-for-byte (diffed the deployed
   /static/app.css against the one in this repo -- identical) and its
   rendered HTML already carries the phase-83 fix
   (`<span class="wx-hero-humidity">&middot; 69% humidity</span>` inside
   `.wx-hero-cond`, confirmed from the live DOM). No overlap or crowding was
   found anywhere at any tested width:
     - .wx-hero-humidity is a nested span inside .wx-hero-cond (its parent),
       not a sibling -- there is nothing for it to overlap.
     - The hourly strip's Humidity column is `display: none` below 720px
       (app.css's existing small-screens block), so it and Wind are never
       both on screen on a phone; above 720px the two sit a fixed 12px
       grid-gap apart at every width tested (721 through 1280px).
     - daily_forecast_strip.html, the other template with a humidity chip
       beside a wind chip, is not included from any page (grepped every
       template; its own file is the only place its name appears besides a
       stale comment in overview.html) -- dead markup, not a rendered
       surface.
   So no code changes were made for item 3: the surface named in the
   original report (weather_hero.html) was already correct and the live box
   confirms it. This file pins that humidity stays nested inside the
   condition line rather than resurfacing as its own pill next to Wind,
   which is the only shape of regression that would reintroduce the overlap
   the owner described.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_MOBILE = _ROOT / "tools" / "webkit" / "check_mobile.mjs"
_IMAGE = _ROOT / "app" / "static" / "favicon-32.png"

_MODAL = (_ROOT / "app" / "templates" / "partials" / "note_editor_modal.html").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_WEATHER_HERO = (_ROOT / "app" / "templates" / "partials" / "weather_hero.html").read_text(encoding="utf-8")
_OVERVIEW = (_ROOT / "app" / "templates" / "partials" / "home_weather_card.html").read_text(encoding="utf-8")

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    port = _free_port()
    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit87") / "check.db")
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


# --------------------------------------------------- 1. edge to edge on a phone


def test_the_open_note_panel_spans_the_full_phone_width(live_app: str) -> None:
    result = subprocess.run(
        ["node", str(_MOBILE), live_app, str(_IMAGE)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    structure = report["structure"]
    # ~1px allowance for sub-pixel layout rounding, not for a real gap.
    assert abs(structure["panelLeft"] - 0) < 1.5, structure
    assert abs(structure["panelRight"] - structure["viewportWidth"]) < 1.5, structure


def test_the_note_editor_does_not_scroll_sideways_on_a_phone(live_app: str) -> None:
    """Phase 96: "isn't snapping to the sides... the close button is cut off
    and both sides are slightly scrollable." Root cause, confirmed by
    measurement (see check_mobile.mjs's own comment on this check): the
    header's own contents ran wider than the panel at phone widths, and
    .note-modal-scroll had only overflow-y set, which CSS computes the
    unset overflow-x up to "auto" for -- so that became its OWN horizontal
    scroller, invisible to the panel's overflow: hidden one level up.
    Checked at 375 (the narrowest realistic phone) and 393 (an iPhone
    14/15/16/17 at 1x, a common non-Plus width) in portrait."""
    result = subprocess.run(
        ["node", str(_MOBILE), live_app, str(_IMAGE)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for key in ("overflow375", "overflow393"):
        leg = report[key]
        # No sideways scroll at all -- not "clipped so you can't see it",
        # actually not there to scroll into.
        assert leg["scrollWidth"] <= leg["viewportWidth"] + 0.5, leg
        # The panel and backdrop both snap exactly to the edges.
        assert abs(leg["panel"]["left"] - 0) < 1.5, leg
        assert abs(leg["panel"]["right"] - leg["viewportWidth"]) < 1.5, leg
        assert abs(leg["backdrop"]["left"] - 0) < 1.5, leg
        assert abs(leg["backdrop"]["right"] - leg["viewportWidth"]) < 1.5, leg
        # Close is fully on screen -- not clipped by the panel and not
        # riding off the right edge waiting for a scroll that shouldn't
        # exist in the first place. Round 9: this is now the TOOLBAR's
        # Close (see check_mobile.mjs) -- the header's own copy is
        # display: none at this width, checked separately below.
        assert leg["close"]["left"] >= -0.5, leg
        assert leg["close"]["right"] <= leg["viewportWidth"] + 0.5, leg
        # Round 9: "there's two close buttons on mobile... the other one
        # doesn't need to exist." One exit per width now.
        assert leg["headerCloseHidden"], leg


def test_the_phone_panel_rules_also_catch_a_sideways_phone() -> None:
    """The bug: 640px alone doesn't cover phone LANDSCAPE (667-932px wide),
    so a phone lying flat fell through to the desktop width rule and kept the
    backdrop's 16px gutter. Fixed by adding a height leg to the same query --
    a phone lying down is always short, and no real tablet is."""
    media_at = _CSS.index("@media (max-width: 640px), (max-height: 480px)")
    block = _CSS[media_at:]
    assert ".note-modal-backdrop { padding: 0; }" in block.split("}\n}")[0]


# ------------------------------------------------------- 2. Remind me's shape


def test_remind_me_wears_the_same_shape_as_duplicate_and_save_as_template():
    dup_at = _MODAL.index('class="btn btn-secondary note-modal-dup"')
    tmpl_at = _MODAL.index('class="btn btn-secondary note-modal-template"')
    # The actual button, not this file's own comment mentioning the class --
    # data-note-remind is the attribute that only appears on the real tag.
    remind_at = _MODAL.index("data-note-remind")
    # All three in the same `btn btn-secondary` family -- not a `chip`.
    assert dup_at > 0 and tmpl_at > 0
    remind_class_open = _MODAL.rindex('class="', 0, remind_at)
    remind_class = _MODAL[remind_class_open:_MODAL.index('"', remind_class_open + 7)]
    assert "btn btn-secondary" in remind_class
    assert "chip" not in remind_class.split()

    # The set-state still lights it -- just via its own rule now, since it no
    # longer shares .chip.is-active.
    assert ".note-modal-remind.is-active" in _CSS
    rule = _CSS[_CSS.index(".note-modal-remind.is-active"):].split("}")[0]
    assert "border-color" in rule


def test_remind_me_is_still_a_button_not_a_link_or_chip_class():
    # Regression guard for the old shape: a plain `chip` class on this
    # control is exactly the bug the owner reported.
    remind_tag_start = _MODAL.rindex("<button", 0, _MODAL.index("data-note-remind"))
    tag = _MODAL[remind_tag_start:_MODAL.index(">", remind_tag_start)]
    assert 'class="chip note-modal-remind' not in tag


# ------------------------------------------------------------ 3. humidity/wind


def test_humidity_stays_nested_in_the_condition_line_not_a_sibling_pill():
    """The shape of the original bug: humidity as ITS OWN pill next to Wind.
    Phase 83 fixed it by nesting .wx-hero-humidity inside .wx-hero-cond
    (confirmed unchanged here, and confirmed live on the deployed box -- see
    this file's module docstring). This pins the nesting itself, which is
    the part that actually prevents the overlap: a sibling pill can collide
    with the next pill over; a span inside the condition text cannot."""
    cond_open = _WEATHER_HERO.index('<div class="wx-hero-cond">')
    cond_close = _WEATHER_HERO.index("</div>", cond_open)
    humidity_at = _WEATHER_HERO.index("wx-hero-humidity")
    assert cond_open < humidity_at < cond_close

    # And it must not ALSO appear as a standalone pill in .wx-pills, which is
    # what would put it back beside Wind.
    pills_open = _WEATHER_HERO.index('<div class="wx-pills">')
    pills_close = _WEATHER_HERO.index("</div>\n</section>", pills_open)
    assert "humidity" not in _WEATHER_HERO[pills_open:pills_close].lower()


def test_the_homepage_weather_card_never_grew_a_humidity_or_wind_row():
    """The homepage's own weather summary (overview.html's .home-wx) shows
    temp/condition/feels/high-low/rain only -- confirmed by reading it while
    tracking this report down. It never rendered humidity or wind at all, so
    it was never a candidate surface for this overlap; pinned here so it
    doesn't quietly grow one without a matching layout check."""
    home_wx_open = _OVERVIEW.index('<div class="home-wx">')
    home_wx_close = _OVERVIEW.index("{% else %}", home_wx_open)
    section = _OVERVIEW[home_wx_open:home_wx_close].lower()
    assert "humidity" not in section
    assert "wind" not in section
