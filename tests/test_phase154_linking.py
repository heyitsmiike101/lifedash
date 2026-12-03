"""Linking, round two (Slice 12E, three complaints from note #47's
feedback note):

* "Link to..." works for pages but not a specific note/item/post/project --
  VERIFIED FALSE against this branch's own HEAD before this slice touched
  anything: notes.js's openLinkToPanel already searches /ui/search?kind=all
  and inserts the row's own deep URL (test_phase59_links.py's
  test_the_picker_searches_the_new_json_route and
  test_phase119_links.py::test_an_inserted_item_link_round_trips already
  cover it end to end). Nothing to fix here; this module adds one more round
  trip -- a PROJECT deep link, the one kind neither existing suite exercises
  through the picker's own insert path -- rather than re-deriving work
  that's already done.
* The Linked panel's search bar doesn't look searchable and doesn't
  autocomplete -- fixed with an always-visible "+ Link" affordance
  (linked_panel.html) and a real combobox (role/aria-* on the input,
  role="option" + stable ids on each result, keyboard handling in app.js's
  linked-panel IIFE): arrows move the highlight, Enter picks it, Escape
  clears the box. Debounce tightened 250ms -> 130ms now that the query
  behind it is cheaper (next point).
* "Search to link is too slow... should include contents, not just titles."
  Notes/items/posts already searched bodies; projects were the exception,
  loading every non-archived project into Python and filtering there on
  every keystroke. projects_svc.list_projects() grows a `q` (SQL LIKE on
  name/description) and `limit`, and both /ui/search and /ui/links/picker
  use it instead of their own copy-pasted Python loop. The picker also now
  excludes anything already linked to/from the source (links_svc's new
  existing_targets()), not just the source itself -- picking a result again
  used to just re-confirm a link the panel above already showed.

Real-browser coverage (typing in the link bar, arrowing down, Enter; the
slash menu's deep-link insert) lives in tools/webkit/check_links.mjs and
check_search.mjs, already exercised by test_phase59_links.py and
test_phase83_live_search.py -- this module doesn't duplicate a browser
harness for behaviour those already prove works.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import Link
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services import projects as projects_svc

_ROOT = Path(__file__).resolve().parent.parent
_APP_JS = (_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
_LINKED_PANEL_HTML = (_ROOT / "app" / "templates" / "partials" / "linked_panel.html").read_text(encoding="utf-8")
_PICKER_RESULTS_HTML = (
    _ROOT / "app" / "templates" / "partials" / "link_picker_results.html"
).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _tables_exist(client):
    """A test in this module that only requests `session` (not `client`)
    would otherwise be the first thing to touch the scratch DB, before the
    app's lifespan has run its migrations -- "no such table" on a bare
    `Note`/`Link` insert. Requesting the session-scoped `client` first boots
    the app once, the same fixture-ordering trick test_phase119_links.py's
    own `_tables_exist` uses."""
    return client


@pytest.fixture(autouse=True)
def _clean_links(session):
    """Sqlite reuses a deleted row's id for the next insert once nothing
    references it -- so a Link row this module forgot to delete, pointing at
    (note, 1)/(note, 2), would silently reattach itself to the NEXT test's
    unrelated notes 1/2 and make them look "already linked" when they are
    not. Same shape as test_phase119_links.py's own `_clean_links`, scoped
    to this module's own writes."""
    def _reset():
        session.execute(delete(Link))
        session.commit()
    _reset()
    yield
    _reset()


# ======================================================= projects.list_projects


def test_list_projects_q_matches_name_in_sql(session):
    hit = projects_svc.create_project(session, name="Kumquat Rollout")
    miss = projects_svc.create_project(session, name="Something else entirely")
    session.commit()
    try:
        rows = projects_svc.list_projects(session, q="kumquat")
        ids = {p.id for p in rows}
        assert hit.id in ids
        assert miss.id not in ids
    finally:
        projects_svc.delete_project(session, hit, hard=True)
        projects_svc.delete_project(session, miss, hard=True)
        session.commit()


