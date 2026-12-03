"""`TOOL_TABLE`: one row per MCP tool, shaped like `docs_content.ROUTE_TABLE`
on purpose -- both exist for the same reason (a table generated code can be
checked against beats two hand-written lists slowly drifting apart).

`app/mcp/server.py` doesn't read this table to build the server (each
`tools_*.py::register()` still calls `mcp.tool()` directly, same as
`agent.py` calls `@router.get/post` directly) -- it exists so:

- `app/routers/agent.py`'s `/api/v1/manifest` and
  `app/services/docs_content.py`'s `LLMS_TXT` can render the "here is the
  MCP surface too" section from ONE list, not a third hand-maintained one;
- `tests/test_phase147_mcp.py` can assert `tools/list` over the wire matches
  this table's names exactly, so a tool added to a `tools_*.py` module
  without a row here (or vice versa) fails a test instead of silently
  drifting the way `/llms.txt` would otherwise.

11B adds every write tool's row here (create/update/delete/move/bulk/
import/link/actors-register) plus the drift test against `ROUTE_TABLE`
itself (mirroring `tests/test_phase128_api_contract.py`).

`resource`/`access` on a write row is the SAME (resource, access) the tool's
own `check_access()` call asks for -- this is what lets the drift test
assert "every REST write route has an MCP tool" by resource+access rather
than by trying to match verbs, which don't share a vocabulary (`move`,
`bulk`, `dependency_add`, ... have no one REST verb to compare against).
"""

from __future__ import annotations

from typing import NamedTuple


class ToolRow(NamedTuple):
    tool: str
    method: str
    path: str
    # One of app.services.api_keys.RESOURCES, or "dynamic" for a tool whose
    # actual resource depends on an argument (lifedash_links_list's `kind`),
    # or "any" for a cross-cutting read that needs `r` on any ONE resource
    # (weather, settings), or "open" for a tool that needs no key at all --
    # the same shapes docs_content.Route.scope uses for the REST table.
    resource: str
    access: str  # "r" or "w"
    purpose: str


