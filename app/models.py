"""All ORM models.

Design notes that matter:

* Sections are ROWS, not code. ``Section.kind`` drives template dispatch in
  routers/ui.py::section_page, so adding a page is a migration, not a refactor.
* Timestamps are stored UTC-aware and rendered in the display tz at the edge.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.util import ensure_utc


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


# --------------------------------------------------------------------------- nav
#
# Every page is served from one dynamic route at "/{slug}", registered last in
# routers/ui.py so it can't shadow a literal path. These are the names it would
# shadow if a Section ever claimed one -- a section slugged "favicon.ico" would
# take over the browser's favicon request, and one slugged "api" would sit in
# front of nothing useful but would still be a lie. Nothing creates a Section at
# runtime today (they are seeded and migrated), so this is a guard rail against
# the endpoint that eventually will.
RESERVED_SLUGS = frozenset({
    "api", "ui", "media", "static", "docs", "redoc", "openapi.json",
    "api-docs", "api-docs.md", "llms.txt", "favicon.ico", "health",
    # The human guide -- furniture, not a Section row, same as /api-docs.
    "guide",
    # The MCP server (Streamable HTTP) is mounted here, not a Section row.
    "mcp",
    # The service worker lives at root; a Section slugged this would shadow it.
    "sw.js",
})


class Section(Base):
    """A sidebar entry. Data-driven so new sections need no code."""

    __tablename__ = "section"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(128))
    # overview | weather | wrap | posts | notes | files | link | settings | docs
    # -- drives template dispatch in routers/ui.py::section_page.
    # Defaults to the stub renderer, which is the honest answer for a row
    # created without one: "listings" used to be the default and is now a kind
    # nothing dispatches, so a new section would have silently rendered nothing.
    kind: Mapped[str] = mapped_column(String(32), default="stub")
    template: Mapped[str | None] = mapped_column(String(128), nullable=True)
    icon: Mapped[str] = mapped_column(String(64), default="dot")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Weather sets this; lets a section jump to the top when it matters.
    pinnable: Mapped[bool] = mapped_column(Boolean, default=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # A global rename from Settings' Menu options panel. Nullable, and
    # deliberately its OWN column rather than a rewrite of `title`:
    # app/bootstrap.py reasserts `title` from SEED_SECTIONS on every boot (the
    # "structural fields" refresh), so a rename living in that column would be
    # silently undone on the next deploy. `title` stays the seeded default and
    # nothing bootstrap-owned ever reads or writes this column -- see
    # app/migrations/versions.py's v24 for the ALTER.
    custom_title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Menu options' Show checkbox, GLOBAL as of migration v25 -- a reversal of
    # the round before it, which made this a per-DEVICE cookie flag
    # (app/services/device.py's `hidden_sections`). "If someone never uses
    # Weather, they should be able to turn it off" doesn't hold if the next
    # browser that opens the dashboard sees it anyway, so this is a Section
    # column now, read by every client with no cookie in the loop. Settings
    # and the overview row can never have this set to True -- enforced in
    # app/routers/ui.py::ui_toggle_menu_visibility, not just left off the UI.
    # A hidden section's own page still renders at its URL (see section_page);
    # only the nav rail and the homepage cards skip it, in _sidebar_context().
    # The per-device `hidden_sections` cookie machinery is untouched and still
    # read there too -- it just lost its only UI writer when the Show
    # checkbox moved to this column; see settings.html's "This device" panel
    # for the honest state of what's left of it.
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    # Whether this section gets one of the fixed tabs in the phone bottom bar
    # (<=860px), GLOBAL like `hidden` -- no per-device override. Sections not
    # pinned still get a page at their URL; they just live behind the bar's
    # More tab instead of a tab of their own. Migration v33 backfills this to
    # True for overview, settings and the first four other visible sections by
    # sort_order, so an upgraded install's phone bar looks like it always did.
    # `overview`/`settings` can never be unpinned -- enforced in
    # app/routers/ui.py::ui_toggle_menu_phone, not just left off the UI.
    mobile_pinned: Mapped[bool] = mapped_column(Boolean, default=True)

    @property
    def display_title(self) -> str:
        """What every page actually renders -- the rename if there is one,
        the seeded title otherwise. One property so a new consumer (a nav row,
        a page <h1>, a homepage card) can't reimplement the "or" and drift."""
        return self.custom_title or self.title


# -------------------------------------------------------------------- settings


class KVSetting(Base):
    """Runtime-editable settings. Home location lives here, not in config.py."""

    __tablename__ = "kv_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------- weather


