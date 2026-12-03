"""Notes read tools -- each calls the same `app/services/notes.py` function
the matching handler in `app/routers/agent.py` calls
(`list_notes_api`/`get_note_api`/`list_note_tags`/`list_note_mentions`).

`lifedash_notes_search` is `lifedash_notes_list` with `q` required -- there
is no separate search index or service function; `notes_svc.list_notes`'s
own `q` argument already does the substring match both use.

Write tools (`lifedash_notes_create|update|delete|append|toggle_task`) mirror
`create_note_api`/`update_note_api`/`delete_note_api`/`append_note_api`/
`check_note_task_api` in `app/routers/agent.py` -- same guards (append/
toggle refuse a template with `not_found` and an archived note with
`conflict`, an append over the size cap is `validation`).
"""

from __future__ import annotations

from datetime import datetime

from app.db import session_scope
from app.mcp.auth import check_access
from app.mcp.exceptions import ConflictError, NotFoundError, ValidationToolError
from app.models import Note
from app.routers.agent import MAX_APPEND_BYTES
from app.schemas import MentionOut, NoteOut
from app.services import notes as notes_svc
from app.services.note_conflict import stale_stamp


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_notes_get(note_id: int) -> dict:
        """One note by id (title, body, tags, pinned, color, archived,
        timestamps). A project card's own note id works here unchanged --
        an item IS a note plus board metadata."""
        with session_scope() as session:
            check_access(session, resource="notes", access="r")
            note = session.get(Note, note_id)
            if note is None:
                raise NotFoundError("note not found")
            return NoteOut.model_validate(note).model_dump(mode="json")

    @mcp.tool()
    def lifedash_notes_list(
        tag: str | None = None,
        archived: bool = False,
        shelved: bool | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """The capture wall, newest first (pinned notes first within that).
        `tag` filters to one tag; `since` (ISO 8601) polls "what changed"
        instead of re-reading everything. `limit` is capped at 500.

        `shelved` is the owner's own "put this away" archive, separate
        from `archived` (Trash) above -- see NoteOut's own `shelved` field.
        Omit it to get the wall's own view (live notes only); pass `True` to
        browse the archive itself, or `False` explicitly for the same thing
        `archived`'s own default already gives you."""
        with session_scope() as session:
            check_access(session, resource="notes", access="r")
            from app.routers.agent import _parse_since

            since_dt = _parse_since(since)
            effective_shelved = False if shelved is None else shelved
            notes = notes_svc.list_notes(
                session, tag=tag, archived=archived, shelved=effective_shelved,
                limit=min(limit, 500),
            )
            if since_dt is not None:
                notes = [n for n in notes if n.updated_at.replace(tzinfo=None) >= since_dt]
            return [NoteOut.model_validate(n).model_dump(mode="json") for n in notes]

    @mcp.tool()
    def lifedash_notes_search(q: str, limit: int = 100) -> list[dict]:
        """Notes whose title or body matches `q` (plain substring, same
        search `GET /api/v1/notes?q=` and the Notes page's own search box
        use). Includes notes the owner has put in their own archive --
        each one comes back with `shelved: true` -- the same "always in
        search" promise every other search surface in this app keeps."""
        with session_scope() as session:
            check_access(session, resource="notes", access="r")
            notes = notes_svc.list_notes(session, q=q, limit=min(limit, 500), shelved=None)
            return [NoteOut.model_validate(n).model_dump(mode="json") for n in notes]

    @mcp.tool()
    def lifedash_notes_tags() -> list[dict]:
        """Every note tag in use, most-used first, with its count."""
        with session_scope() as session:
            check_access(session, resource="notes", access="r")
            return [{"tag": tag, "count": count} for tag, count in notes_svc.all_tags(session)]

    @mcp.tool()
    def lifedash_notes_mentions(open: bool = False) -> list[dict]:
        """Every note carrying an "@claude" marker -- the loop an agent's
        check-in run polls to answer standing questions the owner left in a note.
        `open=True` filters to notes with something still unresolved (see
        the docs' "Talking in notes" section for the marker grammar)."""
        with session_scope() as session:
            check_access(session, resource="notes", access="r")
            return [
                MentionOut(**row).model_dump(mode="json")
                for row in notes_svc.find_mentions(session, open_only=open)
            ]

    # ------------------------------------------------------------- write tools

    @mcp.tool()
    def lifedash_notes_create(
        body: str,
        title: str | None = None,
        tags: list[str] | None = None,
        pinned: bool = False,
        color: str | None = None,
    ) -> dict:
        """A capture on the owner's own wall. Markdown in, `#tags` in the text are
        extracted automatically on top of anything passed in `tags`. `color`
        is a ring colour: red, blue, green, purple or gray (yellow means
        pinned)."""
        with session_scope() as session:
            check_access(session, resource="notes", access="w")
            note = notes_svc.create_note(
                session, body=body, title=title, tags=tags or [], pinned=pinned,
                color=color, source="agent",
            )
            session.commit()
            session.refresh(note)
            return NoteOut.model_validate(note).model_dump(mode="json")

    @mcp.tool()
    def lifedash_notes_update(
        note_id: int,
        body: str | None = None,
        title: str | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        color: str | None = None,
        archived: bool | None = None,
        shelved: bool | None = None,
        base_updated_at: str | None = None,
    ) -> dict:
        """Edits a note in place. Only the fields you pass change. Works on a
        project card's own note id too -- an item IS a note plus board
        metadata (use `lifedash_items_update` for the board-only fields).

        `shelved` is the owner's own "put this away" archive, a state
        separate from `archived` (Trash) -- see `lifedash_notes_archive` for
        the dedicated verb; this field does the same thing inline, for a
        caller already PATCHing other fields in the same call. Silently
        ignored on a project item or a template, same as the REST route it
        mirrors.

        `base_updated_at` (optional) is the `updated_at` you last read: if the
        note has changed since, nothing is written and the call fails with
        `code: "conflict"` and the note's current `updated_at` -- re-fetch,
        merge, retry. Omit it and the edit applies unconditionally."""
        with session_scope() as session:
            check_access(session, resource="notes", access="w")
            note = session.get(Note, note_id)
            if note is None:
                raise NotFoundError("note not found")
            if base_updated_at is not None:
                try:
                    base = datetime.fromisoformat(base_updated_at.strip().replace("Z", "+00:00"))
                except ValueError:
                    raise ValidationToolError("base_updated_at: not an ISO 8601 timestamp") from None
                stale = stale_stamp(note, base)
                if stale is not None:
                    raise ConflictError(
                        "note changed since base_updated_at; re-fetch and retry",
                        updated_at=stale,
                    )
            fields = {
                "body": body, "title": title, "tags": tags, "pinned": pinned,
                "color": color, "archived": archived, "shelved": shelved,
            }
            notes_svc.update_note(
                session, note, actor_source="api",
                **{k: v for k, v in fields.items() if v is not None},
            )
            session.commit()
            session.refresh(note)
            return NoteOut.model_validate(note).model_dump(mode="json")

    @mcp.tool()
    def lifedash_notes_delete(note_id: int) -> dict:
        """Deletes a note permanently -- there is no undo, same as the REST
        DELETE this wraps."""
        with session_scope() as session:
            check_access(session, resource="notes", access="w")
            if not notes_svc.delete_note(session, note_id):
                raise NotFoundError("note not found")
            session.commit()
            return {"deleted": True}

    @mcp.tool()
    def lifedash_notes_append(
        note_id: int,
        markdown: str,
        under: str | None = None,
    ) -> dict:
        """A surgical write: appends `markdown` to the note without sending
        the whole body back -- the shape an agent answering an `@claude`
        mention should use rather than PATCHing a body it read a moment ago
        and that might now be stale. With `under`, appends to the END of that
        heading's own section (any level, case-insensitive) instead of the
        end of the note."""
        if len(markdown.encode("utf-8")) > MAX_APPEND_BYTES:
            raise ValidationToolError(f"append is larger than {MAX_APPEND_BYTES // 1024}KB")
        with session_scope() as session:
            check_access(session, resource="notes", access="w")
            note = session.get(Note, note_id)
            if note is None or note.is_template:
                raise NotFoundError("note not found")
            if note.archived:
                raise ConflictError("note is archived")
            try:
                notes_svc.append_to_note(session, note, markdown=markdown, under=under)
            except ValueError as exc:
                raise NotFoundError(f"no heading matching {exc} in this note") from exc
            session.commit()
            session.refresh(note)
            return NoteOut.model_validate(note).model_dump(mode="json")

    @mcp.tool()
    def lifedash_notes_toggle_task(note_id: int, index: int, done: bool) -> dict:
        """Ticks or unticks the nth `- [ ]` line in the body (counting from
        zero, fenced code skipped). Asking for the state a box is already in
        is a no-op, not a flip into the wrong state."""
        with session_scope() as session:
            check_access(session, resource="notes", access="w")
            note = session.get(Note, note_id)
            if note is None or note.is_template:
                raise NotFoundError("note not found")
            if note.archived:
                raise ConflictError("note is archived")
            already = notes_svc.task_state(note.body, index)
            if already is None:
                raise NotFoundError(f"note {note_id} has no task at index {index}")
            if already != done:
                notes_svc.toggle_task(session, note, index)
                session.commit()
                session.refresh(note)
            return NoteOut.model_validate(note).model_dump(mode="json")
