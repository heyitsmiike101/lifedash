"""Projects read + write tools -- each calls the same `app/services/projects.py`
function the matching handler in `app/routers/agent.py` calls
(`list_projects_api`/`get_project_api`/`get_project_board_api`/
`get_project_gantt_api`/`get_item_api` for reads; `create_project_api`/
`update_project_api`/`delete_project_api`/`create_bucket_api`/
`update_bucket_api`/`delete_bucket_api`/`create_item_api`/`update_item_api`/
`delete_item_api`/`move_item_api`/`bulk_update_items_api`/
`add_dependency_api`/`remove_dependency_api` for writes).

A ValueError out of a projects_svc call is a 422 over REST
(`start_date after due_date`, a bad WIP/priority shape) except
`add_dependency`, which is a 409 (a cycle) -- same split
`add_dependency_api` makes.
"""

from __future__ import annotations

from typing import Any

from app.db import session_scope
from app.mcp.auth import check_access
from app.mcp.exceptions import ConflictError, NotFoundError, ValidationToolError
from app.models import Bucket, Project, ProjectItem
from app.routers.agent import _parse_since
from app.services import actors as actors_svc
from app.services import projects as projects_svc


def _project_dict(session, project: Project) -> dict[str, Any]:
    # Same shape agent.py::_project_dict returns -- kept as a private
    # duplicate rather than importing that router-module helper, the same
    # "tools call services, not routes" line every other tool here holds.
    done, total = projects_svc.project_progress(session, project)
    return {
        "id": project.id, "name": project.name, "description": project.description,
        "color": project.color, "icon": project.icon, "col_width": project.col_width,
        "position": project.position,
        "archived": project.archived_at is not None,
        "done_count": done, "total_count": total,
        "created_at": project.created_at.isoformat() if project.created_at else None,
        "updated_at": project.updated_at.isoformat() if project.updated_at else None,
    }


def _bucket_dict(bucket: Bucket) -> dict[str, Any]:
    # Same shape agent.py::_bucket_dict returns -- private duplicate, same
    # "tools call services, not routes" line every other tool here holds.
    return {
        "id": bucket.id, "project_id": bucket.project_id, "name": bucket.name,
        "position": bucket.position, "wip_limit": bucket.wip_limit, "is_done": bucket.is_done,
    }


