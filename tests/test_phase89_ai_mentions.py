""""AI checks in on notes": the app-side half.

The design is owner-approved and stays AI-free on this side of the fence: an
EXTERNAL agent (an AI agent, on the LAN) is the one that reads a note, decides
what to say, and answers it. This app only provides three things, each
covered in its own section below:

1. Two surgical write verbs -- POST /api/v1/notes/{id}/append and
   POST /api/v1/notes/{id}/tasks/{index} -- so an agent never has to send a
   whole note body back to make a small change. Both run through the normal
   update_note() write path (services/notes.py), which is what gives them
   history snapshots, the `files` tag rule, and a fold into any live collab
   session for free -- there is no second, parallel write path to keep in
   step with the first.
2. GET /api/v1/notes/mentions, which finds the marker.
3. Rendering the marker itself (app/services/markdown.py) and letting it
   round-trip through the editor untouched (app/static/notes_serialize.js,
   proven here and in test_phase35_roundtrip.py's own harness).

The answer convention -- an attributed blockquote, then flipping the marker
to "@claude ✓" -- is documented in docs_content.py and asserted present and
unmangled at the bottom of this file. It is never enforced here: "resolved"
is in-body, zero schema, exactly as CLAUDE.md's "the app stays AI-free"
design calls for.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import notes as notes_svc
from app.services.markdown import render
from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_mentions.mjs"


# ============================================================ append_to_body
#
# The pure body-transform, tested with no session, no route, no database --
# same split test_phase60_collab_server.py draws for merge3.


def test_append_with_no_under_adds_a_blank_line_then_the_markdown():
    assert notes_svc.append_to_body("first line", "second thing") == "first line\n\nsecond thing"


def test_append_to_an_empty_body_is_just_the_markdown():
    assert notes_svc.append_to_body("", "hello") == "hello"
    assert notes_svc.append_to_body("   \n  ", "hello") == "hello"


def test_a_trailing_whitespace_body_does_not_get_double_gaps():
    """However much trailing blank space a body already had, exactly one
    blank line separates it from what gets appended -- never a stack."""
    assert (
        notes_svc.append_to_body("first line\n\n\n\n", "second thing")
        == "first line\n\nsecond thing"
    )
    assert (
        notes_svc.append_to_body("first line   ", "second thing")
        == "first line\n\nsecond thing"
    )


def test_append_under_a_heading_with_no_existing_content():
    body = "## Open questions\n\n## Done"
    got = notes_svc.append_to_body(body, "a new question", under="Open questions")
    assert got == "## Open questions\n\na new question\n\n## Done"


def test_append_under_a_heading_lands_after_existing_content():
    body = "## Open questions\n\nfirst question\n\n## Done"
    got = notes_svc.append_to_body(body, "second question", under="Open questions")
    assert got == "## Open questions\n\nfirst question\n\nsecond question\n\n## Done"


def test_append_under_a_heading_that_already_has_trailing_blanks_does_not_stack():
    body = "## Open questions\n\nfirst question\n\n\n\n## Done"
    got = notes_svc.append_to_body(body, "second question", under="Open questions")
    assert got == "## Open questions\n\nfirst question\n\nsecond question\n\n## Done"


def test_append_under_the_last_heading_in_the_body():
    body = "## Open questions\n\nfirst question"
    got = notes_svc.append_to_body(body, "second question", under="Open questions")
    assert got == "## Open questions\n\nfirst question\n\nsecond question"


def test_append_under_is_case_insensitive_and_matches_any_level():
    body = "# Open Questions\n\nfirst"
    got = notes_svc.append_to_body(body, "second", under="open questions")
    assert got == "# Open Questions\n\nfirst\n\nsecond"


def test_append_under_stops_at_the_next_heading_of_the_same_level():
    body = "## A\n\na-content\n\n## B\n\nb-content"
    got = notes_svc.append_to_body(body, "more a", under="A")
    assert got == "## A\n\na-content\n\nmore a\n\n## B\n\nb-content"


def test_append_under_stops_at_the_next_heading_of_a_higher_level():
    """A section under "### A" ends at the next "##" too -- a HIGHER level
    (fewer '#'s), not merely the same one."""
    body = "### A\n\na-content\n\n## B\n\nb-content"
    got = notes_svc.append_to_body(body, "more a", under="A")
    assert got == "### A\n\na-content\n\nmore a\n\n## B\n\nb-content"


def test_append_under_does_not_stop_at_a_lower_level_subheading():
    """A "###" inside a "##" section is part of that section, not its end."""
    body = "## A\n\n### Sub\n\nsub-content\n\n## B"
    got = notes_svc.append_to_body(body, "more a", under="A")
    assert got == "## A\n\n### Sub\n\nsub-content\n\nmore a\n\n## B"


def test_append_under_finds_the_first_matching_heading_only():
    body = "## A\n\nfirst\n\n## A\n\nsecond"
    got = notes_svc.append_to_body(body, "appended", under="A")
    assert got == "## A\n\nfirst\n\nappended\n\n## A\n\nsecond"


def test_append_under_skips_a_heading_shaped_line_inside_a_fence():
    body = "## A\n\n```\n## A\n```\n\n## B"
    got = notes_svc.append_to_body(body, "more a", under="A")
    assert got == "## A\n\n```\n## A\n```\n\nmore a\n\n## B"


def test_append_under_an_unknown_heading_raises():
    with pytest.raises(ValueError):
        notes_svc.append_to_body("## A\n\ncontent", "x", under="Nonexistent")


# =================================================================== append route


def test_append_route_end_of_note(client):
    note = client.post("/api/v1/notes", json={"body": "first line"}).json()
    r = client.post(f"/api/v1/notes/{note['id']}/append", json={"markdown": "second thing"})
    assert r.status_code == 200, r.text
    assert r.json()["body"] == "first line\n\nsecond thing"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_under_a_heading(client):
    note = client.post(
        "/api/v1/notes", json={"body": "## Open questions\n\nfirst\n\n## Done"}
    ).json()
    r = client.post(
        f"/api/v1/notes/{note['id']}/append",
        json={"markdown": "second", "under": "Open questions"},
    )
    assert r.status_code == 200
    assert r.json()["body"] == "## Open questions\n\nfirst\n\nsecond\n\n## Done"
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_unknown_heading_404s_naming_it(client):
    note = client.post("/api/v1/notes", json={"body": "## A\n\ncontent"}).json()
    r = client.post(
        f"/api/v1/notes/{note['id']}/append",
        json={"markdown": "x", "under": "Nowhere"},
    )
    assert r.status_code == 404
    assert "Nowhere" in r.text
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_404s_for_a_missing_note(client):
    r = client.post("/api/v1/notes/9999999/append", json={"markdown": "x"})
    assert r.status_code == 404


def test_append_route_refuses_an_archived_note_with_409(client):
    note = client.post("/api/v1/notes", json={"body": "x"}).json()
    # DELETE /api/v1/notes/{id} is a HARD delete (see docs_content.py) -- the
    # soft "archived" flag is only reachable through a PATCH.
    client.patch(f"/api/v1/notes/{note['id']}", json={"archived": True})
    r = client.post(f"/api/v1/notes/{note['id']}/append", json={"markdown": "x"})
    assert r.status_code == 409
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_refuses_a_template_with_404(client, session):
    note = notes_svc.create_note(session, body="a template body")
    notes_svc.set_template(session, note, True)
    session.commit()
    r = client.post(f"/api/v1/notes/{note.id}/append", json={"markdown": "x"})
    assert r.status_code == 404
    session.delete(note)
    session.commit()


def test_append_route_caps_the_markdown_at_64kb(client):
    note = client.post("/api/v1/notes", json={"body": "x"}).json()
    huge = "y" * (64 * 1024 + 1)
    r = client.post(f"/api/v1/notes/{note['id']}/append", json={"markdown": huge})
    assert r.status_code == 413
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_at_exactly_the_cap_is_accepted(client):
    note = client.post("/api/v1/notes", json={"body": "x"}).json()
    exactly = "y" * (64 * 1024)
    r = client.post(f"/api/v1/notes/{note['id']}/append", json={"markdown": exactly})
    assert r.status_code == 200
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_writes_through_update_note_with_history_attributed_to_api(client, session):
    note = notes_svc.create_note(session, body="original")
    session.commit()
    r = client.post(f"/api/v1/notes/{note.id}/append", json={"markdown": "an answer"})
    assert r.status_code == 200

    from app.models import NoteRevision
    from sqlalchemy import select

    revs = list(session.scalars(
        select(NoteRevision).where(NoteRevision.note_id == note.id)
    ).all())
    assert len(revs) == 1
    assert revs[0].body == "original"
    assert revs[0].source == "api"
    assert revs[0].device is None
    session.delete(note)
    session.commit()


def test_append_route_reconciles_the_files_tag(client):
    """append runs through update_note(), so a reply that itself links a
    /media attachment gets the same `files` tag reconciliation as any other
    write -- nothing about the shortcut skips that rule."""
    up = client.post(
        "/ui/notes/upload",
        files={"file": ("note.txt", b"hi", "text/plain")},
    ).json()
    note = client.post("/api/v1/notes", json={"body": "no attachment"}).json()
    r = client.post(
        f"/api/v1/notes/{note['id']}/append",
        json={"markdown": f"see [{up['label']}]({up['url']})"},
    )
    assert r.status_code == 200
    assert "files" in r.json()["tags"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_append_route_folds_into_a_live_collab_session(client):
    """The whole point of routing append() through update_note() rather than
    a bespoke write: an editor with the note open right now notices it on
    its next sync, the exact mechanism test_phase60_collab_server.py's own
    test_an_external_write_is_folded_into_the_next_sync proves for a plain
    PATCH."""
    note = client.post("/api/v1/notes", json={"body": "start"}).json()
    nid = note["id"]

    joined = client.post(f"/ui/notes/{nid}/collab/sync", json={
        "device_id": "devA", "name": "A", "base_version": 0,
        "body": None, "caret": None, "closing": False,
    }).json()
    assert joined["version"] == 1

    r = client.post(f"/api/v1/notes/{nid}/append", json={"markdown": "appended externally"})
    assert r.status_code == 200

    synced = client.post(f"/ui/notes/{nid}/collab/sync", json={
        "device_id": "devA", "name": "A", "base_version": 1,
        "body": None, "caret": None, "closing": False,
    }).json()
    assert synced["version"] == 2
    assert "appended externally" in synced["body"]
    client.delete(f"/api/v1/notes/{nid}")


# ==================================================================== tasks route


def test_task_route_ticks_and_unticks(client):
    note = client.post(
        "/api/v1/notes", json={"body": "- [ ] first\n- [ ] second"}
    ).json()
    r = client.post(f"/api/v1/notes/{note['id']}/tasks/0", json={"done": True})
    assert r.status_code == 200
    assert "- [x] first" in r.json()["body"]
    assert "- [ ] second" in r.json()["body"]

    r2 = client.post(f"/api/v1/notes/{note['id']}/tasks/0", json={"done": False})
    assert r2.status_code == 200
    assert "- [ ] first" in r2.json()["body"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_task_route_asking_for_the_current_state_is_a_no_op(client):
    note = client.post("/api/v1/notes", json={"body": "- [ ] only"}).json()
    before = client.get(f"/api/v1/notes/{note['id']}").json()["updated_at"]
    r = client.post(f"/api/v1/notes/{note['id']}/tasks/0", json={"done": False})
    assert r.status_code == 200
    after = client.get(f"/api/v1/notes/{note['id']}").json()["updated_at"]
    assert after == before
    client.delete(f"/api/v1/notes/{note['id']}")


def test_task_route_404s_for_a_bad_index(client):
    note = client.post("/api/v1/notes", json={"body": "no tasks here"}).json()
    r = client.post(f"/api/v1/notes/{note['id']}/tasks/0", json={"done": True})
    assert r.status_code == 404
    note2 = client.post("/api/v1/notes", json={"body": "- [ ] one task"}).json()
    r2 = client.post(f"/api/v1/notes/{note2['id']}/tasks/5", json={"done": True})
    assert r2.status_code == 404
    client.delete(f"/api/v1/notes/{note['id']}")
    client.delete(f"/api/v1/notes/{note2['id']}")


def test_task_route_404s_for_a_missing_note(client):
    r = client.post("/api/v1/notes/9999999/tasks/0", json={"done": True})
    assert r.status_code == 404


def test_task_route_refuses_an_archived_note(client):
    note = client.post("/api/v1/notes", json={"body": "- [ ] x"}).json()
    client.patch(f"/api/v1/notes/{note['id']}", json={"archived": True})
    r = client.post(f"/api/v1/notes/{note['id']}/tasks/0", json={"done": True})
    assert r.status_code == 409
    client.delete(f"/api/v1/notes/{note['id']}")


# ================================================================= mentions grammar


@pytest.mark.parametrize("body,total,resolved", [
    ("Hey @claude, look at this.", 1, 0),
    ("Hey @CLAUDE, look at this.", 1, 0),
    ("Resolved: @claude ✓ thanks.", 1, 1),
    ("Two: @claude first, @claude ✓ second.", 2, 1),
    ("email@claude.example is not a mention.", 0, 0),
    ("@claudex is not a mention either.", 0, 0),
    ("Escaped stays literal: \\@claude here.", 0, 0),
    ("In code: `@claude` should not count.", 0, 0),
    ("```\n@claude in a fence\n```", 0, 0),
    ("No mention at all.", 0, 0),
])
def test_count_mentions_grammar(body, total, resolved):
    got_total, got_resolved = notes_svc._count_mentions(body)
    assert (got_total, got_resolved) == (total, resolved)


def test_mentions_route_lists_open_and_resolved_counts(client):
    note = client.post(
        "/api/v1/notes",
        json={"body": "@claude one\n\n@claude ✓ two"},
    ).json()
    r = client.get("/api/v1/notes/mentions")
    assert r.status_code == 200
    entry = next(e for e in r.json() if e["id"] == note["id"])
    assert entry["mention_count"] == 2
    assert entry["open_count"] == 1
    assert entry["title"] == note["title"]
    client.delete(f"/api/v1/notes/{note['id']}")


def test_mentions_route_open_filter(client):
    fully_open = client.post("/api/v1/notes", json={"body": "@claude help"}).json()
    fully_resolved = client.post("/api/v1/notes", json={"body": "@claude ✓ done"}).json()
    no_mention = client.post("/api/v1/notes", json={"body": "nothing here"}).json()

    ids_open = {e["id"] for e in client.get("/api/v1/notes/mentions?open=1").json()}
    assert fully_open["id"] in ids_open
    assert fully_resolved["id"] not in ids_open
    assert no_mention["id"] not in ids_open

    ids_all = {e["id"] for e in client.get("/api/v1/notes/mentions").json()}
    assert fully_open["id"] in ids_all
    assert fully_resolved["id"] in ids_all
    assert no_mention["id"] not in ids_all

    for n in (fully_open, fully_resolved, no_mention):
        client.delete(f"/api/v1/notes/{n['id']}")


def test_mentions_route_excludes_archived_and_templates(client, session):
    archived = client.post("/api/v1/notes", json={"body": "@claude x"}).json()
    client.delete(f"/api/v1/notes/{archived['id']}")

    template = notes_svc.create_note(session, body="@claude x")
    notes_svc.set_template(session, template, True)
    session.commit()

    ids = {e["id"] for e in client.get("/api/v1/notes/mentions").json()}
    assert archived["id"] not in ids
    assert template.id not in ids
    session.delete(template)
    session.commit()


# ================================================================ renderer


def test_render_open_mention():
    """_MENTION was generalised from the literal "@claude" to any actor
    handle (Phase 2, "Talking on the feed") -- the span now also carries
    data-handle so the UI can resolve it against an actor; see
    markdown.py's own comment on _MENTION."""
    html = render("Ping @claude about this.")
    assert (
        '<span class="ai-mention" data-handle="claude" contenteditable="false">@claude</span>'
        in html
    )
    assert "is-answered" not in html


