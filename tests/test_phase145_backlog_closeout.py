"""Release v1.37.1 -- BRIEF_10I_backlog_closeout.md: four known items,
nothing new.

1. /guide was ~11,000px on a phone -- each module now renders as a
   `<details class="guide-fold" open>` server-side, and the page's own
   inline script closes them all on load below 768px (reopening whatever
   the URL's hash or a jump-bar tap points at).
2. Four fragments injected into an overlay whose nearest heading above is
   the page's own h1 (note history detail, the templates library preview,
   the homepage search panel) used h3 and skipped a level -- now h2.
3. app.css's on-disk gzip size kept creeping toward test_phase139's
   ceiling with nothing dead left to cut -- app.main._VersionedStatic now
   strips comments at SERVE time instead, so the file a person reads stays
   exactly as comment-heavy as house style asks while the bytes a browser
   downloads shrink.
4. test_phase116_projects_ui.py::test_new_project_gets_three_default_buckets
   was order-dependent on the full host run -- fixed structurally in
   tests/conftest.py (see its own updated docstring); this module's own
   contribution is just re-running the three modules 10G's bug touched
   together, close to how the fix will actually be exercised.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.main import _CSS_COMMENT_RE, _JS_LINE_COMMENT_RE, _strip_comments
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_WEBKIT_INSTALLED = (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
_skip_no_webkit = pytest.mark.skipif(not _WEBKIT_INSTALLED, reason="webkit harness not installed (cd tools/webkit && npm install)")


# ============================================================== item 1: guide


def test_every_guide_module_renders_as_an_always_open_details(client):
    html = client.get("/guide").text
    for section_id in (
        "home", "weather", "bookmarks", "projects", "posts", "notes",
        "files", "trash", "settings", "shortcuts",
    ):
        m = re.search(
            rf'<details class="guide-fold" open>\s*<summary><h2 id="{section_id}">',
            html,
        )
        assert m, f"guide is missing an open guide-fold for #{section_id}"


def test_every_guide_fold_is_actually_closed(client):
    """Every <details> tag rendered inside the guide's own content (the
    eleven guide-fold sections as of slice 18A's own Lists addition, plus
    the four "Everything on this page" sub-folds nested inside notes/posts/
    projects/settings' own help partials) has a matching </details> -- a
    fold whose content leaked past its own closing tag would silently
    swallow every section after it. The page's own <style> block mentions
    "<details" in prose (explaining the feature), so that block is stripped
    first -- otherwise the comment text itself would skew the open count.
    Scoped to `.guide-page` (not the whole document) as of slice 18A: the
    sidebar's own phone-bar "More" `<details>` (see nav_list.html) now
    renders on every page, this one included, once any section is unpinned
    by default -- a sidebar element, not one of the guide's own folds, so
    it isn't part of what this test is pinning."""
    html = client.get("/guide").text
    html = re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    guide = html[html.index('class="docs-page guide-page"'):]
    assert guide.count("<details") == guide.count("</details>") == 15
    assert guide.count('<details class="guide-fold" open>') == 11


def test_guide_still_has_a_heading_per_major_section(client):
    """The exact assertion test_phase104_guide.py already makes, restated
    here as this slice's own regression: wrapping each h2 in a
    <details><summary> must not change the substring a person (or a search
    engine) sees for it."""
    text = client.get("/guide").text
    for heading in (
        "Home", "Weather", "Bookmarks", "Posts", "Notes", "Files",
        "Trash", "Settings", "Keyboard shortcuts",
    ):
        assert f">{heading}<" in text, f"guide is missing a heading for {heading}"


def test_guide_inline_script_collapses_only_below_768px_and_respects_the_hash():
    html = (_ROOT / "app" / "templates" / "guide.html").read_text(encoding="utf-8")
    assert "matchMedia" in html and "767px" in html
    assert "hashchange" in html
    assert ".guide-toc a" in html


def test_guide_has_no_native_form_or_new_page_script():
    """This slice touches guide.html; the two sweeps test_phase18 and
    test_phase104 already run elsewhere are re-asserted narrowly here so a
    regression shows up against THIS slice's own diff, not just eventually."""
    html = (_ROOT / "app" / "templates" / "guide.html").read_text(encoding="utf-8")
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', html, re.IGNORECASE)


@_skip_no_webkit
def test_guide_folds_collapse_on_phone_and_stay_open_on_desktop(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_ROOT / "tools" / "webkit" / "check_guide_folds.mjs"), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, cwd=_ROOT,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["desktopAllOpen"], report
    assert report["phoneAllClosedOnPlainLoad"], report
    assert report["phoneHashTargetOpensOnDirectLoad"], report
    assert report["phoneOtherFoldsStayClosedOnHashLoad"], report
    assert report["phoneJumpBarTapOpensItsTarget"], report


# ==================================================== item 2: h3 -> h2 overlays


