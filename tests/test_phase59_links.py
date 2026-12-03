"""Internal linking: #47 auto-links to a note, and the editor gains a way to
link to one on purpose.

Three pieces, sharing one contract with the editor's closed vocabulary:

* markdown.py grows a second inline pass beside #tag -- #47 (a note's own id,
  already stamped on every tile and dereferenced by /notes?note=47) becomes a
  link to it, reusing note-inline-tag so notes_serialize.js needs no change
  at all: that class's branch already hands back an anchor's textContent
  verbatim, and "#47" IS this element's whole textContent.
* notes.js grows a slash-menu entry, "Link to…", that opens an in-page panel
  (never window.prompt -- see the Link button's own .link-entry) searching
  notes via a new JSON mode on /ui/search and offering the app's own fixed
  page list, and inserts exactly the anchor shape markdown.py's _a() would
  have built for an internal link.
* files.js's row context menu grows "Copy a link" to /files?path=...&host=...,
  using the same clipboard-then-execCommand-then-toast ladder as the note-id
  chip and bookmarks.js.

Most of the renderer and route behavior is a plain pytest; the editor pieces
that only a real DOM can answer (does typing "#47" survive autosave, does the
picker actually search and insert, does Escape close only itself) are proven
in tools/webkit/check_links.mjs, modeled on check_tables.mjs and
check_search.mjs.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.services.markdown import render
from tests.test_phase35_roundtrip import _serialize
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_links.mjs"
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_FILES_JS = (_ROOT / "app" / "static" / "files.js").read_text(encoding="utf-8")
_SERIALIZE_JS = (_ROOT / "app" / "static" / "notes_serialize.js").read_text(encoding="utf-8")

# This phase's slice of notes.js: everything from the Link-to-a-page section
# onward, through the modal's Escape guard it also touched. A plain index
# slice, the same shape test_phase56_note_link.py uses for its own IIFE, since
# there is a clean marker at the start and nothing before it in the file is
# this phase's.
# Bounded at the tables section that follows the picker, not run to
# end-of-file: the "never /ui/notes/render" assertion below is a claim about
# the PICKER's mid-line inserts, and the open-ended slice this used to be
# started failing the moment unrelated code later in the file (the composer
# draft restore, phase 69) called that endpoint for its own, legitimate
# reasons.
_LINKTO_JS = _NOTES_JS[
    _NOTES_JS.index("var LINK_PAGES = ["):
    _NOTES_JS.index("// ---------------------------------------------------------------- tables")
]


# =========================================================== the renderer


def test_a_note_ref_becomes_a_link_with_both_classes():
    html = render("See #47 for details.")
    assert '<a class="note-inline-tag note-ref"' in html
    assert 'href="/notes?note=47"' in html
    assert 'contenteditable="false"' in html
    assert ">#47</a>" in html


def test_an_escaped_ref_stays_literal():
    """Mid-line, where the general escape stash (not the coarser line-start
    one _HEADING etc. share) is what runs -- see _ESCAPED_INLINE, which
    strips the backslash before ANY inline pass, #47's included, ever sees a
    literal "#" to match against."""
    html = render("write \\#47 here, not a link")
    assert "<a" not in html
    assert "#47" in html


def test_a_ref_inside_a_code_span_is_code():
    html = render("run `#47` to check")
    assert "<code>#47</code>" in html
    assert "<a" not in html


def test_a_ref_inside_a_fence_is_code():
    html = render("```\nsee #47\n```")
    assert "<a" not in html
    assert "<pre>" in html


def test_mid_word_does_not_link():
    assert render("x#47").strip() == "<p>x#47</p>"


def test_bare_hash_47_is_a_ref_but_a_heading_needs_the_space():
    ref = render("#47")
    assert "<h" not in ref
    assert 'href="/notes?note=47"' in ref

    heading = render("# 47")
    assert "<h2>47</h2>" in heading
    assert "<a" not in heading


def test_a_ref_inside_an_existing_link_label_is_not_reprocessed():
    """The same stash that protects a #section fragment inside an href
    protects a bare #47 sitting in a link's own visible text -- it is already
    part of a finished <a> by the time the ref pass runs."""
    html = render("[#47](https://example.com)")
    assert html.count("<a") == 1
    assert 'href="https://example.com"' in html
    assert ">#47</a>" in html
    assert "note-ref" not in html


def test_a_ref_inside_an_existing_href_is_not_reprocessed():
    html = render("a #47 inside [text](https://example.com/#47) stays put")
    # The bare one in the sentence links; the one riding inside the URL does not.
    assert html.count("note-ref") == 1
    assert 'href="https://example.com/#47"' in html


def test_a_tag_and_a_ref_coexist_on_one_line():
    """#tag needs a LETTER first, #47 needs digits -- the two passes never
    fight over the same "#"."""
    html = render("#47 and #tag")
    assert 'href="/notes?note=47"' in html
    assert 'href="/notes?tag=tag"' in html


def test_a_seven_digit_run_is_left_alone_entirely():
    """Capped at six digits, and \\b's refusal to hold between two digits
    means the cap does not silently link the first six of a longer run."""
    assert "<a" not in render("#1234567")


def test_a_six_digit_id_still_links():
    assert 'href="/notes?note=123456"' in render("#123456")


def test_post_bodies_get_it_too():
    """post_markdown (templating.py) is the same renderer with tag_base
    swapped to /posts -- the ref pass does not read tag_base at all."""
    from app.templating import post_markdown

    html = str(post_markdown("mentioned in #47"))
    assert 'href="/notes?note=47"' in html


def test_a_ref_always_points_at_notes_even_with_a_post_tag_base():
    """Decision: #47 means note 47 wherever it is typed. A #tag written in a
    post filters that post feed -- tag_base says so -- but nobody writing #47
    in a post means "post 47"; posts have no #id notation of their own."""
    html = render("#47 #sometag", tag_base="/posts")
    assert 'href="/notes?note=47"' in html
    assert 'href="/posts?tag=sometag"' in html
    assert "/posts?note=" not in html


