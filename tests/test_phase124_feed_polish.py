"""Phase 124: the feed and Settings get a polish pass on top of slice 5D's
modern-Reddit shape (release v1.34.0, BRIEF_6B_feed_polish.md).

Slice 5D built the vote pill, the Share pill, the overflow menu and the
reply tree; this slice is what Fable's critique found still wrong once that
landed: the composer painted a full textarea before ever collapsing, three
stacked chip rows sat above the feed instead of one toolbar, an authorless
legacy post rendered a bare "?", the card's own ↗ icon duplicated the Share
pill sitting right below it, and the Agents panel's "Edit" button showed a
native disclosure triangle no CSS had ever turned off.

What's worth defending here: none of it reintroduced a real
<form method="post"> or a script file the speed budget doesn't already know
about (both phase18 and phase50's own sweeps still run unmodified below),
the composer's collapsed state is a markup fact a template test can check
without a browser, and the new actor-delete route keeps the same three-way
guard (owner is untouchable, a post or a key blocks it, otherwise it goes)
every other irreversible action in this app already enforces server-side.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import ApiKey, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc

CSS = Path(__file__).resolve().parents[1] / "app" / "static" / "app.css"


@pytest.fixture(autouse=True)
def _clean_feed(client, session):
    """Same convention test_phase122_reddit_feed.py's own `_clean_feed` uses
    -- `client` is session-scoped over one database, so a write here would
    otherwise bleed into the next test's own counts.

    Also sweeps every ApiKey this module's own actor-delete-guard tests mint
    and puts both require-a-key toggles back to open -- same reset
    test_phase120_hardening.py's own `_clean_keys` does, for the same reason:
    api_keys_svc.create_key() flips both toggles ON the moment it mints the
    FIRST key the whole suite's shared database has ever seen, and this
    module (collected before test_phase17 and friends -- pytest sorts
    "124" ahead of "17" as a plain string) would otherwise leave the rest of
    the suite locked out of its own open API.
    """
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()
        client.get("/posts?sort=new")

    _reset()
    yield
    _reset()


def _post_id(html: str) -> str:
    return re.search(r'id="post-(\d+)"', html).group(1)


# --------------------------------------------------------------- composer


def test_composer_paints_collapsed_with_no_visible_textarea_rows(client):
    html = client.get("/posts").text
    # The bar itself -- avatar plus the words "Create post" -- is what's on
    # screen; the whole form (title/rich body/tags/foot) sits inside a
    # separate element CSS starts hidden (.post-composer-form, not merely a
    # small textarea) until app.js's own click/focus handler expands it.
    assert 'data-composer-bar' in html
    assert "Create post" in html
    assert 'class="post-composer-form"' in html
    # Slice 6D: the body is the WYSIWYG surface now (rich_body in
    # note_fields.html) -- still there for a JS-off client to find (a real
    # form, not a fake one this feature only shows once expanded), just no
    # longer a plain <textarea data-composer-body>.
    assert 'data-post-rich-input' in html


def test_composer_bar_carries_owners_avatar(client):
    html = client.get("/posts").text
    bar = re.search(r'<button type="button" class="post-composer-bar"[^>]*>(.*?)</button>', html, re.S)
    assert bar, "composer bar not found"
    assert "post-avatar" in bar.group(1)


# ------------------------------------------------------------- the toolbar


def test_the_feed_carries_exactly_one_toolbar_row(client, session):
    _mk_tagged(client, session, title="zqx-toolbar-post", tags="progress")
    html = client.get("/posts").text
    assert html.count('class="post-toolbar"') == 1
    # The old three rows are gone -- Mentions/Unread and the tag/author
    # rails no longer have chip rows of their own outside the toolbar.
    assert "post-toggle-row" not in html
    assert "note-tagrail" not in html
    assert "post-authors-rail" not in html
    assert "post-sort-row" not in html


def test_the_filter_panel_holds_the_mentions_unread_tag_and_author_chips(client, session):
    _mk_tagged(client, session, title="zqx-filter-post", tags="ops")
    html = client.get("/posts").text
    panel = re.search(r'<div class="post-filter-panel">(.*?)</details>', html, re.S)
    assert panel, "filter panel not found"
    body = panel.group(1)
    assert "Mentions me" in body
    assert "Unread" in body
    assert "#ops" in body
    assert "@" in body  # the author chip row


def test_an_active_tag_shows_as_a_removable_chip_beside_the_sort(client, session):
    _mk_tagged(client, session, title="zqx-active-chip-post", tags="ops")
    html = client.get("/posts?tag=ops").text
    assert 'class="post-toolbar-active"' in html
    assert "#ops" in html.split('class="post-toolbar-active"')[1].split("</div>")[0]


def _mk_tagged(client, session, *, title, tags):
    client.post("/ui/posts", data={"title": title, "body": title, "tags": tags})


# --------------------------------------------------------- authorless posts


def test_an_authorless_post_reads_unknown_source_not_a_bare_question_mark(client, session):
    """Superseded in part by slice 10F (BRIEF_10F_home_weather_nits.md, fix
    5): the avatar glyph itself is no longer a fixed middle dot for every
    authorless post -- it now shows the first letter of `source` (the
    run/task chip right beside it already names) when one is on the row, so
    two authorless posts from different sources no longer wear the identical
    glyph. `source` is set here so this stays the "has a source" case (the
    meta line reads the source itself, not "unknown source" -- that wording
    is reserved for the truly sourceless case, its own test below); the
    true bare-`?` fallback (neither author nor source) is its own test
    below."""
    root = Post(body="zqx-legacy-no-author", author_id=None, source="claude")
    session.add(root)
    session.commit()
    html = client.get("/posts").text
    card = html[html.index(f'id="post-{root.id}"'):]
    card = card[:card.index("</article>") + len("</article>")]
    assert "claude" in card
    assert "unknown source" not in card
    assert "post-avatar-unknown" in card
    # The source's own initial, not a bare glyph standing in for it.
    assert ">C</span>" in card
    assert ">?</span>" not in card


def test_a_sourceless_authorless_post_falls_back_to_a_bare_question_mark(client, session):
    """The one case with truly nothing to initial from (neither an Actor nor
    even the legacy `source` string) -- see fix 5's own note in
    post_card.html for why this is the deliberate fallback, not a bug."""
    root = Post(body="zqx-legacy-no-author-no-source", author_id=None, source=None)
    session.add(root)
    session.commit()
    html = client.get("/posts").text
    card = html[html.index(f'id="post-{root.id}"'):]
    card = card[:card.index("</article>") + len("</article>")]
    assert "post-avatar-unknown" in card
    assert ">?</span>" in card


def test_an_authorless_post_still_shows_its_source_chip_when_it_has_one(client, session):
    root = Post(body="zqx-legacy-with-source", author_id=None, source="research-run")
    session.add(root)
    session.commit()
    html = client.get("/posts").text
    card = html[html.index(f'id="post-{root.id}"'):]
    card = card[:card.index("</article>") + len("</article>")]
    assert "research-run" in card
    assert "unknown source" not in card


# ------------------------------------------------------------------ share


def test_the_card_no_longer_carries_a_duplicate_permalink_icon(client, session):
    client.post("/ui/posts", data={"title": "zqx-no-dup-share", "body": "body"})
    html = client.get("/posts").text
    assert "post-permalink" not in html
    # The overflow menu is still the one control language for every
    # The owner-only action -- Share stays a pill of its own, not folded into it.
    assert 'class="post-overflow note-act-menu"' in html


def test_overflow_menu_orders_pin_then_edit_then_attach_then_trash(client, session):
    client.post("/ui/posts", data={"title": "zqx-overflow-order", "body": "body"})
    html = client.get("/posts").text
    panel = re.search(r'<div class="post-overflow-panel">(.*?)</div>\s*</details>', html, re.S)
    assert panel, "overflow panel not found"
    body = panel.group(1)
    assert body.index("Pin") < body.index("Edit") < body.index("Attach to a project") < body.index("Move to trash")


# --------------------------------------------------------------- thread page


def test_thread_page_h1_is_the_posts_own_title_with_a_breadcrumb(client, session):
    root_id = _post_id(client.post("/ui/posts", data={"title": "zqx-thread-title", "body": "b"}).text)
    html = client.get(f"/posts?post={root_id}").text
    assert "<h1>zqx-thread-title</h1>" in html
    assert "post-thread-crumb" in html
    assert "in Posts" in html


def test_thread_page_falls_back_to_thread_when_the_post_has_no_title(client, session):
    root_id = _post_id(client.post("/ui/posts", data={"body": "zqx-no-title-thread"}).text)
    html = client.get(f"/posts?post={root_id}").text
    assert "<h1>Thread</h1>" in html


# -------------------------------------------------------------- settings


def test_the_identity_panel_is_one_list_not_a_table(client):
    """Was `.settings-table agents-table` with an `.agent-edit` <details>
    per row; slice 15B replaced it with one list and one fetched form
    (tests/test_phase164_identity_panel.py has the shape)."""
    html = client.get("/settings").text
    assert 'class="identity-list"' in html
    assert 'class="settings-table agents-table"' not in html


def test_delete_is_offered_for_an_agent_with_no_posts_or_keys(client, session):
    actor = actors_svc.get_or_create(session, "zqx-deletable", display_name="Deletable")
    session.commit()
    html = client.get("/settings").text
    assert f'data-arm="identity-delete-{actor.id}"' in html


def test_delete_is_offered_for_an_agent_with_a_post(client, session):
    # Slice 10G had the button disabled with a title naming why a post
    # blocked it (mirroring ui_delete_actor's own refusal). 16D reverses
    # that: the owner wanted the identity gone and its posts kept, not the
    # identity kept alive because it has posts -- so a post is no longer a
    # refusal reason at all, and the button is offered same as any other
    # keyless identity. See tests/test_phase171_delete_colour_weather.py for
    # what deleting one with posts does to them.
    actor = actors_svc.get_or_create(session, "zqx-not-deletable", display_name="Not deletable")
    session.add(Post(body="zqx-blocks-delete", author_id=actor.id))
    session.commit()
    html = client.get("/settings").text
    assert f'data-arm="identity-delete-{actor.id}"' in html
    match = re.search(
        rf'<button[^>]*data-arm="identity-delete-{actor.id}"[^>]*>', html,
    )
    assert match is not None
    assert "disabled" not in match.group(0)


# ------------------------------------------------------- actor delete guard


def test_deleting_an_actor_with_a_live_post_keeps_it_and_succeeds(client, session):
    """16D: a post is no longer a delete refusal. The post survives under
    the actor's own name (services/actors.py::delete_actor) -- see
    tests/test_phase171_delete_colour_weather.py for the full shape of
    that snapshot; this only pins that the OLD 400 is gone."""
    actor = actors_svc.get_or_create(session, "zqx-del-post-guard", display_name="Has a post")
    post = Post(body="zqx-guard-post", author_id=actor.id)
    session.add(post)
    session.commit()
    r = client.post(f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 200, r.text
    session.expunge_all()
    assert session.get(type(actor), actor.id) is None
    assert session.get(Post, post.id).author_id is None


def test_deleting_an_actor_with_a_key_is_refused(client, session):
    actor = actors_svc.get_or_create(session, "zqx-del-key-guard", display_name="Has a key")
    key, _ = api_keys_svc.create_key(session, name="zqx-guard-key", actor=actor, scopes={})
    session.commit()
    r = client.post(f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 400
    assert session.get(type(actor), actor.id) is not None
    # An ACTIVE key is the guard (slice 15B); a revoked one is history, not
    # a reason to keep the identity alive.
    api_keys_svc.revoke(session, key)
    session.commit()
    r = client.post(f"/ui/settings/actors/{actor.id}/delete")
    assert r.status_code == 200


def test_deleting_owner_is_refused(client, session):
    owner = actors_svc.owner(session)
    r = client.post(f"/ui/settings/actors/{owner.id}/delete")
    assert r.status_code == 403
    assert actors_svc.owner(session) is not None


def test_deleting_a_clean_actor_succeeds(client, session):
    actor = actors_svc.get_or_create(session, "zqx-del-clean", display_name="Clean")
    session.commit()
    actor_id = actor.id
    r = client.post(f"/ui/settings/actors/{actor_id}/delete")
    assert r.status_code == 200
    # The delete happened over a DIFFERENT session (the route's own, via
    # get_session) -- this fixture's own session already has the row in its
    # identity map from get_or_create() above, and a bare .get() would hand
    # that stale copy back without ever asking the database again.
    session.expire_all()
    from app.models import Actor
    session.expire_all()  # identity map still holds the pre-delete row
    assert session.get(Actor, actor_id) is None


def test_deleting_an_actor_removes_its_own_row_from_the_table(client, session):
    actor = actors_svc.get_or_create(session, "zqx-del-row", display_name="Row")
    session.commit()
    r = client.post(f"/ui/settings/actors/{actor.id}/delete")
    assert f'@{actor.handle}' not in r.text


# ------------------------------------------------ no new script, no form


def test_posts_page_still_loads_exactly_its_three_scripts(client):
    html = client.get("/posts").text
    scripts = set(re.findall(r'src="(/static/[a-zA-Z0-9_.-]+\.js)\?v=', html))
    # Slice 6D: the composer/reply/edit boxes are the note's own WYSIWYG now,
    # so /posts loads the same editor set /notes does (minus notes_sync.js
    # and collab.js -- see tests/test_phase50_speed.py's own _NEEDS comment).
    assert scripts == {
        "/static/app.js", "/static/version-watch.js", "/static/palette.js",
        "/static/highlight.js", "/static/uploads.js", "/static/pulse.js",
        "/static/notes.js", "/static/notes_serialize.js",
        "/static/paste_markdown.js", "/static/fileview.js",
    }


def test_settings_page_carries_no_real_form_either(client):
    html = client.get("/settings").text
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', html, re.IGNORECASE)


def test_posts_page_carries_no_real_form_either(client, session):
    client.post("/ui/posts", data={"body": "zqx-form-sweep-124"})
    html = client.get("/posts").text
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', html, re.IGNORECASE)


# ------------------------------------------------------------- linked panel


def test_linked_panel_is_collapsed_by_default(client, session):
    root_id = _post_id(client.post("/ui/posts", data={"body": "zqx-linked-collapsed"}).text)
    r = client.get(f"/ui/links/post/{root_id}")
    assert 'data-linked-panel' in r.text
    assert "<details open" not in r.text