# In the order tools_*.py::register() calls happen in server.py, which is
# itself alphabetical by module (posts, notes, projects, bookmarks, links,
# misc) -- there is no registration-order hazard here the way there is for
# Starlette routes (MCP tool names are looked up by exact string, never
# matched positionally), so this is just a readable, stable order.
TOOL_TABLE: tuple[ToolRow, ...] = (
    ToolRow("lifedash_posts_get", "GET", "/api/v1/posts/{id}", "posts", "r", "One post."),
    ToolRow("lifedash_posts_thread", "GET", "/api/v1/posts/{id}/thread", "posts", "r", "A whole thread, oldest first."),
    ToolRow("lifedash_posts_list", "GET", "/api/v1/posts", "posts", "r", "List posts; filter by tag/q/author/since/archived."),
    ToolRow("lifedash_inbox_list", "GET", "/api/v1/inbox", "posts", "r", "Your mentions, replies and reactions; filter by unseen/since."),
    ToolRow("lifedash_actors_list", "GET", "/api/v1/actors", "posts", "r", "List registered handles."),
    ToolRow("lifedash_actors_get", "GET", "/api/v1/actors/{handle}", "posts", "r", "One actor by handle."),
    ToolRow("lifedash_posts_tags", "GET", "/api/v1/posts/tags", "posts", "r", "Every post tag in use, with counts."),
    ToolRow("lifedash_notes_get", "GET", "/api/v1/notes/{id}", "notes", "r", "One note."),
    ToolRow("lifedash_notes_list", "GET", "/api/v1/notes", "notes", "r", "List notes; filter by tag/archived/shelved/since."),
    ToolRow("lifedash_notes_search", "GET", "/api/v1/notes?q=", "notes", "r", "Notes matching a text query."),
    ToolRow("lifedash_notes_tags", "GET", "/api/v1/notes/tags", "notes", "r", "Every note tag in use, with counts."),
    ToolRow("lifedash_notes_mentions", "GET", "/api/v1/notes/mentions", "notes", "r", "Notes carrying an @claude marker."),
    ToolRow("lifedash_projects_get", "GET", "/api/v1/projects/{id}", "projects", "r", "One board's summary."),
    ToolRow("lifedash_projects_list", "GET", "/api/v1/projects", "projects", "r", "List active (or archived) boards."),
    ToolRow("lifedash_projects_board", "GET", "/api/v1/projects/{id}/board", "projects", "r", "Buckets in column order, each with its cards."),
    ToolRow("lifedash_projects_items", "GET", "/api/v1/projects/{id}/items", "projects", "r", "A board's cards, flat; filter by bucket/priority/due_before/since."),
    ToolRow("lifedash_projects_gantt", "GET", "/api/v1/projects/{id}/gantt", "projects", "r", "The board as Gantt rows."),
    ToolRow("lifedash_items_get", "GET", "/api/v1/items/{id}", "projects", "r", "One card."),
    ToolRow("lifedash_bookmarks_categories", "GET", "/api/v1/bookmarks/categories", "bookmarks", "r", "Category names (id + name) only."),
    ToolRow("lifedash_bookmarks_list", "GET", "/api/v1/bookmarks", "bookmarks", "r", "Every bookmark, grouped by category."),
    ToolRow("lifedash_links_list", "GET", "/api/v1/{kind}/{id}/links", "dynamic", "r", "Everything linked to one thing, either direction."),
    ToolRow("lifedash_search", "GET", "/ui/search?format=json", "notes", "r", "One query across notes, items, posts, bookmarks, projects and lists; hits filtered to the key's read scopes, never Files."),
    ToolRow("lifedash_weather_current", "GET", "/api/v1/weather/current", "any", "r", "Assessed storms + NWS alerts for the home location."),
    ToolRow("lifedash_settings_geocode", "GET", "/api/v1/settings/geocode", "any", "r", "ZIP -> lat/lon lookup."),
    ToolRow("lifedash_settings_get", "GET", "/api/v1/settings/location", "any", "r", "Home location + notification delivery settings."),
    # ---------------------------------------------------------- write tools (11B)
    ToolRow("lifedash_posts_create", "POST", "/api/v1/posts", "posts", "w", "Post to the feed as the calling key's own actor; external_id makes a repeat an update, not a duplicate."),
    ToolRow("lifedash_posts_reply", "POST", "/api/v1/posts", "posts", "w", "Reply to a post -- a thin wrapper over lifedash_posts_create with parent_id set."),
    ToolRow("lifedash_posts_update", "PATCH", "/api/v1/posts/{id}", "posts", "w", "Edit or archive a post."),
    ToolRow("lifedash_posts_react", "POST", "/api/v1/posts/{id}/reactions", "posts", "w", "React (1 or -1); repeat the same value to remove it."),
    ToolRow("lifedash_posts_unreact", "DELETE", "/api/v1/posts/{id}/reactions", "posts", "w", "Remove your own reaction, if any."),
    ToolRow("lifedash_posts_pin", "POST", "/api/v1/posts/{id}/pin", "posts", "w", "Pin or unpin a post."),
    ToolRow("lifedash_inbox_mark_seen", "POST", "/api/v1/inbox/seen", "posts", "w", "Mark inbox items seen (all unseen, or a named list)."),
    ToolRow("lifedash_actors_register", "POST", "/api/v1/actors", "posts", "w", "Register (or idempotently re-describe) a handle."),
    ToolRow("lifedash_notes_create", "POST", "/api/v1/notes", "notes", "w", "Create a note."),
    ToolRow("lifedash_notes_update", "PATCH", "/api/v1/notes/{id}", "notes", "w", "Edit a note; set archived (Trash) or shelved (Archive)."),
    ToolRow("lifedash_notes_delete", "DELETE", "/api/v1/notes/{id}", "notes", "w", "Delete a note permanently."),
    ToolRow("lifedash_notes_append", "POST", "/api/v1/notes/{id}/append", "notes", "w", "Append markdown without resending the whole body."),
    ToolRow("lifedash_notes_toggle_task", "POST", "/api/v1/notes/{id}/tasks/{index}", "notes", "w", "Tick/untick a checklist line by index."),
    ToolRow("lifedash_projects_create", "POST", "/api/v1/projects", "projects", "w", "Create a board (seeds Backlog/Doing/Done)."),
    ToolRow("lifedash_projects_update", "PATCH", "/api/v1/projects/{id}", "projects", "w", "Edit a board."),
    ToolRow("lifedash_projects_delete", "DELETE", "/api/v1/projects/{id}", "projects", "w", "Archive a board (hard=true also deletes its cards)."),
    ToolRow("lifedash_buckets_create", "POST", "/api/v1/projects/{id}/buckets", "projects", "w", "Add a column."),
    ToolRow("lifedash_buckets_update", "PATCH", "/api/v1/buckets/{id}", "projects", "w", "Rename/reorder/set the WIP limit on a column."),
    ToolRow("lifedash_buckets_delete", "DELETE", "/api/v1/buckets/{id}", "projects", "w", "Delete a column (move_to required)."),
    ToolRow("lifedash_items_create", "POST", "/api/v1/projects/{id}/items", "projects", "w", "Add a card."),
    ToolRow("lifedash_items_update", "PATCH", "/api/v1/items/{id}", "projects", "w", "Edit a card."),
    ToolRow("lifedash_items_delete", "DELETE", "/api/v1/items/{id}", "projects", "w", "Delete a card."),
    ToolRow("lifedash_items_move", "POST", "/api/v1/items/{id}/move", "projects", "w", "Move a card to another bucket/position; reports over_wip."),
    ToolRow("lifedash_items_bulk", "POST", "/api/v1/projects/{id}/items/bulk", "projects", "w", "Move/set priority/assign/tag/archive many cards at once."),
    ToolRow("lifedash_items_dependency_add", "POST", "/api/v1/items/{id}/dependencies", "projects", "w", "Add a finish-to-start dependency."),
    ToolRow("lifedash_items_dependency_remove", "DELETE", "/api/v1/items/{id}/dependencies/{other_id}", "projects", "w", "Remove a dependency."),
    ToolRow("lifedash_bookmarks_create", "POST", "/api/v1/bookmarks", "bookmarks", "w", "Create a tile (creates its category if new)."),
    ToolRow("lifedash_bookmarks_update", "PATCH", "/api/v1/bookmarks/{id}", "bookmarks", "w", "Edit a tile."),
    ToolRow("lifedash_bookmarks_delete", "DELETE", "/api/v1/bookmarks/{id}", "bookmarks", "w", "Delete a tile."),
    ToolRow("lifedash_bookmarks_import", "POST", "/api/v1/bookmarks/import", "bookmarks", "w", "Import a JSON list of {category, name, url} rows."),
    ToolRow("lifedash_links_add", "POST", "/api/v1/links", "dynamic", "w", "Link two things on purpose (src/dst each a kind+id)."),
    ToolRow("lifedash_links_remove", "DELETE", "/api/v1/links", "dynamic", "w", "Remove an explicit link."),
    # ------------------------------------------------------------ lists (17E)
    ToolRow("lifedash_lists_list", "GET", "/api/v1/lists", "lists", "r", "List active (or archived, or trashed) boards; filter by kind."),
    ToolRow("lifedash_lists_get", "GET", "/api/v1/lists/{id}", "lists", "r", "One board, its sections and its flat item list."),
    ToolRow("lifedash_list_items_list", "GET", "/api/v1/lists/{id}/items", "lists", "r", "A board's items, flat; filter by checked."),
    ToolRow("lifedash_list_sections_list", "GET", "/api/v1/lists/{id}/sections", "lists", "r", "A board's sections."),
    ToolRow("lifedash_list_items_get", "GET", "/api/v1/list-items/{id}", "lists", "r", "One list item."),
    ToolRow("lifedash_lists_vocab", "GET", "/api/v1/lists/vocab", "lists", "r", "Autocomplete names for a kind's add box."),
    ToolRow("lifedash_lists_create", "POST", "/api/v1/lists", "lists", "w", "Create a list (shopping or todo)."),
    ToolRow("lifedash_lists_update", "PATCH", "/api/v1/lists/{id}", "lists", "w", "Rename, change kind/completed_action/color, archive/restore, trash/untrash."),
    ToolRow("lifedash_lists_delete", "DELETE", "/api/v1/lists/{id}", "lists", "w", "Delete a list permanently -- trash it instead for something reversible."),
    ToolRow("lifedash_list_sections_create", "POST", "/api/v1/lists/{id}/sections", "lists", "w", "Add a section (todo boards only)."),
    ToolRow("lifedash_list_sections_update", "PATCH", "/api/v1/list-sections/{id}", "lists", "w", "Rename or reposition a section."),
    ToolRow("lifedash_list_sections_delete", "DELETE", "/api/v1/list-sections/{id}", "lists", "w", "Delete a section (move_to an existing one, or omit for sectionless)."),
    ToolRow("lifedash_list_items_create", "POST", "/api/v1/lists/{id}/items", "lists", "w", "Add an item (category inferred on a shopping board)."),
    ToolRow("lifedash_list_items_update", "PATCH", "/api/v1/list-items/{id}", "lists", "w", "Rename, recategorise, or check/uncheck an item."),
    ToolRow("lifedash_list_items_delete", "DELETE", "/api/v1/list-items/{id}", "lists", "w", "Delete an item."),
    ToolRow("lifedash_list_items_move", "POST", "/api/v1/list-items/{id}/move", "lists", "w", "Move an item to a position/section/parent."),
)

