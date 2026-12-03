"""Distance helpers. Home coordinates always come from the DB, never config."""

from __future__ import annotations

from datetime import datetime, timedelta
from math import asin, cos, radians, sin, sqrt

from sqlalchemy.orm import Session

from app.config import settings
from app.models import KVSetting

EARTH_RADIUS_MI = 3958.7613


def haversine_mi(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in statute miles."""
    p1, p2 = radians(lat1), radians(lat2)
    dphi = p2 - p1
    dlambda = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(p1) * cos(p2) * sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_MI * asin(sqrt(a))


def home_coords(session: Session) -> tuple[float, float]:
    """Resolve home from the DB.

    Config values are first-boot defaults only; once the user edits Settings ->
    Location the DB is authoritative, so every caller must read it per request
    rather than caching a module-level constant.
    """
    lat_row = session.get(KVSetting, "home_lat")
    lon_row = session.get(KVSetting, "home_lon")
    lat = lat_row.value if lat_row is not None else settings.home_lat
    lon = lon_row.value if lon_row is not None else settings.home_lon
    return float(lat), float(lon)


def home_coords_set(session: Session) -> bool:
    """Has anyone ever told this install where home actually is?

    bootstrap.py seeds home_lat/home_lon rows at first boot with the config
    defaults (the geographic center of the US) -- they are never absent, so
    "row is None" can't tell "never configured" from "configured". What can:
    those seeded values are real coordinates too (Kansas has weather), so a
    forecast renders fine either way, and the ONLY sign nobody has visited
    Settings -> Location yet is that the DB still matches the shipped
    default exactly. Used alongside home_label's own placeholder check (see
    HOME_LABEL_PLACEHOLDER) to tell "nobody set a location" apart from
    "a location is set but nobody named it" -- see
    app/routers/ui.py::_sidebar_context's home_location_state.
    """
    lat, lon = home_coords(session)
    return (lat, lon) != (float(settings.home_lat), float(settings.home_lon))


def distance_from_home(session: Session, lat: float | None, lon: float | None) -> float | None:
    if lat is None or lon is None:
        return None
    hlat, hlon = home_coords(session)
    return round(haversine_mi(hlat, hlon, lat, lon), 1)


def _interpolate_wind(a_wind, b_wind, frac: float) -> int | None:
    if a_wind is None:
        return b_wind
    if b_wind is None:
        return a_wind
    return round(a_wind + (b_wind - a_wind) * frac)


def interpolate_track(points: list[dict], step_minutes: int = 15) -> list[dict]:
    """Densify a sparse forecast track (points every 6-12h) into samples every
    `step_minutes`, linear in lat/lon between consecutive points. Plain linear
    interpolation, not slerp -- at these distances (a few hundred miles per
    forecast leg) the great-circle curvature error is under a mile, far
    smaller than the forecast uncertainty itself, so slerp buys nothing.

    Each input point needs at minimum {valid_at, lat, lon}; wind_kt is linearly
    interpolated too when both endpoints have a numeric value. (An earlier
    version just took the LATER endpoint's wind for every sample in a segment
    -- which, at frac=0, mislabeled the STARTING point's own current intensity
    as whatever the next forecast step happened to say.)
    """
    if not points:
        return []
    ordered = sorted(points, key=lambda p: p["valid_at"])
    if len(ordered) == 1:
        return [dict(ordered[0])]

    samples: list[dict] = []
    step = timedelta(minutes=step_minutes)
    for a, b in zip(ordered, ordered[1:]):
        span = (b["valid_at"] - a["valid_at"]).total_seconds()
        if span <= 0:
            continue
        t = a["valid_at"]
        while t < b["valid_at"]:
            frac = (t - a["valid_at"]).total_seconds() / span
            samples.append(
                {
                    "valid_at": t,
                    "lat": a["lat"] + (b["lat"] - a["lat"]) * frac,
                    "lon": a["lon"] + (b["lon"] - a["lon"]) * frac,
                    "wind_kt": _interpolate_wind(a.get("wind_kt"), b.get("wind_kt"), frac),
                }
            )
            t += step
    samples.append(
        {
            "valid_at": ordered[-1]["valid_at"], "lat": ordered[-1]["lat"],
            "lon": ordered[-1]["lon"], "wind_kt": ordered[-1].get("wind_kt"),
        }
    )
    return samples


def closest_approach(
    session: Session, samples: list[dict]
) -> tuple[float, dict] | tuple[None, None]:
    """(distance_mi, sample) of the sample nearest home, or (None, None) for
    an empty track."""
    if not samples:
        return None, None
    hlat, hlon = home_coords(session)
    best = min(samples, key=lambda s: haversine_mi(hlat, hlon, s["lat"], s["lon"]))
    return haversine_mi(hlat, hlon, best["lat"], best["lon"]), best