def test_list_projects_q_matches_description_not_just_name(session):
    """The bug report's own third complaint: search has to reach CONTENTS,
    not just the title -- true for notes/posts already, projects were the
    exception this slice closes."""
    hit = projects_svc.create_project(
        session, name="Q3 Planning", description="covers the durian-marker-xyz rollout",
    )
    session.commit()
    try:
        rows = projects_svc.list_projects(session, q="durian-marker-xyz")
        assert hit.id in {p.id for p in rows}
    finally:
        projects_svc.delete_project(session, hit, hard=True)
        session.commit()


def test_list_projects_q_is_case_insensitive_and_limited(session):
    made = [
        projects_svc.create_project(session, name=f"Zzyzx Board {i}")
        for i in range(4)
    ]
    session.commit()
    try:
        rows = projects_svc.list_projects(session, q="ZZYZX", limit=2)
        assert len(rows) == 2
    finally:
        for p in made:
            projects_svc.delete_project(session, p, hard=True)
        session.commit()


def test_list_projects_with_no_q_is_unchanged():
    """Every pre-existing caller passes neither q nor limit -- both have to
    default to "no filtering, no cap" or this would be a breaking change to
    every board-listing page."""
    import inspect

    params = inspect.signature(projects_svc.list_projects).parameters
    assert params["q"].default is None
    assert params["limit"].default is None


# ============================================================== links_svc


def test_existing_targets_covers_both_directions(session):
    a = notes_svc.create_note(session, body="linker a")
    b = notes_svc.create_note(session, body="linker b")
    c = notes_svc.create_note(session, body="linker c")
    links_svc.link(session, ("note", a.id), ("note", b.id))
    links_svc.link(session, ("note", c.id), ("note", a.id))
    session.commit()

    try:
        targets = links_svc.existing_targets(session, "note", a.id)
        assert ("note", b.id) in targets
        assert ("note", c.id) in targets
    finally:
        for n in (a, b, c):
            notes_svc.delete_note(session, n.id)
        session.commit()


def test_existing_targets_is_empty_for_a_dangling_id(session):
    assert links_svc.existing_targets(session, "note", 999_999) == set()


# ================================================================= the picker


def test_picker_excludes_the_source_itself(client, session):
    note = notes_svc.create_note(session, body="pick-source-marker-xyz", title="Pick Source Marker")
    session.commit()
    try:
        r = client.get("/ui/links/picker", params={
            "q": "Pick Source Marker", "src_kind": "note", "src_id": note.id,
        })
        assert f'"dst_id": {note.id}' not in r.text
    finally:
        notes_svc.delete_note(session, note.id)
        session.commit()


def test_picker_excludes_an_already_linked_target(client, session):
    """Picking a result used to just be able to re-confirm a link that
    already exists (the panel above already shows it) -- now it's not even
    offered."""
    src = notes_svc.create_note(session, body="picker src marker")
    target = notes_svc.create_note(session, body="already-linked-marker-xyz", title="Already Linked Marker")
    links_svc.link(session, ("note", src.id), ("note", target.id))
    session.commit()
    try:
        r = client.get("/ui/links/picker", params={
            "q": "Already Linked Marker", "src_kind": "note", "src_id": src.id,
        })
        assert f'"dst_id": {target.id}' not in r.text
    finally:
        notes_svc.delete_note(session, src.id)
        notes_svc.delete_note(session, target.id)
        session.commit()


def test_picker_still_offers_an_unlinked_match(client, session):
    """The exclusion above is scoped to what's ALREADY linked -- an
    otherwise-matching, unrelated note still shows up."""
    src = notes_svc.create_note(session, body="picker src marker two")
    other = notes_svc.create_note(session, body="unlinked-marker-xyz", title="Unlinked Marker")
    session.commit()
    try:
        r = client.get("/ui/links/picker", params={
            "q": "Unlinked Marker", "src_kind": "note", "src_id": src.id,
        })
        assert f'"dst_id": {other.id}' in r.text
    finally:
        notes_svc.delete_note(session, src.id)
        notes_svc.delete_note(session, other.id)
        session.commit()


def test_picker_matches_a_project_on_its_description(client, session):
    project = projects_svc.create_project(
        session, name="Ordinary Name", description="mentions kumquat-picker-marker-xyz",
    )
    session.commit()
    try:
        r = client.get("/ui/links/picker", params={"q": "kumquat-picker-marker-xyz"})
        assert f'"dst_id": {project.id}' in r.text
        assert "Ordinary Name" in r.text
    finally:
        projects_svc.delete_project(session, project, hard=True)
        session.commit()


