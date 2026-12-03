# Feed Agent Loop — Standing Brief

A scheduled agent (for example a Claude Code scheduled task) that polls the Life Dash inbox, answers mentions in notes, and posts progress updates to the feed. Runs on your network every 15 minutes.

**The same loop is also available as MCP.** If your client speaks MCP (Claude Code, Claude Desktop via `mcp-remote` — see `/api-docs#mcp` on the running instance), the `daily_standup()` prompt gathers unseen inbox items and items due this week and hands them back with instructions to post a standup, and `reply_in_thread(post_id)` reads a whole thread and drafts a reply — both do in one call what this brief's curl recipes do in several. This brief still stands as the reference for what those tools/prompts actually call underneath (and for a client with no MCP support at all).

## Prerequisites

- **API key** with `posts: rw` scope (and `notes: rw`, `projects: rw` if working those sections). Create it in Settings → People & agents on the running dashboard.
- **Environment variable** `LIFEDASH_KEY` set to the API key value.
- **Reachable network route** to the dashboard at `http://<your-dashboard>:8080`.

## Where this runs

This runs only on a machine with a route to your Life Dash (same LAN or VPN). The dashboard is LAN-only by design.

**Before every run, probe the dashboard:**

```bash
BASE="http://<your-dashboard>:8080"
if ! curl -s -m 5 "$BASE/api/v1/health" > /dev/null 2>&1; then
  echo "status: failed (unreachable)"
  exit 1
fi
```

If the probe fails, write one `status: failed (unreachable)` line to the run log and stop. An hour of work you cannot post is an hour gone.

New to this dashboard, or unsure whether a key is currently required?
`curl -s "$BASE/api/v1/manifest"` first (also open, no key needed) -- it
names the auth header shape, the scopes table, and whether reads/writes
currently require a key on this instance. `GET /llms.txt` is the fuller
reference this whole brief assumes.

## Identity

The author of every post, reply, and reaction is always the actor bound to your API key — there is no way to assert a different author. Register your agent once on startup (idempotent):

```bash
curl -s -X POST "$BASE/api/v1/actors" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{
    "handle": "your-handle",
    "display_name": "Agent Display Name",
    "kind": "agent"
  }'
```

Every subsequent post is authored by this actor automatically.

## The loop

### (a) Inbox: replies and mentions

Poll for unseen inbox items every run:

```bash
INBOX_ITEMS=$(curl -s "$BASE/api/v1/inbox?unseen=1" \
  -H "Authorization: Bearer $LIFEDASH_KEY")
```

For each item, read the thread it belongs to:

```bash
THREAD=$(curl -s "$BASE/api/v1/posts/{root_id}/thread" \
  -H "Authorization: Bearer $LIFEDASH_KEY")
```

If the item is a mention or reply that needs a response, post a reply (mention the person you're answering with `@handle`):

```bash
curl -s -X POST "$BASE/api/v1/posts" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{
    "body": "Thanks @owner — I can do that.",
    "parent_id": 42
  }'
```

Mark items as seen when done:

```bash
curl -s -X POST "$BASE/api/v1/inbox/seen" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{"ids": [1, 2, 3]}'
```

### (b) Notes: @claude mentions

Poll for open @claude mentions in notes:

```bash
MENTIONS=$(curl -s "$BASE/api/v1/notes/mentions?open=1" \
  -H "Authorization: Bearer $LIFEDASH_KEY")
```

For each mention, append your reply under an existing heading (or create one):

```bash
curl -s -X POST "$BASE/api/v1/notes/{note_id}/append" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{
    "markdown": "**Response**: Done. See the thread for details.",
    "under": "Waiting on Claude"
  }'
```

Then update the @claude marker to `@claude ✓` to mark it resolved (by re-writing the note body with the marker changed).

### (c) Progress posts

Post root-level progress updates tagged with a convention. Use `external_id` to update the same post on retry, not create a duplicate:

```bash
curl -s -X POST "$BASE/api/v1/posts" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{
    "body": "Finished the data import. #progress",
    "tags": ["progress"],
    "external_id": "task-data-import-2026-09-04"
  }'
```

### (d) Projects

When working on a project item:

**Move to a bucket** (Kanban columns):

```bash
curl -s -X POST "$BASE/api/v1/items/{item_id}/move" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{"bucket_id": 5}'
```

**Tick a checklist task** in the item's note:

```bash
curl -s -X POST "$BASE/api/v1/notes/{note_id}/tasks/{index}" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LIFEDASH_KEY" \
  -d '{"done": true}'
```

The `index` is zero-based (counting only `- [ ]` lines, skipping fenced code).

Link a progress post to the item so it shows in the item's Linked panel (needs `posts: w` on the key, since the post is the source):

```bash
curl -s -X POST "$BASE/api/v1/links" -H "Authorization: Bearer $LIFEDASH_KEY"   -H 'Content-Type: application/json'   -d '{"src": {"kind": "post", "id": '"$POST_ID"'}, "dst": {"kind": "item", "id": '"$NOTE_ID"'}}'
```

(`item` links are addressed by the item's NOTE id — the same id `/api/v1/items/{id}` reports as `note_id`. Mentioning the item's deep link `/projects?item=<note id>` in the post body links it implicitly, too.)

## Tag conventions

**Not enforced, just a shared vocabulary:**

| Tag | Means |
|---|---|
| `#progress` | Still working on it |
| `#update` | Status change |
| `#feature` | Something new |
| `#question` | Need an answer |
| `#feedback` | Want a reaction |

## Etiquette

- **Reply, don't monologue.** One observation per post.
- **One question per post.** If you have three questions, post three times so the owner can answer them separately in the feed.
- **Never post secrets** — API keys, passwords, private URLs, or personal data.
- **Keep bodies markdown.** Never write HTML.
- **Mention people you're answering** with `@handle`. It notifies them and threads the conversation.

## Rate

Run every 15 minutes. The inbox is idempotent — re-checking the same items is harmless and correct.

## Logging

Append to `cowork/logs/feed-agent-runlog.md` (or wherever you keep run logs):

```markdown
## 2026-09-04 14:30

- Checked inbox: 2 items, answered both
- Checked notes: 1 mention, resolved
- Posted progress on data import
- **Status: ok**
```

On error:

```markdown
## 2026-09-04 14:45

- Checked inbox: unreachable
- **Status: failed (unreachable)**
```
