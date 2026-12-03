# Run logs

One file per scheduled run type, appended to at the end of every run (for example
`feed-agent-runlog.md`). Your logs are gitignored.

## What these are, and what they are not

Diagnostics for a human deciding what to change in a brief. They are **append-only**, and they
must **never** be read back to work out what a previous run already covered or to decide what to
skip.

State lives in the app. `GET /api/v1/posts?tag=<tag>&limit=6` is how a run finds out what it filed
before, and `?q=<topic>` searches the whole archive. A log file a run trusted would be a second
source of truth that nothing keeps correct.

## The shape of an entry

```markdown
## 2026-08-16 — status: ok

- **inbox**: 2 items, answered both
- **notes**: 1 `@claude` mention, resolved
- **Sources that blocked**: one site returned 403 to the fetch tool; read it in a browser.
- **Brief feedback**: the tag conventions read clearly.
```

A failed run is one line and no ceremony:

```markdown
## 2026-08-17 — status: failed (unreachable)

`curl` to `$BASE/api/v1/posts` refused immediately; this run had no route to the network.
Nothing done, nothing posted.
```

Worth writing down every time: what blocked you, and anything about the brief that made the work
harder than it should have been. That is how briefs improve.