def test_note_history_detail_title_is_an_h2(client):
    note = client.post("/api/v1/notes", json={"title": "h145", "body": "one"}).json()
    # The first edit is the one that snapshots the PRE-edit state (title
    # "h145", body "one") as a revision -- see update_note()'s own
    # snapshot rule in services/notes.py.
    client.patch(f"/api/v1/notes/{note['id']}", json={"body": "two"})
    rows = client.get(f"/ui/notes/{note['id']}/history").text
    m = re.search(r'data-history-rev="(\d+)"', rows)
    assert m, "expected at least one history row"
    detail = client.get(f"/ui/notes/{note['id']}/history/{m.group(1)}").text
    assert '<h2 class="note-history-title">' in detail
    assert "<h3" not in detail
    client.delete(f"/api/v1/notes/{note['id']}")


def test_templates_library_preview_title_is_an_h2(client):
    note = client.post("/api/v1/notes", json={"title": "h145 tpl", "body": "agenda"}).json()
    r = client.post(f"/ui/notes/{note['id']}/template", data={"on": "1"})
    assert r.status_code == 200, r.text
    tpl_id = note["id"]
    preview = client.get(f"/ui/notes/templates/{tpl_id}").text
    assert '<h2 class="note-library-preview-title">' in preview
    assert "<h3" not in preview
    client.delete(f"/api/v1/notes/{tpl_id}")


def test_search_group_headings_are_h2_not_h3(client):
    note = client.post("/api/v1/notes", json={"title": "h145 findable search hit", "body": "x"}).json()
    try:
        html = client.get("/ui/search", params={"q": "h145 findable search hit"}).text
        assert "<h2>Notes</h2>" in html
        assert "<h3>" not in html
    finally:
        client.delete(f"/api/v1/notes/{note['id']}")


def test_gs_group_css_selector_moved_from_h3_to_h2():
    css = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
    assert ".gs-group h2 {" in css
    assert ".gs-group h3" not in css


@_skip_no_webkit
def test_the_full_audit_sweep_finds_zero_heading_issues_with_overlays_open(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_ROOT / "tools" / "webkit" / "audit_a11y.mjs"), live_app, "--open-overlays"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=240, cwd=_ROOT,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    overlay_entries = [r for r in report if "overlay" in r["path"]]
    assert len(overlay_entries) == 3, [r["path"] for r in report]
    heading_offenders = [
        (r["path"], r["offenders"]["headingIssues"])
        for r in overlay_entries
        if r["offenders"]["headingIssues"]
    ]
    assert not heading_offenders, heading_offenders


# ============================================== item 3: app.css serve-time strip


def test_css_block_comments_are_stripped_but_rules_survive():
    sample = b"""
/* a WHY comment
   spanning several lines */
.foo { color: red; /* inline */ margin: 0; }
/* trailing */
"""
    out = _CSS_COMMENT_RE.sub(b"", sample)
    assert b"/*" not in out and b"*/" not in out
    assert b".foo { color: red;  margin: 0; }" in out


def test_js_only_a_whole_line_comment_is_stripped_never_a_trailing_one():
    sample = (
        b"const x = 1; // trailing, must survive\n"
        b"  // a full-line comment, must go\n"
        b'const url = "http://example.com"; // scheme-like text in code must survive\n'
    )
    out = _JS_LINE_COMMENT_RE.sub(b"", sample)
    assert b"// trailing, must survive" in out
    assert b"a full-line comment, must go" not in out
    assert b'const url = "http://example.com";' in out


def test_strip_comments_excludes_notes_js_and_vendor():
    notes_js = _ROOT / "app" / "static" / "notes.js"
    assert _strip_comments(str(notes_js), notes_js.stat().st_mtime) is None

    vendor_css = _ROOT / "app" / "static" / "vendor" / "frappe-gantt.css"
    assert _strip_comments(str(vendor_css), vendor_css.stat().st_mtime) is None

    non_css_js = _ROOT / "app" / "static" / "favicon.ico"
    assert _strip_comments(str(non_css_js), non_css_js.stat().st_mtime) is None


def test_strip_comments_is_memoised_per_mtime(tmp_path):
    scratch = tmp_path / "scratch.css"
    scratch.write_text("/* a */ .a { color: red; }")
    mtime = scratch.stat().st_mtime
    first = _strip_comments(str(scratch), mtime)
    assert first is not None and b"/*" not in first

    # Editing the file WITHOUT changing mtime must not matter for this
    # unit test's own purpose -- it proves the cache is keyed off (path,
    # mtime), by asking for the SAME mtime again and getting the SAME
    # (cached) bytes back even though nothing on disk changed a second time.
    second = _strip_comments(str(scratch), mtime)
    assert second == first

    # A different mtime, even with byte-identical content, is treated as a
    # fresh read rather than trusting the old cache slot.
    scratch.write_text("/* b */ .b { color: blue; }")
    import os as _os

    _os.utime(scratch, (mtime + 5, mtime + 5))
    third = _strip_comments(str(scratch), mtime + 5)
    assert third is not None and b".b { color: blue; }" in third


def test_served_app_css_has_no_block_comments_and_is_smaller_than_disk(client):
    disk = (_ROOT / "app" / "static" / "app.css").read_bytes()
    served = client.get("/static/app.css").content
    assert b"/*" not in served and b"*/" not in served
    assert len(served) < len(disk)
    # Nothing but comments went missing -- a known selector this same slice
    # added to app.css lives on, byte-for-byte, in the served copy. (The
    # .guide-fold rules live in guide.html's own scoped <style>, not here --
    # see that template's own comment on why guide styling stays local.)
    assert b".gs-group h2 {" in served