def test_render_resolved_mention():
    html = render("Resolved: @claude ✓ thanks.")
    assert (
        '<span class="ai-mention is-answered" data-handle="claude" contenteditable="false">'
        '@claude ✓</span>' in html
    )


def test_render_mention_case_preserved_in_the_visible_text():
    html = render("Hey @Claude!")
    assert ">@Claude<" in html


def test_render_a_non_mention_email_is_left_alone():
    html = render("Reach me at agent@claude.example please.")
    assert "ai-mention" not in html
    assert "agent@claude.example" in html


def test_render_escaped_mention_stays_literal():
    html = render("Not a mention: \\@claude here.")
    assert "ai-mention" not in html
    assert "@claude" in html


def test_render_mention_inside_inline_code_is_untouched():
    html = render("Run `echo @claude` please.")
    assert "ai-mention" not in html
    assert "<code>echo @claude</code>" in html


def test_render_mention_inside_a_fence_is_untouched():
    html = render("```\n@claude in a fence\n```")
    assert "ai-mention" not in html
    assert "@claude in a fence" in html


# ============================================================== serializer
#
# The full markdown -> render() -> editor DOM -> markdown round trip lives in
# test_phase35_roundtrip.py's own harness (ROUND_TRIP["mention_open"] and
# ROUND_TRIP["mention_resolved"]) -- this file adds the cases there rather
# than duplicating the node harness, since that is the one place the
# invariant ("what render() emits, the serializer hands back byte for byte")
# is already checked against the real notes_serialize.js under node.