# ----------------------------------------------- a bad or missing id is fine


def test_render_never_touches_the_database():
    """Purity: render() takes no session, so it cannot check #47 against a
    real note -- and the id an unwritten note will get tomorrow is exactly
    as valid to link to today as one that already exists."""
    import inspect

    from app.services import markdown as md

    assert "session" not in inspect.signature(md.render).parameters


def test_opening_a_note_by_a_nonexistent_id_is_a_quiet_200(client):
    r = client.get("/notes?note=999999")
    assert r.status_code == 200
    assert 'data-note-modal' not in r.text or "note-editor-modal" not in r.text
    # No editor got rendered into the modal slot for an id that doesn't exist.
    assert 'data-note-modal-body' not in r.text


# ------------------------------------------------------------ files links


def test_a_relative_files_link_renders_as_a_working_anchor():
    """The Files "Copy a link" URL, pasted into a note: a relative URL passes
    _safe_url on the strength of its leading "/" alone, the same as /notes
    and every other in-app path."""
    html = render("[a file](/files?path=a%2Fb&host=h1)")
    assert 'href="/files?path=a%2Fb&amp;host=h1"' in html
    assert "<a" in html and "note-attachment" not in html   # not /media/, so a plain link


# ================================================================ /ui/search


def _note(client, body, title=None):
    payload = {"body": body}
    if title is not None:
        payload["title"] = title
    r = client.post("/api/v1/notes", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def test_json_mode_returns_id_and_title(client):
    note = _note(client, "a body about kumquats", title="Kumquat Notes")
    r = client.get("/ui/search", params={"q": "kumquat", "kind": "notes", "format": "json"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    hits = r.json()
    assert {"id": note["id"], "title": "Kumquat Notes"} in hits
    client.delete(f"/api/v1/notes/{note['id']}")


def test_json_mode_on_an_empty_query_is_an_empty_list(client):
    r = client.get("/ui/search", params={"q": "", "kind": "notes", "format": "json"})
    assert r.status_code == 200
    assert r.json() == []


def test_json_mode_without_a_title_falls_back_to_empty_string(client):
    note = _note(client, "a titleless body mentioning durian-marker-xyz")
    r = client.get("/ui/search", params={"q": "durian-marker-xyz", "kind": "notes", "format": "json"})
    hits = [h for h in r.json() if h["id"] == note["id"]]
    assert hits == [{"id": note["id"], "title": ""}]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_json_mode_respects_this_devices_hidden_tags(client):
    """Same courtesy the HTML mode already gives the wall and the plain
    search -- a note this browser is set to hide must not be offered as
    something to link INTO another note either."""
    note = client.post("/api/v1/notes", json={
        "title": "quiet linkable note", "body": "zebra-link-marker", "tags": ["hidemelinkjson"],
    }).json()
    try:
        client.post("/ui/settings/device",
                    data={"hidden_note_tags": "hidemelinkjson"},
                    headers={"HX-Request": "true"})
        r = client.get("/ui/search?q=zebra-link-marker&kind=notes&format=json",
                        headers={"HX-Request": "true"})
        assert r.json() == []

        client.post("/ui/settings/device", data={"hidden_note_tags": ""},
                    headers={"HX-Request": "true"})
        r = client.get("/ui/search?q=zebra-link-marker&kind=notes&format=json",
                        headers={"HX-Request": "true"})
        assert any(h["id"] == note["id"] for h in r.json())
    finally:
        client.post("/ui/settings/device", data={"hidden_note_tags": ""},
                    headers={"HX-Request": "true"})
        client.delete(f"/api/v1/notes/{note['id']}")


def test_json_mode_does_not_html_escape_the_title(client):
    """JSON, not a rendered fragment -- a title with markup in it travels
    as data. The client only ever writes it in with textContent (see the
    source assertion below), so there is no HTML context for it to escape
    into on either side."""
    note = _note(client, "body for the script-title check", title="<script>alert(1)</script>")
    r = client.get("/ui/search", params={"q": "script-title check", "kind": "notes", "format": "json"})
    hits = [h for h in r.json() if h["id"] == note["id"]]
    assert hits == [{"id": note["id"], "title": "<script>alert(1)</script>"}]
    client.delete(f"/api/v1/notes/{note['id']}")


# =========================================================== notes.js source


def test_the_slash_menu_offers_link_to():
    assert '{ key: "linkto", label: "Link to…", hint: "A note or a page" }' in _NOTES_JS
    assert "linkto: openLinkToPanel," in _NOTES_JS


def test_the_page_list_is_fixed_and_covers_every_page():
    for url in ('"/weather"', '"/posts"', '"/notes"', '"/bookmarks"', '"/files"',
                '"/settings"', '"/"'):
        assert url in _LINKTO_JS


def test_the_picker_searches_the_new_json_route():
    """Slice 4 widened this to kind=all, the picker's own notes-only view
    from the earlier release -- see test_phase119_links.py for the Items/
    Posts/Projects groups that widening added. Slice 13A moved it again, off
    kind=all onto its own kind=link -- same note/item/post/project rows, but
    never the NAS-backed file search kind=all still carries for the command
    palette (test_phase157_search_cost.py owns the "why")."""
    assert '"/ui/search?kind=link&format=json&q=' in _LINKTO_JS


def test_the_picker_debounces():
    assert "200)" in _LINKTO_JS
    assert "setTimeout" in _LINKTO_JS


def test_picked_notes_are_inserted_as_text_never_as_markup():
    """A note titled "<script>" must never reach innerHTML. Both places that
    write a title into the DOM use the safe property. Comments stripped
    first -- this docstring's own prose says "innerHTML", and a test failing
    on its own documentation is a trap this suite has stepped in before (see
    tests/test_phase49_paste.py::_uncommented)."""
    assert "item.textContent = label;" in _LINKTO_JS
    assert "a.textContent = label;" in _LINKTO_JS
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _LINKTO_JS, flags=re.S)
    # Every innerHTML assignment in this slice, and what is on its right-hand
    # side -- a title or a page label may never be one of them.
    rhs = re.findall(r"innerHTML\s*=\s*(.+?);", code, flags=re.S)
    assert rhs, "expected at least the panel skeleton and the results-list clear"
    for value in rhs:
        assert "label" not in value and "note." not in value and "page." not in value


def test_the_inserted_anchor_matches_a_internal_link():
    """Built with createElement to the exact shape markdown.py::_a() emits
    for an internal link: target=_blank, rel=noopener noreferrer, no title
    attribute at all -- never through /ui/notes/render (comments aside, which
    explain the "never" -- see _uncommented in test_phase49_paste.py for why
    this strips them before checking), which wraps a line in a <p> that would
    have to be unwrapped again for a mid-line insert."""
    assert 'a.target = "_blank";' in _LINKTO_JS
    assert 'a.rel = "noopener noreferrer";' in _LINKTO_JS
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _LINKTO_JS, flags=re.S)
    assert "/ui/notes/render" not in code


def test_no_window_prompt_in_this_slice():
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _LINKTO_JS, flags=re.S)
    assert "window.prompt" not in code