def _resolve_bucket(session, project: Project, bucket_id: int | None) -> Bucket:
    if bucket_id is None:
        ordered = sorted(project.buckets, key=lambda b: b.position)
        if not ordered:
            raise ValidationToolError("project has no buckets")
        return ordered[0]
    bucket = session.get(Bucket, bucket_id)
    if bucket is None or bucket.project_id != project.id:
        raise NotFoundError("bucket not found on this project")
    return bucket


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_projects_get(project_id: int) -> dict:
        """One board's summary (name, color, icon, done/total card counts).
        Use `lifedash_projects_board` for its buckets and cards."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            return _project_dict(session, project)

    @mcp.tool()
    def lifedash_projects_list(archived: bool = False) -> list[dict]:
        """Every board -- active by default, `archived=True` for the
        archived ones instead."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            return [
                _project_dict(session, p)
                for p in projects_svc.list_projects(session, archived=archived)
            ]

    @mcp.tool()
    def lifedash_projects_board(project_id: int) -> list[dict]:
        """The Kanban board: every bucket (column) in position order, each
        with its own ordered, non-archived cards. A card here is the same
        flat shape `lifedash_items_get` returns for one card."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            return projects_svc.board(session, project)

    @mcp.tool()
    def lifedash_projects_items(
        project_id: int, bucket: int | None = None, priority: str | None = None,
        due_before: str | None = None, since: str | None = None, limit: int = 500,
    ) -> list[dict]:
        """A board's cards as a flat table (bucket order, then position),
        same as `GET /api/v1/projects/{id}/items`. Filters: `bucket` id,
        `priority`, `due_before` (YYYY-MM-DD), `since` (ISO 8601, cards
        updated at or after it). `limit` caps at 500."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            try:
                since_dt = _parse_since(since)
            except Exception as exc:  # noqa: BLE001 -- _parse_since raises an HTTPException(422)
                raise ValidationToolError(str(getattr(exc, "detail", exc))) from exc
            rows = projects_svc.table(session, project)
            if bucket is not None:
                rows = [r for r in rows if r["bucket_id"] == bucket]
            if priority is not None:
                rows = [r for r in rows if r["priority"] == priority]
            if due_before is not None:
                rows = [r for r in rows if r["due_date"] is not None and r["due_date"] < due_before]
            if since_dt is not None:
                rows = [r for r in rows if r["updated_at"] >= since_dt.isoformat() + "+00:00"]
            return rows[: max(0, min(limit, 500))]

    @mcp.tool()
    def lifedash_projects_gantt(project_id: int) -> dict:
        """The board as Gantt rows -- start/due dates and dependency arrows,
        the same data the Gantt view renders."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            return projects_svc.gantt_rows(session, project)

    @mcp.tool()
    def lifedash_items_get(item_id: int) -> dict:
        """One card, flat (note fields + board fields: bucket, dates,
        priority, assignee, task_progress, due_status) -- same shape a card
        inside `lifedash_projects_board`'s response carries."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            item = session.get(ProjectItem, item_id)
            if item is None:
                raise NotFoundError("item not found")
            return projects_svc.item_to_dict(item)

    # ------------------------------------------------------------- write tools

    @mcp.tool()
    def lifedash_projects_create(
        name: str, description: str = "", color: str | None = None, icon: str | None = None,
    ) -> dict:
        """Creates a board -- seeds Backlog/Doing/Done buckets automatically.
        `color`/`icon` are cosmetic (ring colour, a free emoji)."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            project = projects_svc.create_project(
                session, name=name, description=description, color=color, icon=icon,
            )
            session.commit()
            session.refresh(project)
            return _project_dict(session, project)

    @mcp.tool()
    def lifedash_projects_update(
        project_id: int,
        name: str | None = None,
        description: str | None = None,
        color: str | None = None,
        icon: str | None = None,
        col_width: str | None = None,
        archived: bool | None = None,
    ) -> dict:
        """Edits a board's own fields. Only the ones you pass change.
        `col_width` is the Board's column width: narrow, normal, wide or xwide.
        `archived=false` restores an archived board; `true` archives it."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            fields = {"name": name, "description": description, "color": color, "icon": icon, "col_width": col_width}
            try:
                projects_svc.update_project(
                    session, project, **{k: v for k, v in fields.items() if v is not None},
                )
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            if archived is True and project.archived_at is None:
                projects_svc.archive_project(session, project)
            elif archived is False and project.archived_at is not None:
                projects_svc.restore_project(session, project)
            session.commit()
            session.refresh(project)
            return _project_dict(session, project)

    @mcp.tool()
    def lifedash_projects_delete(project_id: int, hard: bool = False) -> dict:
        """Soft by default (archives the board, reversible). `hard=true` also
        hard-deletes every item's own note -- loud and irreversible, same as
        `DELETE /api/v1/projects/{id}?hard=1`."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            if hard:
                projects_svc.delete_project(session, project, hard=True)
            else:
                projects_svc.archive_project(session, project)
            session.commit()
            return {"archived": not hard, "deleted": bool(hard)}

    @mcp.tool()
    def lifedash_buckets_create(
        project_id: int, name: str, wip_limit: int | None = None, is_done: bool = False,
    ) -> dict:
        """Adds a column to a board."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            bucket = projects_svc.add_bucket(session, project, name, wip_limit=wip_limit, is_done=is_done)
            session.commit()
            return _bucket_dict(bucket)

    @mcp.tool()
    def lifedash_buckets_update(
        bucket_id: int,
        name: str | None = None,
        wip_limit: int | None = None,
        is_done: bool | None = None,
        before_bucket_id: int | None = None,
    ) -> dict:
        """Renames, sets the WIP limit, flips the "done" flag, and/or
        reorders a column (`before_bucket_id` places it directly above the
        named one, on the same project)."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            bucket = session.get(Bucket, bucket_id)
            if bucket is None:
                raise NotFoundError("bucket not found")
            if name is not None:
                projects_svc.rename_bucket(session, bucket, name)
            if wip_limit is not None:
                projects_svc.set_wip_limit(session, bucket, wip_limit)
            if is_done is not None:
                bucket.is_done = is_done
                session.flush()
            if before_bucket_id is not None:
                before = session.get(Bucket, before_bucket_id)
                if before is None or before.project_id != bucket.project_id:
                    raise NotFoundError("before_bucket_id not found on this project")
                projects_svc.reorder_bucket(session, bucket, before)
            session.commit()
            return _bucket_dict(bucket)

    @mcp.tool()
    def lifedash_buckets_delete(bucket_id: int, move_to: int) -> dict:
        """Deletes a column. Every card on it moves to `move_to` first --
        never orphans a card."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            bucket = session.get(Bucket, bucket_id)
            if bucket is None:
                raise NotFoundError("bucket not found")
            target = session.get(Bucket, move_to)
            if target is None or target.project_id != bucket.project_id:
                raise NotFoundError("move_to bucket not found on this project")
            try:
                projects_svc.delete_bucket(session, bucket, target)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            return {"deleted": True, "moved_to": target.id}

    @mcp.tool()
    def lifedash_items_create(
        project_id: int,
        title: str | None = None,
        body: str = "",
        tags: list[str] | None = None,
        bucket_id: int | None = None,
        start_date: str | None = None,
        due_date: str | None = None,
        priority: str = "none",
        estimate_hours: float | None = None,
        milestone: bool = False,
        assignee: str | None = None,
    ) -> dict:
        """Adds a card. `bucket_id` omitted uses the project's first bucket
        (usually Backlog). Dates are `YYYY-MM-DD`; `priority` is one of none,
        low, med, high, urgent; `assignee` is an actor handle (registered on
        the fly if it doesn't exist yet)."""
        from datetime import date as _date

        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            bucket = _resolve_bucket(session, project, bucket_id)
            assignee_actor = actors_svc.get_or_create(session, assignee) if assignee else None
            try:
                item = projects_svc.create_item(
                    session, project, bucket, title=title, body=body, tags=tags or [],
                    source="api",
                    start_date=_date.fromisoformat(start_date) if start_date else None,
                    due_date=_date.fromisoformat(due_date) if due_date else None,
                    priority=priority, estimate_hours=estimate_hours,
                    milestone=milestone, assignee=assignee_actor,
                )
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(item)
            return projects_svc.item_to_dict(item)

    @mcp.tool()
    def lifedash_items_update(
        item_id: int,
        title: str | None = None,
        body: str | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        color: str | None = None,
        archived: bool | None = None,
        bucket_id: int | None = None,
        start_date: str | None = None,
        due_date: str | None = None,
        priority: str | None = None,
        estimate_hours: float | None = None,
        milestone: bool | None = None,
        assignee: str | None = None,
    ) -> dict:
        """Edits a card -- note fields (title/body/tags/pinned/color/archived)
        and board fields (bucket/dates/priority/estimate/milestone/assignee)
        both in one call. Only the fields you pass change; `assignee=""`
        unassigns. Moving `bucket_id` here lands the card at the bottom of
        the new column -- use `lifedash_items_move` for a specific position."""
        from datetime import date as _date

        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            item = session.get(ProjectItem, item_id)
            if item is None:
                raise NotFoundError("item not found")
            fields: dict[str, Any] = {
                "title": title, "body": body, "tags": tags, "pinned": pinned,
                "color": color, "archived": archived, "bucket_id": bucket_id,
                "priority": priority, "estimate_hours": estimate_hours, "milestone": milestone,
            }
            fields = {k: v for k, v in fields.items() if v is not None}
            if start_date is not None:
                fields["start_date"] = _date.fromisoformat(start_date)
            if due_date is not None:
                fields["due_date"] = _date.fromisoformat(due_date)
            if assignee is not None:
                fields["assignee"] = actors_svc.get_or_create(session, assignee) if assignee else None
            try:
                projects_svc.update_item(session, item, actor_source="api", **fields)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(item)
            return projects_svc.item_to_dict(item)

    @mcp.tool()
    def lifedash_items_delete(item_id: int) -> dict:
        """Deletes a card permanently."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            item = session.get(ProjectItem, item_id)
            if item is None:
                raise NotFoundError("item not found")
            projects_svc.delete_item(session, item)
            session.commit()
            return {"deleted": True}

    @mcp.tool()
    def lifedash_items_move(
        item_id: int, bucket_id: int, before_item_id: int | None = None,
    ) -> dict:
        """Moves a card to a (possibly different) bucket at a specific
        position -- `before_item_id` names the card this one should now sit
        directly above, omitted for the bottom of the bucket. The response's
        `over_wip` flag says whether the destination bucket is now over its
        own WIP limit -- informational, the move still happens either way."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            item = session.get(ProjectItem, item_id)
            if item is None:
                raise NotFoundError("item not found")
            bucket = session.get(Bucket, bucket_id)
            if bucket is None or bucket.project_id != item.project_id:
                raise NotFoundError("bucket not found on this project")
            before_item = None
            if before_item_id is not None:
                before_item = session.get(ProjectItem, before_item_id)
                if before_item is None:
                    raise NotFoundError("before_item_id not found")
            try:
                over_wip = projects_svc.move_item(session, item, bucket, before_item)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(item)
            return {**projects_svc.item_to_dict(item), "over_wip": over_wip}

    @mcp.tool()
    def lifedash_items_bulk(ids: list[int], action: str, value: str = "") -> dict:
        """Applies one action to many cards at once: move, priority, assign,
        tag or archive. `value` is a bucket id (move), priority name
        (priority), actor handle (assign), or tag (tag) -- unused for
        archive. A bad id, or one from a DIFFERENT project than the first
        card's, is silently skipped rather than failing the whole batch --
        `updated` counts what actually changed."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            items = [item for item in (session.get(ProjectItem, i) for i in ids) if item is not None]
            if items:
                project_id = items[0].project_id
                items = [item for item in items if item.project_id == project_id]
            try:
                touched = projects_svc.bulk_update(session, items, action, value)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            return {"updated": touched, "requested": len(ids)}

    @mcp.tool()
    def lifedash_items_dependency_add(item_id: int, depends_on: int, type: str = "FS") -> dict:
        """Adds a finish-to-start dependency: `depends_on` must finish before
        `item_id` starts (`depends_on` is the FROM side of the arrow the
        Gantt view draws). Refused (`conflict`) if it would create a cycle."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            item = session.get(ProjectItem, item_id)
            if item is None:
                raise NotFoundError("item not found")
            depends_on_item = session.get(ProjectItem, depends_on)
            if depends_on_item is None:
                raise NotFoundError("depends_on item not found")
            try:
                dep = projects_svc.add_dependency(session, depends_on_item, item, type=type)
            except ValueError as exc:
                raise ConflictError(str(exc)) from exc
            session.commit()
            return {"from_item_id": dep.from_item_id, "to_item_id": dep.to_item_id, "type": dep.type}

    @mcp.tool()
    def lifedash_items_dependency_remove(item_id: int, other_id: int) -> dict:
        """Removes a dependency between two cards, whichever direction it
        runs."""
        with session_scope() as session:
            check_access(session, resource="projects", access="w")
            item = session.get(ProjectItem, item_id)
            other = session.get(ProjectItem, other_id)
            if item is None or other is None:
                raise NotFoundError("item not found")
            removed = projects_svc.remove_dependency(session, other, item) or projects_svc.remove_dependency(
                session, item, other
            )
            session.commit()
            return {"removed": removed}
