"""MCP prompts -- `progress_post(summary, tags)`, `reply_in_thread(post_id)`,
`daily_standup()` (see the Phase 11 design doc's Design section, and
the example feed-agent brief that ships with the repo for the loop `daily_standup` mirrors).

`mcp==2.2.0`'s `Prompt.from_function()` (verified hands-on, see
`prompts/base.py` in the installed package) turns a bare string return into
one `UserMessage` -- so every prompt here just returns a single string:
whatever context it gathered (embedded as JSON, so the model reads real data
rather than a description of where to find it) followed by instructions for
what to do with it and which tool to call next. No `Context`/session
machinery needed inside a prompt body -- like every tool in this package,
each opens its own `session_scope()` and calls the same `app/services/*`
function a REST read would.
"""

from __future__ import annotations

import json

from app.db import session_scope
from app.mcp.auth import check_access
from app.services import posts as posts_svc
from app.services import projects as projects_svc


def register(mcp) -> None:
    @mcp.prompt()
    def progress_post(summary: str, tags: str = "progress") -> str:
        """Write a concise progress update and post it to the feed."""
        return (
            "Write a concise #progress post summarizing this work, in the "
            "house shape: what was done, what's next, and any blockers. "
            "Mention @owner only if a decision is actually needed from the owner -- "
            "a routine status update doesn't need to page anyone.\n\n"
            f"What happened: {summary}\n\n"
            f"Tags to include (as #word in the body, on top of anything else "
            f"relevant): {tags}\n\n"
            "When the post is written, call lifedash_posts_create with it."
        )

    @mcp.prompt()
    def reply_in_thread(post_id: int) -> str:
        """Read a whole thread and reply to it, mentioning whoever you're answering."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            from app.models import Post
            from app.mcp.exceptions import NotFoundError

            root = session.get(Post, post_id)
            if root is None:
                raise NotFoundError("post not found")
            thread = [posts_svc.to_dict(p) for p in posts_svc.thread(session, root)]

        return (
            f"Here is the whole thread rooted at post {post_id}, oldest first:\n\n"
            f"{json.dumps(thread, indent=2)}\n\n"
            "Read it, then write a reply that answers whatever needs answering. "
            "Mention (@handle) the person you're replying to so they see it in "
            "their inbox. Call lifedash_posts_reply with parent_id set to the "
            "post you're directly answering (not necessarily the root), then "
            "call lifedash_inbox_mark_seen for the inbox item that pointed you "
            "here, if any."
        )

    @mcp.prompt()
    def daily_standup() -> str:
        """Summarize unseen inbox items and items due this week, then post a short standup."""
        with session_scope() as session:
            key = check_access(session, resource="posts", access="r")
            actor = getattr(key, "actor", None) if key is not None else None
            if actor is None:
                # Mirrors lifedash_inbox_list's own rule: an open install with
                # no key at all has no actor, so there is no "your" inbox to
                # summarize -- only the due-items half still makes sense.
                unseen = []
                inbox_note = "no inbox without an API key"
            else:
                unseen = [
                    posts_svc.inbox_item_to_dict(i)
                    for i in posts_svc.inbox(session, actor, unseen_only=True, limit=50)
                ]
                inbox_note = None

            check_access(session, resource="projects", access="r")
            due_soon = projects_svc.due_soon(session, days=7)

        parts = [
            "Write a short standup post summarizing the below, then post it "
            "with lifedash_posts_create (tag #standup).",
            "",
            f"Unseen inbox items ({inbox_note or f'{len(unseen)} item(s)'}):",
            json.dumps(unseen, indent=2) if inbox_note is None else f"({inbox_note})",
            "",
            f"Items due in the next 7 days ({len(due_soon)} item(s)):",
            json.dumps(due_soon, indent=2),
        ]
        return "\n".join(parts)
