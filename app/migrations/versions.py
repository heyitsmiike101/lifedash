"""A deliberately tiny migration runner.

Alembic is overkill for a single-file SQLite app that one person runs. What we
actually need is: create the schema if absent, and apply ordered forward steps
when the schema changes later. Version lives in ``kv_setting['schema_version']``.

To add a migration: append a ``(version, description, callable)`` tuple. The
callable receives a live Connection and must be idempotent where cheap.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import Connection, inspect, text

from app.models import Base

log = logging.getLogger("lifedash.migrations")

# Bumped whenever MIGRATIONS gains an entry.
SCHEMA_VERSION = 38


def _v2_agent_judgment_and_notify(conn: Connection) -> None:
    """Add the scout's own PING/MAYBE/SKIP call and per-category notify rules.

    ``notification`` is created by create_all (new table), so only the ALTERs
    belong here. SQLite has no ADD COLUMN IF NOT EXISTS, hence the introspection.
    """
    existing_listing = {r[1] for r in conn.execute(text("PRAGMA table_info(listing)"))}
    for column, ddl in (
        ("agent_verdict", "ALTER TABLE listing ADD COLUMN agent_verdict VARCHAR(16)"),
        ("agent_reason", "ALTER TABLE listing ADD COLUMN agent_reason TEXT"),
        ("flags", "ALTER TABLE listing ADD COLUMN flags JSON DEFAULT '[]'"),
    ):
        if column not in existing_listing:
            conn.execute(text(ddl))

    existing_category = {r[1] for r in conn.execute(text("PRAGMA table_info(category)"))}
    if "notify" not in existing_category:
        conn.execute(text("ALTER TABLE category ADD COLUMN notify JSON DEFAULT '{}'"))


def _v3_storm_cone_image(conn: Connection) -> None:
    """Adds the full-size NHC cone graphic URL to storm_snapshot."""
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(storm_snapshot)"))}
    if "cone_image_url" not in existing:
        conn.execute(text("ALTER TABLE storm_snapshot ADD COLUMN cone_image_url TEXT"))


def _v4_marketplace_email_fed(conn: Connection) -> None:
    """Retire scraping for Facebook Marketplace: mark every marketplace category
    email-fed and flip its active FB query to origin='email'. Matches the pivot
    to email alerts (fresh installs get this from the seed; this backfills an
    existing DB). Idempotent -- the WHERE guards skip already-converted rows.
    Real estate is handled per-search in the UI; dealer-site/Zillow queries and
    the f150 category's scrape queries are deliberately left alone."""
    conn.execute(text(
        "UPDATE category "
        "SET criteria = json_set(coalesce(criteria, '{}'), '$.ingest', 'email') "
        "WHERE section_id IN (SELECT id FROM section WHERE slug = 'marketplace') "
        "AND json_extract(coalesce(criteria, '{}'), '$.ingest') IS NOT 'email'"
    ))
    # Every active Facebook Marketplace query becomes email-fed (covers the
    # marketplace items and the f150 category's FB slice; its dealer_site query
    # keeps scraping).
    conn.execute(text(
        "UPDATE search_query SET origin = 'email' "
        "WHERE source = 'facebook_marketplace' AND status = 'active' AND origin != 'email'"
    ))


def _v5_merge_shopping(conn: Connection) -> None:
    """Collapse Marketplace + Trucks into one Shopping section.

    Searches are configured by an AI agent now, not in the dashboard, so splitting
    "things you buy" across two sidebar entries bought nothing -- one Shopping
    feed with a filter chip per search is the same information in one place.
    Real Estate stays its own section: an ongoing flip scan isn't shopping.

    Categories are MOVED, not recreated, so every listing, verdict and term
    signal follows them; only the two now-empty sections are dropped. Note the
    section rows must be deleted only AFTER the reassignment -- the ORM cascades
    section -> categories -> listings, and doing it in the other order would
    take the entire review history with it.
    """
    sid = conn.execute(
        text("SELECT id FROM section WHERE slug = 'shopping'")
    ).scalar_one_or_none()
    if sid is None:
        conn.execute(text(
            "INSERT INTO section (slug, title, kind, icon, sort_order, enabled, pinnable, config) "
            "VALUES ('shopping', 'Shopping', 'listings', 'tag', 30, 1, 0, '{}')"
        ))
        sid = conn.execute(text("SELECT id FROM section WHERE slug = 'shopping'")).scalar_one()

    conn.execute(
        text(
            "UPDATE category SET section_id = :sid WHERE section_id IN "
            "(SELECT id FROM section WHERE slug IN ('marketplace', 'trucks'))"
        ),
        {"sid": sid},
    )
    conn.execute(text("DELETE FROM section WHERE slug IN ('marketplace', 'trucks')"))


def _v6_realestate_requires_image(conn: Connection) -> None:
    """Real estate listings must carry a photo. Applies to every category in the
    realestate section rather than the flip-candidates slug alone, so a second
    real estate search added later inherits the rule. Only sets the key where it
    is absent -- if someone has deliberately turned it off, leave it off."""
    conn.execute(text(
        "UPDATE category "
        "SET criteria = json_set(coalesce(criteria, '{}'), '$.require_image', json('true')) "
        "WHERE section_id IN (SELECT id FROM section WHERE slug = 'realestate') "
        "AND json_extract(coalesce(criteria, '{}'), '$.require_image') IS NULL"
    ))