def test_the_mention_cases_are_registered_in_the_roundtrip_harness():
    from tests.test_phase35_roundtrip import ROUND_TRIP

    assert ROUND_TRIP["mention_open"] == "Ping @claude about this."
    assert ROUND_TRIP["mention_resolved"] == "Resolved: @claude ✓ thanks."


# =================================================================== docs


def test_docs_describe_talking_in_notes(client):
    text = client.get("/api-docs.md").text
    assert "## Talking in notes" in text
    assert "@claude" in text
    assert "/api/v1/notes/mentions" in text
    assert "/api/v1/notes/{id}/append" in text or "/append" in text
    assert "/tasks/" in text


def test_docs_section_renders_unmangled_as_html(client):
    r = client.get("/api-docs")
    assert r.status_code == 200
    assert ">Talking in notes<" in r.text or "Talking in notes" in r.text
    # A raw, un-closed code span or fence in the section would leak a stray
    # backtick into the rendered page -- same regression class
    # test_markdown_to_html_merges_multiline_list_items_before_inline_formatting
    # in test_phase5_settings.py guards for the docs page as a whole.
    from app.services.docs_content import API_DOCS_MARKDOWN, markdown_to_html

    i = API_DOCS_MARKDOWN.index("## Talking in notes")
    j = API_DOCS_MARKDOWN.index("## Auth")
    section_html = markdown_to_html(API_DOCS_MARKDOWN[i:j])
    assert "`" not in section_html


