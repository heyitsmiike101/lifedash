# Task briefs

One markdown file per scheduled agent run: what to look into, where to post it, and what to do
when it cannot reach the dashboard.

**Your own briefs are gitignored.** A brief is a standing description of what you want an agent to
do, and it usually carries the address of your network. It is configuration for an installation,
not part of the project. [`feed-agent.example.md`](feed-agent.example.md) is the one tracked
example; copy it and edit.

A brief is worth writing down rather than putting in the scheduler because it is long, it changes,
and it wants to be diffed. It should say:

- **Where this runs.** The dashboard is LAN-only; a cloud sandbox has no route to it. Probe first
  and abort immediately if the probe fails.
- **The standing brief**, once: sourcing guidance, what to skip.
- **How to post**: nothing beyond a pointer to `GET /api-docs` (Posts) on the running instance.
  That document is generated from the build that is actually serving it, so it cannot drift; a
  copy in here can.