def _v7_wrap_item_feedback(conn: Connection) -> None:
    """Feedback columns on wrap_item.

    create_all() adds new TABLES to an existing database but never new COLUMNS,
    so wrap_feedback appeared on its own while these four did not -- every wrap
    read 500'd with "no such column: wrap_item.item_key" on the live instance
    while a fresh test database was perfectly happy. Anything added to an
    existing model needs a step here.

    item_key is backfilled empty rather than computed: it only matters for
    carrying feedback across a re-post, and nothing that predates this migration
    has feedback to carry. The next post of a day fills it in.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(wrap_item)"))}
    for column, ddl in (
        ("item_key", "ALTER TABLE wrap_item ADD COLUMN item_key VARCHAR(64) DEFAULT ''"),
        ("vote", "ALTER TABLE wrap_item ADD COLUMN vote INTEGER"),
        ("comment", "ALTER TABLE wrap_item ADD COLUMN comment TEXT"),
        ("voted_at", "ALTER TABLE wrap_item ADD COLUMN voted_at DATETIME"),
    ):
        if column not in existing:
            conn.execute(text(ddl))


def _v8_dashboard_and_docs_link(conn: Connection) -> None:
    """Overview becomes "Dashboard", and API Docs stops being a sidebar entry.

    The docs themselves are untouched -- /api-docs is still the canonical URL
    and still served; only the nav row goes, replaced by a link on the Settings
    page. Deleting the row rather than disabling it keeps the sidebar honest:
    a disabled section is still a section, and this one is simply not one.

    Title is only renamed when it is still the seeded "Overview", so a title the
    user has since changed is left alone.
    """
    conn.execute(text(
        "UPDATE section SET title = 'Dashboard' "
        "WHERE slug = 'overview' AND title = 'Overview'"
    ))
    conn.execute(text("DELETE FROM section WHERE slug = 'api-docs'"))


def _v9_jobs_and_notes(conn: Connection) -> None:
    """Jobs and Notes arrive as new TABLES, which create_all() handles on its
    own -- so this step exists for the two things it doesn't.

    First, the sections. bootstrap.seed() inserts them, but seed no longer
    refreshes ``sort_order`` on an existing row (it was resetting the menu order
    on every redeploy), so a brand-new section has to be positioned exactly once
    and here is that once. Placing them relative to the LARGEST current order
    rather than at their seeded 62/64 keeps them at the bottom of whatever
    arrangement the user has already made, instead of landing in the middle of
    it because the numbers happened to line up.

    Second, nothing else: no column is added to an existing table by this
    release. If that changes, it changes here -- create_all() adds tables and
    never columns, which is the trap migration v7 was written to close.
    """
    top = conn.execute(text("SELECT COALESCE(MAX(sort_order), 0) FROM section")).scalar_one()
    for offset, (slug, title, kind, icon) in enumerate(
        (("jobs", "Jobs", "jobs", "badge"), ("notes", "Notes", "notes", "note")), start=1
    ):
        exists = conn.execute(
            text("SELECT 1 FROM section WHERE slug = :slug"), {"slug": slug}
        ).scalar_one_or_none()
        if exists:
            continue
        conn.execute(
            text(
                "INSERT INTO section (slug, title, kind, icon, sort_order, enabled, "
                "pinnable, config) VALUES (:slug, :title, :kind, :icon, :order, 1, 0, '{}')"
            ),
            # Settings pins itself to the foot of the rail by kind, not by
            # order, so sitting above it numerically is correct.
            {"slug": slug, "title": title, "kind": kind, "icon": icon,
             "order": top + offset},
        )


def _v10_note_archived_at(conn: Connection) -> None:
    """Delete used to be permanent; it now archives for 30 days first, and the
    countdown needs a timestamp create_all() can't add to an existing table."""
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    if "archived_at" not in existing:
        conn.execute(text("ALTER TABLE note ADD COLUMN archived_at DATETIME"))
    # Anything already archived under the old hard-delete-only model has no
    # start-of-countdown recorded -- back-date it to now rather than purging it
    # immediately on the next cleanup pass.
    conn.execute(text(
        "UPDATE note SET archived_at = CURRENT_TIMESTAMP "
        "WHERE archived = 1 AND archived_at IS NULL"
    ))


def _v11_retire_listings_and_jobs(conn: Connection) -> None:
    """Shopping, Real Estate and Jobs are gone, and so is everything they held.

    The scouting model this app was built around is retired: instead of three
    sections an agent files structured findings into, there is one AI Posts wall
    it can write anything to. That leaves eleven tables describing a search
    pipeline nothing runs any more, and rows in them that only ever meant
    something to that pipeline.

    Dropped outright rather than left dormant, at the owner's explicit instruction --
    a dormant table is one nobody migrates and everybody trips over. The DROPs
    are ordered children-first so a foreign key can never block one.
    """
    for table in (
        # listings side, children before parents
        "listing_query", "price_point", "review_event", "term_signal",
        "listing", "search_query", "category", "agent_run",
        # jobs side
        "job_match", "job_posting", "job_company", "job_profile",
    ):
        conn.execute(text(f"DROP TABLE IF EXISTS {table}"))

    conn.execute(text(
        "DELETE FROM section WHERE slug IN ('shopping', 'realestate', 'jobs')"
    ))
    # The jobs scout's saved search target. Nothing reads it now.
    conn.execute(text("DELETE FROM kv_setting WHERE key = 'jobs_search'"))


def _v12_ai_posts(conn: Connection) -> None:
    """The AI Posts wall, replacing the three sections v11 retired.

    The `post` table itself comes from create_all -- this only has to add the
    section row, and to put it where Shopping used to sit rather than at the
    bottom of the menu, because that is where the eye already goes.
    """
    exists = conn.execute(
        text("SELECT 1 FROM section WHERE slug = 'posts'")
    ).scalar_one_or_none()
    if exists is None:
        conn.execute(text(
            "INSERT INTO section (slug, title, kind, icon, sort_order, enabled, "
            "pinnable, config) VALUES ('posts', 'AI Posts', 'posts', 'feed', 30, 1, 0, '{}')"
        ))


def _v13_files_section(conn: Connection) -> None:
    """The NAS browser. Nothing to create -- its whole state is kv_setting rows
    written from Settings -- so this only adds the nav entry, below Notes."""
    exists = conn.execute(
        text("SELECT 1 FROM section WHERE slug = 'files'")
    ).scalar_one_or_none()
    if exists is None:
        conn.execute(text(
            "INSERT INTO section (slug, title, kind, icon, sort_order, enabled, "
            "pinnable, config) VALUES ('files', 'Files', 'files', 'folder', 66, 1, 0, '{}')"
        ))


def _v14_asset_trash_and_retention(conn: Connection) -> None:
    """note_asset.trashed_at, so a removed attachment can be listed in the
    archive rather than vanishing, and the retention setting that decides how
    long anything archived is kept."""
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note_asset)"))}
    if "trashed_at" not in existing:
        conn.execute(text("ALTER TABLE note_asset ADD COLUMN trashed_at DATETIME"))
    conn.execute(text(
        "INSERT OR IGNORE INTO kv_setting (key, value, updated_at) "
        "VALUES ('archive_days', '90', CURRENT_TIMESTAMP)"
    ))


def _v15_note_colour(conn: Connection) -> None:
    """note.color, so a note can be picked out of the wall at a glance.

    Additive and nullable: every existing note keeps the default ring, and
    nothing has to be backfilled. Yellow is not one of the choices -- that ring
    means pinned, and a colour that could be either would make pinning
    unreadable."""
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    if "color" not in existing:
        conn.execute(text("ALTER TABLE note ADD COLUMN color VARCHAR(16)"))


def _v16_link_preview(conn: Connection) -> None:
    """The link_preview cache table itself comes from create_all, which runs
    before any of these. This exists so the version moves and the release is
    recorded -- there is no column to add and nothing to backfill."""
    return None