def test_escape_closes_the_picker_without_leaving_the_modal_via_the_slash_guard():
    assert 'e.key === "Escape"' in _LINKTO_JS
    assert 'closeLinkToPanel(ed)' in _LINKTO_JS
    # The modal's own Escape-closes-the-note handler was extended to back off
    # while this panel (not just the slash menu) is open -- same shape,
    # extended, not a second mechanism invented beside it. Phase 86 pulled
    # that guard's condition into its own subOverlayOpen(panel) helper
    # (shared by the ordinary full-open Escape and split view's own
    # full<->split conversion), so this now reads that function's body
    # rather than an inline `if`.
    guard = _NOTES_JS[_NOTES_JS.index("function subOverlayOpen(panel) {")
                       :_NOTES_JS.index("function attachFullChrome(")]
    assert '.querySelector(".note-slash")' in guard
    assert '.querySelector(".note-link-picker")' in guard


def test_arrow_keys_and_enter_walk_the_results_like_the_slash_menu():
    assert '"ArrowDown"' in _LINKTO_JS and '"ArrowUp"' in _LINKTO_JS
    assert '"is-active"' in _LINKTO_JS
    assert 'active.click()' in _LINKTO_JS


def test_note_title_falls_back_to_note_plus_id():
    assert 'return note.title || "note " + note.id;' in _LINKTO_JS


