"""Phase 167: an empty query flag must never 422 a /ui GET route.

The same bug shipped twice in two releases. A template or script prints a
boolean-ish query flag as `archived={{ '1' if x else '' }}` -- an EMPTY
string when unset, because that is what a `{% if %}` in a URL naturally
produces -- and the route declares the parameter `int` or `bool`. FastAPI
does not treat `archived=` as "use the default"; it treats it as an invalid
int and answers 422. Nothing crashes, nothing logs; the page just quietly
stops refreshing.

  * v1.40.0 (slice 14B found it): /ui/posts/wall -- the feed's 10s pulse
    refresh had returned 422 for the plain feed since it shipped.
  * v1.40.0 (slice 14A caused it, slice 15 found it): /ui/notes/wall and
    /ui/notes/pulse -- notes.js started sending every wall filter on every
    request, empty when unset, and both routes declared them `int`. From
    v1.40.0 until v1.41.0 closing a note did not refresh the wall behind
    it and no tab noticed another tab's edit.

Both times the Docker suite was green, because nothing in it sent the
parameter empty. This sends every query parameter of every /ui GET route
empty, at once, and refuses a 422. A route that genuinely cannot accept an
empty value for some parameter should say so with a plain default, not a
validation error the browser never shows anyone.
"""

from __future__ import annotations

import pytest

from app.main import app


def _ui_get_routes():
    """Walk the OpenAPI document rather than app.routes: FastAPI 0.141
    wraps included routers in _IncludedRouter objects that app.routes no
    longer flattens, and the schema is the one view that is stable across
    that change."""
    schema = app.openapi()
    for path, ops in schema["paths"].items():
        if not path.startswith("/ui/") or "{" in path:
            continue  # path params need a real row; this bug is about query flags
        get = ops.get("get")
        if not get:
            continue
        params = [p["name"] for p in get.get("parameters", []) if p.get("in") == "query"]
        if params:
            yield path, params


_ROUTES = list(_ui_get_routes())


def test_the_sweep_actually_found_the_routes_that_bit_us():
    paths = {path for path, _ in _ROUTES}
    assert "/ui/notes/wall" in paths
    assert "/ui/notes/pulse" in paths
    assert "/ui/posts/wall" in paths


@pytest.mark.parametrize("path,params", _ROUTES, ids=[p for p, _ in _ROUTES])
def test_every_query_param_sent_empty_is_not_a_422(client, path, params):
    query = "&".join(f"{name}=" for name in params)
    r = client.get(f"{path}?{query}")
    # Only FastAPI's own validation shape counts -- a list of errors with a
    # ("query", name) location. A route that answers 422 with its own
    # {"detail": "unknown prompt"} made a decision; a route that answers
    # with int_parsing on an empty string never saw the request at all.
    validation = (
        r.status_code == 422
        and isinstance(r.json().get("detail"), list)
        and any(e.get("loc", [None])[0] == "query" for e in r.json()["detail"])
    )
    assert not validation, (
        f"{path} rejects an empty query flag with 422 -- declare it `str` and "
        f"parse it, the way ui_posts_wall and ui_notes_wall do:\n{r.text[:400]}"
    )