def _wrap_post_body(edition: dict, items: list[dict], notes: list[dict]) -> str:
    """One edition, written out as the markdown of a post.

    Everything the wrap page used to render from columns has to survive as
    prose here, because prose is all a post has: the summary, both kinds of
    item, the "so what" that was the whole reason findings were worth filing,
    and the sources -- a single-source claim in market research is a rumour,
    so they stay attached to the finding they support.
    """
    out: list[str] = []
    if edition.get("summary"):
        out.append(edition["summary"].strip())

    for kind, heading in (("finding", "## Findings"), ("gap", "## Gaps")):
        of_kind = [i for i in items if (i.get("kind") or "finding") == kind]
        if not of_kind:
            continue
        out.append(heading)
        for item in of_kind:
            out.append(f"### {(item.get('title') or '').strip()}")
            if item.get("body"):
                out.append(item["body"].strip())
            if item.get("so_what"):
                out.append(f"**So what:** {item['so_what'].strip()}")
            sources = item.get("sources") or []
            links = [
                f"[{(s.get('label') or 'source').strip()}]({s['url'].strip()})"
                for s in sources
                if isinstance(s, dict) and s.get("url")
            ]
            if links:
                out.append("Sources: " + ", ".join(links))
            if item.get("comment") or item.get("vote"):
                said = {1: "Liked this.", -1: "Not useful."}.get(item.get("vote"), "")
                out.append(f"**the owner:** {said} {(item.get('comment') or '').strip()}".strip())

    for note in notes:
        out.append(f"**Steering note ({note['scope']}):** {note['comment'].strip()}")

    return "\n\n".join(part for part in out if part)


def _v17_wrap_becomes_posts(conn: Connection) -> None:
    """The old research-briefing section is retired; every edition it holds becomes an AI Post.

    The same retirement the scouting sections got in
    v11 -- with one difference that matters: those tables held the state of a
    pipeline, and these hold weeks of written research. So this CONVERTS before
    it drops. Each edition becomes one post, headline as the title, its items
    written out as markdown underneath, filed under the date it was written
    rather than the date it was migrated so the feed still reads in order.

    external_id is "wrap:<track>:<date>", the same idempotency key a re-post
    would use, so running this twice cannot duplicate a briefing.

    The tracks' briefs are NOT carried into the database. A brief is the
    standing instruction handed to a research run, and that lives with the
    agent, outside this app.
    """
    tables = {
        row[0]
        for row in conn.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table'")
        )
    }
    if "wrap_edition" in tables:
        editions = conn.execute(text(
            "SELECT e.id, e.edition_date, e.headline, e.summary, e.created_at, "
            "       t.slug AS track_slug, t.label AS track_label "
            "FROM wrap_edition e JOIN wrap_track t ON t.id = e.track_id "
            "ORDER BY e.edition_date, t.slug"
        )).mappings().all()

        for edition in editions:
            items = [
                dict(row)
                for row in conn.execute(
                    text(
                        "SELECT kind, title, body, so_what, sources, vote, comment "
                        "FROM wrap_item WHERE edition_id = :id ORDER BY sort_order, id"
                    ),
                    {"id": edition["id"]},
                ).mappings()
            ]
            for item in items:
                try:
                    item["sources"] = json.loads(item["sources"] or "[]")
                except (ValueError, TypeError):
                    item["sources"] = []

            notes: list[dict] = []
            if "wrap_feedback" in tables:
                for row in conn.execute(
                    text(
                        "SELECT f.comment, f.track_id FROM wrap_feedback f "
                        "WHERE f.edition_date = :date "
                        "  AND (f.track_id IS NULL OR f.track_id = "
                        "       (SELECT id FROM wrap_track WHERE slug = :slug))"
                    ),
                    {"date": edition["edition_date"], "slug": edition["track_slug"]},
                ).mappings():
                    notes.append({
                        "comment": row["comment"],
                        "scope": "this beat" if row["track_id"] else "the whole day",
                    })

            body = _wrap_post_body(dict(edition), items, notes)
            title = edition["headline"] or f"{edition['track_label']} — {edition['edition_date']}"
            conn.execute(
                text(
                    "INSERT INTO post (title, body, tags, source, external_id, "
                    "                  created_at, updated_at) "
                    "VALUES (:title, :body, :tags, :source, :external_id, "
                    "        :created_at, :created_at) "
                    "ON CONFLICT(external_id) DO NOTHING"
                ),
                {
                    "title": title,
                    "body": body,
                    "tags": json.dumps(["daily-wrap", edition["track_slug"]]),
                    "source": "dailywrap-scout",
                    "external_id": f"wrap:{edition['track_slug']}:{edition['edition_date']}",
                    # Filed under when it was WRITTEN, so the feed still reads
                    # in order. An edition old enough to predate the column
                    # falls back to its own date, which is the thing that
                    # column was standing in for anyway.
                    "created_at": edition["created_at"] or f"{edition['edition_date']} 12:00:00",
                },
            )
        log.info("converted %s wrap editions into posts", len(editions))

    # Children before parents, so a foreign key can never block a drop.
    for table in ("wrap_item", "wrap_feedback", "wrap_edition", "wrap_track"):
        conn.execute(text(f"DROP TABLE IF EXISTS {table}"))

    conn.execute(text("DELETE FROM section WHERE slug = 'daily-wrap'"))
    # The wrap page's own unread badge counter; nothing reads it now.
    conn.execute(text("DELETE FROM kv_setting WHERE key = 'wrap_last_seen'"))


def _v18_nas_multi_host(conn: Connection) -> None:
    """One host with a list of shares becomes a list of hosts with one share
    each.

    The old shape assumed every share was on the same box behind the same
    login, which is only true until you own two NASes. Each share in the old
    list therefore becomes its own entry -- same host, same credentials, so
    nothing changes about what any of them can reach -- and the old default
    share stays first, which is what every link and every pinned folder written
    before today still means.

    The password comes along to each of them. It is one credential today; that
    it is now stored per entry is what lets the second box have a different one.
    """
    row = conn.execute(
        text("SELECT value FROM kv_setting WHERE key = 'nas_smb'")
    ).scalar()
    if not row:
        return
    old = json.loads(row) if isinstance(row, str) else row
    if not isinstance(old, dict) or "hosts" in old:
        return  # already converted, or nothing recognisable to convert

    host = str(old.get("host") or "")
    names = [str(s) for s in (old.get("shares") or []) if str(s).strip()]
    default = str(old.get("share") or "")
    if default and default in names:
        names.remove(default)
    if default:
        names.insert(0, default)
    if not host or not names:
        return

    entries, ids = [], []
    for i, share in enumerate(names, start=1):
        entry_id = f"h{i}"
        ids.append(entry_id)
        entries.append({
            "id": entry_id,
            # With one share the box's own name is the useful label; with
            # several, the share name is the only thing that tells them apart.
            "name": host if len(names) == 1 else share,
            "host": host,
            "share": share,
            "root": str(old.get("root") or ""),
            "username": str(old.get("username") or ""),
            "domain": str(old.get("domain") or ""),
            "port": int(old.get("port") or 445),
            "default_path": str(old.get("default_path") or ""),
        })

    conn.execute(
        text("UPDATE kv_setting SET value = :v WHERE key = 'nas_smb'"),
        {"v": json.dumps({"v": 2, "hosts": entries})},
    )

    secret = conn.execute(
        text("SELECT value FROM kv_setting WHERE key = 'nas_smb_secret'")
    ).scalar()
    if secret:
        old_secret = json.loads(secret) if isinstance(secret, str) else secret
        token = (old_secret or {}).get("token")
        if token:
            conn.execute(
                text("UPDATE kv_setting SET value = :v WHERE key = 'nas_smb_secret'"),
                {"v": json.dumps({"v": 2, "tokens": {i: token for i in ids}})},
            )
    log.info("NAS config: 1 host + %s share(s) -> %s entries", len(names), len(entries))


