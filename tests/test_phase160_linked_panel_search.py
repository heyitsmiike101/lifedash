"""The Linked panel's "+ Link" search never worked -- note #47, the owner's
loudest complaint, written three times.

Root cause (proven in a real browser against the live host, not
re-investigated here -- see BRIEF_14C_linked_panel_search.md):
`.linked-panel-add-input` in partials/linked_panel.html carried `hx-get`,
`hx-trigger`, `hx-target`, `hx-swap` and `hx-vals` -- but no `name`. htmx
names a request parameter after the input's OWN `name`; with none, every
keystroke sent `/ui/links/picker?src_kind=...&src_id=...` with no `q` at
all, and `q: str = ""` on the route made that failure silent -- 200, empty
body, indistinguishable from "no matches" unless you already knew to look.

Every earlier test of this box (test_phase154_linking.py's own combobox
section) only ever grepped the rendered HTML for `role="combobox"` and the
like -- true on this exact broken markup, because the bug is an attribute
that's ABSENT, not one that's wrong. None of them ever typed a character and
looked for a row. This module is the fix's proof, in three layers:

1. A named regression pin on the one input this bug lived in.
2. A general sweep -- every hx-get/hx-post-bearing input, select or textarea
   in every template needs a `name`, or it silently searches/submits the
   empty string forever. Runs over every template file, not just this one,
   so the next control built the same way fails CI instead of shipping.
3. An end-to-end test that does not know the input is called "q" -- it reads
   the name straight off the rendered tag the way htmx itself would, and
   builds the request from that. Delete the `name` attribute again and this
   test goes back to red without anyone updating it, which a test that just
   asserts `name="q"` literally in the markup would not do.

The full keyboard contract (arrow keys, Enter creating a link and
re-rendering the panel, Escape clearing the box) needs a real DOM and is
covered by tools/webkit/check_linked_panel_search.mjs, across all four
surfaces the panel renders on: a note, a project item, a post thread, and a
project's own header.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import Link
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc
from app.services import projects as projects_svc
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_TEMPLATES = _ROOT / "app" / "templates"
_LINKED_PANEL_HTML = (_TEMPLATES / "partials" / "linked_panel.html").read_text(encoding="utf-8")
_CHECK = _ROOT / "tools" / "webkit" / "check_linked_panel_search.mjs"


@pytest.fixture(autouse=True)
def _tables_exist(client):
    """First fixture in the module has to be the session-scoped `client` --
    same fixture-ordering reasoning test_phase119_links.py's own
    `_tables_exist` gives -- or `session` boots the scratch DB before the
    app's lifespan has run its migrations."""
    return client


@pytest.fixture(autouse=True)
def _clean_links(session):
    def _reset():
        session.execute(delete(Link))
        session.commit()
    _reset()
    yield
    _reset()


# =================================================== 1. the named regression


def test_the_link_bar_input_carries_name_q():
    """The one-word attribute the bug was. Pinned by name so a future
    "clean up this redundant attribute" pass has to look twice."""
    match = re.search(
        r'<input[^>]*class="linked-panel-add-input"[^>]*>', _LINKED_PANEL_HTML,
    )
    assert match, "couldn't find the link bar's own <input> in linked_panel.html"
    name_match = re.search(r'\bname="([^"]*)"', match.group(0))
    assert name_match is not None, "the link bar's <input> has no name= at all"
    assert name_match.group(1) == "q", (
        "the link bar's name must match ui_links_picker's own `q` parameter"
    )


# ============================================================ 2. the sweep
#
# Every hx-get/hx-post-bearing <input>/<select>/<textarea> in every template
# needs a name, or htmx sends nothing for it and the control looks broken
# instead of failing loudly. A button carrying hx-vals (a link-picker row, a
# checklist toggle) is not this bug -- hx-vals supplies its own values
# server-side, with nothing depending on the element's own value at all.

_HX_INPUT_RE = re.compile(
    r"<(input|select|textarea)\b[^>]*>", re.IGNORECASE | re.DOTALL,
)


