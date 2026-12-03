"""Cross-site write refusal for the browser UI.

The app has no login by design, so any page the user's browser loads can POST
to it and the request goes through -- the same-origin policy stops an attacker
READING the response, not the side effect. One middleware (app/main.py) runs
this check on every state-changing `/ui/` request, so a new route cannot be
forgotten the way a per-route guard can. `/api/v1` and `/mcp` are not covered:
they authenticate with a bearer key and JSON, which a browser will not attach
cross-site on its own.

Policy, in order (first match wins):
  1. `HX-Request: true` -> allow. It is a custom header, so a cross-origin
     fetch carrying it needs a CORS preflight this app never answers.
  2. `Sec-Fetch-Site: same-origin | none` -> allow (browser-asserted).
  3. `Sec-Fetch-Site: cross-site | same-site` -> refuse.
  4. `Origin` present: `null` or a host[:port] that differs from the request's
     Host -> refuse. The scheme is ignored on purpose: the app is reached over
     http://lifedash.example.lan and https://lifedash.example.com (a proxy that sets Host).
  5. Neither header (curl, TestClient, old clients) -> allow. A browser always
     sends at least one of them on a cross-origin POST.
"""

from __future__ import annotations

from urllib.parse import urlsplit

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _norm_hostport(value: str) -> str:
    """Lower-case host[:port] with a default port (80/443) dropped."""
    value = value.strip().lower()
    for suffix in (":80", ":443"):
        if value.endswith(suffix):
            return value[: -len(suffix)]
    return value


def is_cross_site(headers: dict[str, str]) -> bool:
    """True when the (lower-cased-key) request headers show a cross-site write."""
    if headers.get("hx-request") == "true":
        return False
    site = headers.get("sec-fetch-site", "").lower()
    if site in ("same-origin", "none"):
        return False
    if site in ("cross-site", "same-site"):
        return True
    origin = headers.get("origin")
    if origin is None:
        return False
    if origin.strip().lower() == "null":
        return True
    host = headers.get("host", "")
    try:
        origin_host = urlsplit(origin).netloc
    except ValueError:
        return True
    if not origin_host or not host:
        return True
    return _norm_hostport(origin_host) != _norm_hostport(host)


class CrossSiteGuard:
    """Pure-ASGI middleware: 403 a cross-site non-safe request under `/ui/`."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in SAFE_METHODS
            and scope.get("path", "").startswith("/ui/")
        ):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            if is_cross_site(headers):
                body = b'{"detail":"cross-site writes are not allowed","code":"forbidden"}'
                await send({
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
