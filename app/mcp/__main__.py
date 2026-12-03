"""Optional local entry point: `python -m app.mcp --stdio`.

**Not the documented path for any real client.** `mcp-remote` bridging to the
Streamable HTTP server this app already serves at `/mcp` (see
`app/mcp/server.py`, mounted inside the running container) is what every
client config in the docs points at, because it needs nothing installed on
the client beyond `node`. This entry exists for the one case that's
different: a machine that already has THIS APP'S OWN CHECKOUT and wants an
MCP client to reach it without a network hop at all -- it runs in-process,
against the same `LIFEDASH_DB_PATH` (`app/config.py`) the full app would use,
migrating that DB on startup exactly as `app/main.py`'s own lifespan does,
then serves the same tools/resources/prompts over stdio.

Stdio has no `Authorization` header -- there's no HTTP request to carry one,
so the open-install-until-the-first-key rule `/mcp` and every REST route
share cannot apply here the same way. This entry instead REQUIRES
`LIFEDASH_MCP_KEY` (a real key's plaintext, minted in Settings -> API keys)
so every tool call resolves a real actor and a real scope check, exactly as
if that key had arrived as a bearer header on every request -- the "legacy"
carve-out, not a new auth model. `mcp.run(transport="stdio")` (`mcp==2.2.0`)
is a synchronous call that owns its own event loop for the life of the
process, so the bearer only needs setting once, not per-request the way
`server.py`'s `_BearerMiddleware` sets and resets it for each Streamable
HTTP call.
"""

from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.mcp")
    parser.add_argument(
        "--stdio", action="store_true",
        help="Serve the MCP server over stdio, in-process against this app's own DB.",
    )
    args = parser.parse_args(argv)
    if not args.stdio:
        parser.print_help()
        return 0

    key = os.environ.get("LIFEDASH_MCP_KEY")
    if not key:
        print(
            "LIFEDASH_MCP_KEY is required for the stdio entry: stdio carries no "
            "bearer header, so this is the only way a tool call gets a real "
            "actor and a real scope check. Set it to a key's plaintext from "
            "Settings -> API keys.",
            file=sys.stderr,
        )
        return 1

    from app.db import engine
    from app.mcp import auth as mcp_auth
    from app.mcp.server import mcp
    from app.migrations import run_migrations

    run_migrations(engine)
    mcp_auth.set_bearer(key)  # set once for the whole process -- no per-request reset over stdio.
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
