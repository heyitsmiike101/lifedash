"""Slice 10H: BRIEF_10H_phone_board.md's three phone fixes.

1. The board's column strip snaps one column at a time under the phone
   breakpoint instead of leaving one column visible and a bare 20px peek
   of the next with nothing saying there are three columns at all.
2. A column indicator (one pill per bucket, with counts) renders under the
   view-options bar on a phone, highlighted by an IntersectionObserver as
   the strip scrolls and tappable to jump.
3. /guide gets a sticky, horizontally-scrolling jump list on a phone instead
   of an 11,000px page with no way to jump -- reusing the existing desktop
   TOC rather than duplicating its own anchor list a second time.

Same split every other phase in this suite uses: server-side/CSS-text
assertions here need no browser at all, and the real-WebKit half (board
drag with SortableJS autoscroll, the a11y sweep) is skipped wherever the
tools/webkit harness isn't installed.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_PROJECTS_JS = (_ROOT / "app" / "static" / "projects.js").read_text(encoding="utf-8")
_BOARD_PARTIAL = (_ROOT / "app" / "templates" / "partials" / "projects_board.html").read_text(encoding="utf-8")
_GUIDE_HTML = (_ROOT / "app" / "templates" / "guide.html").read_text(encoding="utf-8")
_FILTER_BAR = (_ROOT / "app" / "templates" / "partials" / "projects_filter_bar.html").read_text(encoding="utf-8")
_BOARD_DRAG = _ROOT / "tools" / "webkit" / "check_board_drag.mjs"
_AUDIT = _ROOT / "tools" / "webkit" / "audit_a11y.mjs"

_webkit_installed = (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()


def _phone_media_block(css: str) -> str:
    """Pulls out the body of the `@media (max-width: 700px)` block that
    carries the board's phone rules (the same breakpoint every other phone
    rule in this file already uses -- see its own header comment on
    `.board-col-strip`'s snap rule) -- a plain brace counter, since this
    file's media queries can nest comments (and, elsewhere, other braces
    inside `color-mix()`/`calc()`) that a regex alone would mis-balance."""
    marker = "/* Columns snap one-at-a-time"
    start = css.index(marker)
    open_brace = css.index("{", css.rindex("@media", 0, start))
    depth = 0
    i = open_brace
    while True:
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    return css[open_brace:i + 1]


# --------------------------------------------------------------- fix 1: CSS


def test_snap_scrolling_rules_live_inside_the_phone_media_query():
    block = _phone_media_block(_APP_CSS)
    assert "scroll-snap-type: x mandatory" in block
    assert "scroll-snap-align: start" in block
    assert "scroll-padding" in block
    # `overscroll-behavior-x: contain` was tried and deliberately dropped --
    # real-WebKit testing found it silently defeats SortableJS's own
    # autoscroll in this engine (a held edge-drag never once moves
    # scrollLeft with `contain`; the default `auto` scrolls immediately).
    # See the CSS's own comment and the phone-autoscroll webkit check below.
    # (Scoped to the actual `.board-col-strip` DECLARATION, not this test's
    # own comment two lines up, which necessarily says the property's name.)
    strip_rule = re.search(r"\.board-col-strip \{[^}]*\}", block)
    assert strip_rule and "overscroll-behavior-x" not in strip_rule.group(0)
    # Not 85vw any more -- the brief's own complaint was that 85vw left too
    # thin (and unlabelled) a peek of the next column. The comment above the
    # rule is allowed to still SAY "85vw" (it's explaining the change); only
    # the actual `.board-col` declaration is checked here.
    col_rule = re.search(r"\.board-col \{[^}]*\}", block)
    assert col_rule and "85vw" not in col_rule.group(0)
    assert "calc(100vw" in col_rule.group(0)


def test_snap_rules_do_not_leak_outside_the_phone_media_query():
    # The desktop board rule (no snap-type at all) must stay untouched --
    # a snap type set globally would make a WIDE desktop board's own
    # horizontal scroll jump a whole column at a time too.
    desktop_block = _APP_CSS[_APP_CSS.index(".board-col-strip {"):_APP_CSS.index(".board-col-strip {") + 200]
    assert "scroll-snap-type" not in desktop_block


def test_snap_type_is_suspended_during_an_active_card_drag():
    # Real-WebKit testing (check_board_drag.mjs's own phone-autoscroll pass)
    # found that `scroll-snap-type` on the strip -- mandatory OR proximity,
    # either one -- silently defeats SortableJS's own autoscroll in this
    # engine, with no `overscroll-behavior` involved at all. The fix is a
    # class toggled for exactly the span of a drag (projects.js's own
    # onStart/onEnd on the card Sortable), not a CSS change alone.
    block = _phone_media_block(_APP_CSS)
    assert ".board-col-strip.is-dragging-card { scroll-snap-type: none; }" in block
    assert "is-dragging-card" in _PROJECTS_JS
    assert "onStart:" in _PROJECTS_JS


# ------------------------------------------------------- fix 2: indicator


def test_indicator_markup_renders_one_pill_per_bucket_with_counts(client):
    project = client.post("/api/v1/projects", json={"name": "phone board indicator"}).json()
    try:
        # GET .../board is the agent-facing read of the exact same
        # bucket/item structure the template loops over -- no HTML parsing
        # needed to learn each default bucket's own id.
        board = client.get(f"/api/v1/projects/{project['id']}/board").json()
        names = {col["bucket"]["name"]: col["bucket"]["id"] for col in board}
        assert {"Backlog", "Doing", "Done"} <= set(names)

        item = client.post(
            f"/api/v1/projects/{project['id']}/items",
            json={"title": "indicator card", "bucket_id": names["Doing"]},
        ).json()
        try:
            html = client.get(f"/projects?project={project['id']}&view=board").text
            assert 'class="board-col-indicator"' in html

            # One pill per bucket, each carrying the bucket id and its own
            # rendered count -- Doing shows 1 now that a card lives there.
            for bucket_name, count in (("Backlog", 0), ("Doing", 1), ("Done", 0)):
                bucket_id = names[bucket_name]
                pill_re = re.compile(
                    r'data-indicator-bucket="%d"[^>]*aria-pressed="(true|false)">\s*%s\s+%d'
                    % (bucket_id, re.escape(bucket_name), count)
                )
                assert pill_re.search(html), f"no pill for {bucket_name} ({count}) in:\n{html}"

            # Exactly one pill starts pressed (the first bucket) -- the
            # IntersectionObserver corrects this once the page has laid out,
            # but the server-rendered default has to be a single truthy pill,
            # never zero and never all of them.
            pressed = re.findall(r'board-col-indicator-pill[^>]*aria-pressed="true"', html)
            assert len(pressed) == 1
        finally:
            client.delete(f"/api/v1/notes/{item['note_id']}")
    finally:
        client.delete(f"/api/v1/projects/{project['id']}")


def test_indicator_is_inside_the_pulse_target_so_a_refresh_carries_it():
    # #projects-body is what pulse re-fetches wholesale, and BOTH the filter
    # bar and the board partial render inside it (partials/projects_body.html
    # includes them back to back). The indicator moved from the board
    # partial into the filter bar so it shares the phone "View options" row
    # (one control row before the first card, not two -- test_phase137's
    # 260px gate); it must still be inside that pulse target, and must not
    # be rendered twice.
    assert '"board-col-indicator"' in _FILTER_BAR
    assert "data-indicator-bucket" in _FILTER_BAR
    assert 'aria-pressed="{{' in _FILTER_BAR
    assert '"board-col-indicator"' not in _BOARD_PARTIAL
    body = (_ROOT / "app" / "templates" / "partials" / "projects_body.html").read_text(encoding="utf-8")
    assert 'id="projects-body"' in body
    assert body.index('id="projects-body"') < body.index('partials/projects_filter_bar.html')


def test_indicator_hidden_on_desktop_and_shown_under_the_phone_breakpoint():
    before_media = _APP_CSS[:_APP_CSS.index("@media (max-width: 700px)", _APP_CSS.index(".board-col-strip {"))]
    # The base (desktop-scope) rule must hide it.
    base_rule = re.search(r"\.board-col-indicator\s*\{[^}]*\}", _APP_CSS, re.S)
    assert base_rule and "display: none" in base_rule.group(0)
    block = _phone_media_block(_APP_CSS)
    assert ".board-col-indicator { display: flex; }" in block


def test_projects_js_wires_the_indicator_with_an_intersection_observer():
    assert "IntersectionObserver" in _PROJECTS_JS
    assert "board-col-indicator-pill" in _PROJECTS_JS
    assert "aria-pressed" in _PROJECTS_JS
    assert "scrollIntoView" in _PROJECTS_JS
    # Re-wired after every board re-render, same rule the Sortable
    # instances above it in the same file already follow.
    idx = _PROJECTS_JS.index("column indicator")
    section = _PROJECTS_JS[idx:idx + 3000]
    assert "htmx:afterSettle" in section


# ---------------------------------------------------------------- fix 3: guide


def test_guide_toc_lists_every_h2_heading_with_a_matching_id():
    heading_ids = re.findall(r'<h2 id="([^"]+)">', _GUIDE_HTML)
    assert len(heading_ids) >= 8   # every section, not just a couple

    toc_hrefs = re.findall(r'<a href="#([^"]+)">', _GUIDE_HTML[
        _GUIDE_HTML.index('class="guide-toc"'):_GUIDE_HTML.index("</nav>")
    ])
    assert set(heading_ids) == set(toc_hrefs)


def test_guide_toc_becomes_a_sticky_scrolling_bar_under_768px():
    m = re.search(r"@media \(max-width: 767px\) \{(.*?)\n  \}\n", _GUIDE_HTML, re.S)
    assert m, "no phone media query found in guide.html"
    block = m.group(1)
    assert "position: sticky" in block
    assert "overflow-x: auto" in block
    assert ".guide-toc" in block


def test_guide_page_renders_the_toc_and_all_headings(client):
    html = client.get("/guide").text
    assert 'class="guide-toc"' in html
    for anchor in ("home", "weather", "bookmarks", "projects", "posts",
                   "notes", "files", "trash", "settings", "shortcuts"):
        assert f'id="{anchor}"' in html
        assert f'href="#{anchor}"' in html


# ----------------------------------------------------------- real browser


pytestmark_webkit = pytest.mark.skipif(
    not _webkit_installed,
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_the_board_drag_still_works_at_375_with_snap_and_autoscroll(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_BOARD_DRAG), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=240,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # The pre-existing desktop/phone/WIP/pulse-swap legs (BRIEF_5C, already
    # covered by test_phase121) still have to pass -- a regression here
    # would mean this slice's own CSS changes broke the ordinary drag.
    #
    # Slice 12H: the desktop half of this used to assert `domInDoing` alone,
    # which is true of a card sitting in ANY column the DOM happens to have
    # put it in mid-render. It now says the whole sentence -- the server
    # agrees the card is in Doing, and `done_at` is still unset, which is
    # the only thing that distinguishes "landed in Doing" from "overshot
    # into Done". That distinction is exactly what turned a fast-sweep
    # helper bug into a plausible-looking board regression; see
    # tests/test_phase156_board_drag.py for the full story.
    assert report["desktop"]["domInDoing"] is True
    assert report["desktop"]["serverInDoing"] is True
    assert report["desktop"]["doneAtAfterDoing"] is None
    assert report["phone"]["domInDoing"] is True
    assert report["phone"]["serverInDoing"] is True

    # This slice's own addition: SortableJS's autoscroll actually moved the
    # 375px strip (not just "the drop happened to land somewhere"), and the
    # card ended up in Doing on both the DOM and the server afterwards.
    auto = report["phoneAutoscroll"]
    assert auto["scrollAdvanced"] is True, "the strip never scrolled during the held drag"
    assert auto["domInDoing"] is True
    assert auto["serverInDoing"] is True


@pytestmark_webkit
def test_board_and_guide_have_zero_a11y_offenders_at_375(live_app: str) -> None:  # noqa: F811
    import os
    import urllib.parse
    import urllib.request

    # `live_app` is module-scoped, and the board-drag test above it in this
    # same module already minted a key (mintProjectsKey, over
    # /ui/settings/api-keys) to read done_at back -- creating a database's
    # FIRST key flips BOTH `api_require_key_for_reads`/`_writes` on for the
    # rest of that database's life (see services/api_keys.py::create_key's
    # own docstring), so a plain unauthenticated /api/v1 call that worked
    # fine in isolation now gets a 401. Minting a second, fully-scoped key
    # here and sending it as a bearer token is what keeps this test honest
    # regardless of what ran before it in the same live server.
    key_resp = urllib.request.urlopen(urllib.request.Request(
        live_app + "/ui/settings/api-keys",
        data=urllib.parse.urlencode({
            "name": "a11y-audit-seed", "new_actor_handle": "a11yauditseed",
            "actor_display_name": "A11y Audit Seed",
            "notes_r": "1", "notes_w": "1", "posts_r": "1", "posts_w": "1",
            "projects_r": "1", "projects_w": "1",
        }).encode(),
        method="POST",
    ), timeout=10).read().decode()
    m = re.search(r'id="api-key-plaintext" value="([^"]+)"', key_resp)
    assert m, "couldn't mint a seed api key: " + key_resp[:500]
    auth = {"Authorization": f"Bearer {m.group(1)}"}

    def post(path: str, data: dict) -> dict:
        req = urllib.request.Request(
            live_app + path, data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", **auth}, method="POST",
        )
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    note_id = json.loads(
        urllib.request.urlopen(
            urllib.request.Request(live_app + "/api/v1/notes", headers=auth), timeout=5
        ).read()
    )[0]["id"]
    post_row = post("/api/v1/posts", {"body": "phone board a11y post"})
    project = post("/api/v1/projects", {"name": "phone board a11y project"})

    env = dict(os.environ)
    env["AUDIT_NOTE_ID"] = str(note_id)
    env["AUDIT_POST_ID"] = str(post_row["id"])
    env["AUDIT_PROJECT_ID"] = str(project["id"])

    result = subprocess.run(
        ["node", str(_AUDIT), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=480, cwd=_ROOT, env=env,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    offenders = []
    for entry in report:
        if entry["width"] != 375:
            continue
        if "view=board" not in entry["path"] and "/guide" not in entry["path"]:
            continue
        o = entry["offenders"]
        total = (len(o["unnamedControls"]) + len(o["divAsButton"]) + len(o["noFocusRing"])
                  + len(o["lowContrast"]) + len(o["imagesNoAlt"]) + len(o["headingIssues"]))
        if total:
            offenders.append((entry["path"], entry["width"], o))

    assert not offenders, json.dumps(offenders, indent=2)[:4000]
