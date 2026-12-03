"""Search, weather and settings-read tools -- the odds and ends that don't
belong to one resource's own `tools_*.py` module.

`lifedash_search` calls the exact function `GET /ui/search?format=json`
does (`app.routers.ui::global_search`) -- not a copy of its logic -- and then
drops every hit whose resource the calling key cannot read, plus all NAS
files (no API scope). That function takes a FastAPI `Request` only to read this browser's own hidden-tags
device cookie (`_device_view(request)`, which already accepts
`request=None` and answers with the open defaults for a caller with no
device at all -- an MCP client is exactly that caller, same as a plain curl
request over the REST API already is), so calling it with `request=None`
is calling the SAME code path the brief asks for, not a parallel one.

`lifedash_weather_current` and `lifedash_settings_get` mirror
`agent.py::weather_current`/`get_location`/`get_notify` -- gated on "any
read key" (`r` on any one resource) rather than a resource of their own, same as
those REST routes: neither weather nor settings has a scope in
`api_keys.RESOURCES`, and inventing one just for a single read nobody could
ever be granted `w` on would be a scope with no other reason to exist.
"""

from __future__ import annotations

import json

from app.db import session_scope
from app.mcp.auth import readable_resources
from app.mcp.exceptions import NotFoundError
from app.models import KVSetting
from app.schemas import LocationOut, NotifyOut
from app.services import location as location_svc
from app.services import weather as weather_svc
from app.services.geo import home_coords

# Which API scope a search hit's `kind` belongs to. "file" is deliberately
# absent: a NAS file has no scope, so no key may see one through MCP.
_HIT_RESOURCE = {
    "note": "notes", "item": "projects", "project": "projects",
    "post": "posts", "bookmark": "bookmarks", "list": "lists",
}


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_search(q: str, kind: str = "all") -> list[dict]:
        """One query across notes, items, posts, bookmarks, projects and
        lists -- the same search the homepage's search box and command
        palette run, but only over what the calling key may read: a hit is
        returned only if the key has read scope on its resource (notes ->
        notes, items/projects -> projects, posts -> posts, bookmarks ->
        bookmarks, lists -> lists). NAS Files hits are never returned (Files
        has no API scope). Callable by any key with at least one read scope.
        `kind` narrows to one of "notes", "items", "all" (default); each hit
        carries `{kind, id, title, url}` you can follow up on with the
        matching `lifedash_*_get` tool."""
        from app.routers.ui import global_search

        with session_scope() as session:
            readable = readable_resources(session)
            # A kind-narrowed search answers `{id, title}` rows with no `kind`
            # key, so its gate is the whole call rather than a per-row filter.
            if kind == "notes":
                needed = "notes"
            elif kind == "items":
                needed = "projects"
            else:
                needed = None
            if needed is not None and needed not in readable:
                return []
            response = global_search(
                None, session, q=q, kind=kind, format="json", skip_files=True,
            )
            rows = json.loads(response.body)
            if needed is not None:
                return rows
            return [
                row for row in rows
                if _HIT_RESOURCE.get(row.get("kind")) in readable
            ]

    @mcp.tool()
    def lifedash_weather_current() -> dict:
        """Assessed storms + NWS alerts + threat level for the home
        location. Never errors on a network failure with no cache -- returns
        `available: false` instead."""
        with session_scope() as session:
            readable_resources(session)  # "any read key": r on any one resource
            result = weather_svc.get_weather_assessment(session)
            session.commit()  # persists the fetch cache + any new storm snapshots
            return result

    @mcp.tool()
    def lifedash_settings_geocode(zip: str) -> dict:
        """ZIP -> lat/lon/label lookup (Nominatim), same as `GET
        /api/v1/settings/geocode`. Not found is an error: fall back to
        manual lat/lon."""
        with session_scope() as session:
            readable_resources(session)  # "any read key"
            result = location_svc.geocode_zip(zip)
            if result is None:
                raise NotFoundError(f"could not geocode ZIP '{zip}'")
            return result

    @mcp.tool()
    def lifedash_settings_get() -> dict:
        """Home location (lat/lon/label/zip/radius) and notification
        delivery settings (ntfy enabled/channel/target) -- read-only; there
        is no settings-write tool (a settings change needs an "admin key",
        `w` on every resource, same as `PATCH /api/v1/settings/*` over
        REST -- 11B, if it ships one, will need the same admin check)."""
        with session_scope() as session:
            readable_resources(session)  # "any read key": r on any one resource
            lat, lon = home_coords(session)
            label = session.get(KVSetting, "home_label")
            zip_row = session.get(KVSetting, "home_zip")
            radius = session.get(KVSetting, "default_radius_mi")
            location = LocationOut(
                lat=lat, lon=lon,
                label=label.value if label else "", zip=zip_row.value if zip_row else "",
                default_radius_mi=radius.value if radius else 50,
            )

            def _val(key, default):
                row = session.get(KVSetting, key)
                return row.value if row is not None else default

            notify = NotifyOut(
                enabled=bool(_val("notify_enabled", False)),
                channel=str(_val("notify_channel", "ntfy")),
                target=str(_val("notify_target", "") or ""),
            )
            return {
                "location": location.model_dump(mode="json"),
                "notify": notify.model_dump(mode="json"),
            }
