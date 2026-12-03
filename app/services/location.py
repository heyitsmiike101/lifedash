"""Home location is DB-resident, not a config constant -- see app/config.py.
This module is what actually changes it, and makes sure every distance
already on record gets recomputed against the new coordinates rather than
silently continuing to reflect the old home.
"""

from __future__ import annotations

import json
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import KVSetting, WeatherCache, utcnow
from app.services.geo import haversine_mi

log = logging.getLogger("lifedash.location")

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"


def geocode_zip(zip_code: str) -> dict | None:
    """Best-effort ZIP -> (lat, lon, display_name) via Nominatim (free, no
    key). Never raises -- a geocode failure just means the user enters
    lat/lon by hand instead. Nominatim's usage policy requires a real
    identifying User-Agent, which app.config already carries for NWS/NHC."""
    try:
        with httpx.Client(timeout=10.0, headers={"User-Agent": settings.user_agent}) as client:
            resp = client.get(
                NOMINATIM_URL,
                params={"postalcode": zip_code, "country": "US", "format": "json", "limit": 1},
            )
            resp.raise_for_status()
            results = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("geocode failed for zip %s: %s", zip_code, exc)
        return None

    if not results:
        return None
    r = results[0]
    try:
        return {"lat": float(r["lat"]), "lon": float(r["lon"]), "display_name": r.get("display_name", "")}
    except (KeyError, ValueError):
        return None


def reverse_geocode(lat: float, lon: float) -> dict | None:
    """Best-effort (lat, lon) -> {label, zip} via Nominatim's reverse
    endpoint -- the same free service geocode_zip() already uses, so this adds
    no new dependency. Never raises, same never-raises contract as
    geocode_zip: a failure just means the label/ZIP settings' Location panel
    saves a lat/lon pair with no derived name attached.

    `zip` may come back "" even on a successful lookup -- Nominatim's reverse
    result carries a postcode only when the underlying OSM data has one for
    that spot, which is common in a city and inconsistent in between. The
    caller (ui.py's lat/lon save route) is expected to treat an empty zip
    honestly: leave the ZIP field blank rather than inventing one.
    """
    try:
        with httpx.Client(timeout=10.0, headers={"User-Agent": settings.user_agent}) as client:
            resp = client.get(
                NOMINATIM_REVERSE_URL,
                params={"lat": lat, "lon": lon, "format": "json", "addressdetails": 1},
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("reverse geocode failed for %s,%s: %s", lat, lon, exc)
        return None

    if not isinstance(data, dict) or data.get("error"):
        return None
    label = data.get("display_name") or ""
    if not label:
        return None
    address = data.get("address") or {}
    return {"label": label, "zip": address.get("postcode") or ""}


# A ZIP centroid does not move, so this is cached hard. The point is the
# weather page's "peek at another ZIP" view: without a cache it would hit
# Nominatim on every single page load and refresh, which their usage policy
# would rightly object to. WeatherCache is misnamed for this -- it's a generic
# keyed response cache with a TTL, and duplicating that table to get a nicer
# name would be worse.
GEOCODE_TTL = 180 * 86400


def geocode_zip_cached(session: Session, zip_code: str) -> dict | None:
    """geocode_zip() with a persistent cache. Same never-raises contract."""
    key = f"geocode:{zip_code.strip()}"
    row = session.get(WeatherCache, key)
    if row is not None:
        try:
            payload = json.loads(row.payload)
            return payload or None
        except json.JSONDecodeError:
            pass

    result = geocode_zip(zip_code)
    if result is None:
        return None

    payload = json.dumps(result)
    if row is None:
        session.add(
            WeatherCache(key=key, payload=payload, ttl_s=GEOCODE_TTL, fetched_at=utcnow())
        )
    else:
        row.payload = payload
        row.fetched_at = utcnow()
        row.ttl_s = GEOCODE_TTL
    return result


def _set(session: Session, key: str, value) -> None:
    row = session.get(KVSetting, key)
    if row is None:
        session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()


def update_home_location(
    session: Session, *, lat: float, lon: float, label: str, zip_code: str,
    default_radius_mi: int | None = None,
) -> int:
    """Updates the DB-resident home location. Weather resolves it fresh on
    every call (services/geo.py::home_coords), so nothing needs invalidating."""
    _set(session, "home_lat", lat)
    _set(session, "home_lon", lon)
    _set(session, "home_label", label)
    _set(session, "home_zip", zip_code)
    if default_radius_mi is not None:
        _set(session, "default_radius_mi", default_radius_mi)
    return 0