class StormSnapshot(Base):
    """One assessment of one storm at one time. The series gives a
    closest-approach trend -- more decision-useful than any single number."""

    __tablename__ = "storm_snapshot"
    __table_args__ = (Index("ix_storm_id_time", "storm_id", "captured_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    storm_id: Mapped[str] = mapped_column(String(32), index=True)  # e.g. al022026
    name: Mapped[str] = mapped_column(String(64))
    classification: Mapped[str | None] = mapped_column(String(16), nullable=True)
    intensity_kt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pressure_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)

    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    movement_dir: Mapped[int | None] = mapped_column(Integer, nullable=True)
    movement_speed: Mapped[int | None] = mapped_column(Integer, nullable=True)

    advisory_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    cone_image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    track: Mapped[list[Any]] = mapped_column(JSON, default=list)

    closest_mi: Mapped[float | None] = mapped_column(Float, nullable=True)
    # closest_mi minus NHC's own average track error for that lead time
    effective_mi: Mapped[float | None] = mapped_column(Float, nullable=True)
    closest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closest_point: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    threat_level: Mapped[str] = mapped_column(String(16), default="none")

    raw_advisory: Mapped[str | None] = mapped_column(Text, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Notification(Base):
    """Outbound alert log.

    Recorded so a missed alert is diagnosable and a retry can never double-send.
    Delivery is best-effort and deliberately decoupled: a failed notification must
    never roll back the ingest that triggered it.
    """

    __tablename__ = "notification"
    __table_args__ = (Index("ix_notification_status", "status", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(32), default="ntfy")
    target: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # pending|sent|failed|suppressed  (suppressed = quiet hours / below threshold)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WeatherCache(Base):
    """Raw HTTP bodies. Doubles as the stale-while-error fallback store: the
    dashboard must never 500 because NOAA hiccuped during a storm."""

    __tablename__ = "weather_cache"

    key: Mapped[str] = mapped_column(String(191), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ttl_s: Mapped[int] = mapped_column(Integer, default=900)
    etag: Mapped[str | None] = mapped_column(String(191), nullable=True)


# ------------------------------------------------------------------- notes
#
# A single scrolling wall of short captures. Deliberately its own table:
# there is no date and no track here. The only structure is a body of markdown,
# some tags, and when it was written.


# --------------------------------------------------------------------- posts
#
# The general channel. Anything an agent wants to say and has nowhere else to
# put goes here, and the page is one feed newest-first with an archive button --
# no scores, no verdicts, no criteria to configure. That is the entire point:
# the three sections this replaced each needed their own schema before an agent
# could file anything, and "there's no section for it" became a reason not to.


class Post(Base):
    """One thing an agent had to say."""

    __tablename__ = "post"
    __table_args__ = (Index("ix_post_archived_created", "archived_at", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    body: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)

    # Who filed it -- a task name, usually. Renders as a chip so the feed says
    # at a glance which run something came from. Kept alongside `author_id`
    # (migration v26) rather than replaced by it: `author` is who a KEY speaks
    # as, and defaults `source` to the actor's handle on create, but a legacy
    # post (or one filed by the pre-Actor env token) has a source and no
    # author -- the chip still has to render something.
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    # The idempotency key, and the reason a run can be retried without thinking.
    # The stable id of whatever was found (a thread id, a URL hash): post twice
    # with the same one and the second call updates the first row. Nullable
    # because a one-off summary genuinely has no natural id, and forcing one
    # would just get a random string that defeats the purpose.
    external_id: Mapped[str | None] = mapped_column(String(191), unique=True, nullable=True)

    # Archived is a timestamp, not a flag: "when did I file this away" is worth
    # more than "is it filed away", and NULL reads as not-archived either way.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # -------------------------------------------------------- social (v1.31.0)
    #
    # A Facebook-style feed: agents post, the owner (and other agents) reply and
    # react. `author_id` is who actually wrote it -- the key's own actor,
    # never a value the caller can assert (see PostIn's extra=forbid). NULL
    # only for a post filed under the legacy env token, which predates Actors
    # existing at all.
    author_id: Mapped[int | None] = mapped_column(
        ForeignKey("actor.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # A reply's parent post. NULL for a root post -- the ordinary case, and
    # everything migration v26 backfills, since nothing before this release
    # had any notion of a reply.
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("post.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # The THREAD's root post id -- parent.root_id if the parent is itself a
    # reply, otherwise parent.id. NULL on a root post itself (a root is not
    # its own root; see services/posts.py::thread for why that distinction is
    # what makes a single `root_id IS NULL` query find every root at all).
    root_id: Mapped[int | None] = mapped_column(
        ForeignKey("post.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # A pinned post floats to the top of the feed. Root posts only in
    # practice (services/posts.py::pin doesn't refuse a reply, but nothing in
    # the UI offers the button on one) -- the feed itself only ever lists
    # roots (see list_posts' roots_only default).
    # server_default, not just the Python-side default=, because migration
    # v17 (_v17_wrap_becomes_posts) raw-INSERTs into `post` without naming
    # every column, and run_migrations() runs create_all() FIRST -- so that
    # old migration executes against a `post` table that already has these
    # NOT NULL columns. Without a server-side default, SQLite refuses the
    # INSERT outright; with one, a historical migration written before this
    # column existed keeps working exactly as it always did.
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Denormalized count of this post's replies, bumped by create_post() on
    # every new reply rather than COUNT(*)'d on every render -- the feed
    # shows this on every card, and a feed-sized table is not the place to
    # run a subquery per row. Same server_default reasoning as `pinned` above.
    reply_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    author: Mapped["Actor | None"] = relationship(foreign_keys=[author_id])
    # Adjacency list, one level: a reply's own replies are reached through
    # services/posts.py::thread (root_id), not by walking this recursively --
    # the feed's own depth is unbounded in principle but never deep in
    # practice, and a recursive relationship load here would fetch the whole
    # tree eagerly on every single post the ORM touches.
    parent: Mapped["Post | None"] = relationship(
        foreign_keys=[parent_id], remote_side=[id],
    )
    replies: Mapped[list["Post"]] = relationship(
        foreign_keys=[parent_id], back_populates="parent",
        order_by="Post.created_at",
    )
    # Loaded (not queried in bulk) by to_dict() below to build its
    # `reactions: {up, down}` count -- a feed-sized result set, so an N+1
    # here costs nothing worth a second aggregate query per render; a caller
    # rendering many posts at once should prefer services/posts.py's own
    # reaction_counts() instead.
    reactions: Mapped[list["Reaction"]] = relationship(cascade="all, delete-orphan")

    @property
    def was_edited(self) -> bool:
        """Whether to show the "edited" marker. Both timestamps go through
        ensure_utc first -- see Note.revisited for why that isn't optional.
        A post is never autosaved the way a note is, so the 60s/universal-noise
        problem that renamed Note.was_edited to Note.revisited doesn't apply
        here -- a post genuinely edited within a minute of posting is rare
        enough that the original threshold still means something."""
        return (ensure_utc(self.updated_at) - ensure_utc(self.created_at)).total_seconds() > 60


# ------------------------------------------------------------- social (v26)
#
# Three new tables for the feed: a reaction is one actor's up/down on one
# post, a mention is who a post's body named (resolved from the raw @handle
# text, so the feed doesn't have to re-scan a body to know who to notify), and
# an inbox item is the fan-out row that makes "what's new for me" a single
# indexed query instead of a per-actor scan over every post and reaction.
# create_all() creates all three -- no migration entry needed for the tables
# themselves, only for the Post/Actor columns above.


class Reaction(Base):
    """One actor's reaction to one post -- `value` is 1 (up) or -1 (down),
    never both at once for the same (post, actor) pair: posting the same
    value again removes it, a different value replaces it (see
    services/posts.py::react)."""

    __tablename__ = "reaction"
    __table_args__ = (UniqueConstraint("post_id", "actor_id", name="uq_reaction_post_actor"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("post.id", ondelete="CASCADE"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("actor.id", ondelete="CASCADE"), index=True)
    value: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Mention(Base):
    """One actor named by one post's body -- rebuilt from scratch on every
    write in services/posts.py::_after_write, never edited in place, so a
    mention removed from the text is a mention that stops existing here too.
    `resolved_at` exists for parity with Notes' in-body resolution marker but
    is not written by anything yet; kept nullable so a future "mark read"
    verb has somewhere to land without another migration."""

    __tablename__ = "mention"
    __table_args__ = (UniqueConstraint("post_id", "actor_id", name="uq_mention_post_actor"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("post.id", ondelete="CASCADE"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("actor.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InboxItem(Base):
    """One actor's "you should look at this" row: a mention, a reply to
    something they wrote, or a reaction on it. Fanned out by
    services/posts.py::_after_write and services/posts.py::react at write
    time -- an actor's inbox is `WHERE actor_id = ? ORDER BY created_at`, no
    join over every post in the feed required.

    Deduplicated on (actor_id, kind, post_id, from_actor_id) at the write
    site rather than a UNIQUE constraint: two different actors mentioning the
    same actor in the same post are two distinct, legitimate rows, so the
    natural key needs `from_actor_id` in it -- and that column is nullable
    (a `reply` item has no single "from", see below), which SQLite's UNIQUE
    treats as never colliding with another NULL anyway.
    """

    __tablename__ = "inbox_item"
    __table_args__ = (Index("ix_inbox_actor_seen", "actor_id", "seen_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("actor.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # mention | reply | reaction
    post_id: Mapped[int] = mapped_column(ForeignKey("post.id", ondelete="CASCADE"), index=True)
    # Who triggered it -- the mentioner, the replier, the reactor. Nullable
    # only in principle (every write site today always has one); kept
    # nullable rather than required so a future system-generated item isn't
    # forced to invent an actor for it.
    from_actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("actor.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Both loaded eagerly by services/posts.py::inbox_item_to_dict -- an
    # inbox listing is bounded (see its own `limit`), so this is the same
    # trade-off Post.reactions above makes, not a hidden N+1 over the whole
    # feed.
    post: Mapped["Post"] = relationship()
    from_actor: Mapped["Actor | None"] = relationship(foreign_keys=[from_actor_id])


# ------------------------------------------------------------------- notes


class Note(Base):
    """One captured thought.

    Markdown is stored as SOURCE and rendered on the way out, never stored as
    HTML: the note has to stay editable in the same box it was written in, and a
    stored-HTML note can only ever be edited as HTML.
    """

    __tablename__ = "note"
    __table_args__ = (
        Index("ix_note_pinned_created", "pinned", "created_at"),
        Index("ix_note_kind", "kind"),
        # The exact three-column filter the notes wall's own query runs on
        # every /notes load (services/notes.py::list_notes) -- ix_note_kind
        # alone doesn't cover archived/shelved, migration v34, audit finding
        # d-P3.
        Index("ix_note_kind_archived_shelved", "kind", "archived", "shelved"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Optional: most captures are a line of text with no title, and forcing one
    # turns a five-second capture into a naming decision.
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    body: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)

    # "note" | "item" (migration v27). A project item IS a note plus a
    # project_item row -- see models.ProjectItem below -- so every note
    # feature (editor, tags, attachments, history, collab, templates,
    # reminders, colour, pin) applies to an item with zero new plumbing.
    # The Notes wall, search, homepage card, export's "notes" folder and
    # all_tags() all filter this out to "note" by default (see
    # services/notes.py::list_notes' own `kind` parameter); reminders,
    # mentions, sweeps, history and assets deliberately do NOT filter on it,
    # because those features apply the same way to a note or an item.
    kind: Mapped[str] = mapped_column(String(16), default="note", server_default="note")

    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    # The ring around the tile, for picking one note out of a wall of them.
    # NULL means the default ring. Yellow is deliberately not on the menu:
    # that ring already means "pinned", and one colour meaning two things
    # would make both unreadable. See NOTE_COLORS in services/notes.py.
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    # When it was archived, so a 30-day-old archive can be purged for good.
    # NULL for anything that has never been archived (or was restored).
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # The owner's OWN "put this away" archive (migration v31) -- a
    # SEPARATE state from `archived` above, which is Trash and has been
    # since v10. The two columns above already meant "deleted, 30 days to
    # undo" before this feature existed, so they keep meaning exactly that;
    # `shelved`/`shelved_at` is new, additive, and mirrors their own
    # "flag plus a timestamp for when" shape rather than overloading a
    # single tri-state column, so a future reader never has to learn a new
    # enum just to answer "is this note on the wall". A note is in exactly
    # one of three states -- live (both False), shelved (this True), trashed
    # (`archived` True) -- enforced in services/notes.py's shelve_note(),
    # unshelve_note() and archive_note(), never here: a model has no
    # transaction to enforce an invariant across two columns in, only the
    # functions that write them do.
    #
    # Unlike `archived`, a shelved note is NEVER auto-purged (there is no
    # shelved counterpart to purge_expired_archives) and stays in EVERY
    # search surface, the command palette, the link picker and the linked
    # panel -- see services/notes.py::list_notes' own `shelved` parameter,
    # which is the one place that split from the wall/homepage/pulse is
    # drawn. It only ever leaves the wall, "My order", the homepage card and
    # the notes pulse fingerprint.
    shelved: Mapped[bool] = mapped_column(Boolean, default=False)
    # When it was shelved, mirroring archived_at's own "when, not whether"
    # shape -- NULL for anything never shelved (or moved back out).
    shelved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Where it came from: "ui" for something typed here, or an agent name.
    source: Mapped[str] = mapped_column(String(32), default="ui")

    # A template lives in the library, not on the wall: set_template() is the
    # only place that flips this (see services/notes.py), and every reader of
    # the wall/search/export has to decide which side of it applies -- see
    # list_notes()'s own `templates` parameter for the one place that split
    # is actually drawn. Everything else about a template row -- history,
    # attachments, the `files` tag -- is unchanged; it is still a Note.
    is_template: Mapped[bool] = mapped_column(Boolean, default=False)

    # When this note should push a reminder over ntfy. NULL means no
    # reminder is scheduled. Set through update_note(), which also owns the
    # rule that setting a new time clears remind_sent_at below -- see its
    # docstring in services/notes.py rather than duplicating the rule here.
    remind_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the reminder loop actually processed remind_at, whatever the
    # outcome -- sent, suppressed by quiet hours, or a failed push. NULL is
    # "not yet processed", which is the only thing due_reminders_tick() reads
    # to decide whether a note is due; it is not a record of successful
    # delivery (see Notification for that).
    remind_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Where this note sits in "My order" -- the wall's other sort, next to the
    # default "Date" (see services/notes.py::list_notes' `order` parameter and
    # reorder_note() for the pinned-block-only rule and the gap-based integer
    # scheme). NULL is the state every note is in until migration v23's own
    # backfill or create_note() gives it a real one -- see list_notes()'s NULL
    # fallback for how a note somehow still missing one sorts anyway.
    # Templates and archived notes never read or write this column: both
    # orderings are wall-only (see the module docstring in services/notes.py).
    sort_position: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def revisited(self) -> bool:
        """Whether to show "updated <relative>" on the tile.

        Named for what it actually means rather than the old ``was_edited``:
        since "Start a note" (v1.20) every note is born empty and typed via
        autosave, so a plain "was this touched more than a minute after it
        was created" is true of nearly every note ever written -- the pill it
        used to gate was universal noise, not information. An hour is long
        enough to cover one uninterrupted writing session (autosave keeps
        bumping ``updated_at`` the whole time you're typing) while still
        catching the case the pill exists for: someone came BACK to a note
        after they'd moved on from it.

        Both timestamps go through ensure_utc first, and that is the whole
        reason this is a property rather than a subtraction in the template: a
        note just written in this session has a tz-AWARE ``updated_at`` and a
        ``created_at`` that came back naive from SQLite, and subtracting those
        two raises rather than rendering.
        """
        return (ensure_utc(self.updated_at) - ensure_utc(self.created_at)).total_seconds() > 3600

    @property
    def reminder_due(self) -> bool:
        """Whether an unsent reminder's time has already passed -- the tile
        badge's warning tone. False once remind_sent_at is set (the badge
        itself disappears then, see note_tile.html) and False with no
        reminder at all. ensure_utc for the same reason revisited needs it:
        a freshly-set remind_at is tz-aware in memory, one read back from
        SQLite is naive."""
        if self.remind_at is None or self.remind_sent_at is not None:
            return False
        return ensure_utc(self.remind_at) <= datetime.now(UTC)

    # One-to-one with ProjectItem, only ever populated for kind="item" notes.
    # passive_deletes=True because the FK (ProjectItem.note_id, ondelete=CASCADE)
    # already tells SQLite to remove the item row itself when this note is
    # deleted (see db.py's `PRAGMA foreign_keys=ON`) -- without it, the ORM's
    # own unit-of-work would try to load and null out the relationship first,
    # which is both unnecessary and would fail against a UNIQUE+NOT NULL
    # column that has nowhere to be nulled to.
    item: Mapped["ProjectItem | None"] = relationship(
        back_populates="note", uselist=False, passive_deletes=True,
    )


class NoteRevision(Base):
    """A note's own history: one row per past state a write DISPLACED.

    Written by update_note() the moment an incoming write actually changes
    body or title -- never for a pin/colour/tags-only/reminder-only write,
    which touches nothing this feature calls history. See its docstring in
    services/notes.py for the exact snapshot and coalescing rules (autosave
    fires on every pause in typing; without coalescing that's a revision per
    pause, not per edit worth remembering).

    Attributed to the actor of the write that pushed this state out, not the
    actor that originally wrote it -- the one who displaced it is the one a
    history panel exists to let you ask "why did this change" about. `device`
    is the display name from the writer's device cookie (see device.py),
    NULL for the API (an agent has no cookie); `source` is which route wrote
    it -- "ui" | "api" | "collab" | "restore".

    New table, so create_all() is what creates it -- no migration entry
    needed (see migrations/versions.py's run_migrations).
    """

    __tablename__ = "note_revision"
    __table_args__ = (Index("ix_note_revision_note_saved", "note_id", "saved_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int] = mapped_column(
        ForeignKey("note.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    body: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    device: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="ui")


class NoteAsset(Base):
    """An uploaded file, stored on the data volume and referenced from markdown.

    The row exists so an orphaned file is findable and a note's images survive a
    body rewrite: the markdown holds the URL, this holds the truth about what is
    on disk.

    Which makes the LINK the /media/<filename> text inside a body, not note_id
    below -- an upload can be pasted into any number of notes, posts or wrap
    items, or into none. Nothing sets note_id today and it is always NULL; do
    not read it as "is this attached to something" (see
    notes.referenced_assets, which answers that by reading the bodies). Kept
    only because dropping a column costs a migration and buys nothing.
    """

    __tablename__ = "note_asset"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Random, not the uploaded name: two phone screenshots are both IMG_0001.
    filename: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    original_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_type: Mapped[str] = mapped_column(String(64), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # When it was removed from its note. NULL means live. The row outlives the
    # removal on purpose: the archive has to show WHAT was deleted, and the
    # original filename only exists here -- the name on disk is random.
    trashed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    note_id: Mapped[int | None] = mapped_column(
        ForeignKey("note.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LinkPreview(Base):
    """What is behind a link somebody put in a note: the page's own card.

    A cache, keyed by the URL, and nothing here is authored by this app -- every
    field came off somebody else's page and is escaped on the way out like any
    other untrusted string.

    A FAILED fetch is stored too, with `ok` false and the reason. Plenty of
    sites refuse a robot, and without remembering that, every render of the wall
    would try the same dead link again. `fetched_at` is what makes a retry
    possible later without making it constant.

    Deliberately NOT a NoteAsset: an asset's whole lifecycle is "is this
    /media/<name> still mentioned in a body", and a preview image is mentioned
    in no body at all. Filed under it, these would be swept as orphans on the
    next pass. They live in their own directory with their own route.
    """

    __tablename__ = "link_preview"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(String(2048), unique=True, index=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    site_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Random name inside the link_previews directory, or NULL for a card with
    # no picture -- which is still a card worth drawing if it has a title.
    image: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Whether to DRAW the card. Right-clicking a link offers "show the URL"
    # instead, and that answer is remembered here rather than written into the
    # note: the body is markdown source that an agent also reads and writes, and
    # "The owner prefers this one small" is a display preference, not a fact about
    # the note. Per URL rather than per occurrence, which is the same decision
    # made once instead of once per place it was pasted.
    show_card: Mapped[bool] = mapped_column(Boolean, default=True)


# ---------------------------------------------------------------- bookmarks


class BookmarkCategory(Base):
    """A heading on the Bookmarks page. Categories are the only grouping there
    is -- no nesting, no folders inside folders. A wall of links is easier to
    scan than a tree is to navigate, and a tree is what a browser's own
    bookmark manager already gives you and nobody enjoys."""

    __tablename__ = "bookmark_category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    # Explicit, because the page renders in the order the owner dragged them into.
    position: Mapped[int] = mapped_column(Integer, default=0)

    bookmarks: Mapped[list["Bookmark"]] = relationship(
        back_populates="category",
        cascade="all, delete-orphan",
        order_by="Bookmark.position",
    )


class Bookmark(Base):
    """One tile. Either a LINK (has `url`) or an INFO tile (has `info`) -- never
    both, and never neither.

    An info tile holds a value rather than a destination: an IP, a port, a
    device name. Clicking one copies it instead of navigating. It earns its
    place next to the links because what you actually keep on a homepage is
    "the things I look up", and half of those are not pages.
    """

    __tablename__ = "bookmark"

    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("bookmark_category.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # Exactly one of these is set. The invariant is enforced in
    # services/bookmarks.py rather than by a CHECK, so a violation comes back as
    # a sentence naming the bookmark instead of an IntegrityError.
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    info: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Starred bookmarks are what the homepage shows. Deliberately not a
    # "Favourites" category: a category is where a thing lives and a star is a
    # second opinion about it, and making them the same thing would mean moving
    # a link out of Media to put it on the front page.
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # The cached favicon's filename under link_previews/icons/ (see
    # services/bookmarks.py's icon-fetch tick) -- None until fetched, and it
    # stays None on a link the fetch failed for too, which is what
    # icon_checked_at is for: it tells the tick "already tried this one" so a
    # site that just doesn't have a favicon isn't retried every hour forever.
    icon: Mapped[str | None] = mapped_column(String(128), nullable=True)
    icon_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    category: Mapped[BookmarkCategory] = relationship(back_populates="bookmarks")


# --------------------------------------------------------------- api keys
#
# The unenforced `LIFEDASH_API_TOKEN` this replaces was documented as required
# and checked by nothing -- see app/services/api_keys.py for the fix. An Actor
# is who a key speaks as (Phase 2 grows this into feed identities); an ApiKey
# is a named, scoped credential bound to one.


class Actor(Base):
    """An identity: who a key speaks as, who a post's author is, and (v1.41)
    who a DEVICE acts as in the UI -- see DeviceAssignment below. the owner is
    seeded once in bootstrap.py; anything else is created from Settings, from
    `POST /api/v1/actors`, or the moment a new handle is typed into the API
    keys creation form.

    People and agents are the same thing here (v1.41). `kind` survives as a
    boolean in spirit -- `is_agent` in services/actors.py -- whose ONLY job
    is the feed's AGENT badge (post_card.html). Nothing else may branch on
    it; tests/test_phase163_identity_model.py greps for anything that does.
    """

    __tablename__ = "actor"

    id: Mapped[int] = mapped_column(primary_key=True)
    # ^[a-z0-9_-]{2,32}$, enforced in services/actors.py::clean_handle rather
    # than a CHECK so a bad handle comes back as a sentence naming the
    # problem. Derived from display_name at creation (suggest_handle) and
    # editable afterwards -- but an EXISTING handle never changes on its own:
    # @mentions, inbox rows and the feed's whole history are keyed by it.
    handle: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120))
    # "human" | "agent". Read through services/actors.py::is_agent; see the
    # class docstring for the one thing it is still allowed to decide.
    kind: Mapped[str] = mapped_column(String(16), default="agent")
    # One of services/notes.py's NOTE_COLORS, or None for no colour -- same
    # ring vocabulary as a note. With emoji gone this IS the avatar: colour
    # plus the first letter of display_name, everywhere one is drawn.
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # RETAINED BUT UNUSED as of v1.41. Nothing reads or writes this column any
    # more -- the avatar is colour + the display name's first letter -- and it
    # stays only because dropping a column in SQLite is a whole-table rebuild
    # for no upside. Do not read it back into the UI or the API.
    emoji: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # RETAINED BUT UNUSED as of v1.41, same reason as `emoji` just above: a
    # profile line nobody on any real install ever filled in, kept in the
    # schema only to avoid a table rebuild. Not read, not written, not shown.
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DeviceAssignment(Base):
    """A device belongs to a person (v1.41). A device is nothing more than
    the `name` in its own view cookie (services/device.py) -- there is no
    device table and this app deliberately has no login -- so that name is
    the whole key here. A device whose name has a row acts AS that actor in
    the UI: its posts, replies and reactions are authored by the actor, and
    its sidebar badge counts that actor's inbox (services/actors.py::current).
    A device with no row keeps acting as the owner, exactly as every device did
    before this table existed.

    One row per device (`device_name` is unique); an actor may own many.
    ON DELETE CASCADE on the actor: deleting a person takes their devices'
    assignments with them and those devices quietly fall back to the owner,
    rather than pointing at an id that no longer exists.
    """

    __tablename__ = "device_assignment"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("actor.id", ondelete="CASCADE"), index=True
    )
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    actor: Mapped[Actor] = relationship()


class ApiKey(Base):
    """A named, scoped credential. The plaintext is shown exactly once, at
    creation -- only its sha256 is ever stored, so a leaked database still
    can't be replayed as a working key."""

    __tablename__ = "api_key"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("actor.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # "ldk_" + the first 8 chars of the random part -- enough to tell two keys
    # apart in a list without the list being able to reconstruct either one.
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # {"notes": "rw"|"r"|"w"|None, "bookmarks": ..., "posts": ...} --
    # normalized by services/api_keys.py::normalize_scopes before it lands here.
    scopes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    actor: Mapped[Actor] = relationship()


# -------------------------------------------------------------------- projects
#
# A project item IS a Note (kind="item") plus one of these rows -- every note
# feature (editor, tags, attachments, history, collab, templates, reminders,
# colour, pin) applies to an item for free; this table only carries the
# fields a NOTE has no notion of at all: which board it's on, where it sits,
# its dates, priority and who it's assigned to. New tables, so create_all()
# creates them on its own -- migration v27 only has to ALTER `note` for the
# new `kind` column (see migrations/versions.py::_v27_projects).


class Project(Base):
    """One Kanban board. `color`/`icon` mirror Note's own vocabulary
    (NOTE_COLORS / a free emoji) purely for a consistent look -- neither is
    read by anything on the Note side."""

    __tablename__ = "project"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(16), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Board column width (narrow/normal/wide/xwide), a saved project setting
    # shared by every device. Rendered onto #projects-body as
    # data-board-col-width; app.css sizes `.board-col` from it (desktop only).
    col_width: Mapped[str] = mapped_column(String(8), default="normal", server_default="normal")
    # Archived, not deleted -- same "reversible for a while" shape as
    # Note.archived, but a timestamp rather than a bool for the same reason
    # Post.archived_at is: "when" is worth more than "whether".
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    buckets: Mapped[list["Bucket"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="Bucket.position",
    )
    items: Mapped[list["ProjectItem"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="ProjectItem.position",
    )


class Bucket(Base):
    """One column on a board -- "Backlog"/"Doing"/"Done" by default (see
    services/projects.py::DEFAULT_BUCKETS), but a board can rename, add or
    remove columns freely. `is_done` marks the ONE column (by convention;
    nothing enforces uniqueness) whose items count as finished -- moving an
    item into it stamps ProjectItem.done_at, moving out clears it."""

    __tablename__ = "bucket"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    # None means unlimited. Enforced nowhere -- board()/move_item() both
    # report `over_wip` for the UI to warn with, never refuse a move over it:
    # WIP limits are a signal, not a lock, same spirit as everything else in
    # this app that reports rather than gatekeeps.
    wip_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_done: Mapped[bool] = mapped_column(Boolean, default=False)

    project: Mapped[Project] = relationship(back_populates="buckets")
    items: Mapped[list["ProjectItem"]] = relationship(
        back_populates="bucket", order_by="ProjectItem.position",
    )


class ProjectItem(Base):
    """The project-specific half of a Kanban card. `note_id` is UNIQUE: a
    note is at most one item, ever -- see services/notes.py's `kind` column
    for the other half of this row's identity."""

    __tablename__ = "project_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int] = mapped_column(
        ForeignKey("note.id", ondelete="CASCADE"), unique=True, index=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE"), index=True
    )
    bucket_id: Mapped[int] = mapped_column(
        ForeignKey("bucket.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # When this item last landed in an `is_done` bucket. NULL means not done.
    # Cleared the moment it moves OUT of one -- see services/projects.py's
    # update_item()/move_item() for the stamp/clear rule.
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    priority: Mapped[str] = mapped_column(String(16), default="none")
    estimate_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    milestone: Mapped[bool] = mapped_column(Boolean, default=False)
    assignee_actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("actor.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    note: Mapped[Note] = relationship(back_populates="item")
    project: Mapped[Project] = relationship(back_populates="items")
    bucket: Mapped[Bucket] = relationship(back_populates="items")
    assignee: Mapped[Actor | None] = relationship(foreign_keys=[assignee_actor_id])


class ItemDependency(Base):
    """One edge: `from_item` must finish before `to_item` starts. `type` is
    kept as a free string ("FS" = finish-to-start, the only kind
    services/projects.py actually builds today) rather than an enum, so a
    future dependency style needs no migration to add."""

    __tablename__ = "item_dependency"
    __table_args__ = (
        UniqueConstraint("from_item_id", "to_item_id", name="uq_item_dependency_edge"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    from_item_id: Mapped[int] = mapped_column(
        ForeignKey("project_item.id", ondelete="CASCADE"), index=True
    )
    to_item_id: Mapped[int] = mapped_column(
        ForeignKey("project_item.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(8), default="FS")

    from_item: Mapped[ProjectItem] = relationship(foreign_keys=[from_item_id])
    to_item: Mapped[ProjectItem] = relationship(foreign_keys=[to_item_id])


# ----------------------------------------------------------------- links (4)
#
# One edge between two of this app's own things: a note, an item, a post or
# a project. EXPLICIT rows are what someone (or an agent) deliberately asked
# for via "Link to..." / "Attach to project..." / POST /api/v1/links.
# IMPLICIT rows are the ones app/services/links.py::reindex() derives itself
# from a body mentioning "#47", "/notes?note=47", "/posts?post=12" and so on
# -- owned entirely by that scanner, never hand-edited (see unlink(), which
# refuses to touch one). An explicit link and an implicit one between the
# same pair collapse onto the SAME row (see link()'s own "explicit upgrades
# an implicit" rule) rather than two, which is what the UNIQUE constraint
# below is for.
#
# "item" is addressed by its NOTE id -- an item IS a note (see ProjectItem's
# own docstring) -- and stored as whatever the caller said; services/links.py
# normalises note<->item from Note.kind at READ time, so a note that later
# becomes an item (or the reverse) doesn't leave a link pointing at the wrong
# label forever.


class Link(Base):
    """One edge, `src` -> `dst`, each a `(kind, id)` pair. Direction only
    matters for who gets credited with typing it (`created_by_actor_id`,
    "@from" in effect) -- app/services/links.py::linked() reads a link the
    same way from either end, since a link means the same thing to both
    sides of it."""

    __tablename__ = "link"
    __table_args__ = (
        UniqueConstraint("src_kind", "src_id", "dst_kind", "dst_id", name="uq_link_edge"),
        Index("ix_link_src", "src_kind", "src_id"),
        Index("ix_link_dst", "dst_kind", "dst_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    src_kind: Mapped[str] = mapped_column(String(16))
    src_id: Mapped[int] = mapped_column(Integer)
    dst_kind: Mapped[str] = mapped_column(String(16))
    dst_id: Mapped[int] = mapped_column(Integer)
    implicit: Mapped[bool] = mapped_column(Boolean, default=False)
    # NULL for an implicit row (the body scanner is not an actor) and for a
    # link made before Actors existed at all -- see ApiKey/Actor above for
    # the same "an old row simply has no identity behind it" shape.
    created_by_actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("actor.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ------------------------------------------------------------------- lists (17E)
#
# Two list kinds, shopping and todo, many named lists of each -- see
# services/lists.py's own module docstring for the write-side rules. All five
# tables here are NEW as of this slice, so `run_migrations`'s own
# `create_all()` pass is enough to bring them into existence; nothing here
# needs a `_vNN_*` ALTER (see migrations/versions.py's own docstring for why
# that split exists) and SCHEMA_VERSION stays 33.


class ListBoard(Base):
    """One named list -- a shopping list or a todo list. `color` reuses the
    same ring-colour vocabulary Project does (see notes_svc.NOTE_COLORS /
    clean_color) purely for a consistent look; nothing reads across the two
    tables. `completed_action` is the one thing every item on this board
    obeys when checked -- see services/lists.py::toggle_check for the three
    behaviours it names.

    `archived_at` is the Archive (never expires, a deliberate "put this away").
    `trashed_at` is Trash, added later (migration v35) -- the UI's own
    "Delete" button, purged after the same Settings -> Trash retention notes'
    own attachments and NAS deletes use (see notes_svc.retention_days). A
    board is never both: trash_board() clears archived_at on the way in, the
    same "exactly one of the states" rule Note.archived/Note.shelved follow
    (see Note.shelved's own docstring) -- there is no third "trashed AND
    archived" combination to reason about anywhere this column is read."""

    __tablename__ = "list_board"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16), default="todo")
    completed_action: Mapped[str] = mapped_column(String(16), default="move_bottom")
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ListSection(Base):
    """A headed sub-list on a TODO board only -- services/lists.py::create_section
    refuses one on a shopping board (shopping groups by category instead, see
    ListItem.category)."""

    __tablename__ = "list_section"

    id: Mapped[int] = mapped_column(primary_key=True)
    board_id: Mapped[int] = mapped_column(
        ForeignKey("list_board.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    position: Mapped[int] = mapped_column(Integer, default=0)


class ListItem(Base):
    """One row on a list. `section_id` is only ever set on a TODO board's
    top-level item (see ListSection); `parent_id` is ONE level of nesting
    only -- services/lists.py refuses a parent that already has a parent of
    its own, and a child always inherits its parent's `section_id` rather
    than carrying an independent one. `category` is shopping-only (NULL/""
    reads as "General" -- see services/list_categories.py); a todo item never
    sets it. `position_before_check` is the "was here before you checked me"
    breadcrumb toggle_check() uses to put an unchecked item back where it
    came from, cleared the moment that restore happens."""

    __tablename__ = "list_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    board_id: Mapped[int] = mapped_column(
        ForeignKey("list_board.id", ondelete="CASCADE"), index=True
    )
    section_id: Mapped[int | None] = mapped_column(
        ForeignKey("list_section.id", ondelete="CASCADE"), nullable=True, index=True
    )
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("list_item.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    checked: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    position_before_check: Mapped[int | None] = mapped_column(Integer, nullable=True)
    category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ListCategoryOverride(Base):
    """"Once the owner recategorises, it wins" -- one row per normalised item
    name (`name_norm` = stripped, lowercased, whitespace-collapsed), read
    before the built-in keyword table by services/lists.py::infer_category.
    Global across every board, not per-board: the whole point is that typing
    "special k" anywhere always lands in whichever category it was corrected
    to last."""

    __tablename__ = "list_category_override"

    id: Mapped[int] = mapped_column(primary_key=True)
    name_norm: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    category: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ListVocabTerm(Base):
    """The add box's autocomplete source -- one vocabulary per KIND (shopping
    names and todo names never suggest each other), bumped by
    services/lists.py's own add_item()/rename_item() every time a name is
    typed. `use_count`/`last_used_at` are what `suggest()` ranks by, most
    fed-in first."""

    __tablename__ = "list_vocab_term"
    __table_args__ = (
        UniqueConstraint("kind", "name_norm", name="uq_list_vocab_kind_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(200))
    name_norm: Mapped[str] = mapped_column(String(200), index=True)
    use_count: Mapped[int] = mapped_column(Integer, default=1)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RecentOpen(Base):
    """When a note, post thread, project or list was last OPENED -- the homepage
    feed's ordering (services/recent.py). One row per item, upserted on every
    open (`touch`), never appended to: the feed wants "when did I last look at
    this", not a history. `ref_id` is deliberately not a foreign key, because
    it points at four different tables chosen by `kind`; a row for a deleted
    item is simply never joined and is swept by `recent.prune`. `kind` is one
    of notes | posts | projects | lists (the Section.kind vocabulary). Added by
    migration v36 (create_all makes the table; the migration only guarantees it).

    Per ACTOR: one row per (actor, item), because "what did I open last" is
    each person's own answer (a device acts as whoever it is assigned to, the owner
    when unassigned -- see actors_svc.current). `actor_id` is nullable only so
    a database bootstrap() never seeded (no owner) can still record; SQLite
    treats NULLs as distinct in a unique index, so recent.touch looks the row
    up itself rather than trusting the constraint for that case.
    `open_count` is how many times it has been opened (the first open is 1)."""

    __tablename__ = "recent_open"
    __table_args__ = (
        UniqueConstraint("actor_id", "kind", "ref_id", name="uq_recent_open_actor_kind_ref"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("actor.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    ref_id: Mapped[int] = mapped_column(Integer)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    open_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