def _v19_notes_files_tag(conn: Connection) -> None:
    """Backfill the machine-managed `files` tag onto every note it now
    belongs to, using the exact rule that governs it on every write going
    forward (see notes_svc.reconcile_files_tag): present iff the body links
    at least one /media/ attachment.

    Data-only -- no column to add, `tags` already exists -- so this just
    walks every note, archived included, and applies that one shared rule
    function rather than re-deriving the "has attachments" logic here.
    Idempotent: a note whose tag is already correct is left untouched, so a
    second run (a container restart, say) writes nothing.
    """
    from app.services.notes import reconcile_files_tag

    rows = conn.execute(text("SELECT id, body, tags FROM note")).all()
    for note_id, body, tags_raw in rows:
        current = json.loads(tags_raw) if isinstance(tags_raw, str) else (tags_raw or [])
        if not isinstance(current, list):
            current = []
        fixed = reconcile_files_tag(body or "", current)
        if fixed != current:
            conn.execute(
                text("UPDATE note SET tags = :t WHERE id = :nid"),
                {"t": json.dumps(fixed), "nid": note_id},
            )


def _v20_note_reminders(conn: Connection) -> None:
    """note.remind_at / note.remind_sent_at, for a reminder that pushes over
    ntfy when it comes due (see notes_svc.due_reminders_tick).

    Both additive and nullable -- a note with no reminder is the state every
    existing row is already in, so there is nothing to backfill, only the
    two ALTERs create_all() cannot do for a table that already exists.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    for column, ddl in (
        ("remind_at", "ALTER TABLE note ADD COLUMN remind_at DATETIME"),
        ("remind_sent_at", "ALTER TABLE note ADD COLUMN remind_sent_at DATETIME"),
    ):
        if column not in existing:
            conn.execute(text(ddl))


def _v21_retire_situation_room(conn: Connection) -> None:
    """Drop the Situation Room nav entry, by request.

    It was a kind="link" section pointing at an external dashboard; the owner
    asked for the menu row to go. The link-section MACHINERY stays -- only
    this row leaves. Bootstrap never deletes rows (it only inserts and
    reasserts titles), so removing the seed alone would leave the live row in
    every existing install; this is the half that actually takes it off the
    menu. Idempotent: deleting a row that is already gone deletes nothing.
    """
    conn.execute(text("DELETE FROM section WHERE slug = 'situation-room' AND kind = 'link'"))


def _v22_note_templates(conn: Connection) -> None:
    """note.is_template, for the templates library.

    Additive and boolean, defaulted to 0/false -- every existing note is
    already an ordinary note, so there is nothing to backfill, only the one
    ALTER create_all() cannot do for a table that already exists. Guarded
    the same way v20's two columns are: idempotent against a second run.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    if "is_template" not in existing:
        conn.execute(text("ALTER TABLE note ADD COLUMN is_template BOOLEAN DEFAULT 0"))


def _v23_note_sort_position(conn: Connection) -> None:
    """note.sort_position, for "My order" -- the wall's other sort, next to
    the default "Date". See services/notes.py::list_notes' `order` parameter
    and reorder_note() for what actually reads and writes it.

    Additive and nullable like v20's reminder columns, but this one also
    BACKFILLS in the same migration: an owner who has never touched the new
    toggle should find "My order" already looks exactly like the wall they
    were just reading, not a shuffle. The backfill walks every note this
    feature will ever order -- active, non-template, same as
    list_notes()'s own default filters -- in exactly the order the wall's
    DEFAULT ("date") query already sorts them (pinned DESC, created_at DESC,
    id DESC; mirrored here rather than re-derived, per list_notes() itself)
    and assigns ascending positions REORDER_GAP apart, the exact spacing
    reorder_note() and create_note() both assume is there.
    WHERE sort_position IS NULL on the UPDATE is what makes a second run
    idempotent -- a value this already set is never overwritten.
    """
    from app.services.notes import REORDER_GAP

    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    if "sort_position" not in existing:
        conn.execute(text("ALTER TABLE note ADD COLUMN sort_position INTEGER"))

    rows = conn.execute(text(
        "SELECT id FROM note WHERE archived = 0 AND is_template = 0 "
        "ORDER BY pinned DESC, created_at DESC, id DESC"
    )).all()
    for i, (note_id,) in enumerate(rows):
        conn.execute(
            text(
                "UPDATE note SET sort_position = :p "
                "WHERE id = :nid AND sort_position IS NULL"
            ),
            {"p": (i + 1) * REORDER_GAP, "nid": note_id},
        )