def test_llms_txt_also_carries_the_new_section(client):
    """Slice 6F split /llms.txt out into its own, denser document (see
    docs_content.py::LLMS_TXT) -- it no longer serves the exact same
    markdown as /api-docs.md, so this can't check for the human doc's own
    "## Talking in notes" heading verbatim any more. What has to survive the
    split is the CONTENT: an agent reading llms.txt cold still needs to find
    the @claude-in-notes convention and the endpoints it's built on."""
    r = client.get("/llms.txt")
    assert r.status_code == 200
    assert "@claude" in r.text
    assert "/api/v1/notes/mentions" in r.text
    assert "/api/v1/notes/{id}/append" in r.text or "/notes/47/append" in r.text


# ---------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_a_mention_survives_open_type_autosave_byte_identical(live_app) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["openMentionSurvived"] == "Ping @claude about the migration. Thanks."
    assert report["resolvedMentionSurvived"] == (
        "Resolved already: @claude ✓ nothing further. Confirmed."
    )


@pytestmark_webkit
def test_a_typed_mention_decorates_live_not_on_the_next_open(live_app) -> None:  # noqa: F811
    """Round 9: "mentioning Claude doesn't format it until it closes, and
    some point later." Typing "@claude" then a space has to show the pill
    immediately -- no close/reopen -- and typing straight afterward must
    land as plain text beside the island, not inside it (it is
    contenteditable="false") or thrown to the wrong end of the note. The
    saved body has to come back byte-identical too: the live decoration is
    cosmetic DOM, and notes_serialize.js's generic wrapper fallback is what
    is supposed to hand the markdown back out unchanged either way."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    live = report["liveMention"]
    assert live["pillBeforeSpace"] is False
    assert live["pillAfterSpace"] is True
    assert live["savedBody"] == "Notes before. @claude more text"


@pytestmark_webkit
def test_a_typed_mention_also_decorates_on_enter(live_app) -> None:  # noqa: F811
    """The caret leaving the word without a trailing space -- here, an Enter
    that splits the line -- is the other way a mention "closes" live."""
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    on_enter = report["mentionOnEnter"]
    assert on_enter["pillShown"] is True
    assert on_enter["savedBody"] == "Ping @claude\n\nnext line"
