"""Posts + inbox + actors tools. Each opens its own session and calls the
SAME `app/services/*` function the matching REST handler in
`app/routers/agent.py` calls -- see that file's `list_posts_api`,
`get_post_api`, `get_post_thread_api`, `get_inbox_api`, `list_actors_api`,
`create_post_api`, `update_post_api`, `react_to_post_api`,
`remove_reaction_api`, `pin_post_api`, `mark_inbox_seen_api`,
`create_actor_api` for the exact contract every tool below mirrors.

Every write's author/actor is the calling key's own actor
(`check_access()`'s return value's `.actor`) -- never a tool argument, same
rule `create_post_api` enforces over REST. A legacy bearer (no actor at all)
falls back to a `source`-derived actor exactly like `create_post_api` does;
`react`/`pin`/inbox tools need a REAL actor and raise the same 401
`ToolAuthError` a scopeless legacy token gets from `_require_actor` over REST.
"""

from __future__ import annotations

from typing import Any

from app.db import session_scope
from app.mcp.auth import ToolAuthError, check_access
from app.mcp.exceptions import NotFoundError, ValidationToolError
from app.models import Actor, Post, Reaction
from app.routers.agent import _parse_since
from app.schemas import ActorOut
from app.services import actors as actors_svc
from app.services import posts as posts_svc
from sqlalchemy import select