# =========================================================== notes_serialize.js


def test_the_serializer_needed_no_change_for_note_refs():
    """The one branch that matters (note-inline-tag -> textContent) predates
    this phase; the only diff here is documentation that it now also carries
    #47. If this substring is gone, the round trip below is the thing that
    would actually catch it -- this just proves the reasoning is written down
    where the next reader will look."""
    assert "note-ref" in _SERIALIZE_JS
    assert 'hasClass(child, "note-inline-tag")) return child.textContent;' in _SERIALIZE_JS


# =========================================================== files.js source


def test_the_context_menu_offers_copy_a_link():
    assert '"Copy a link"' in _FILES_JS


def test_the_link_is_built_from_the_rows_own_dataset():
    assert '"/files?path=" + encodeURIComponent(entry.dataset.path)' in _FILES_JS
    assert "location.origin" in _FILES_JS
    assert '"&host=" + encodeURIComponent(currentHost())' in _FILES_JS


def test_the_files_copy_uses_the_same_ladder_as_the_note_id_chip():
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _FILES_JS, flags=re.S)
    assert "navigator.clipboard && window.isSecureContext" in code
    assert 'document.execCommand("copy")' in code
    assert "window.prompt" not in code
    assert "lifedash" in code and "toast" in code


# =================================================================== round trip


ROUND_TRIP = {
    "note_ref": "See #47 for the plan.",
    "note_ref_and_link": "#47 and [Weather](/weather).",
    "note_ref_and_tag": "#47 filed under #groceries.",
}


@pytest.mark.parametrize("name", sorted(ROUND_TRIP))
def test_serialize_of_render_is_stable_for_note_refs(name):
    """serialize(render(x)) == x, node's own serializer against Python's own
    renderer -- no browser needed for this half of the contract."""
    source = ROUND_TRIP[name]
    assert _serialize(source) == source


