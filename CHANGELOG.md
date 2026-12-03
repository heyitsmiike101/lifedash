# Changelog

## 1.50.0 — first public release

- **Owner identity.** The dashboard's owner is now set by `LIFEDASH_OWNER_NAME` (default
  `Owner`); their `@handle` is derived from it on first boot. Unassigned devices act as the owner.
- **Docker Compose loads `.env`.** Copy `.env.example` to `.env`, edit, and `docker compose up -d`.
- **Documentation.** New README (quick start, AI-assisted install, agent and MCP setup, feature
  tour, configuration, security, credits), `AGENTS.md`, `CONTRIBUTING.md` and this changelog.

Earlier history was private and is not included here.
