"""Editor autocomplete for @handles/#tags (release v1.36.0,
BRIEF_9E_autocomplete_feed.md).

The popover itself (notes.js's acTriggerInfo/acUpdate/acPick) is a
keystroke-by-keystroke DOM feature with no server round-trip of its own --
proven for real by tools/webkit/check_feed.mjs and the iOS-style beforeinput
run, not by anything here. What IS worth defending server-side: the two JSON
routes the popover reads from (actors.json already existed; posts/tags.json
already existed; notes/tags.json is new this slice).

The feed's own mute/follow feature this module used to also cover was
removed entirely in slice 12F (BRIEF_12F) -- "what is the point of follow
and mute on posts? that seems unnecessary for a locally hosted app" -- see
that slice's own test module for the removal's own coverage (every mute/
follow route now 404s).
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete

from app.models import ApiKey, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import device as device_svc


@pytest.fixture(autouse=True)
def _clean_feed(client, session):
    """Same convention every other posts-touching test module in this suite
    uses (see test_phase124_feed_polish.py's own `_clean_feed`): `client` is
    session-scoped over one database, so a write here would otherwise bleed
    into another test's counts."""
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()
        client.cookies.delete("lifedash_view")

    _reset()
    yield
    _reset()


def _actor(session, handle, kind="agent"):
    a = actors_svc.get_or_create(session, handle, display_name=handle.title(), kind=kind)
    session.commit()
    return a


# --------------------------------------------------------------- JSON routes


def test_notes_tags_json_is_a_plain_list(client, session):
    from app.services import notes as notes_svc

    notes_svc.create_note(session, body="a note about #camping and #gear")
    session.commit()
    tags = client.get("/ui/notes/tags.json").json()
    assert isinstance(tags, list)
    assert "camping" in tags and "gear" in tags


def test_notes_tags_json_is_hidden_tag_aware(client, session):
    from app.services import notes as notes_svc

    notes_svc.create_note(session, body="a note tagged #medical")
    session.commit()
    raw = device_svc.serialize([], ["medical"])
    client.cookies.set("lifedash_view", raw)
    try:
        tags = client.get("/ui/notes/tags.json").json()
        assert "medical" not in tags
    finally:
        client.cookies.delete("lifedash_view")


# ------------------------------------------------------------- round-trip


def test_an_autocompleted_mention_serializes_to_the_plain_handle(client, session):
    """The popover inserts "@handle " as plain text (notes.js's acPick),
    which is exactly what a hand-typed mention looks like -- the serializer
    and the renderer have no way to tell the two apart, and shouldn't need
    one. Proven here at the render layer: a body of "@scout" round-trips
    through markdown.render() as the same live-mention shape a hand-typed
    one gets."""
    from app.services import markdown as md

    scout = _actor(session, "scout")
    html = md.render("hey @scout, look at this")
    assert 'class="ai-mention' in html
    assert 'data-handle="scout"' in html