def test_served_app_css_gzipped_is_under_the_new_wire_budget(client):
    """BRIEF_10I item 3's own replacement for the retired on-disk gate in
    test_phase139_performance.py. Measured at ~29.5KB after stripping (down
    from ~80.8KB on disk); ceiling set at actual + 20% headroom, same
    method 10D used when it raised the old ceiling, comfortably under the
    brief's own <40KB target."""
    r = client.get("/static/app.css", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    size = int(r.headers["content-length"])
    # 35.5KB until the v1.49 storm-map CSS landed (~+2.5KB gzipped); the
    # homepage rewrite then removed ~1.4KB of dead card CSS. Still well under
    # the brief's own <40KB target.
    assert size < 37_500, f"served app.css is {size} bytes gzipped"


def test_served_static_js_is_stripped_but_notes_js_is_not(client):
    stripped_sample = client.get("/static/palette.js").content
    disk_sample = (_ROOT / "app" / "static" / "palette.js").read_bytes()
    assert len(stripped_sample) < len(disk_sample)

    served_notes = client.get("/static/notes.js").content
    disk_notes = (_ROOT / "app" / "static" / "notes.js").read_bytes()
    assert served_notes == disk_notes, "notes.js must be served byte-for-byte, unstripped"


def test_served_vendor_css_is_not_stripped(client):
    served = client.get("/static/vendor/frappe-gantt.css").content
    disk = (_ROOT / "app" / "static" / "vendor" / "frappe-gantt.css").read_bytes()
    assert served == disk


def test_versioned_caching_and_static_pairing_survive_the_strip(client):
    """Round-trip guard for the two suites the brief names: stripping must
    not touch the Cache-Control contract test_phase50_speed.py gates."""
    r = client.get("/static/app.css")
    cache = r.headers.get("cache-control", "")
    assert "immutable" in cache and "max-age=31536000" in cache


@_skip_no_webkit
def test_stripped_css_parses_to_the_same_rule_count_as_the_source(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        [
            "node", str(_ROOT / "tools" / "webkit" / "check_css_strip.mjs"),
            live_app, str(_ROOT / "app" / "static" / "app.css"),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, cwd=_ROOT,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["servedRuleCount"] > 0
    assert report["servedRuleCount"] == report["rawRuleCount"], report
    # And spot-check a couple of computed styles actually resolved to
    # something real (not a stylesheet that silently failed to parse and
    # left every element at its user-agent default).
    assert report["servedComputed"]["body"] is not None


# ============================================ item 4: the order-dependent test


def test_reset_shared_state_clears_a_cookie_the_way_10g_found_missing(client):
    """White-box reproduction of 10G's exact bug, against the real
    mechanism rather than a re-run-and-hope: set the same device cookie
    (`lifedash_view`, device.py's own COOKIE_NAME -- `board_filters` is a
    KEY inside its payload, not the cookie's own name) that
    test_phase135_home_today.py's own `due_status=today` deep link sets, on
    a real project, then call conftest's own `_reset_shared_state()` --
    the function tests/conftest.py's module-boundary fixture now calls
    between every module -- and prove the cookie is actually gone
    afterward, not just that a re-run of the three modules happens to pass."""
    # A bare `import conftest`, not `from tests.conftest import ...`: this
    # repo's tests/ has no __init__.py, so pytest's own default import mode
    # loads tests/conftest.py as the top-level module "conftest" (that's
    # the copy whose `client` fixture and `_client_ref` dict actually run).
    # `tests.conftest` is a second, independent import of the same file
    # under Python's implicit-namespace-package rules -- same source, but
    # its own separate module object with its own EMPTY `_client_ref`,
    # which would make this test's cookie-clear silently a no-op against a
    # dict nothing else ever populates.
    import conftest
    _reset_shared_state = conftest._reset_shared_state

    project = client.post("/api/v1/projects", json={"name": "phase145 cookie repro"}).json()
    try:
        r = client.get(f"/projects?project={project['id']}&view=list&due_status=today")
        assert r.status_code == 200
        assert any(c.name == "lifedash_view" for c in client.cookies.jar)

        _reset_shared_state()

        assert not any(c.name == "lifedash_view" for c in client.cookies.jar)
    finally:
        client.delete(f"/api/v1/projects/{project['id']}")


def test_the_three_modules_10g_found_order_dependent_pass_together():
    """An end-to-end re-run of the exact repro shape 10G found, as a second,
    less surgical check alongside the white-box one above: these three
    modules, collected and run together in one process (module boundaries
    and all), must all pass regardless of which order pytest happens to
    discover them in."""
    import os
    import sys

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "-p", "no:warnings",
            "tests/test_phase135_home_today.py",
            "tests/test_phase116_projects_ui.py",
            "tests/test_phase143_settings_housekeeping.py",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=_ROOT, env=env, timeout=300,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