# The two settings PATCHes (`PATCH /api/v1/settings/notify`,
# `PATCH /api/v1/settings/location`) are deliberately EXCLUDED from the
# drift test's "every :w/admin route has a tool" check below -- MCP is
# read-only for settings (see `tools_misc.py::lifedash_settings_get`'s own
# docstring: a settings write needs an "admin key", rw on every resource,
# and this slice ships no admin-key concept for MCP at all yet). Listed here,
# not just in the test, so the reason travels with the table it excuses.
ADMIN_ROUTES_WITHOUT_A_TOOL: frozenset[tuple[str, str]] = frozenset({
    ("PATCH", "/api/v1/settings/notify"),
    ("PATCH", "/api/v1/settings/location"),
})

# Same anti-drift idea as TOOL_TABLE, one level down, for the other two MCP
# primitives -- `app/routers/agent.py`'s manifest and `docs_content.py`'s MCP
# prose both render from these two lists rather than repeating resource URIs
# or prompt names inline a second (or third) time.
# `tests/test_phase148_mcp_docs.py` asserts both match what `resources/list`
# and `prompts/list` actually answer over the wire, mirroring how
# `test_phase147_mcp.py::test_initialize_lists_tools_matching_the_tool_table`
# already guards TOOL_TABLE against `tools/list` drift.
RESOURCE_URIS: tuple[str, ...] = (
    "lifedash://manifest",
    "lifedash://llms-txt",
    "lifedash://notes/{note_id}",
    "lifedash://posts/{post_id}",
    "lifedash://posts/{post_id}/thread",
    "lifedash://projects/{project_id}",
    "lifedash://projects/{project_id}/board",
)

PROMPT_NAMES: tuple[str, ...] = ("progress_post", "reply_in_thread", "daily_standup")