def _hx_bearing_value_inputs() -> list[tuple[Path, int, str]]:
    """(file, 1-based line, tag text) for every input/select/textarea in the
    template tree that itself carries hx-get or hx-post -- the shape that
    needs its own `name` for htmx to send anything at all."""
    found = []
    for path in sorted(_TEMPLATES.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        for m in _HX_INPUT_RE.finditer(text):
            tag = m.group(0)
            if "hx-get" in tag or "hx-post" in tag:
                line = text.count("\n", 0, m.start()) + 1
                found.append((path, line, tag))
    return found


def test_every_hx_bearing_form_control_has_a_name():
    offenders = [
        f"{path.relative_to(_ROOT)}:{line}: {' '.join(tag.split())[:160]}"
        for path, line, tag in _hx_bearing_value_inputs()
        if re.search(r"\bname\s*=", tag) is None
    ]
    assert offenders == [], (
        "these controls send their own value on an htmx trigger but carry no "
        "name -- htmx names the request parameter after the input's own name, "
        "so without one the value is silently dropped:\n" + "\n".join(offenders)
    )


def test_the_sweep_actually_found_more_than_the_one_known_control():
    """A sweep that only ever sees the one input this phase already fixed is
    not proving anything about the REST of the app -- this pins that the
    scan genuinely walked other hx-bearing controls (item_strip.html's
    bucket/priority/assignee selects, the date/number fields, settings'
    checkboxes) and found them already correct, not that it silently
    matched nothing."""
    all_found = _hx_bearing_value_inputs()
    assert len(all_found) >= 10, (
        f"only found {len(all_found)} hx-bearing form controls across the "
        "template tree -- the scan regex likely stopped matching"
    )
    files_covered = {path.name for path, _, _ in all_found}
    assert "item_strip.html" in files_covered
    assert "linked_panel.html" in files_covered


# ============================================ 3. end-to-end, name discovered


def _extract_input_name(html: str, input_class: str) -> str | None:
    """Reads the `name` htmx would actually use off a rendered <input>, the
    same way the browser does -- never hardcodes "q", so this test cannot
    pass by accident if the attribute goes missing again under a different
    name."""
    match = re.search(
        rf'<input[^>]*class="{re.escape(input_class)}"[^>]*>', html,
    )
    assert match, f"no <input class=\"{input_class}\"> in the rendered panel"
    name_match = re.search(r'\bname="([^"]*)"', match.group(0))
    return name_match.group(1) if name_match else None


def test_typing_in_the_note_panel_finds_a_real_row_end_to_end(client, session):
    """This is the test that would have caught the actual bug: it builds the
    picker request the way htmx would -- from whatever `name` the rendered
    input carries, not a hardcoded `q=`. Before the fix, `_extract_input_name`
    returns None, the built request carries no query param at all, and the
    assertion below fails exactly the way the live bug did (empty body, no
    row) instead of passing for the wrong reason."""
    host = notes_svc.create_note(session, body="host", title="Search Host Note")
    target = notes_svc.create_note(session, body="findme", title="Zzzendtoend Target")
    session.commit()
    try:
        panel = client.get(f"/ui/links/note/{host.id}")
        assert panel.status_code == 200
        name = _extract_input_name(panel.text, "linked-panel-add-input")
        assert name is not None, "the link bar's <input> has no name -- htmx would send nothing"

        params = {name: "Zzzendtoend", "src_kind": "note", "src_id": host.id}
        r = client.get("/ui/links/picker", params=params)
        assert r.status_code == 200
        assert "Zzzendtoend Target" in r.text
        assert "linked-panel-pick" in r.text
    finally:
        notes_svc.delete_note(session, host.id)
        notes_svc.delete_note(session, target.id)
        session.commit()


def test_typing_in_the_project_item_panel_finds_a_real_row_end_to_end(client, session):
    """Same proof, on the OTHER surface the brief calls out by name: a
    project item's own Linked panel is served by the same
    /ui/links/note/{id} route (normalise() turns it into an "item" panel),
    so this is the one genuinely different code path (links_svc.normalise)
    the note-only test above does not exercise."""
    project = projects_svc.create_project(session, name="Zzzitempanel Board")
    bucket = sorted(project.buckets, key=lambda b: b.position)[0]
    item = projects_svc.create_item(session, project, bucket, title="Search Host Item")
    target = notes_svc.create_note(session, body="findme", title="Zzzenditem Target")
    session.commit()
    try:
        panel = client.get(f"/ui/links/note/{item.note_id}")
        assert panel.status_code == 200
        # An item's own id (in links_svc, in this panel's DOM id, in every
        # hx-vals its buttons carry) is the underlying NOTE's id, not
        # ProjectItem.id -- see links_svc.normalise's own "note<->item" note.
        assert f'id="linked-panel-item-{item.note_id}"' in panel.text
        name = _extract_input_name(panel.text, "linked-panel-add-input")
        assert name is not None

        params = {name: "Zzzenditem", "src_kind": "item", "src_id": item.note_id}
        r = client.get("/ui/links/picker", params=params)
        assert r.status_code == 200
        assert "Zzzenditem Target" in r.text
    finally:
        projects_svc.delete_project(session, project, hard=True)
        notes_svc.delete_note(session, target.id)
        session.commit()


def test_typing_in_the_post_thread_panel_finds_a_real_row_end_to_end(client, session):
    post, _ = posts_svc.create_post(session, body="host post")
    target = notes_svc.create_note(session, body="findme", title="Zzzendpost Target")
    session.commit()
    try:
        panel = client.get(f"/ui/links/post/{post.id}")
        assert panel.status_code == 200
        name = _extract_input_name(panel.text, "linked-panel-add-input")
        assert name is not None

        params = {name: "Zzzendpost", "src_kind": "post", "src_id": post.id}
        r = client.get("/ui/links/picker", params=params)
        assert r.status_code == 200
        assert "Zzzendpost Target" in r.text
    finally:
        notes_svc.delete_note(session, target.id)
        session.commit()


def test_typing_in_the_project_panel_finds_a_real_row_end_to_end(client, session):
    project = projects_svc.create_project(session, name="Zzzendproject Board")
    target = notes_svc.create_note(session, body="findme", title="Zzzendproj Target")
    session.commit()
    try:
        panel = client.get(f"/ui/links/project/{project.id}")
        assert panel.status_code == 200
        name = _extract_input_name(panel.text, "linked-panel-add-input")
        assert name is not None

        params = {name: "Zzzendproj", "src_kind": "project", "src_id": project.id}
        r = client.get("/ui/links/picker", params=params)
        assert r.status_code == 200
        assert "Zzzendproj Target" in r.text
    finally:
        projects_svc.delete_project(session, project, hard=True)
        notes_svc.delete_note(session, target.id)
        session.commit()


# =================================================== 4. real-browser, all four
#
# TestClient can prove the route returns rows; it cannot press a real Enter
# key, watch aria-activedescendant track a real highlight, or watch an
# outerHTML swap land in a real DOM. check_linked_panel_search.mjs does all
# four surfaces in one script: a note, a project item, a post thread, and a
# project's own header.


@pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_the_link_bar_combobox_works_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for surface in ("note", "item", "post", "project"):
        r = report[surface]
        assert r["detailsOpenOnQuickAdd"] is True, surface
        assert r["focusedOnQuickAdd"] is True, surface
        # The actual bug: before the fix this is 0 on every surface.
        assert r["pickCountAfterTyping"] >= 1, surface
        assert r["ariaExpandedAfterResults"] == "true", surface
        assert r["firstIsActiveByDefault"] is True, surface
        assert r["activeDescendantMatchesActiveElement"] is True, surface
        assert r["linkedAfterEnter"] is True, surface
        assert r["valueAfterEscape"] == "", surface
        # Escape dismisses the suggestions, never the note editor around
        # them. It used to do both: this keydown handler ran in bubble
        # phase, so notes.js's own Escape listener closed the whole panel,
        # and preventDefault cannot stop a second listener from running.
        # None on the post and project surfaces, which have no editor open.
        assert r["editorStillOpenAfterEscape"] is not False, surface
        assert r["resultsClearedAfterEscape"] is True, surface