# ---------------------------------------------------------------- real WebKit


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_links_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    for case in report["roundTrip"]:
        assert case["same"], f"{case['source']!r} came back as {case['out']!r}"

    # Typing "#47" is plain text while the editor is open; it becomes the chip
    # only when the note is next opened, through render().
    assert "#47" in report["storedNoteRef"]
    assert report["chipOnReopen"] is True

    # The slash picker found the seeded note and inserted a real markdown link
    # -- the note's own deep URL, never one of the fixed "Pages" entries
    # (Weather/Posts/Notes/.../Home) that used to be all that had rendered
    # by the time a person gave up and hit Enter (BRIEF_13A_search_nas_cost.md).
    assert "[Pickable Target](/notes?note=" in report["pickedMarkdown"]
    assert "[Pickable Target](/notes?note=" in report["storedAfterPick"]
    assert not re.search(r"\]\(/(weather|posts|notes|projects|bookmarks|files|settings)\)",
                          report["pickedMarkdown"])

    # Slice 13A: the picker's own request (kind=link, not kind=all) never
    # rides behind the NAS's file-search budget -- see check_links.mjs's own
    # comment on this leg. A generous ceiling well under the old 4s failure,
    # not a tight one that would make an ordinarily-loaded CI box flaky.
    assert report["searchElapsedMs"] < 1000, report["searchElapsedMs"]

    # Escape closes only the picker.
    assert report["pickerGoneAfterEscape"] is True
    assert report["modalStillOpenAfterEscape"] is True

    # Phase 66: the Link card's insertion marker -- exactly one, positioned
    # inside the block (not defaulted to the panel's own top-left corner) --
    # and gone the moment the card closes.
    assert report["markerCountOnOpen"] == 1
    assert report["markerRightOfBlockEdge"] is True
    assert report["markerGoneAfterClose"] is True

    # Phase 66: Ctrl+Z (Meta+Z on macOS) undoes a link inserted with no
    # selection. This is the leg that fails against the pre-fix notes.js --
    # see this module's own regression note below for how that was checked.
    assert report["anchorPresentBeforeUndo"] is True
    assert report["anchorGoneAfterUndo"] is True
    assert "undo-marker-xyz" not in report["serializedAfterUndo"]
    assert "undo-marker-xyz" not in report["storedAfterUndo"]

    # Slice 14A (7a): an ordinary inline link. A plain click places the caret
    # INSIDE the link's text and opens nothing, and typing there edits it.
    # Phase 82's plain-click-opens rule left no gesture that could do that at
    # all -- "it's almost as if the text box isn't selectable".
    assert report["plainClickOpenedPopup"] is False
    assert report["caretInsideLinkAfterPlainClick"] is True
    assert report["typedInsideLinkText"] is True
    assert report["mainPageStillOnNotes"] is True

    # ...a drag still selects across it...
    assert report["selectionAcrossLink"] is True

    # ...and following the link is one visible, mouse-only, touch-reachable
    # step: the link bar's own button.
    assert report["linkBarShowsUrl"] == "https://example.com/docs"
    assert report["linkBarOpenedPopup"] is True
    assert report["linkBarPopupUrl"] == "https://example.com/docs"
    assert report["linkBarGoneAfterEscape"] is True
    assert report["modalStillOpenAfterLinkBarEscape"] is True

    # Slice 14A (7b): the owner's actual note. A body that is nothing but a URL is
    # a LINK CARD -- contenteditable="false" and atomic on purpose, which is
    # kept -- so the note had no editable position anywhere in it. There is
    # always somewhere to type now, a click on the card lands the caret
    # there, and what gets stored is still the plain markdown.
    assert report["cardIsUneditable"] is True
    assert report["cardNoteHasSomewhereToType"] is True
    assert report["cardClickOpenedTheBar"] is True
    assert report["caretBesideCardAfterClick"] is True
    assert report["storedBesideCard"] == (
        "https://example.com/only-a-link\n\na note about it"
    )

    # An attachment chip's own click handler (download the body, remove at
    # the tail) is untouched by the new link-click behaviour.
    assert report["attachmentClickDownloaded"] is True
    assert report["attachmentClickDidNotOpenPopup"] is True
    assert report["attachmentStillInDom"] is True

    # Phase 95: the "Link to…" picker opens at the caret, not pinned under
    # the toolbar -- see check_links.mjs's own leg 9 comment for how this is
    # stash-verified red against the old behaviour.
    assert report["linkToPanelNearCaretLine"] is True
    assert report["linkToPanelNotAtToolbarTop"] is True
