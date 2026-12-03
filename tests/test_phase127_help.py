"""Slice 6E: a per-page help drawer -- how each module works, how to
integrate between tools, and how AI interacts with it.

A "?" button in every page header (and the homepage) loads
app/templates/help/{kind}.html into base.html's #help-drawer-root via its own
hx-get. Every partial shares the same four tabs (Using it / Connect / Let AI
in / Shortcuts) -- see app/templates/help/_base.html, the shell they all
extend. guide.html now INCLUDES the same "Using it" prose (app/templates/
help/_using_*.html) rather than duplicating it, so there is exactly one
source of truth for what a page's controls do.

The one thing genuinely worth a real browser -- Tab staying inside the
drawer, Shift+/ opening it, Escape returning focus to the "?" button -- is
tools/webkit/check_help.mjs, following the same skip-if-absent shape as
check_a11y.mjs.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.main import app
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_help.mjs"
_APP_JS = (_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
_GUIDE = (_ROOT / "app" / "templates" / "guide.html").read_text(encoding="utf-8")

# slug -> the page it lives on, so one parametrized test covers all eight
# built-out modules without eight near-identical functions.
_PAGES = {
    "weather": "/weather",
    "bookmarks": "/bookmarks",
    "posts": "/posts",
    "notes": "/notes",
    "files": "/files",
    "projects": "/projects",
    "settings": "/settings",
}

_TABS = (
    ('data-help-tab-btn="using"', 'data-help-tab-panel="using"'),
    ('data-help-tab-btn="connect"', 'data-help-tab-panel="connect"'),
    ('data-help-tab-btn="ai"', 'data-help-tab-panel="ai"'),
    ('data-help-tab-btn="shortcuts"', 'data-help-tab-panel="shortcuts"'),
)


# --------------------------------------------------------- the "?" button


@pytest.mark.parametrize("slug,page", list(_PAGES.items()))
def test_every_section_page_has_a_help_button(client, slug, page):
    html = client.get(page).text
    assert 'data-help-open' in html
    assert f'hx-get="/ui/help/{slug}"' in html
    assert 'aria-label="Help for this page"' in html


def test_the_homepage_has_a_help_button_too(client):
    html = client.get("/").text
    assert 'data-help-open' in html
    assert 'hx-get="/ui/help/home"' in html


# ------------------------------------------------------------ the drawer


@pytest.mark.parametrize("slug", ["home", *list(_PAGES.keys())])
def test_the_help_partial_renders_with_all_four_tabs(client, slug):
    r = client.get(f"/ui/help/{slug}")
    assert r.status_code == 200
    for btn, panel in _TABS:
        assert btn in r.text, f"{slug} help is missing the {btn} tab button"
        assert panel in r.text, f"{slug} help is missing the {panel} panel"
    assert 'data-focus-trap' in r.text
    assert 'role="dialog"' in r.text
    assert 'data-help-close' in r.text


def test_help_drawer_is_never_cached():
    """A fragment, loaded fresh on every open -- no caching directive was
    ever asked for, and none should be added by accident."""
    src = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
    idx = src.index('def help_drawer(')
    snippet = src[idx: idx + 1200]
    assert "Cache-Control" not in snippet


def test_an_unknown_slug_404s(client):
    assert client.get("/ui/help/nope-not-a-real-page").status_code == 404


def test_a_hidden_section_still_gets_help(client):
    """Menu options' per-device hide (or the GLOBAL Show checkbox) hides a
    section from the NAV -- the page it still opens, and this page's own
    help, are unaffected."""
    r = client.post(
        "/ui/settings/device",
        data={"hidden_sections": ["weather"], "hidden_note_tags": "", "device_name": ""},
        follow_redirects=False,
    )
    assert r.status_code == 303
    try:
        assert client.get("/ui/help/weather").status_code == 200
    finally:
        client.cookies.delete("lifedash_view")


def test_a_link_kind_section_has_no_help():
    """A "link" section only ever redirects elsewhere -- there is no module
    here for a help drawer to explain."""
    from app.routers.ui import HELP_KINDS

    assert "link" not in HELP_KINDS
    assert "docs" not in HELP_KINDS


# ------------------------------------------------------------- one source


def test_guide_still_includes_the_using_it_partials():
    """guide.html moved its prose into help/_using_*.html and now includes
    them, rather than keeping a second copy -- test_phase104_guide.py's own
    heading/content assertions have to keep passing against the RENDERED
    page, which this only complements: it proves the include wiring itself,
    not the prose."""
    for slug in ("home", "weather", "bookmarks", "posts", "notes", "files",
                 "projects", "settings"):
        assert f'{{% include "help/_using_{slug}.html" %}}' in _GUIDE


def test_the_using_it_tab_is_the_same_file_the_guide_includes(client):
    for slug in _PAGES:
        r = client.get(f"/ui/help/{slug}").text
        using_it = (_ROOT / "app" / "templates" / "help" / f"_using_{slug}.html").read_text(
            encoding="utf-8"
        )
        # A sentence lifted straight from the fragment, not the whole thing --
        # whitespace around the {% include %} can differ from the file's own
        # edges without meaning the wrong content rendered.
        needle = using_it.strip().splitlines()[0].strip()
        assert needle in r, f"{slug} drawer's Using it tab doesn't contain {needle!r}"


# ------------------------------------------------------ 9G: summary + fold

# The four modules long enough that the drawer used to scroll past them
# before a reader saw anything else (BRIEF_9G_small_fixes.md).
_LONG_MODULES = ("notes", "posts", "projects", "settings")


@pytest.mark.parametrize("slug", _LONG_MODULES)
def test_the_long_modules_fold_behind_a_details_in_the_drawer(client, slug):
    """The drawer (no `expanded` passed to help_drawer) gets a short summary
    up front and the full prose collapsed behind a "Everything on this page"
    <details> -- collapsed, i.e. no `open` attribute, since a reader landed
    here from the "?" button wants the short version first."""
    r = client.get(f"/ui/help/{slug}").text
    assert "<details>" in r
    assert "Everything on this page" in r
    # Not the expanded form -- that would read "<details open>".
    assert "<details open>" not in r


@pytest.mark.parametrize("slug", _LONG_MODULES)
def test_guide_renders_the_same_long_module_expanded(client, slug):
    """/guide passes expanded=True (ui.py's guide_page) so the SAME partial's
    <details> opens by default there -- one source of prose, two defaults
    for how much of it shows without a click."""
    r = client.get("/guide").text
    partial = (_ROOT / "app" / "templates" / "help" / f"_using_{slug}.html").read_text(
        encoding="utf-8"
    )
    assert "{% if expanded %} open{% endif %}" in partial
    assert "<details open>" in r


def test_guide_page_passes_expanded_to_its_included_partials():
    src = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
    idx = src.index("def guide_page(")
    snippet = src[idx: idx + 800]
    assert 'ctx["expanded"] = True' in snippet


# ------------------------------------------------------- every /api/v1 path


def _normalize(path: str) -> tuple[str, ...]:
    """A path as a tuple of segments, with any {param} or purely-numeric
    segment collapsed to a wildcard -- so /api/v1/posts/{post_id} (the real
    route) and /api/v1/posts/42 (a curl example with a concrete id) compare
    equal without either side needing to know the other's naming."""
    segs = path.strip("/").split("/")
    out = []
    for s in segs:
        if (s.startswith("{") and s.endswith("}")) or s.isdigit():
            out.append("*")
        else:
            out.append(s)
    return tuple(out)


def _real_api_routes() -> set[tuple[str, ...]]:
    # app.routes doesn't flatten an include_router's own routes on every
    # FastAPI version (some wrap them in an opaque _IncludedRouter with no
    # public `.routes`) -- the generated OpenAPI schema is the one view of
    # the route table that's guaranteed flat and public on all of them, and
    # it's exactly what a real agent reading /openapi.json would see too.
    paths = app.openapi()["paths"].keys()
    return {_normalize(p) for p in paths if p.startswith("/api/v1")}


# Every /api/v1/... substring mentioned in the help partials, stopped at the
# first character that can't be part of a path (whitespace, a quote, a
# backtick, a closing tag, markdown punctuation). Query strings (?unseen=1)
# are stripped separately since they're never part of the route itself.
_PATH_RE = re.compile(r"/api/v1/[A-Za-z0-9_\-/{}]+")


def test_every_api_path_mentioned_in_help_partials_is_a_real_route():
    real = _real_api_routes()
    assert real, "no /api/v1 routes found -- the app didn't register agent.router?"

    help_dir = _ROOT / "app" / "templates" / "help"
    checked = 0
    for template in sorted(help_dir.glob("*.html")):
        text = template.read_text(encoding="utf-8")
        for match in _PATH_RE.findall(text):
            path = match.split("?")[0].rstrip(".,;:'\"")
            normalized = _normalize(path)
            assert normalized in real, (
                f"{template.name} mentions {match!r}, which matches no real "
                f"route (normalized {normalized})"
            )
            checked += 1
    assert checked >= 15, "expected many /api/v1 mentions across the help partials"


# --------------------------------------------------------- report a bug


def test_compose_and_tags_params_expand_the_composer(client):
    r = client.get("/posts?compose=1&tags=bug")
    assert r.status_code == 200
    assert 'class="post-composer is-expanded" id="post-composer"' in r.text
    assert 'value="bug"' in r.text


def test_without_compose_the_composer_starts_collapsed(client):
    r = client.get("/posts")
    assert 'class="post-composer" id="post-composer"' in r.text
    assert 'class="post-composer is-expanded" id="post-composer"' not in r.text


def test_the_help_drawers_report_a_bug_link_points_at_compose(client):
    r = client.get("/ui/help/posts")
    assert "/posts?compose=1&amp;tags=bug" in r.text


# -------------------------------------------------------------- shortcuts


def test_shift_slash_handler_exists_in_app_js():
    assert '"?"' in _APP_JS or "'?'" in _APP_JS
    assert "data-help-open" in _APP_JS


def test_the_focus_trap_is_reused_not_reimplemented():
    """This slice's own instructions: the drawer opts into app.js's EXISTING
    generic [data-focus-trap] MutationObserver (there is exactly one
    `new MutationObserver(` in the whole file) rather than a second copy of
    it living in this same IIFE."""
    idx = _APP_JS.index("help drawer")
    snippet = _APP_JS[idx: idx + 4000]
    assert "new MutationObserver(" not in snippet
    assert _APP_JS.count("new MutationObserver(") == 1
    assert "data-help-drawer" in snippet
    assert "data-focus-trap" in snippet


# ------------------------------------------------------------- phase18/50


def test_help_partials_post_no_real_form(client):
    _POST_FORM = re.compile(r'<form[^>]*method\s*=\s*"post"', re.IGNORECASE)
    for slug in ["home", *list(_PAGES.keys())]:
        r = client.get(f"/ui/help/{slug}")
        assert not _POST_FORM.search(r.text), f"help/{slug} has a navigating form"


def test_help_drawer_root_ships_no_new_script():
    """The drawer's JS lives in app.js, which every page already loads --
    adding a new page script here would mean updating
    tests/test_phase50_speed.py's _NEEDS map for no reason."""
    base = (_ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    assert 'id="help-drawer-root"' in base
    assert "help.js" not in base
    assert "help-drawer-root" in _APP_JS


# ----------------------------------------------------------- real WebKit


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_help_drawer_traps_focus_and_shift_slash_opens_it(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["focusLandedInsideDrawerOnOpen"] is True
    assert report["tabNeverLeftTheDrawer"] is True
    assert report["connectTabVisibleAfterClick"] is True
    assert report["focusReturnedToOpenerOnEscape"] is True
    assert report["shiftSlashOpenedTheDrawer"] is True