def _v24_section_custom_title(conn: Connection) -> None:
    """section.custom_title, for the Menu options rename.

    Additive and nullable like v20's reminder columns -- every existing row is
    already un-renamed, so there is nothing to backfill, only the one ALTER
    create_all() cannot do for a table that already exists. Guarded the same
    way v22's is_template is: idempotent against a second run. See
    app/models.py::Section.display_title for the read side, and
    app/bootstrap.py's own note for why seed() must never touch this column.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(section)"))}
    if "custom_title" not in existing:
        conn.execute(text("ALTER TABLE section ADD COLUMN custom_title VARCHAR(128)"))


def _v25_section_hidden(conn: Connection) -> None:
    """section.hidden, for Menu options' Show checkbox going GLOBAL.

    v24 gave the app a per-row rename column; this is the same shape for the
    checkbox next to it, which used to write a per-device cookie
    (device_svc's `hidden_sections`) and now writes here instead -- "hide
    Weather" is meant to hide it for whoever opens the dashboard, not just the
    browser that clicked the box. Additive with a default of False, so every
    existing row keeps showing for everyone, which is the same behavior it
    already had -- there is nothing to backfill. Guarded against a second run
    the same way v24's custom_title is. See app/models.py::Section.hidden and
    app/routers/ui.py::ui_toggle_menu_visibility for the read/write sides.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(section)"))}
    if "hidden" not in existing:
        conn.execute(
            text("ALTER TABLE section ADD COLUMN hidden BOOLEAN NOT NULL DEFAULT 0")
        )


def _v26_social_posts(conn: Connection) -> None:
    """Posts becomes a social feed: author/parent/root/pinned/reply_count on
    `post`, `bio` on `actor`, and an Actor for every distinct `post.source`
    that never had one -- see app/services/actors.py::clean_handle for the
    exact normalization rule.

    `reaction`, `mention` and `inbox_item` are new TABLES, which create_all()
    handles on its own (see run_migrations) -- this only has to do the
    ALTERs create_all() can't do to a table that already exists, plus the
    data backfill.

    Idempotent by construction: the ALTERs guard on PRAGMA table_info like
    every other one in this file, the indexes use IF NOT EXISTS, and the
    backfill query itself only selects sources with `author_id IS NULL` --
    once every post has an author, a second run finds nothing left to do.
    root_id needs no backfill: a post that predates replies existing has no
    parent, and "a root's own root_id is NULL" (see models.py::Post) is
    already the column's default.
    """
    from app.services.actors import clean_handle

    existing_post = {r[1] for r in conn.execute(text("PRAGMA table_info(post)"))}
    for column, ddl in (
        ("author_id", "ALTER TABLE post ADD COLUMN author_id INTEGER"),
        ("parent_id", "ALTER TABLE post ADD COLUMN parent_id INTEGER"),
        ("root_id", "ALTER TABLE post ADD COLUMN root_id INTEGER"),
        ("pinned", "ALTER TABLE post ADD COLUMN pinned BOOLEAN DEFAULT 0"),
        ("reply_count", "ALTER TABLE post ADD COLUMN reply_count INTEGER DEFAULT 0"),
    ):
        if column not in existing_post:
            conn.execute(text(ddl))

    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_parent_id ON post (parent_id)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_root_id ON post (root_id)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_post_author_id ON post (author_id)"))

    existing_actor = {r[1] for r in conn.execute(text("PRAGMA table_info(actor)"))}
    if "bio" not in existing_actor:
        conn.execute(text("ALTER TABLE actor ADD COLUMN bio TEXT"))

    # One Actor per distinct source still missing an author. Two sources that
    # clean_handle() collapses to the same handle (e.g. "Research Scout" and
    # "research-scout") correctly land on the SAME actor -- get-or-create by the
    # cleaned handle, not by the raw source string.
    sources = [
        row[0]
        for row in conn.execute(text(
            "SELECT DISTINCT source FROM post "
            "WHERE source IS NOT NULL AND author_id IS NULL"
        ))
    ]
    for source in sources:
        handle = clean_handle(source)
        actor_id = conn.execute(
            text("SELECT id FROM actor WHERE handle = :h"), {"h": handle}
        ).scalar_one_or_none()
        if actor_id is None:
            conn.execute(
                text(
                    "INSERT INTO actor (handle, display_name, kind, created_at) "
                    "VALUES (:h, :d, 'agent', CURRENT_TIMESTAMP)"
                ),
                {"h": handle, "d": source},
            )
            actor_id = conn.execute(
                text("SELECT id FROM actor WHERE handle = :h"), {"h": handle}
            ).scalar_one()
        conn.execute(
            text("UPDATE post SET author_id = :aid WHERE source = :src AND author_id IS NULL"),
            {"aid": actor_id, "src": source},
        )


def _v27_projects(conn: Connection) -> None:
    """Projects: note.kind, plus project/bucket/project_item/item_dependency.

    `project`, `bucket`, `project_item` and `item_dependency` are new TABLES,
    which create_all() handles on its own (see run_migrations) -- this only
    has to do the one ALTER create_all() can't do to `note`, which already
    exists.

    Additive with a server-side default of 'note': every row that predates
    Projects existing is already an ordinary note, and SQLite backfills a
    DEFAULT for every existing row on an ADD COLUMN for free, so there is no
    separate UPDATE to run. Guarded the same way every other single-column
    ALTER in this file is: idempotent against a second run.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    if "kind" not in existing:
        conn.execute(
            text("ALTER TABLE note ADD COLUMN kind VARCHAR(16) NOT NULL DEFAULT 'note'")
        )
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_note_kind ON note (kind)"))


def _v28_bookmark_icon(conn: Connection) -> None:
    """bookmark.icon / bookmark.icon_checked_at, for cached favicons (see
    services/bookmarks.py's icon-fetch tick).

    Both additive and nullable -- an existing bookmark has no favicon yet
    either way, so there is nothing to backfill, only the two ALTERs
    create_all() cannot do for a table that already exists. Guarded the same
    way v20's two columns are: idempotent against a second run.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(bookmark)"))}
    for column, ddl in (
        ("icon", "ALTER TABLE bookmark ADD COLUMN icon VARCHAR(128)"),
        ("icon_checked_at", "ALTER TABLE bookmark ADD COLUMN icon_checked_at DATETIME"),
    ):
        if column not in existing:
            conn.execute(text(ddl))


def _v29_performance_indexes(conn: Connection) -> None:
    """Two composite indexes the 10B perf audit's own measurements justified
    (see tools/perf/measure.py and tests/test_phase139_performance.py):

    `post.root_id` already had its own single-column index (the FK), which
    answers "does this reply belong to that thread" -- but services/posts.py
    ::thread() and ::replies_preview_for() both filter on root_id AND order
    by created_at, and a single-column index can satisfy the filter but still
    leaves SQLite sorting the matches itself. The composite lets it walk the
    index in order instead.

    `project_item.bucket_id` has the same story: board()'s own per-bucket
    `sorted(live, key=lambda i: i.position)` (Python, over rows already
    fetched) doesn't need this, but move_item()'s own sibling query
    (`WHERE bucket_id = :b ORDER BY position`) does, and that one runs on
    every single drag.

    `CREATE INDEX IF NOT EXISTS` -- idempotent against a second run, the same
    convention _v27_projects' own index uses.
    """
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_post_root_created ON post (root_id, created_at)")
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_project_item_bucket_position "
            "ON project_item (bucket_id, position)"
        )
    )