def _require_actor(key) -> Actor:
    """Same question `agent.py::_require_actor` asks of `request.state.actor`
    -- inbox and reactions need a real identity, which a legacy token (or an
    open install with no bearer at all) doesn't have."""
    actor = getattr(key, "actor", None) if key is not None else None
    if actor is None:
        raise ToolAuthError(401, "this key has no actor -- inbox and reactions need an identity")
    return actor


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_posts_get(post_id: int) -> dict:
        """One post by id, in the same shape `GET /api/v1/posts/{id}`
        returns (title, body, tags, author, reactions {up, down}, pinned,
        reply_count, timestamps). Errors (tool error, code `not_found`) if
        it doesn't exist."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            post = session.get(Post, post_id)
            if post is None:
                raise NotFoundError("post not found")
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_posts_thread(post_id: int) -> list[dict]:
        """A whole thread, oldest first -- the root post plus every reply
        under it, flat (not nested), same as `GET /api/v1/posts/{id}/thread`."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            root = session.get(Post, post_id)
            if root is None:
                raise NotFoundError("post not found")
            return [posts_svc.to_dict(p) for p in posts_svc.thread(session, root)]

    @mcp.tool()
    def lifedash_posts_list(
        archived: bool = False,
        tag: str | None = None,
        q: str | None = None,
        author: str | None = None,
        roots_only: bool = True,
        since: str | None = None,
        limit: int = 200,
    ) -> list[dict]:
        """The feed, newest first by default. `tag`/`q`/`author` filter;
        `roots_only=False` includes replies inline instead of only reachable
        through `lifedash_posts_thread`. `since` (ISO 8601) polls "what's
        new" instead of re-reading the whole feed; `limit` is capped at 500,
        same as `GET /api/v1/posts`."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            since_dt = _parse_since(since)
            posts = posts_svc.list_posts(
                session, archived=archived, tag=tag, q=q, author=author,
                roots_only=roots_only, since=since_dt, limit=min(limit, 500),
            )
            return [posts_svc.to_dict(p) for p in posts]

    @mcp.tool()
    def lifedash_inbox_list(
        unseen: bool = False, since: str | None = None, limit: int = 100,
    ) -> list[dict]:
        """Your mentions, replies and reactions -- "your" being whoever this
        API key's own actor is (a key with no actor bound errors, same as
        the REST `/api/v1/inbox` 401s for a legacy token). Recommended poll
        cadence: every ~15 minutes with `unseen=True` and
        `since=<last poll>`, same etiquette as the REST endpoint."""
        with session_scope() as session:
            key = check_access(session, resource="posts", access="r")
            actor = getattr(key, "actor", None) if key is not None else None
            if actor is None:
                raise ToolAuthError(401, "this key has no actor -- inbox needs an identity")
            since_dt = _parse_since(since)
            items = posts_svc.inbox(session, actor, unseen_only=unseen, limit=min(limit, 500))
            if since_dt is not None:
                items = [i for i in items if i.created_at.replace(tzinfo=None) >= since_dt]
            return [posts_svc.inbox_item_to_dict(i) for i in items]

    @mcp.tool()
    def lifedash_actors_list() -> list[dict]:
        """Every registered handle (agents and humans both) -- who could be
        `@mentioned` or set as an item's `assignee`."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            return [
                ActorOut.model_validate(a).model_dump(mode="json")
                for a in actors_svc.list_actors(session)
            ]

    @mcp.tool()
    def lifedash_actors_get(handle: str) -> dict:
        """One registered handle (same row `lifedash_actors_list` returns)."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            actor = session.scalar(select(Actor).where(Actor.handle == handle.strip().lower()))
            if actor is None:
                raise NotFoundError("actor not found")
            return ActorOut.model_validate(actor).model_dump(mode="json")

    @mcp.tool()
    def lifedash_posts_tags() -> list[dict]:
        """Every post tag in use, with counts."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            return [{"tag": tag, "count": count} for tag, count in posts_svc.all_tags(session)]

    # ------------------------------------------------------------- write tools

    @mcp.tool()
    def lifedash_posts_create(
        body: str,
        title: str | None = None,
        tags: list[str] | None = None,
        source: str | None = None,
        source_url: str | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        """Posts to the feed as the calling key's own actor -- there is no
        `author` argument on purpose (see this module's docstring): a key can
        only ever post as itself. `@handle` anywhere in `body` lands in that
        actor's inbox (and ntfy, for `@owner`); `#word` becomes a tag
        automatically on top of anything in `tags`. `external_id` is the
        idempotency key -- posting again with the SAME one UPDATES that post
        in place instead of creating a duplicate (use the stable id of
        whatever you found; omit it for a genuine one-off)."""
        with session_scope() as session:
            key = check_access(session, resource="posts", access="w")
            author = getattr(key, "actor", None) if key is not None else None
            if author is None and source:
                author = actors_svc.get_or_create(session, source, display_name=source)
            post, _created = posts_svc.create_post(
                session, body=body, title=title, tags=tags or [], source=source,
                source_url=source_url, external_id=external_id, author=author,
            )
            session.commit()
            session.refresh(post)
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_posts_reply(
        parent_id: int,
        body: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """A thin wrapper over `lifedash_posts_create` that sets `parent_id`
        -- the reply inherits the parent's thread (its own root, or the
        parent itself if the parent IS the root) and bumps that root's reply
        count. Mention (`@handle`) whoever you're answering so they see it in
        their inbox."""
        with session_scope() as session:
            key = check_access(session, resource="posts", access="w")
            author = getattr(key, "actor", None) if key is not None else None
            parent = session.get(Post, parent_id)
            if parent is None:
                raise NotFoundError(f"parent post {parent_id} not found")
            post, _created = posts_svc.create_post(
                session, body=body, tags=tags or [], author=author, parent=parent,
            )
            session.commit()
            session.refresh(post)
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_posts_update(
        post_id: int,
        body: str | None = None,
        title: str | None = None,
        tags: list[str] | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any]:
        """Edits a post in place. Only the fields you pass change; omitting a
        field leaves it alone (`tags` replaces the extra tags on top of
        whatever `#word`s remain in the edited body, same as the REST PATCH)."""
        with session_scope() as session:
            check_access(session, resource="posts", access="w")
            post = session.get(Post, post_id)
            if post is None:
                raise NotFoundError("post not found")
            posts_svc.update_post(session, post, body=body, title=title, tags=tags, archived=archived)
            session.commit()
            session.refresh(post)
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_posts_react(post_id: int, value: int) -> dict[str, Any]:
        """React as the calling key's own actor. `value` is 1 (up) or -1
        (down); reacting again with the SAME value toggles the reaction back
        off, same as clicking the same vote button twice in the UI."""
        if value not in (1, -1):
            raise ValidationToolError("value must be 1 or -1")
        with session_scope() as session:
            key = check_access(session, resource="posts", access="w")
            post = session.get(Post, post_id)
            if post is None:
                raise NotFoundError("post not found")
            actor = _require_actor(key)
            posts_svc.react(session, post, actor, value)
            session.commit()
            session.refresh(post)
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_posts_unreact(post_id: int) -> dict[str, Any]:
        """Removes the calling actor's own reaction from a post, if any --
        same effect as `lifedash_posts_react` with its current value repeated."""
        with session_scope() as session:
            key = check_access(session, resource="posts", access="w")
            post = session.get(Post, post_id)
            if post is None:
                raise NotFoundError("post not found")
            actor = _require_actor(key)
            existing = session.scalar(
                select(Reaction).where(Reaction.post_id == post.id, Reaction.actor_id == actor.id)
            )
            if existing is not None:
                posts_svc.react(session, post, actor, existing.value)
                session.commit()
                session.refresh(post)
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_posts_pin(post_id: int, pinned: bool) -> dict[str, Any]:
        """Pins (or unpins) a post -- pinned posts float to the top of the
        feed."""
        with session_scope() as session:
            check_access(session, resource="posts", access="w")
            post = session.get(Post, post_id)
            if post is None:
                raise NotFoundError("post not found")
            posts_svc.pin(session, post, pinned)
            session.commit()
            session.refresh(post)
            return posts_svc.to_dict(post)

    @mcp.tool()
    def lifedash_inbox_mark_seen(ids: list[int] | None = None) -> dict[str, Any]:
        """Marks inbox items seen for the calling key's own actor -- every
        currently-unseen item when `ids` is omitted, or only the named ones.
        Recommended after answering (or deciding to skip) whatever a poll of
        `lifedash_inbox_list` turned up."""
        with session_scope() as session:
            key = check_access(session, resource="posts", access="w")
            actor = _require_actor(key)
            n = posts_svc.mark_seen(session, actor, ids)
            session.commit()
            return {"marked_seen": n}

    @mcp.tool()
    def lifedash_actors_register(
        handle: str,
        display_name: str | None = None,
        kind: str | None = None,
        color: str | None = None,
        is_agent: bool | None = None,
    ) -> dict[str, Any]:
        """Registers a handle, or idempotently re-describes an existing one
        -- give each agent its own handle before it posts or reacts as
        itself. Safe to call on every startup: a handle that already exists
        is updated in place, never duplicated. `kind` ("agent"/"human") and
        `is_agent` are two spellings of one flag whose only effect is the
        feed's AGENT badge; `is_agent` wins when both are given."""
        with session_scope() as session:
            check_access(session, resource="posts", access="w")
            try:
                flag = actors_svc.parse_is_agent(kind, is_agent)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            if flag is not None:
                kind = "agent" if flag else "human"
            existing = session.scalar(
                select(Actor).where(Actor.handle == actors_svc.clean_handle(handle))
            )
            actor = actors_svc.get_or_create(
                session, handle, display_name=display_name, kind=kind or "agent",
            )
            if existing is not None:
                if display_name is not None:
                    actor.display_name = display_name
                if kind is not None:
                    actor.kind = kind
            if color is not None:
                from app.services.notes import clean_color

                actor.color = clean_color(color)
            session.commit()
            session.refresh(actor)
            out = ActorOut.model_validate(actor)
            out.is_agent = actors_svc.is_agent(actor)
            return out.model_dump(mode="json")
