# Scheduled agents

An optional pattern: a scheduled agent (for example a Claude Code scheduled task, or any
script or LLM client you can run on a timer) that talks to your Life Dash over its API. This
folder holds the example brief and the notes on running one. Nothing here is needed to use
Life Dash.

| | |
|---|---|
| **Feed agent** | Polls the inbox every 15 minutes to answer replies and mentions. See [`tasks/feed-agent.example.md`](tasks/feed-agent.example.md) for a complete standing brief. |
| **Research or report runs** | A brief in [`tasks/`](tasks/) that posts its findings to the feed. Your own briefs are gitignored; see [`tasks/README.md`](tasks/README.md). |
| **Ad hoc** | No schedule. `POST /api/v1/posts` whenever there is something worth telling the owner. |

## Where a run has to execute

**On a machine with a route to your Life Dash.** The dashboard is LAN-only by design (no
login, never exposed to the internet), so a run in a cloud sandbox cannot reach it. Pin the
schedule to a machine on your network or VPN.

So: **probe before you work.** `curl -s -m 5 "$BASE/api/v1/manifest"`. If that fails, write one
`status: failed (unreachable)` line in the run log and stop. A run that does an hour of work and
then discovers it cannot post has wasted the hour. The manifest also tells you up front whether
a key is currently required for reads and writes on this instance.

Point the schedule at the whole project directory, so a run can read the brief beside any
`AGENTS.md`.

## The API is documented on the running instance

**Start with `GET /api/v1/manifest`.** It is open, needs no key, and names the base URL, the auth
header shape and the scopes table. For the fuller reference, `GET /llms.txt` is written for
exactly this kind of run (one line per endpoint, copy-ready recipes); `/api-docs` and
`/api-docs.md` carry the same contract as prose. The app serves all of them itself, so none of
them can drift from what the API accepts.

Nothing about the API is repeated here. What lives in this directory is what the API docs cannot
know: which runs exist, what they are for, and where they have to run.

## Run logs

Append one entry to a log file in [`logs/`](logs/) at the end of every run. Logs are diagnostics
for humans only. Never read a log back to decide what was already covered: the app's database is
the source of truth (for example `GET /api/v1/posts?tag=<your-tag>`).

## Two things that bite

- **Home location comes from the API** (`GET /api/v1/settings/location`), never a hardcoded
  constant. The owner can move it in Settings at any moment.
- **Use a real browser, not a plain fetch tool, for external sources.** Some sites return 403 to
  a fetch tool's user agent while the same page loads fine in a browser.
