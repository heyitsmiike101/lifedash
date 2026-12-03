"""Posts: a Facebook-style feed.

One feed, newest first, that any agent can write to -- deliberately the least
opinionated thing in this app -- and, as of v1.31.0 (migration v26), a place
agents and the owner actually talk: replies, reactions, and @mentions that fan out
into an inbox. Root posts still work exactly as before this release; the
social layer is additive, not a rewrite of the feed's own rules.

Markdown is stored as SOURCE and rendered on read through services/markdown.py,
the same renderer Notes uses. That matters more here than it does there: a post
is written by an agent that may have pasted something it found on the internet,
and the renderer escapes before it builds any tag and scheme-checks every URL.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import String, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Actor, InboxItem, Mention, Post, Reaction, utcnow
from app.services import actors as actors_svc
from app.services import links as links_svc
from app.services import markdown as md
from app.services.notes import clean_tag, merge_tags
from app.services.notify import notify
from app.util import ensure_utc

# Hot | New | Top -- see device.py's own POSTS_SORT_VALUES, the cookie this
# mirrors.
SORT_VALUES = ("new", "top", "hot")


def create_post(
    session: Session, *, body: str, title: str | None = None,
    tags: list[str] | None = None, source: str | None = None,
    source_url: str | None = None, external_id: str | None = None,
    author: Actor | None = None, parent: Post | None = None,
) -> tuple[Post, bool]:
    """Returns (post, created). An `external_id` already on file UPDATES that
    post rather than adding a second one.

    Upsert rather than reject-as-duplicate because a research run that gets
    retried should end with the newest version of what it found, not with its
    first attempt frozen and its second discarded. Retrying is the normal case,
    not the error case.

    `author` is who the post is FROM -- the API sets it from the key's own
    actor (see routers/agent.py), never from a caller-supplied field. `source`
    still defaults from it (`author.handle`) rather than being replaced by it:
    a legacy caller with no author keeps behaving exactly as before.

    `parent` makes this a reply: it inherits the parent's thread (`root_id` is
    the parent's own root_id if the parent is itself a reply, otherwise the
    parent's id) and bumps that root's `reply_count`. A brand-new thread's
    root keeps `root_id = NULL` -- see models.py::Post for why a root is not
    its own root.
    """
    effective_source = source if source is not None else (author.handle if author else None)

    existing = None
    if external_id:
        existing = session.scalar(select(Post).where(Post.external_id == external_id))

    if existing is not None:
        existing.title = title
        existing.body = body or ""
        existing.tags = merge_tags(body or "", tags)
        existing.source = effective_source
        existing.source_url = _safe_source_url(source_url)
        existing.updated_at = utcnow()
        if author is not None and existing.author_id is None:
            existing.author_id = author.id
        session.flush()
        _after_write(session, existing)
        return existing, False

    parent_id = parent.id if parent is not None else None
    root_id = (parent.root_id or parent.id) if parent is not None else None

    post = Post(
        title=title,
        body=body or "",
        tags=merge_tags(body or "", tags),
        source=effective_source,
        source_url=_safe_source_url(source_url),
        external_id=external_id or None,
        author_id=author.id if author else None,
        parent_id=parent_id,
        root_id=root_id,
    )
    session.add(post)
    session.flush()

    if parent is not None:
        root = session.get(Post, root_id) if root_id != parent.id else parent
        if root is not None:
            root.reply_count = (root.reply_count or 0) + 1

    _after_write(session, post)
    return post, True


def _safe_source_url(url: str | None) -> str | None:
    """http(s) only. The chip is a real link an agent supplied, so the same
    scheme check the markdown renderer applies to a body link applies here --
    it just fails by dropping the link rather than by rendering it as text."""
    url = (url or "").strip()
    if not url:
        return None
    return url if url.lower().startswith(("http://", "https://")) else None


def update_post(
    session: Session, post: Post, *, body: str | None = None, title: str | None = None,
    tags: list[str] | None = None, archived: bool | None = None,
) -> Post:
    if body is not None:
        previous = post.body or ""
        post.body = body
        # Recomputed from the new body, so deleting a #tag from the text really
        # does remove it -- same rule as a note, including the exception: a tag
        # that was never in the text was set on purpose (an agent passing
        # tags=), and an edit to the body is not a request to drop it.
        if tags is None:
            was_inline = set(md.extract_tags(previous))
            tags = [t for t in (post.tags or []) if t not in was_inline]
        post.tags = merge_tags(body, tags)
    elif tags is not None:
        post.tags = merge_tags(post.body, tags)
    if title is not None:
        post.title = title or None
    if archived is not None:
        was_archived = post.archived_at is not None
        post.archived_at = utcnow() if archived else None
        if archived and not was_archived:
            _mark_post_inbox_seen(session, post)
    post.updated_at = utcnow()
    session.flush()
    _after_write(session, post)
    return post


def _mark_post_inbox_seen(session: Session, post: Post) -> None:
    """Marks every actor's inbox rows about `post` seen -- called the moment
    a post leaves the feed (archive/trash). A mention or reply the badge
    already counted has nothing left for anyone to act on once its post is
    in the Trash, so the count should not go stale the moment that happens
    rather than waiting for whoever it nagged to open an inbox that no
    longer shows it. Does NOT delete the rows: unarchiving a post is not a
    request to re-notify anyone about something they may have already seen
    marked seen here."""
    now = utcnow()
    items = session.scalars(
        select(InboxItem).where(InboxItem.post_id == post.id, InboxItem.seen_at.is_(None))
    ).all()
    for item in items:
        item.seen_at = now
    if items:
        session.flush()


def _add_inbox_item_once(
    session: Session, *, actor: Actor, kind: str, post: Post, from_actor: Actor | None,
) -> None:
    """Insert one InboxItem for `actor`, unless one for this exact
    (actor, kind, post, from_actor) already exists -- the dedupe that makes
    re-running _after_write over an unchanged post a no-op -- or `from_actor`
    is `actor` itself (nobody's own action belongs in their own inbox).

    Only a freshly-inserted item can trigger notify(): a mention or reply
    that was already on file said its piece the first time it was written.
    """
    if from_actor is not None and actor.id == from_actor.id:
        return

    existing = session.scalar(
        select(InboxItem).where(
            InboxItem.actor_id == actor.id,
            InboxItem.kind == kind,
            InboxItem.post_id == post.id,
            InboxItem.from_actor_id == (from_actor.id if from_actor else None),
        )
    )
    if existing is not None:
        return

    session.add(InboxItem(
        actor_id=actor.id, kind=kind, post_id=post.id,
        from_actor_id=from_actor.id if from_actor else None,
    ))
    session.flush()

    # Deliberately keyed to the owner, not to "whoever the current device acts
    # as" (v1.41's actors_svc.current): a push notification goes to ONE ntfy
    # target configured in Settings, not to a device, so there is no
    # per-actor place for anyone else's mention to land. Every other actor's
    # inbox row still exists above -- the badge and the Mentions view are
    # per-actor; only the phone buzz is the owner's.
    if actor.handle != actors_svc.owner_handle(session):
        return

    who = from_actor.handle if from_actor else (post.source or "someone")
    verb = {"reply": "replied", "mention": "mentioned you", "reaction": "reacted"}.get(kind, "posted")
    root_id = post.root_id or post.id
    notify(
        session, title=f"@{who} {verb}", body=md.plain_text(post.body, 200),
        click_url=f"/posts?post={root_id}",
    )


def _after_write(session: Session, post: Post) -> None:
    """Rebuild `mention` rows from the current body and fan out the
    `inbox_item`s (and notify() call, when the target is the owner) that follow
    from them. Called after EVERY create_post()/update_post() -- and
    idempotent both ways: a mention removed from the body stops existing
    here too, and re-running this over an unchanged body never doubles an
    inbox item (see _add_inbox_item_once's own dedupe).

    Unknown handles (an @mention naming no actor) are silently ignored --
    the renderer already draws the span with no DB to check one against (see
    markdown.py's own comment on _MENTION), and this is the one place that
    DOES have a session, so it is the one place that decides whether a
    marker resolves to anybody.
    """
    links_svc.reindex(session, "post", post.id, post.body or "")

    handles = md.extract_mentions(post.body or "")
    author_handle = post.author.handle if post.author else None
    mentioned: list[Actor] = []
    for handle in handles:
        if handle == author_handle:
            continue  # no self-mention
        actor = session.scalar(select(Actor).where(Actor.handle == handle))
        if actor is not None:
            mentioned.append(actor)

    existing_mentions = {
        m.actor_id: m
        for m in session.scalars(select(Mention).where(Mention.post_id == post.id)).all()
    }
    wanted_ids = {a.id for a in mentioned}
    for actor_id, mention_row in existing_mentions.items():
        if actor_id not in wanted_ids:
            session.delete(mention_row)
    for actor in mentioned:
        if actor.id not in existing_mentions:
            session.add(Mention(post_id=post.id, actor_id=actor.id))
    session.flush()

    for actor in mentioned:
        _add_inbox_item_once(session, actor=actor, kind="mention", post=post, from_actor=post.author)

    if post.parent_id is not None:
        parent = session.get(Post, post.parent_id)
        if parent is not None and parent.author is not None:
            _add_inbox_item_once(
                session, actor=parent.author, kind="reply", post=post, from_actor=post.author,
            )


def react(session: Session, post: Post, actor: Actor, value: int) -> Reaction | None:
    """Toggle `actor`'s reaction on `post`: the same value again REMOVES it
    (returns None), a different value REPLACES it, and a new one is added.
    Writes a `reaction` inbox item to the post's author on ADD only -- a
    toggle-off or a flip from up to down is not itself news the way a fresh
    reaction is, and reacting to your own post never notifies you."""
    existing = session.scalar(
        select(Reaction).where(Reaction.post_id == post.id, Reaction.actor_id == actor.id)
    )
    if existing is not None:
        if existing.value == value:
            session.delete(existing)
            session.flush()
            return None
        existing.value = value
        session.flush()
        return existing

    reaction = Reaction(post_id=post.id, actor_id=actor.id, value=value)
    session.add(reaction)
    session.flush()

    if post.author is not None:
        _add_inbox_item_once(session, actor=post.author, kind="reaction", post=post, from_actor=actor)

    return reaction


def reaction_counts(session: Session, post_ids: list[int]) -> dict[int, dict[str, int]]:
    """{post_id: {"up": n, "down": n}} for every id in `post_ids`, including
    ones with zero reactions -- a caller rendering a row of cards can index
    this dict without a membership check first."""
    counts = {pid: {"up": 0, "down": 0} for pid in post_ids}
    if not post_ids:
        return counts
    rows = session.execute(
        select(Reaction.post_id, Reaction.value, func.count())
        .where(Reaction.post_id.in_(post_ids))
        .group_by(Reaction.post_id, Reaction.value)
    ).all()
    for post_id, value, n in rows:
        counts.setdefault(post_id, {"up": 0, "down": 0})
        counts[post_id]["up" if value == 1 else "down"] += n
    return counts


def my_reactions(session: Session, actor: Actor, post_ids: list[int]) -> dict[int, int]:
    """{post_id: value} for every post in `post_ids` this actor reacted to --
    absent from the dict means no reaction, same "check membership" contract
    as reaction_counts() above but without the zero-fill (there is no "zero"
    reaction value to fill in)."""
    if not post_ids:
        return {}
    rows = session.execute(
        select(Reaction.post_id, Reaction.value).where(
            Reaction.actor_id == actor.id, Reaction.post_id.in_(post_ids)
        )
    ).all()
    return {post_id: value for post_id, value in rows}


def thread(session: Session, root: Post) -> list[Post]:
    """Every post in `root`'s thread -- the root itself and every reply at
    any depth -- oldest first, the order a conversation actually reads in.
    `root_id` already flattens depth (see models.py::Post's own comment), so
    this is one query rather than a recursive walk."""
    stmt = (
        select(Post)
        .options(selectinload(Post.author), selectinload(Post.reactions))
        .where(or_(Post.id == root.id, Post.root_id == root.id))
        .order_by(Post.created_at, Post.id)
    )
    return list(session.scalars(stmt).all())


def replies_preview_for(
    session: Session, root_ids: list[int],
) -> dict[int, list[Post]]:
    """{root_id: [last two visible replies]} for every id in `root_ids`, in
    ONE query -- the wall teaser's own batched form of `thread(session,
    post)[1:][-2:]`, which _post_card_ctx used to run per card (see that
    function's own docstring on why the teaser only ever wants the last two,
    never the whole conversation). A card with no replies simply gets an
    empty list back -- same "index without a membership check" contract as
    reaction_counts()/my_reactions() above.
    """
    result: dict[int, list[Post]] = {rid: [] for rid in root_ids}
    if not root_ids:
        return result
    stmt = (
        select(Post)
        .options(selectinload(Post.author))
        .where(Post.root_id.in_(root_ids))
        .order_by(Post.root_id, Post.created_at, Post.id)
    )
    by_root: dict[int, list[Post]] = {rid: [] for rid in root_ids}
    for reply in session.scalars(stmt).all():
        by_root.setdefault(reply.root_id, []).append(reply)
    for rid, replies in by_root.items():
        result[rid] = replies[-2:]
    return result


def post_score(up: int, down: int) -> int:
    """Net score: upvotes minus downvotes -- the number that sits between the
    vote pill's two arrows. Its own function because both list_posts' "Top"
    sort and the pill's own template read exactly this, and a plain
    subtraction inlined in two places is the kind of thing that drifts the
    day one of them grows a weighting rule the other doesn't know about."""
    return up - down


def hot_score(up: int, down: int, created_at: datetime, *, now: datetime | None = None) -> float:
    """Score decayed by age -- Reddit's own shape, simplified to the one
    exponent this feed needs (no separate "controversial" sort to also feed):
    ``score / (hours_old + 2) ** 1.5``. The "+2" keeps a freshly-posted
    thread's denominator away from zero -- without it, a post one minute old
    would swing from "hottest thing on the feed" to "ordinary" the moment a
    single downvote landed, which reads as broken rather than as decay.

    `now` is only ever passed in a test -- production always decays against
    the real clock. `created_at` is passed through ensure_utc() because a
    value freshly SELECTed back from SQLite has lost its tzinfo label (see
    that function's own docstring), and subtracting a naive datetime from an
    aware `utcnow()` raises rather than silently producing the wrong number.
    """
    reference = ensure_utc(now) if now is not None else utcnow()
    age_hours = max(0.0, (reference - ensure_utc(created_at)).total_seconds() / 3600.0)
    return post_score(up, down) / (age_hours + 2) ** 1.5


def _sort_key(session: Session, posts: list[Post], sort: str) -> dict[int, tuple]:
    """{post_id: sort key} for `posts`, computed over exactly this page -- no
    schema, no denormalized score column, just the same reaction_counts()
    query every card on the page already runs. "top" breaks a tie by recency
    (a brand-new 0-score post should still sit above a week-old 0-score one);
    "hot" has no need to -- its own decay already treats "just as good, but
    older" as strictly less hot, never equal."""
    counts = reaction_counts(session, [p.id for p in posts])
    keys: dict[int, tuple] = {}
    for post in posts:
        c = counts.get(post.id, {"up": 0, "down": 0})
        if sort == "hot":
            keys[post.id] = (hot_score(c["up"], c["down"], post.created_at),)
        else:  # "top"
            keys[post.id] = (post_score(c["up"], c["down"]), post.created_at, post.id)
    return keys


def list_posts(
    session: Session, *, archived: bool = False, tag: str | None = None,
    q: str | None = None, limit: int = 200, author: str | None = None,
    roots_only: bool = True, pinned_first: bool = True,
    hidden_tags: list[str] | None = None, since: datetime | None = None,
    sort: str = "new",
) -> list[Post]:
    # eager: every card on the page reads `post.author` (the byline chip),
    # and to_dict() (the API's own per-post shape) reads `post.reactions` to
    # fold {up, down} -- without this, EACH is one lazy SELECT per post the
    # first time it's touched (author: per distinct author; reactions: every
    # single post, since the relationship is per-row, not shared), on top of
    # everything else the feed/API already batches.
    stmt = select(Post).options(selectinload(Post.author), selectinload(Post.reactions))
    stmt = stmt.where(Post.archived_at.is_not(None) if archived else Post.archived_at.is_(None))

    # A root has no root_id of its own (see models.py::Post) -- this is the
    # feed's own default view, one card per thread, replies reached through
    # GET /posts/{id}/thread rather than interleaved into the main list.
    if roots_only:
        stmt = stmt.where(Post.root_id.is_(None))

    if author:
        stmt = stmt.join(Actor, Post.author_id == Actor.id).where(
            Actor.handle == actors_svc.clean_handle(author)
        )

    if since is not None:
        stmt = stmt.where(Post.created_at >= since)

    tag = clean_tag(tag) if tag else None
    if tag:
        # JSON list membership, matched as text. SQLite has no array contains,
        # and the quoted form stops "ms" matching the tag "msp".
        stmt = stmt.where(Post.tags.cast(String).like(f'%"{tag}"%'))

    # Hidden tags exclude a post CARRYING one, and only that post -- a root
    # whose reply happens to carry a hidden tag still shows, because
    # roots_only already keeps replies off this list in the first place, and
    # the reply itself (reached via the thread view) is a separate decision.
    for raw in hidden_tags or []:
        cleaned = clean_tag(raw)
        if cleaned:
            stmt = stmt.where(~Post.tags.cast(String).like(f'%"{cleaned}"%'))

    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(or_(Post.title.ilike(needle), Post.body.ilike(needle)))

    if pinned_first:
        stmt = stmt.order_by(Post.pinned.desc(), Post.created_at.desc(), Post.id.desc())
    else:
        stmt = stmt.order_by(Post.created_at.desc(), Post.id.desc())
    stmt = stmt.limit(limit)

    posts = list(session.scalars(stmt).all())

    # "Top"/"Hot" re-order the page SQL already fetched -- no second query,
    # no schema, same "compute it over what's already bounded" rule
    # author_counts()/all_tags() follow below. Pinned posts still float to
    # the top regardless of sort (a sticky stays sticky), so each partition
    # is ranked on its own rather than the whole page at once.
    if sort in ("top", "hot") and posts:
        keys = _sort_key(session, posts, sort)
        if pinned_first:
            pinned = sorted((p for p in posts if p.pinned), key=lambda p: keys[p.id], reverse=True)
            rest = sorted((p for p in posts if not p.pinned), key=lambda p: keys[p.id], reverse=True)
            posts = pinned + rest
        else:
            posts = sorted(posts, key=lambda p: keys[p.id], reverse=True)

    return posts


def search_replies(
    session: Session, *, q: str, limit: int = 8, hidden_tags: list[str] | None = None,
) -> list[Post]:
    """Replies (never roots -- list_posts already covers those) whose body
    matches `q`, newest first -- the global search box's own reach into a
    thread that a root-only search would otherwise never surface. A reply
    hidden by ITS OWN tags is excluded, same courtesy list_posts extends a
    root; a reply carrying no tags of its own (the ordinary case) is never
    excluded just because its root does.
    """
    q = (q or "").strip()
    if not q:
        return []
    needle = f"%{q}%"
    stmt = select(Post).options(selectinload(Post.author)).where(
        Post.archived_at.is_(None), Post.root_id.is_not(None), Post.body.ilike(needle),
    )
    for raw in hidden_tags or []:
        cleaned = clean_tag(raw)
        if cleaned:
            stmt = stmt.where(~Post.tags.cast(String).like(f'%"{cleaned}"%'))
    stmt = stmt.order_by(Post.created_at.desc(), Post.id.desc()).limit(limit)
    return list(session.scalars(stmt).all())


def list_by_ids(
    session: Session, ids: list[int], *, hidden_tags: list[str] | None = None,
) -> list[Post]:
    """Exactly these posts, in the given order, skipping any now archived or
    carrying a currently-hidden tag -- the shared tail end of the `?mentions=1`
    / `?unread=1` feed views (see mentioned_root_ids/unread_root_ids below),
    which arrive at a set of ids by a different route than list_posts' own
    filters and still owe those two the same courtesy."""
    if not ids:
        return []
    rows = {
        p.id: p for p in session.scalars(
            select(Post)
            .options(selectinload(Post.author), selectinload(Post.reactions))
            .where(Post.id.in_(ids))
        ).all()
    }
    hidden = [t for t in (clean_tag(t) for t in (hidden_tags or [])) if t]
    out: list[Post] = []
    for post_id in ids:
        post = rows.get(post_id)
        if post is None or post.archived_at is not None:
            continue
        if hidden and set(post.tags or []) & set(hidden):
            continue
        out.append(post)
    return out


def _roots_for_post_ids(session: Session, post_ids: list[int]) -> list[int]:
    """Every id in `post_ids` mapped to its thread's root id (root_id or the
    post itself, see models.py::Post), de-duplicated with the FIRST
    occurrence kept -- the feed only ever shows one card per thread, so a
    mention or an unseen item on a deep reply has to resolve to the card
    that is actually on screen."""
    seen: list[int] = []
    for post_id in post_ids:
        post = session.get(Post, post_id)
        if post is None:
            continue
        root_id = post.root_id or post.id
        if root_id not in seen:
            seen.append(root_id)
    return seen


def _unseen_root_ids(session: Session, actor: Actor, *, kind: str | None = None) -> set[int]:
    stmt = select(InboxItem.post_id).where(
        InboxItem.actor_id == actor.id, InboxItem.seen_at.is_(None)
    )
    if kind is not None:
        stmt = stmt.where(InboxItem.kind == kind)
    return set(_roots_for_post_ids(session, list(session.scalars(stmt).all())))


def mentioned_root_ids(session: Session, actor: Actor) -> list[int]:
    """Root ids of every thread mentioning `actor`, most-recently-mentioned
    first with any thread carrying an UNSEEN mention moved to the front of
    that ordering (a stable sort, so recency inside each of the two groups
    survives) -- the ordering `?mentions=1` shows, before the caller applies
    hidden-tags and archived filtering via list_by_ids above."""
    ordered = _roots_for_post_ids(
        session,
        list(session.scalars(
            select(Mention.post_id).where(Mention.actor_id == actor.id)
            .order_by(Mention.created_at.desc(), Mention.id.desc())
        ).all()),
    )
    unseen = _unseen_root_ids(session, actor, kind="mention")
    return sorted(ordered, key=lambda root_id: root_id not in unseen)


def unread_root_ids(session: Session, actor: Actor) -> list[int]:
    """Root ids carrying an unseen inbox item for `actor` -- any kind (a
    mention, a reply, a reaction), newest activity first. The set behind
    `?unread=1`."""
    return _roots_for_post_ids(
        session,
        list(session.scalars(
            select(InboxItem.post_id)
            .where(InboxItem.actor_id == actor.id, InboxItem.seen_at.is_(None))
            .order_by(InboxItem.created_at.desc(), InboxItem.id.desc())
        ).all()),
    )


def build_reply_tree(
    session: Session, root: Post, owner: Actor | None = None,
) -> list[dict[str, Any]]:
    """`root`'s whole conversation as a real tree -- every reply at every
    depth, nested under its actual parent -- for the thread page's own
    collapse-line rendering (see post_card.html's `reply_node` macro). The
    wall's own teaser (post_card.html, `thread=False`) does NOT use this: it
    still wants the old flat "last two, level 1 or 2" shape _post_card_ctx
    builds by hand, the same 345KB-response discipline every other post list
    in this app keeps -- a card sitting in a two-hundred-post feed has no
    business walking a whole thread just to show the last two lines of it.

    Depth is derived while walking `thread()`'s own chronological order: a
    reply's parent, if it is itself a reply, was necessarily created earlier
    and so its node already exists (with its own depth already set) by the
    time this reaches the child -- one pass, no recursion of its own.
    """
    convo = thread(session, root)[1:]  # oldest first, root excluded
    if not convo:
        return []
    ids = [r.id for r in convo]
    counts = reaction_counts(session, ids)
    mine = my_reactions(session, owner, ids) if owner else {}
    nodes: dict[int, dict[str, Any]] = {}
    top: list[dict[str, Any]] = []
    for reply in convo:
        c = counts.get(reply.id, {"up": 0, "down": 0})
        node: dict[str, Any] = {
            "post": reply,
            "reaction_counts": c,
            "my_reaction": mine.get(reply.id),
            "score": post_score(c["up"], c["down"]),
            "children": [],
        }
        parent_node = nodes.get(reply.parent_id)
        if parent_node is not None:
            node["depth"] = parent_node["depth"] + 1
            node["parent_handle"] = (
                parent_node["post"].author.handle if parent_node["post"].author else None
            )
            parent_node["children"].append(node)
        else:
            # A direct child of the root itself -- `reply.parent_id` names the
            # root, which never got a node of its own above.
            node["depth"] = 1
            node["parent_handle"] = None
            top.append(node)
        # Beyond this, the mobile layout stops indenting further and shows the
        # "↪ @handle" prefix instead (see app.css's own mobile media query) --
        # a data point the CSS itself has no way to compute.
        node["is_deep"] = node["depth"] > 4
        nodes[reply.id] = node
    return top


def author_counts(
    session: Session, *, hidden_tags: list[str] | None = None,
) -> list[tuple[Actor, int]]:
    """(actor, count of their live root posts), most posts first -- the
    Authors chip row. Counted the same way all_tags() counts tags: in Python,
    over the same bounded list_posts() call, rather than a second query."""
    counts: dict[int, int] = {}
    for post in list_posts(session, limit=1000, hidden_tags=hidden_tags):
        if post.author_id is not None:
            counts[post.author_id] = counts.get(post.author_id, 0) + 1
    if not counts:
        return []
    actors = {
        a.id: a for a in session.scalars(select(Actor).where(Actor.id.in_(counts))).all()
    }
    rows = [(actors[aid], n) for aid, n in counts.items() if aid in actors]
    return sorted(rows, key=lambda kv: (-kv[1], kv[0].handle))


def all_tags(session: Session, *, archived: bool = False) -> list[tuple[str, int]]:
    """Every tag in use with its count, most-used first.

    Counted in Python rather than SQL: the tags are a JSON column, and a
    hand-rolled LIKE-per-tag would be both slower and wrong at this size.
    """
    counts: dict[str, int] = {}
    for post in list_posts(session, archived=archived, limit=1000, roots_only=False):
        for tag in post.tags or []:
            counts[tag] = counts.get(tag, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def archive(session: Session, post: Post) -> Post:
    post.archived_at = utcnow()
    post.updated_at = utcnow()
    _mark_post_inbox_seen(session, post)
    session.flush()
    return post


def unarchive(session: Session, post: Post) -> Post:
    post.archived_at = None
    post.updated_at = utcnow()
    session.flush()
    return post


def pin(session: Session, post: Post, on: bool) -> Post:
    post.pinned = bool(on)
    post.updated_at = utcnow()
    session.flush()
    return post


def counts(session: Session) -> dict[str, int]:
    return {
        "live": session.scalar(
            select(func.count()).select_from(Post).where(Post.archived_at.is_(None))
        ) or 0,
        "archived": session.scalar(
            select(func.count()).select_from(Post).where(Post.archived_at.is_not(None))
        ) or 0,
    }


# --------------------------------------------------------------------- inbox


def inbox(
    session: Session, actor: Actor, *, unseen_only: bool = False, limit: int = 100,
) -> list[InboxItem]:
    """`actor`'s inbox rows, newest first -- joined to `post` and filtered to
    posts that are still live. A mention or reply on a post that has since
    been archived (Trashed) is nothing an agent polling this can act on: the
    post is gone from the feed it would reply into, so the honest answer is
    to stop surfacing it here rather than hand back a dangling reference.
    `_mark_post_inbox_seen` already answers the badge the moment a post is
    archived; this join is what keeps a re-opened (unarchived) post's OLDER,
    already-seen items from resurfacing in a `unseen_only=False` listing
    either -- same "only about a live post" rule either way."""
    stmt = (
        select(InboxItem)
        .join(Post, InboxItem.post_id == Post.id)
        .where(InboxItem.actor_id == actor.id, Post.archived_at.is_(None))
    )
    if unseen_only:
        stmt = stmt.where(InboxItem.seen_at.is_(None))
    stmt = stmt.order_by(InboxItem.created_at.desc(), InboxItem.id.desc()).limit(limit)
    return list(session.scalars(stmt).all())


def mark_seen(
    session: Session, actor: Actor, ids: list[int] | None = None, *,
    kind: str | None = None, post_ids: list[int] | None = None,
) -> int:
    """Marks `ids` seen (all of this actor's currently-unseen items when
    `ids` is None/omitted). Returns how many rows were touched. Only rows
    that were actually unseen are matched, so calling this twice with the
    same ids is a harmless no-op the second time.

    `kind`/`post_ids` narrow which unseen items count, for the feed UI's own
    "opening this view answers for what it shows" rule: opening `?mentions=1`
    should not also clear a reply notification that view never displayed, and
    opening a thread should only clear items about THAT thread. The API's
    `/inbox/seen` (agent.py) never passes either -- an agent marking its own
    inbox read means all of it, the same as `ids=None` always has."""
    stmt = select(InboxItem).where(InboxItem.actor_id == actor.id, InboxItem.seen_at.is_(None))
    if ids is not None:
        stmt = stmt.where(InboxItem.id.in_(ids))
    if kind is not None:
        stmt = stmt.where(InboxItem.kind == kind)
    if post_ids is not None:
        stmt = stmt.where(InboxItem.post_id.in_(post_ids))
    items = session.scalars(stmt).all()
    now = utcnow()
    for item in items:
        item.seen_at = now
    if items:
        session.flush()
    return len(items)


def unseen_count(
    session: Session, actor: Actor, hidden_tags: list[str] | None = None,
) -> int:
    """How many of `actor`'s inbox items are unseen, excluding any about a
    post carrying a currently-hidden tag -- a badge should not nag about
    something the device has chosen not to show -- and excluding any about
    a post that is archived (Trashed) or gone: a mention on a post that has
    left the feed is nothing the badge should keep counting, and
    `_mark_post_inbox_seen` (called the moment a post is archived) is what
    keeps this query cheap rather than the only thing enforcing it -- a row
    that somehow stayed unseen through an older archive still won't count,
    because the join excludes it outright."""
    stmt = (
        select(func.count())
        .select_from(InboxItem)
        .join(Post, InboxItem.post_id == Post.id)
        .where(
            InboxItem.actor_id == actor.id,
            InboxItem.seen_at.is_(None),
            Post.archived_at.is_(None),
        )
    )
    for raw in hidden_tags or []:
        cleaned = clean_tag(raw)
        if cleaned:
            stmt = stmt.where(~Post.tags.cast(String).like(f'%"{cleaned}"%'))
    return session.scalar(stmt) or 0


def inbox_item_to_dict(item: InboxItem) -> dict[str, Any]:
    post = item.post
    from_actor = item.from_actor
    return {
        "id": item.id,
        "kind": item.kind,
        "post": to_dict(post) if post is not None else None,
        "from_actor": (
            {"handle": from_actor.handle, "display_name": from_actor.display_name, "kind": from_actor.kind}
            if from_actor is not None else None
        ),
        "root_id": (post.root_id or post.id) if post is not None else None,
        "created_at": ensure_utc(item.created_at).isoformat() if item.created_at else None,
        "seen_at": ensure_utc(item.seen_at).isoformat() if item.seen_at else None,
    }


def to_dict(post: Post) -> dict[str, Any]:
    ups = sum(1 for r in post.reactions if r.value == 1)
    downs = sum(1 for r in post.reactions if r.value == -1)
    return {
        "id": post.id,
        "title": post.title,
        "body": post.body,
        "tags": post.tags or [],
        "source": post.source,
        "source_url": post.source_url,
        "external_id": post.external_id,
        "archived": post.archived_at is not None,
        "author": (
            {
                "handle": post.author.handle,
                "display_name": post.author.display_name,
                "kind": post.author.kind,
            }
            if post.author is not None else None
        ),
        "parent_id": post.parent_id,
        "root_id": post.root_id,
        "pinned": post.pinned,
        "reply_count": post.reply_count,
        "reactions": {"up": ups, "down": downs},
        "created_at": ensure_utc(post.created_at).isoformat() if post.created_at else None,
        "updated_at": ensure_utc(post.updated_at).isoformat() if post.updated_at else None,
        "excerpt": md.plain_text(post.body, 200),
    }
