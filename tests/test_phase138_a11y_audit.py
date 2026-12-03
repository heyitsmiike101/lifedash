"""Slice 10A: an accessibility & keyboard audit across every page.

Slice 1B (test_phase113_a11y.py) checked the note modal's own focus trap and
a handful of icon-only buttons. This slice widens the lens to the whole app --
every page, at desktop and phone width -- using the hand-written sweep in
tools/webkit/audit_a11y.mjs (no axe, no new dependency: the accessibility
tree and computed styles Playwright already exposes are enough for what this
brief asks for).

Two halves, same split test_phase113 already drew:

* Server-side checks over the RENDERED HTML of every page, parsed with the
  stdlib parser -- one h1 per page, no skipped heading levels, every <img>
  has alt, the skip link is the first link on the page, aria-pressed on the
  vote arrows, and the --text-dim token (parsed straight out of app.css)
  actually holds 4.5:1 against the card background it is used on.
* The real-browser sweep, which is the only thing that can answer "does
  every button have a *computed* accessible name" and "does Tab actually
  leave a visible ring everywhere" -- skipped wherever the WebKit harness
  isn't installed, same as every other tools/webkit check.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_AUDIT = _ROOT / "tools" / "webkit" / "audit_a11y.mjs"
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")

# Every page the brief names, plus the query strings that need a real id --
# filled in per-test from whatever the `client` fixture already has lying
# around (or a note/post/project this module seeds and cleans up itself).
PAGE_PATHS = [
    "/", "/posts", "/projects", "/notes", "/bookmarks", "/lists", "/files",
    "/weather", "/settings", "/guide",
]


# ------------------------------------------------------------ HTML parsing


class _PageScan(HTMLParser):
    """Enough of a DOM to answer the server-side checks below: the sequence
    of headings, every <img>'s alt, and each button/a's own attrs plus the
    text between its open and close tag (accumulated while the tag is on the
    stack, same shape test_phase35's own _TreeBuilder uses for the same
    reason -- a real nested tree is more than this needs)."""

    _VOID = {"br", "hr", "img", "input", "meta", "link"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.headings: list[int] = []
        self.images: list[dict[str, str]] = []
        self.controls: list[dict] = []   # button/a/input, in document order
        self.first_link_href: str | None = None
        self._stack: list[tuple[str, dict, list[str]]] = []  # tag, attrs, text-parts
        # Every open tag, so a control nested arbitrarily deep under an
        # [inert] ancestor can be recognised as inert too -- home_notes_card's
        # own note preview is exactly this: a checklist's checkboxes render
        # for real (so the preview looks right), inside a `.home-square-body`
        # marked inert on purpose (see that template's own comment) so
        # neither a click nor a Tab ever reaches them there. An inert
        # control is not a control a keyboard or screen-reader user can ever
        # land on, so "no accessible name" is not an offense a real browser
        # would ever surface for it either.
        self._all_tags: list[tuple[str, bool]] = []   # tag, is_inert
        self._inert_depth = 0

    def _attrs_dict(self, attrs) -> dict[str, str]:
        return {k: (v if v is not None else "") for k, v in attrs}

    def handle_starttag(self, tag, attrs):
        a = self._attrs_dict(attrs)
        is_inert = "inert" in a
        if is_inert:
            self._inert_depth += 1
        if tag not in self._VOID:
            self._all_tags.append((tag, is_inert))
        if tag == "img":
            self.images.append(a)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.headings.append(int(tag[1]))
        if tag == "a" and self.first_link_href is None and "href" in a:
            self.first_link_href = a["href"]
        if tag in ("button", "a", "input"):
            self._stack.append((tag, a, [], self._inert_depth > 0))
        elif self._stack:
            # Nested markup (an <img alt="..."> inside a button, say)
            # contributes no text of its own but its attrs might carry the
            # name (alt) -- recorded so the closing handler can fall back to it.
            if tag == "img" and a.get("alt"):
                self._stack[-1][2].append(a["alt"])

    def handle_startendtag(self, tag, attrs):
        # A void/self-closed tag never nests anything, so its own `inert`
        # (rare, but not impossible) never needs to survive past this call --
        # unlike handle_starttag, nothing here pushes onto _all_tags, and
        # (unlike handle_endtag) nothing here pops it either.
        a = self._attrs_dict(attrs)
        was_inert = self._inert_depth > 0 or "inert" in a
        if tag in ("button", "a", "input"):
            if not was_inert:
                self.controls.append({"tag": tag, "attrs": a, "text": ""})
            return
        if tag == "img":
            self.images.append(a)

    def handle_endtag(self, tag):
        while self._all_tags and self._all_tags[-1][0] != tag:
            # Recover from an unclosed tag (a void element missed by _VOID,
            # or genuinely mismatched markup) rather than desyncing the
            # inert count for the rest of the document.
            _, was_inert = self._all_tags.pop()
            if was_inert:
                self._inert_depth -= 1
        if self._all_tags and self._all_tags[-1][0] == tag:
            _, was_inert = self._all_tags.pop()
            if was_inert:
                self._inert_depth -= 1
        if tag in ("button", "a", "input") and self._stack and self._stack[-1][0] == tag:
            t, a, parts, was_inert = self._stack.pop()
            if not was_inert:
                self.controls.append({"tag": t, "attrs": a, "text": "".join(parts).strip()})

    def handle_data(self, data):
        if self._stack:
            self._stack[-1][2].append(data)


def _scan(html: str) -> _PageScan:
    p = _PageScan()
    p.feed(html)
    return p


def _accessible_name(control: dict) -> str:
    a = control["attrs"]
    if a.get("aria-label", "").strip():
        return a["aria-label"].strip()
    if control["text"].strip():
        return control["text"].strip()
    if a.get("title", "").strip():
        return a["title"].strip()
    if a.get("value", "").strip() and a.get("type") in ("submit", "button"):
        return a["value"].strip()
    if a.get("placeholder", "").strip() and control["tag"] == "input":
        return a["placeholder"].strip()
    return ""


# -------------------------------------------------------------- fixtures


@pytest.fixture(scope="module")
def seeded(client):
    """One note, one post and one project -- enough for every page in
    PAGE_PATHS to render its "with an item open" state too. Cleaned up at
    teardown: `client` is the session-scoped TestClient every other test
    module shares, and HOUSE_RULES is explicit that a module minting rows
    against a shared fixture has to put them back."""
    note = client.post("/api/v1/notes", json={"title": "a11y", "body": "hello"}).json()
    post = client.post("/api/v1/posts", json={"body": "a11y post"}).json()
    project = client.post("/api/v1/projects", json={"name": "a11y project"}).json()
    board = client.post("/api/v1/lists", json={"name": "a11y list", "kind": "shopping"}).json()
    client.post(f"/api/v1/lists/{board['id']}/items", json={"name": "milk"})
    try:
        yield {
            "note": note["id"], "post": post["id"], "project": project["id"],
            "board": board["id"],
        }
    finally:
        client.delete(f"/api/v1/notes/{note['id']}")
        # A root post can only be archived, not hard-deleted -- see
        # ui_delete_post's own docstring in ui.py (that route is for a
        # REPLY only).
        client.post(f"/ui/posts/{post['id']}/archive")
        client.delete(f"/api/v1/projects/{project['id']}")
        client.delete(f"/api/v1/lists/{board['id']}")


def _all_page_htmls(client, seeded) -> dict[str, str]:
    ids = seeded
    paths = PAGE_PATHS + [
        f"/posts?post={ids['post']}",
        f"/notes?note={ids['note']}",
        f"/projects?project={ids['project']}&view=board",
        f"/projects?project={ids['project']}&view=list",
        f"/projects?project={ids['project']}&view=calendar",
        f"/lists?board={ids['board']}",
    ]
    out = {}
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code}"
        out[path] = r.text
    return out


# ------------------------------------------------------------------ (g)


def test_every_page_has_exactly_one_h1_and_no_skipped_heading_levels(client, seeded):
    for path, html in _all_page_htmls(client, seeded).items():
        scan = _scan(html)
        h1_count = scan.headings.count(1)
        assert h1_count == 1, f"{path}: h1 count = {h1_count} ({scan.headings})"
        prev = 0
        for h in scan.headings:
            if prev:
                assert h <= prev + 1, f"{path}: skipped from h{prev} to h{h}"
            prev = h


# ------------------------------------------------------------------ (e)


def test_every_image_has_an_alt_attribute(client, seeded):
    for path, html in _all_page_htmls(client, seeded).items():
        scan = _scan(html)
        for img in scan.images:
            assert "alt" in img, f"{path}: <img src={img.get('src')!r}> has no alt"


# ------------------------------------------------------------------ (a)


def test_every_button_link_and_input_has_an_accessible_name(client, seeded):
    # A handful of controls are legitimately name-by-context (a hidden CSRF
    # field, say) -- input[type=hidden] is the one broad, defensible
    # exemption; everything else on a real page needs a name of its own.
    for path, html in _all_page_htmls(client, seeded).items():
        scan = _scan(html)
        for c in scan.controls:
            if c["tag"] == "input" and c["attrs"].get("type") == "hidden":
                continue
            if c["attrs"].get("aria-hidden") == "true":
                continue
            name = _accessible_name(c)
            assert name, f"{path}: unnamed <{c['tag']} {c['attrs']}>"


# ------------------------------------------------------------- skip link


def test_the_skip_link_is_the_first_link_on_every_page(client, seeded):
    for path, html in _all_page_htmls(client, seeded).items():
        assert 'class="skip-link"' in html, f"{path}: no skip link"
        scan = _scan(html)
        assert scan.first_link_href == "#content", (
            f"{path}: first link is {scan.first_link_href!r}, not the skip link"
        )
    assert 'id="content"' in client.get("/").text


# --------------------------------------------------------- vote arrows


def test_vote_arrows_carry_aria_pressed(client, seeded):
    html = client.get(f"/posts?post={seeded['post']}").text
    assert html.count('class="post-vote post-vote-up') >= 1
    # Every post-vote button on the page states its own pressed state --
    # a screen reader has no other way to tell "you already upvoted this"
    # from the visual-only is-active class.
    up_buttons = re.findall(r'<button[^>]*class="post-vote post-vote-up[^>]*>', html)
    down_buttons = re.findall(r'<button[^>]*class="post-vote post-vote-down[^>]*>', html)
    assert up_buttons and down_buttons
    for tag in up_buttons + down_buttons:
        assert "aria-pressed=" in tag, tag


def test_comment_and_share_pills_name_include_more_than_the_glyph(client, seeded):
    html = client.get(f"/posts?post={seeded['post']}").text
    assert 'data-post-share=' in html
    idx = html.find("post-share-pill")
    assert idx != -1
    snippet = html[idx - 200: idx + 200]
    assert "aria-label=" in snippet


# --------------------------------------------------------- reduced motion


def test_reduced_motion_media_query_is_present_in_app_css():
    assert "prefers-reduced-motion: reduce" in _APP_CSS
    # The toast's own entrance animation is the one this slice added a guard
    # for -- .save-ok and the others already had theirs from earlier slices.
    idx = _APP_CSS.find(".toast {")
    assert idx != -1
    tail = _APP_CSS[idx: idx + 800]
    assert "@media (prefers-reduced-motion: reduce) { .toast" in tail


# --------------------------------------------------------------- contrast


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def chan(c: int) -> float:
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (chan(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(_hex_to_rgb(fg_hex)) + 0.05
    l2 = _relative_luminance(_hex_to_rgb(bg_hex)) + 0.05
    return max(l1, l2) / min(l1, l2)


def _token(name: str) -> str:
    m = re.search(rf"--{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}})", _APP_CSS)
    assert m, f"token --{name} not found in app.css"
    return m.group(1)


def test_text_dim_meets_aa_contrast_against_the_card_and_raised_backgrounds():
    text_dim = _token("text-dim")
    bg_card = _token("bg-card")
    bg_raised = _token("bg-raised")
    for bg in (bg_card, bg_raised):
        ratio = _contrast(text_dim, bg)
        assert ratio >= 4.5, f"--text-dim {text_dim} on {bg} is only {ratio:.2f}:1"


# ---------------------------------------------------------------- real WebKit


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_the_full_audit_sweep_finds_zero_offenders(live_app: str) -> None:  # noqa: F811
    import os
    import urllib.request

    # live_app is seeded with one note (test_phase38's own fixture); a post
    # and a project are missing from it, so this test seeds those two itself
    # against the SAME live server before running the sweep -- the sweep's
    # own env vars (AUDIT_*) are how audit_a11y.mjs learns which ids to visit.
    def post(path: str, data: dict) -> dict:
        req = urllib.request.Request(
            live_app + path, data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    note_id = json.loads(
        urllib.request.urlopen(live_app + "/api/v1/notes", timeout=5).read()
    )[0]["id"]
    post_row = post("/api/v1/posts", {"body": "webkit a11y post"})
    project = post("/api/v1/projects", {"name": "webkit a11y project"})
    board = post("/api/v1/lists", {"name": "webkit a11y list", "kind": "shopping"})

    env = dict(os.environ)
    env["AUDIT_NOTE_ID"] = str(note_id)
    env["AUDIT_POST_ID"] = str(post_row["id"])
    env["AUDIT_PROJECT_ID"] = str(project["id"])
    env["AUDIT_BOARD_ID"] = str(board["id"])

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
        o = entry["offenders"]
        total = (len(o["unnamedControls"]) + len(o["divAsButton"]) + len(o["noFocusRing"])
                  + len(o["lowContrast"]) + len(o["imagesNoAlt"]) + len(o["headingIssues"]))
        if total:
            offenders.append((entry["path"], entry["width"], o))

    assert not offenders, json.dumps(offenders, indent=2)[:4000]
