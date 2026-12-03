"""Regression tests for the verified UI-review pass (worktree ui-review-fixes):

* [P2] Bookmark group headings -- the collapse control moved off the <h2>
  itself (role="button"/tabindex="0") onto a real <button> nested inside it,
  so heading navigation in a screen reader sees an actual heading again.
* [P2] Unlabeled inputs -- the shared tag_field() input (note_fields.html)
  and the post composer's title input now carry an aria-label; a placeholder
  alone is not an accessible name.
* [P2] Phone tap targets on /posts and the homepage -- .chip, .post-vote,
  .post-pill, .post-overflow-item/-btn and .help-btn all reach 44px at phone
  width, the same min-height/min-width technique the list rows (search
  app.css for "audit finding") and the home-card controls already use.
* [P2] touch-action on drag surfaces -- the Kanban board, the note wall and
  the Gantt bars each carry the touch-action the shape of their own drag
  wiring calls for (see the comments beside each rule in app.css).
* Home-card title links get a visible :focus-visible ring instead of the
  browser default.

No new webkit/browser check: nothing here needs a real engine, and
tools/webkit's own audit (test_phase138_a11y_audit.py) already sweeps the
rendered pages for divs wearing role="button" and missing focus rings.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_BOOKMARKS_JS = (_ROOT / "app" / "static" / "bookmarks.js").read_text(encoding="utf-8")
_BOOKMARKS_BODY = (
    _ROOT / "app" / "templates" / "partials" / "bookmarks_body.html"
).read_text(encoding="utf-8")
_NOTE_FIELDS = (
    _ROOT / "app" / "templates" / "partials" / "note_fields.html"
).read_text(encoding="utf-8")
_POST_COMPOSER = (
    _ROOT / "app" / "templates" / "partials" / "post_composer.html"
).read_text(encoding="utf-8")


# ------------------------------------------------------- bookmark headings


def test_bookmark_group_heading_carries_no_role_button_or_tabindex():
    # The whole point of the fix: an <h2> that fakes being a button drops out
    # of screen-reader heading navigation. Swept across every template, not
    # just bookmarks_body.html, so the same mistake can't recur elsewhere.
    for path in (_ROOT / "app" / "templates").rglob("*.html"):
        html = path.read_text(encoding="utf-8")
        for m in re.finditer(r"<h[1-6]\b[^>]*>", html):
            tag = m.group(0)
            assert 'role="button"' not in tag, f"{path}: heading wears role=button: {tag}"
            assert "tabindex" not in tag, f"{path}: heading wears tabindex: {tag}"


def test_bookmark_group_heading_wraps_a_real_button():
    assert "data-bm-collapse" in _BOOKMARKS_BODY
    m = re.search(r"<h2 class=\"bm-group-head\">(.*?)</h2>", _BOOKMARKS_BODY, re.S)
    assert m, "bm-group-head heading not found"
    inner = m.group(1)
    assert "<button" in inner
    assert 'type="button"' in inner
    assert "data-bm-collapse" in inner
    assert "aria-expanded=" in inner


def test_bookmarks_js_has_no_duplicate_keydown_toggle_for_the_collapse_button():
    # A real <button> already fires a native `click` on Enter/Space; a
    # leftover keydown listener calling toggle() directly would double-fire
    # (native click + the manual call) and undo its own toggle on every
    # keyboard activation. One click listener wiring data-bm-collapse is
    # correct; a second listener keyed on keydown+Enter/Space is the bug.
    click_listeners = re.findall(
        r'addEventListener\("click".*?data-bm-collapse', _BOOKMARKS_JS, re.S
    )
    assert click_listeners, "no click listener wires data-bm-collapse"
    keydown_toggle = re.search(
        r'addEventListener\("keydown".*?data-bm-collapse.*?toggle\(', _BOOKMARKS_JS, re.S
    )
    assert keydown_toggle is None, "a keydown handler still calls toggle() directly"


# ------------------------------------------------------------ unlabeled inputs


def test_tag_input_entry_has_an_accessible_name():
    m = re.search(r'<input class="tag-input-entry"[^>]*>', _NOTE_FIELDS, re.S)
    assert m, "tag-input-entry not found"
    tag = m.group(0)
    assert "aria-label=" in tag, f"tag-input-entry has no aria-label: {tag}"


def test_post_title_input_has_an_accessible_name():
    m = re.search(r'<input class="post-composer-title"[^>]*>', _POST_COMPOSER, re.S)
    assert m, "post-composer-title not found"
    tag = m.group(0)
    assert "aria-label=" in tag, f"post-composer-title has no aria-label: {tag}"


# --------------------------------------------------------- phone tap targets


def test_phone_tap_target_rules_exist_for_posts_controls():
    # Each selector must appear with a 44px min-height/min-width somewhere in
    # a max-width phone media query -- not asserting exact byte offsets (the
    # file moves), just that the rule exists at all.
    for selector in (
        r"\.post-vote-pill,\s*\.post-vote-pill-sm\s*\{\s*min-height:\s*44px",
        r"\.post-vote\s*\{\s*min-width:\s*44px",
        r"\.post-pill\s*\{\s*min-height:\s*44px",
        r"\.post-overflow-btn\s*\{[^}]*min-width:\s*44px[^}]*min-height:\s*44px",
        r"\.post-overflow-item\s*\{\s*min-height:\s*44px",
    ):
        assert re.search(selector, _APP_CSS), f"missing phone tap-target rule: {selector}"


def test_phone_tap_target_rules_exist_for_chips_and_help_button():
    assert re.search(r"\.chip:not\(\.chip-static\)\s*\{\s*min-height:\s*44px", _APP_CSS)
    # .help-btn's OWN 44px override, inside the shared phone-tuning block --
    # distinct from .project-head > .help-btn, which was already fixed.
    idx = _APP_CSS.find("---------------------------------------------------------- phone tuning")
    assert idx != -1
    block = _APP_CSS[idx: idx + 2000]
    assert re.search(r"\.help-btn\s*\{\s*width:\s*44px;\s*height:\s*44px", block)


# ------------------------------------------------------------------ touch-action


def test_drag_surfaces_carry_the_right_touch_action():
    # Whole-item, delay-based drags (no Sortable `handle`) get "manipulation"
    # so a swipe still scrolls the page -- `none` there would fight the very
    # gesture Sortable's own delay is designed to let through as a scroll.
    for selector, value in (
        (r"\.board-card\s*\{", "manipulation"),
        (r"\.note-tile\s*\{", "manipulation"),
    ):
        m = re.search(selector, _APP_CSS)
        assert m, f"{selector} not found"
        block = _APP_CSS[m.start(): m.start() + 1200]
        assert f"touch-action: {value};" in block, f"{selector} missing touch-action: {value}"

    # Handle-scoped drags (an explicit Sortable `handle`, or a small drawn
    # shape like a Gantt bar) are safe with "none" -- nothing else on that
    # element's own hit area is meant to scroll the page.
    assert re.search(r"\.board-col-head\s*\{[^}]*touch-action:\s*none", _APP_CSS)
    assert re.search(r"#gantt-chart \.bar-wrapper\s*\{\s*touch-action:\s*none", _APP_CSS)

    # The existing list-row fix (already shipped) is untouched.
    assert re.search(r"\.list-item-drag\s*\{[^}]*touch-action:\s*none", _APP_CSS)


# --------------------------------------------------------------- focus ring


def test_home_card_title_link_has_a_focus_visible_ring():
    m = re.search(r"\.home-card-head a\s*\{", _APP_CSS)
    assert m, ".home-card-head a rule not found"
    tail = _APP_CSS[m.start(): m.start() + 400]
    assert "focus-visible" in tail
    assert re.search(r"\.home-card-head a:focus-visible\s*\{\s*outline:\s*2px solid var\(--accent\)", _APP_CSS)