def _v30_notification_columns(conn: Connection) -> None:
    """notification.status/reason/attempts/error/sent_at -- whatever a long-lived
    install's table is still missing from the current Notification model.

    `notification` predates this migration file (it shipped in the v1.2.0
    baseline, back when notify() had fewer fields and listing-scoped alerts
    were still a thing), and unlike every table below it was never once
    touched by an ALTER here -- create_all() only creates tables that don't
    exist yet, so a host whose `notification` table was laid down before a
    column was added to the model has carried the gap in silence ever since.
    Silence, that is, until something tries to INSERT a row with that column
    populated: `notify()`'s own INSERT is best-effort and swallows its own
    exception (see services/notify.py), but that INSERT isn't flushed inside
    notify()'s try -- it lands in the same transaction as the post that
    triggered it, so a missing column there took the whole request down with
    it. Every `@owner` mention or reply calls notify(); nothing else does, so
    the failure mode looked like "mentioning the owner breaks posts" when it was
    really "this table has drifted from its model."
    ('sent_at' can, in principle, already be there too; introspection covers
    the whole model rather than guessing which subset survived on any given
    host.)
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(notification)"))}
    for column, ddl in (
        ("channel", "ALTER TABLE notification ADD COLUMN channel VARCHAR(32) DEFAULT 'ntfy'"),
        ("target", "ALTER TABLE notification ADD COLUMN target TEXT"),
        ("title", "ALTER TABLE notification ADD COLUMN title TEXT"),
        ("body", "ALTER TABLE notification ADD COLUMN body TEXT"),
        # SQLite can't ADD a NOT NULL column without a default; "pending" matches
        # the model's own Python-side default for a fresh row.
        ("status", "ALTER TABLE notification ADD COLUMN status VARCHAR(16) DEFAULT 'pending'"),
        ("reason", "ALTER TABLE notification ADD COLUMN reason VARCHAR(64)"),
        ("attempts", "ALTER TABLE notification ADD COLUMN attempts INTEGER DEFAULT 0"),
        ("error", "ALTER TABLE notification ADD COLUMN error TEXT"),
        ("created_at", "ALTER TABLE notification ADD COLUMN created_at DATETIME"),
        ("sent_at", "ALTER TABLE notification ADD COLUMN sent_at DATETIME"),
    ):
        if column not in existing:
            conn.execute(text(ddl))


def _v31_notes_shelved(conn: Connection) -> None:
    """note.shelved + note.shelved_at, for the owner's own "put this away" archive
     -- a SEPARATE state from `archived`/`archived_at`, which is
    Trash and has been since v10 (see Note.shelved's own docstring in
    models.py for the full "one note, exactly one of three states" story).

    No data to move: `archived`/`archived_at` already meant Trash before this
    slice touched anything, and this slice never changes what they mean --
    every note "already archived today" (the phrase the owner and the person
    building this agreed on) is a note with `archived=True`, and it reads as
    trashed after this migration for exactly the same reason it read that
    way before it: nothing about that column changed. The two new columns
    default to False/NULL for every existing row, which is correct for a
    trashed row (it was never shelved) and for a live one (nothing to
    migrate) alike -- so this is a schema-only ALTER, not a backfill.

    `PRAGMA table_info` gate, same idempotent-against-a-second-run shape as
    every other ALTER in this file.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(note)"))}
    if "shelved" not in existing:
        # SQLite can't ADD a NOT NULL column without a default; "0" matches
        # the model's own Python-side default=False for a fresh row.
        conn.execute(text("ALTER TABLE note ADD COLUMN shelved BOOLEAN NOT NULL DEFAULT 0"))
    if "shelved_at" not in existing:
        conn.execute(text("ALTER TABLE note ADD COLUMN shelved_at DATETIME"))


def _v32_one_key_per_actor(conn: Connection) -> None:
    """One active API key per identity (v1.41, slice 15A). `device_assignment`
    is a new TABLE and comes from create_all(); the only data move here is
    the one-shot collapse the new rule needs on an install that minted
    several keys for the same actor back when that was allowed.

    For every actor holding MORE than one active key: keep the one most
    recently used (falling back to most recently created -- a key that has
    never been used is the one least likely to be sitting in some agent's
    config), revoke the rest with a revoked_at of now, and log each decision
    by prefix so the person upgrading can see which credential just stopped
    working. Nothing else: handles are untouched, no device is assigned to
    anyone, and already-revoked rows are left where they are (create_key()
    clears an actor's older dead keys on its next rotation, and
    delete_revoked() still exists for a one-off sweep).

    Idempotent by construction -- a second run finds no actor with two
    active keys and does nothing.
    """
    rows = conn.execute(text(
        "SELECT id, actor_id, prefix, last_used_at, created_at FROM api_key "
        "WHERE revoked_at IS NULL ORDER BY actor_id, id"
    )).all()
    by_actor: dict[int, list] = {}
    for row in rows:
        by_actor.setdefault(row[1], []).append(row)
    for actor_id, keys in by_actor.items():
        if len(keys) < 2:
            continue
        # SQLite stores these as ISO-8601 text, which sorts correctly as
        # strings -- and a NULL last_used_at (never used) sorts below any
        # real timestamp, which is exactly the fallback order wanted.
        keep = max(keys, key=lambda r: ((r[3] or ""), (r[4] or ""), r[0]))
        for row in keys:
            if row[0] == keep[0]:
                continue
            conn.execute(
                text("UPDATE api_key SET revoked_at = CURRENT_TIMESTAMP WHERE id = :id"),
                {"id": row[0]},
            )
            log.info(
                "v32: actor %s held %d active keys; revoked %s, kept %s",
                actor_id, len(keys), row[2], keep[2],
            )


