"""Pydantic contracts for the machine-facing API.

These double as the source for the generated API docs, so field descriptions are
written for an AI agent reading them cold.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class UTCModel(BaseModel):
    """Base for every *Out schema carrying a `datetime` field.

    Every timestamp column round-trips through SQLite naive-but-always-UTC
    (see models.py's own docstring) -- read straight off an ORM object with
    `from_attributes`, that naive value would serialize with no `+00:00`
    offset at all, which is exactly the "several return naive strings" bug
    this slice's brief calls out. Restoring the UTC label here, once, covers
    every *Out model that inherits this rather than requiring each one to
    remember to call ensure_utc() on the way in.
    """

    @field_validator("*", mode="before")
    @classmethod
    def _label_naive_datetimes_utc(cls, value: Any) -> Any:
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class NotifyOut(BaseModel):
    enabled: bool
    channel: str
    target: str


class NotifyUpdate(BaseModel):
    """Where deal alerts get delivered. Lives on the API because the dashboard
    is a display surface, not a control panel -- ask an AI agent to change it."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    target: str | None = Field(
        default=None,
        description="Full ntfy topic URL, e.g. http://ntfy.example.lan:8090/lifedash",
    )


# ------------------------------------------------------------------- settings


class LocationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float | None = None
    lon: float | None = None
    label: str | None = None
    zip: str | None = None
    default_radius_mi: int | None = None


class LocationOut(BaseModel):
    lat: float
    lon: float
    label: str
    zip: str
    default_radius_mi: int


# ---------------------------------------------------------------------- notes


class NoteIn(BaseModel):
    """A capture. Only the body is required -- a title is a decision, and making
    one mandatory is what turns a five-second capture into a thing you put off."""

    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, description="Markdown. #tags in the text are extracted.")
    title: str | None = None
    tags: list[str] = Field(
        default_factory=list,
        description="Extra tags on top of any #tags found in the body.",
    )
    pinned: bool = False
    color: str | None = Field(
        default=None,
        description="Ring colour: red, blue, green, purple or gray. Yellow means pinned.",
    )
    source: str = Field(default="agent", description="Who wrote it: 'ui', or an agent name.")


class NoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str | None = None
    title: str | None = None
    tags: list[str] | None = None
    pinned: bool | None = None
    color: str | None = None
    archived: bool | None = None
    # The owner's own "put this away" archive -- a SEPARATE state from
    # `archived` above, which is Trash. See Note.shelved's own docstring in
    # models.py. Setting this on a project item is a no-op: shelving only
    # ever applies to a plain note.
    shelved: bool | None = None
    base_updated_at: datetime | None = Field(
        default=None,
        description=(
            "Optional optimistic-concurrency guard. Send the `updated_at` you "
            "last read; if the note has changed since, nothing is written and "
            "the response is a 409 with `code: \"conflict\"` and the note's "
            "current `updated_at` -- re-fetch, merge, retry. Omit it and the "
            "edit applies unconditionally, as before."
        ),
    )


class NoteAppendIn(BaseModel):
    """A surgical write: markdown appended to a note without sending the
    whole body back. See POST /api/v1/notes/{id}/append."""

    model_config = ConfigDict(extra="forbid")

    markdown: str = Field(min_length=1, description="Markdown to append.")
    under: str | None = Field(
        default=None,
        description=(
            "A heading's text (any level, case-insensitive). Appends to the "
            "END of that heading's own section instead of the end of the "
            "note. Omit to append to the end of the note."
        ),
    )


class TaskCheckIn(BaseModel):
    """POST /api/v1/notes/{id}/tasks/{index} -- tick or untick one `- [ ]`
    line by its position in the body, counting from zero."""

    model_config = ConfigDict(extra="forbid")

    done: bool


class MentionOut(UTCModel):
    id: int
    title: str | None
    updated_at: datetime
    mention_count: int
    open_count: int


class NoteOut(UTCModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str | None
    body: str
    tags: list[Any]
    pinned: bool
    color: str | None
    archived: bool
    shelved: bool
    source: str
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------- posts


class PostIn(BaseModel):
    """Anything an agent wants to say. Only the body is required.

    `external_id` is the idempotency key: post twice with the same one and the
    second call updates the first post instead of adding a duplicate. Use the
    stable id of whatever you found. Omit it for a genuine one-off.
    """

    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, description="Markdown. #tags in the text are extracted.")
    title: str | None = None
    tags: list[str] = Field(
        default_factory=list,
        description="Extra tags on top of any #tags found in the body.",
    )
    source: str | None = Field(
        default=None, description="Who filed it, e.g. 'research-run'. Renders as a chip."
    )
    source_url: str | None = Field(
        default=None, description="Where it came from. http(s) only; anything else is dropped."
    )
    external_id: str | None = Field(
        default=None,
        description="Stable id of the thing found. Re-posting the same one updates in place.",
    )
    parent_id: int | None = Field(
        default=None,
        description="Reply to this post instead of starting a new thread.",
    )

    # There is deliberately no `author` field here. The author is always the
    # KEY's own actor (see routers/agent.py::create_post_api) -- a field that
    # let a caller assert one would let any key post as any actor, which is
    # exactly the impersonation the whole point of scoped keys exists to
    # rule out. extra="forbid" above turns a caller that tries anyway into a
    # clean 422 naming the field, not a silently-ignored one.


class PostUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str | None = None
    title: str | None = None
    tags: list[str] | None = None
    archived: bool | None = None


class ActorRef(BaseModel):
    """Who wrote or reacted to something -- the small, public-facing shape of
    an Actor embedded in a post or an inbox item. Never the full row: an
    Actor has no secret to hide, but a post's `author` is a reference to one,
    not a place to grow a second copy of its fields."""

    handle: str
    display_name: str
    kind: str


class ReactionCounts(BaseModel):
    up: int
    down: int


class PostOut(UTCModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str | None
    body: str
    tags: list[Any]
    source: str | None
    source_url: str | None
    external_id: str | None
    archived: bool
    author: ActorRef | None = None
    parent_id: int | None = None
    root_id: int | None = None
    pinned: bool = False
    reply_count: int = 0
    reactions: ReactionCounts = Field(default_factory=lambda: ReactionCounts(up=0, down=0))
    created_at: datetime
    updated_at: datetime


class ReactionIn(BaseModel):
    """POST /api/v1/posts/{id}/reactions. The actor is always the key's own
    -- there is no field here to react as someone else."""

    model_config = ConfigDict(extra="forbid")

    value: Literal[1, -1] = Field(description="1 for up, -1 for down.")


class PinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pinned: bool


# --------------------------------------------------------------------- actors


class ActorIn(BaseModel):
    """Registers (or, idempotently, re-describes) an identity. Handle is
    the only field that can't change once picked -- see PATCH-less design
    below, this is upsert-by-handle rather than a separate PATCH endpoint,
    the same "adopt by name" convention bookmarks_svc.create() uses for a
    category typed slightly differently from an existing one.

    `extra="ignore"`, not "forbid" (v1.41): `bio` and `emoji` were dropped
    from the model, and an older agent script that still sends them must
    keep working rather than 422 on a field this app simply no longer
    reads. `is_agent` is the boolean spelling of `kind`; either is accepted,
    `is_agent` wins when both are sent."""

    model_config = ConfigDict(extra="ignore")

    handle: str = Field(min_length=2, max_length=32, description="^[a-z0-9_-]{2,32}$")
    display_name: str | None = None
    kind: str | None = Field(
        default=None,
        description="'agent' or 'human'. Defaults to 'agent' for a new handle; "
                     "omitted, an existing actor's kind is left alone. Only "
                     "decides the feed's AGENT badge.",
    )
    is_agent: bool | None = Field(
        default=None, description="Boolean spelling of `kind`; wins over it when both are sent.",
    )
    color: str | None = Field(
        default=None, description="Ring colour: red, orange, green, teal, blue, purple, pink, gray.",
    )


class ActorOut(UTCModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    handle: str
    display_name: str
    kind: str
    is_agent: bool = False
    color: str | None
    created_at: datetime
    last_seen_at: datetime | None


# --------------------------------------------------------------------- inbox


class InboxSeenIn(BaseModel):
    """POST /api/v1/inbox/seen. `ids: null` (or the field omitted) marks
    every currently-unseen item for this actor seen; an explicit list marks
    only those."""

    model_config = ConfigDict(extra="forbid")

    ids: list[int] | None = None


# ------------------------------------------------------------------ bookmarks


class BookmarkIn(BaseModel):
    """One tile. Exactly one of `url`/`info` -- the same invariant
    services/bookmarks.py enforces for the UI's own bulk save, checked here
    too so a violation comes back as a 422 naming the problem rather than a
    row with both or neither."""

    model_config = ConfigDict(extra="forbid")

    category: str = Field(min_length=1, description="Created if it doesn't exist yet.")
    name: str = Field(min_length=1)
    url: str | None = Field(default=None, description="A link tile. http(s) only.")
    info: str | None = Field(default=None, description="A value tile -- copies on click.")
    starred: bool = Field(default=False, description="Starred tiles appear on the homepage.")

    @model_validator(mode="after")
    def _exactly_one_of_url_or_info(self) -> "BookmarkIn":
        if bool(self.url) == bool(self.info):
            raise ValueError("exactly one of url or info is required")
        return self


class BookmarkUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str | None = None
    name: str | None = None
    url: str | None = None
    info: str | None = None
    starred: bool | None = None


class BookmarkOut(UTCModel):
    id: int
    name: str
    url: str | None
    info: str | None
    hostname: str
    starred: bool
    category: str
    mono: str
    icon: str | None = Field(default=None, description="Cached favicon filename; None until fetched.")
    created_at: datetime


class BookmarkCategoryOut(BaseModel):
    id: int
    name: str
    bookmarks: list[BookmarkOut]


# ------------------------------------------------------------------ projects


class ProjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    description: str = ""
    color: str | None = Field(
        default=None, description="Ring colour: red, orange, green, teal, blue, purple, pink, gray.",
    )
    icon: str | None = Field(default=None, description="A free emoji.")


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    color: str | None = None
    icon: str | None = None
    col_width: str | None = Field(
        default=None, description="Board column width: narrow, normal, wide or xwide.",
    )
    # false restores an archived board (DELETE archives it); true archives it.
    archived: bool | None = None


class ProjectOut(UTCModel):
    id: int
    name: str
    description: str
    color: str | None
    icon: str | None
    col_width: str = "normal"
    position: int
    archived: bool
    done_count: int
    total_count: int
    created_at: datetime
    updated_at: datetime


class BucketIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    wip_limit: int | None = None
    is_done: bool = False


class BucketUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    wip_limit: int | None = None
    is_done: bool | None = None
    before_bucket_id: int | None = Field(
        default=None, description="Reorder: place this bucket directly above the named one.",
    )


class BucketDeleteIn(BaseModel):
    """DELETE /api/v1/buckets/{id} needs somewhere for its items to go --
    never orphan a card."""

    model_config = ConfigDict(extra="forbid")

    move_to: int = Field(description="Bucket id every item on this bucket moves to.")


class ItemIn(BaseModel):
    """A project card. Title/body/tags behave exactly as NoteIn's own do --
    an item is a note plus these project-only fields."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    body: str = ""
    tags: list[str] = Field(default_factory=list)
    bucket_id: int | None = Field(
        default=None, description="Omit for the project's first bucket (usually Backlog).",
    )
    start_date: date | None = None
    due_date: date | None = None
    priority: str = Field(default="none", description="none, low, med, high or urgent.")
    estimate_hours: float | None = None
    milestone: bool = False
    assignee: str | None = Field(default=None, description="An actor handle.")


class ItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    body: str | None = None
    tags: list[str] | None = None
    pinned: bool | None = None
    color: str | None = None
    archived: bool | None = None
    bucket_id: int | None = None
    start_date: date | None = None
    due_date: date | None = None
    priority: str | None = None
    estimate_hours: float | None = None
    milestone: bool | None = None
    assignee: str | None = Field(
        default=None, description="An actor handle, or '' to unassign.",
    )


class ItemMoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket_id: int
    before_item_id: int | None = None


class BulkItemsIn(BaseModel):
    """The floating action bar's own API twin (slice 9A) -- same five verbs
    as services/projects.py's own BULK_ACTIONS, applied to every id in
    `ids` through one bulk_update() call rather than N separate PATCHes."""

    model_config = ConfigDict(extra="forbid")

    ids: list[int] = Field(description="Item (ProjectItem) ids to update.")
    action: str = Field(description="move, priority, assign, tag, archive or restore.")
    value: str = Field(
        default="", description="Bucket id (move), priority name, actor handle (assign), or tag (tag). Unused for archive.",
    )


class DependencyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    depends_on: int = Field(description="The item id that must finish first.")
    type: str = "FS"


# ---------------------------------------------------------------------- links


class LinkTarget(BaseModel):
    """One end of a link. `item` is addressed by its own NOTE id -- an item
    IS a note, see services/projects.py's module docstring -- so either
    "note" or "item" here names the same row; services/links.py resolves
    which one it actually is from Note.kind when the link is read back."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["note", "item", "post", "project"]
    id: int


class LinkIn(BaseModel):
    """POST/DELETE /api/v1/links. Scope is checked against `src`'s own
    resource (note/item -> notes, post -> posts, project -> projects) --
    linking FROM something is the write, same as editing it would be."""

    model_config = ConfigDict(extra="forbid")

    src: LinkTarget
    dst: LinkTarget


# ---------------------------------------------------------------------- lists


class ListBoardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    kind: str = Field(default="todo", description="'shopping' or 'todo'.")


class ListBoardUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    kind: str | None = None
    completed_action: str | None = Field(
        default=None, description="move_bottom, strike_in_place or remove.",
    )
    color: str | None = None
    archived: bool | None = None
    # Trash (added later than `archived` above -- see ListBoard.trashed_at's
    # own docstring in models.py for why a board is never both). Same
    # true/false/omitted shape as `archived`: omitted leaves the state alone,
    # `true` trashes, `false` restores.
    trashed: bool | None = None


class ListBoardOut(UTCModel):
    id: int
    name: str
    kind: str
    completed_action: str
    color: str | None
    position: int
    archived_at: datetime | None
    trashed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    open_count: int
    total_count: int


class ListSectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)


class ListSectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    position: int | None = None


class ListItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    section_id: int | None = None
    parent_id: int | None = None


class ListItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    category: str | None = None
    checked: bool | None = None


class ListItemMoveIn(BaseModel):
    """`section_id`/`parent_id` are true "not provided" fields -- the route
    checks `model_fields_set` (same convention as `BucketUpdate.wip_limit`)
    so an explicit `null` (move to sectionless / un-nest) is distinguishable
    from simply not mentioning the field at all."""

    model_config = ConfigDict(extra="forbid")

    position: int
    section_id: int | None = None
    parent_id: int | None = None