def test_picker_result_rows_are_options_with_accessible_names(client, session):
    note = notes_svc.create_note(session, body="a11y row marker", title="Accessible Row Marker")
    session.commit()
    try:
        r = client.get("/ui/links/picker", params={"q": "Accessible Row Marker"})
        assert 'role="option"' in r.text
        assert 'aria-label="note: Accessible Row Marker"' in r.text
    finally:
        notes_svc.delete_note(session, note.id)
        session.commit()


def test_an_empty_query_still_renders_nothing_to_offer(client):
    r = client.get("/ui/links/picker", params={"q": ""})
    assert r.status_code == 200
    assert "No matches." not in r.text  # empty box stays empty, not "no matches"


# ==================================================== combobox / keyboard nav


def test_the_link_bar_is_a_combobox():
    assert 'role="combobox"' in _LINKED_PANEL_HTML
    assert 'aria-autocomplete="list"' in _LINKED_PANEL_HTML
    assert 'aria-expanded="false"' in _LINKED_PANEL_HTML
    assert 'role="listbox"' in _LINKED_PANEL_HTML


def test_the_debounce_is_130ms():
    assert "delay:130ms" in _LINKED_PANEL_HTML
    assert "delay:250ms" not in _LINKED_PANEL_HTML


def test_a_quick_add_affordance_is_always_visible():
    """Not inside the <details> -- the whole point is it works before that
    disclosure is ever opened."""
    # The real tag, not the word "<details" as it appears inside an earlier
    # comment explaining why the disclosure starts closed.
    before_details = _LINKED_PANEL_HTML[:_LINKED_PANEL_HTML.index("<details data-linked-panel-kind")]
    assert "data-linked-panel-quick-add" in before_details
    assert "+ Link" in before_details


def test_picker_rows_carry_role_option_and_a_stable_id():
    assert 'role="option"' in _PICKER_RESULTS_HTML
    assert 'id="linked-panel-opt-' in _PICKER_RESULTS_HTML


def test_app_js_wires_arrow_keys_enter_and_escape_for_the_link_bar():
    section = _APP_JS[_APP_JS.index("// ---------------------------------------------- quick-add + typeahead (12E)"):]
    assert '"ArrowDown"' in section and '"ArrowUp"' in section
    assert '"Enter"' in section
    assert '"Escape"' in section
    assert "aria-activedescendant" in section
    assert "linked-panel-add-input" in section


def test_quick_add_opens_the_details_and_focuses_the_input():
    section = _APP_JS[_APP_JS.index("// ---------------------------------------------- quick-add + typeahead (12E)"):]
    assert "data-linked-panel-quick-add" in section
    assert "details.open = true" in section
    assert "input.focus()" in section


# ============================================ deep links from the slash menu
#
# Verified true today (see this module's own docstring): notes.js's picker
# already inserts a PROJECT's own canonical deep URL, the one kind neither
# test_phase59_links.py nor test_phase119_links.py exercises through an
# actual insert-and-round-trip. Mirrors
# test_phase119_links.py::test_an_inserted_item_link_round_trips, which this
# is modeled on, for the one kind it doesn't cover.


def test_project_deep_link_round_trips_through_the_editor():
    from tests.test_phase35_roundtrip import _serialize

    source = "See [Ordinary Name](/projects?project=42) for the board."
    assert _serialize(source) == source


def test_entity_info_project_url_matches_what_the_picker_would_insert(session):
    """The picker's own JSON (kind=all, notes.js's openLinkToPanel) and
    links_svc._entity_info build a project's URL the exact same way -- a
    link inserted from the slash menu and one shown in the Linked panel must
    never disagree about what a project's own deep link looks like."""
    project = projects_svc.create_project(session, name="Deep Link Check")
    session.commit()
    try:
        info = links_svc.title_for(session, "project", project.id)
        assert info == "Deep Link Check"
        # _entity_info is private, but its contract (title_for's own thin
        # wrapper) is what both the panel and the picker's JSON route rely
        # on -- read the url straight off it too, the same way ui.py does.
        from app.services.links import _entity_info

        entity = _entity_info(session, "project", project.id)
        assert entity["url"] == f"/projects?project={project.id}"
    finally:
        projects_svc.delete_project(session, project, hard=True)
        session.commit()