def _v33_mobile_pinned(conn: Connection) -> None:
    """section.mobile_pinned, for the phone bottom bar's fixed tabs (slice 17C).

    Additive, default True on the model -- but unlike `hidden`, this one DOES
    need a backfill, because "everyone gets a tab" is wrong the moment there
    are more than a handful of sections: the whole point is a bar that fits
    on a 375px screen. Only runs the backfill the first time the column is
    added; if it already existed (a second run, or an install that already
    has it), leave whatever Settings has since set alone -- overwriting a
    person's own pin choices on every boot would be its own bug.

    Backfill: pin `overview` and `settings` (always on the bar, enforced in
    app/routers/ui.py::ui_toggle_menu_phone, not just here) plus the first
    FOUR other non-hidden sections ordered by sort_order, so an upgraded
    install's bar shows the same handful of tabs it always did, with anything
    past that living behind More instead of scrolling the bar sideways.
    Hidden sections are never pinned -- they don't appear in the nav at all.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(section)"))}
    if "mobile_pinned" in existing:
        return
    conn.execute(
        text("ALTER TABLE section ADD COLUMN mobile_pinned BOOLEAN NOT NULL DEFAULT 1")
    )
    # Unpin everything first, then re-pin the set that should show by default.
    conn.execute(text("UPDATE section SET mobile_pinned = 0"))
    conn.execute(text(
        "UPDATE section SET mobile_pinned = 1 WHERE slug IN ('overview', 'settings')"
    ))
    others = conn.execute(text(
        "SELECT id FROM section WHERE slug NOT IN ('overview', 'settings') "
        "AND hidden = 0 ORDER BY sort_order, id LIMIT 4"
    )).all()
    for row in others:
        conn.execute(
            text("UPDATE section SET mobile_pinned = 1 WHERE id = :id"),
            {"id": row[0]},
        )


def _v34_note_wall_index(conn: Connection) -> None:
    """The exact three-column filter the notes wall's own query runs on
    every /notes load (services/notes.py::list_notes, `WHERE kind = :kind
    AND archived = :archived AND shelved = :shelved`) -- only ix_note_kind
    (kind alone) existed before this. At this app's actual scale (a personal
    LAN install) the missing index has never shown up in the measured
    /notes numbers (see tools/perf/measure.py), but audit finding d-P3
    flagged it as the exact combination worth pinning with a real index
    rather than leaving it to a full-table boolean scan forever.

    `CREATE INDEX IF NOT EXISTS` -- idempotent against a second run, same
    convention _v29_performance_indexes' own indexes use.
    """
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_note_kind_archived_shelved "
            "ON note (kind, archived, shelved)"
        )
    )


def _v35_list_board_trashed(conn: Connection) -> None:
    """list_board.trashed_at, so a list's own "Delete" moves it to a Trash
    (recoverable, purged after Settings -> Trash's own retention) instead of
    the window.confirm'd hard delete it used to be -- same "add a `_at`
    column, no data to move" shape as `_v31_notes_shelved` above. Every
    existing board already has `trashed_at IS NULL` for free once the column
    exists (a fresh nullable column defaults to NULL, correct for a board
    that's never been trashed under the new rule), so this is schema-only.

    `PRAGMA table_info` gate, same idempotent-against-a-second-run shape
    every ALTER in this file uses.
    """
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(list_board)"))}
    if "trashed_at" not in existing:
        conn.execute(text("ALTER TABLE list_board ADD COLUMN trashed_at DATETIME"))



def _v37_project_col_width(conn: Connection) -> None:
    """project.col_width ("narrow"/"normal"/"wide"/"xwide"), the Board's column
    width moved from a per-device localStorage value to a saved project
    setting. Every existing board keeps "normal" via the column default.
    `PRAGMA table_info` gate, same idempotent shape as the ALTERs above."""
    existing = {r[1] for r in conn.execute(text("PRAGMA table_info(project)"))}
    if "col_width" not in existing:
        conn.execute(text("ALTER TABLE project ADD COLUMN col_width VARCHAR(8) NOT NULL DEFAULT 'normal'"))


def _v36_recent_open(conn: Connection) -> None:
    """recent_open, the homepage feed's "last opened" ledger (services/recent.py).
    create_all() has already made the table by the time migrations run (it is
    a new table, not a new column), so this only guarantees it for a caller
    that runs a migration in isolation -- `checkfirst` makes it a no-op
    otherwise. Nothing to backfill: an item never opened simply falls back to
    its own updated_at in the feed."""
    Base.metadata.tables["recent_open"].create(conn, checkfirst=True)


def _v38_owner_handle(conn: Connection) -> None:
    """Record which actor is the owner (kv_setting['owner_handle']): the
    earliest-created human actor. Idempotent: an existing marker is kept, and
    a database with no human actor (bootstrap seeds one later) is left alone."""
    have = conn.execute(
        text("SELECT 1 FROM kv_setting WHERE key = 'owner_handle'")
    ).first()
    if have is not None:
        return
    handle = conn.execute(
        text("SELECT handle FROM actor WHERE kind = 'human' ORDER BY id LIMIT 1")
    ).scalar_one_or_none()
    if handle is None:
        return
    conn.execute(
        text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            "VALUES ('owner_handle', :v, CURRENT_TIMESTAMP)"
        ),
        {"v": json.dumps(handle)},
    )


MIGRATIONS: list[tuple[int, str, Callable[[Connection], None]]] = [
    (2, "agent verdict/reason/flags on listing, notify on category",
     _v2_agent_judgment_and_notify),
    (3, "storm_snapshot.cone_image_url", _v3_storm_cone_image),
    (4, "marketplace categories -> email-fed; FB queries -> origin=email",
     _v4_marketplace_email_fed),
    (5, "marketplace + trucks sections merge into one shopping section",
     _v5_merge_shopping),
    (6, "real estate categories require a photo on new listings",
     _v6_realestate_requires_image),
    (7, "wrap_item feedback columns (vote/comment/item_key)", _v7_wrap_item_feedback),
    (8, "overview -> Dashboard; api-docs leaves the sidebar", _v8_dashboard_and_docs_link),
    (9, "jobs + notes sections (tables come from create_all)", _v9_jobs_and_notes),
    (10, "note.archived_at, for the 30-day undo window", _v10_note_archived_at),
    (11, "retire shopping/realestate/jobs and drop their tables",
     _v11_retire_listings_and_jobs),
    (12, "the AI Posts section (post table comes from create_all)", _v12_ai_posts),
    (13, "the Files section (NAS browser; state lives in kv_setting)", _v13_files_section),
    (14, "note_asset.trashed_at + the archive retention setting",
     _v14_asset_trash_and_retention),
    (15, "note.color, for the ring around a note", _v15_note_colour),
    (16, "link_preview, the card cache for links in a note", _v16_link_preview),
    (17, "retire the briefing section; its editions become AI Posts", _v17_wrap_becomes_posts),
    (18, "NAS config: one host with many shares -> many hosts, one share each",
     _v18_nas_multi_host),
    (19, "notes with attachments gain the files tag", _v19_notes_files_tag),
    (20, "note.remind_at + note.remind_sent_at, for reminders over ntfy",
     _v20_note_reminders),
    (21, "retire the Situation Room link section", _v21_retire_situation_room),
    (22, "note.is_template, for the notes templates library", _v22_note_templates),
    (23, "note.sort_position + backfill, for \"My order\"", _v23_note_sort_position),
    (24, "section.custom_title, for renaming a menu entry", _v24_section_custom_title),
    (25, "section.hidden, for Menu options' Show checkbox going global",
     _v25_section_hidden),
    (26, "posts becomes a social feed: author/parent/root/pinned/reply_count, "
         "actor.bio, and an Actor backfilled per post.source",
     _v26_social_posts),
    (27, "note.kind, for project items (project/bucket/project_item/"
         "item_dependency tables come from create_all)",
     _v27_projects),
    (28, "bookmark.icon + icon_checked_at, for cached favicons", _v28_bookmark_icon),
    (29, "post(root_id, created_at) + project_item(bucket_id, position), "
         "composite indexes the 10B perf audit's own measurements justified",
     _v29_performance_indexes),
    (30, "notification's missing status/reason/attempts/error/sent_at columns "
         "on installs whose table predates them",
     _v30_notification_columns),
    (31, "note.shelved + note.shelved_at, the owner's own archive separate from Trash "
         "",
     _v31_notes_shelved),
    (32, "one active API key per actor: collapse extras to the most recently "
         "used (device_assignment table comes from create_all)",
     _v32_one_key_per_actor),
    (33, "section.mobile_pinned, backfilled to overview/settings plus the "
         "first four other sections so the phone bar looks like it always did",
     _v33_mobile_pinned),
    (34, "ix_note_kind_archived_shelved, the notes wall's own three-column filter",
     _v34_note_wall_index),
    (35, "list_board.trashed_at, so deleting a list moves it to Trash instead "
         "of a window.confirm'd hard delete",
     _v35_list_board_trashed),
    (36, "recent_open, the homepage feed's per-item last-opened time",
     _v36_recent_open),
    (37, "project.col_width, the board's column width as a saved project setting",
     _v37_project_col_width),
    (38, "kv_setting['owner_handle'], the earliest human actor",
     _v38_owner_handle),
]


def _read_version(conn: Connection) -> int | None:
    """The stamped schema version, or None when no marker row exists.

    An unparsable marker raises instead of reading as "no marker": a damaged
    value on a database full of data must stop the boot, not be mistaken for a
    brand-new install."""
    row = conn.execute(
        text("SELECT value FROM kv_setting WHERE key = 'schema_version'")
    ).scalar_one_or_none()
    if row is None:
        return None
    try:
        return int(json.loads(row) if isinstance(row, str) else row)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            f"kv_setting['schema_version'] is unreadable ({row!r}). Refusing to "
            "start rather than guess which migrations have already run. Repair: "
            "set that row's value to the schema version this database is really "
            "at (e.g. UPDATE kv_setting SET value = '35' WHERE key = "
            "'schema_version'), or restore a backup."
        ) from exc


def _write_version(conn: Connection, version: int) -> None:
    conn.execute(
        text(
            "INSERT INTO kv_setting (key, value, updated_at) "
            "VALUES ('schema_version', :v, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = :v, updated_at = CURRENT_TIMESTAMP"
        ),
        {"v": json.dumps(version)},
    )


# Tables only a database somebody has actually used would have. Their presence
# without a version marker means the marker was lost, not that the DB is new.
_USER_DATA_TABLES = frozenset({
    "note", "post", "bookmark", "actor", "project", "list_board", "api_key",
})

PRE_MIGRATION_PREFIX = "pre-migration-v"
PRE_MIGRATION_KEEP = 5


def _snapshot_before_migrating(engine, current: int, target: int) -> str | None:  # noqa: ANN001
    """Copy the database to <data dir>/backups/ before a migration touches it.

    Uses sqlite3's backup API, which is consistent under WAL (a plain file copy
    could miss the -wal contents). Returns the snapshot path, or None for an
    in-memory database. Raises if the snapshot can't be written: migrating
    without a backup is the one thing this exists to prevent.
    """
    db_path = engine.url.database
    if not db_path or db_path == ":memory:" or db_path.startswith("file::memory:"):
        return None
    backups = os.path.join(os.path.dirname(os.path.abspath(db_path)), "backups")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest_path = os.path.join(
        backups, f"{PRE_MIGRATION_PREFIX}{current}-to-v{target}-{stamp}.db"
    )
    try:
        os.makedirs(backups, exist_ok=True)
        raw = engine.raw_connection()
        try:
            dest = sqlite3.connect(dest_path)
            try:
                raw.driver_connection.backup(dest)
            finally:
                dest.close()
        finally:
            raw.close()
    except Exception as exc:
        try:
            os.remove(dest_path)
        except OSError:
            pass
        raise RuntimeError(
            f"Could not take the pre-migration backup of {db_path} "
            f"(v{current} -> v{target}): {exc}. Refusing to migrate without one."
        ) from exc
    log.info("pre-migration snapshot written to %s", dest_path)

    # Keep only the newest few; the prefix check leaves anything else alone.
    old = sorted(
        f for f in os.listdir(backups)
        if f.startswith(PRE_MIGRATION_PREFIX) and f.endswith(".db")
    )
    # Oldest first by the UTC stamp at the end of the name (the version digits
    # earlier in it would sort v10 before v9).
    old.sort(key=lambda n: n.rsplit("-", 1)[-1])
    for name in old[:-PRE_MIGRATION_KEEP]:
        try:
            os.remove(os.path.join(backups, name))
        except OSError:
            log.warning("could not prune old snapshot %s", name)
    return dest_path


def run_migrations(engine) -> int:  # noqa: ANN001
    """Create missing tables, then apply forward migrations. Returns final version."""
    # Looked at BEFORE create_all, which would otherwise make every database
    # look populated: what was already here, and what version it says it is.
    existing = set(inspect(engine).get_table_names())
    current: int | None = None
    if "kv_setting" in existing:
        with engine.connect() as conn:
            current = _read_version(conn)

    if current is None and existing & _USER_DATA_TABLES:
        raise RuntimeError(
            "This database already holds data (tables: "
            f"{', '.join(sorted(existing & _USER_DATA_TABLES))}) but "
            "kv_setting['schema_version'] is missing. Refusing to start: "
            "guessing would either skip migrations it needs or re-run ones it "
            "doesn't. Repair: insert the right marker by hand (INSERT INTO "
            "kv_setting (key, value, updated_at) VALUES ('schema_version', "
            "'<the version this database was last run at>', CURRENT_TIMESTAMP)), "
            "or restore a backup."
        )

    if current is not None and current < SCHEMA_VERSION:
        _snapshot_before_migrating(engine, current, SCHEMA_VERSION)

    # create_all is additive and safe on an existing DB -- it only creates what's
    # missing, so it handles both first boot and newly-added tables.
    Base.metadata.create_all(engine)

    with engine.begin() as conn:
        current = _read_version(conn)
        if current is None:
            _write_version(conn, SCHEMA_VERSION)
            log.info("initialized schema at version %s", SCHEMA_VERSION)
            return SCHEMA_VERSION

        applied = current
        for version, description, fn in MIGRATIONS:
            if version <= current:
                continue
            log.info("applying migration %s: %s", version, description)
            fn(conn)
            applied = version

        if applied != current:
            _write_version(conn, applied)
        return applied
