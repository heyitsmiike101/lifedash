"""Parses an NHC forecast/advisory text product into a track.

The format is stable-but-not-contractual, so every regex here is wrapped by
the caller (weather.py) in a try/except that falls back to the current
position only -- a parse failure must degrade the dashboard, never break it.

The trickiest bit, called out explicitly because it's the #1 bug this kind of
parser invites: NHC's "DD/HHMMZ" timestamps carry no month or year. Every
timestamp is reconstructed by rolling forward from the advisory's own issuance
date (parsed from its header line), handling month (and year) rollover.
"""

from __future__ import annotations

import html as html_module
import re
from datetime import UTC, datetime

MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

# "2100 UTC TUE JUL 21 2026" -- hour/minute, weekday (ignored), month name, day, year.
ISSUANCE_RE = re.compile(r"(\d{2})(\d{2}) UTC \w{3} (" + "|".join(MONTHS) + r") (\d{1,2}) (\d{4})")

# "CENTER LOCATED NEAR 29.4N  87.2W AT 21/2100Z" -- current position. Deliberately
# does NOT match "CENTER WAS LOCATED NEAR ..." (the superseded prior position,
# which has an extra "WAS" breaking this literal sequence).
CURRENT_POS_RE = re.compile(
    r"CENTER LOCATED NEAR\s+([\d.]+)([NS])\s+([\d.]+)([EW])\s+AT\s+(\d{2})/(\d{4})Z"
)

FORECAST_VALID_RE = re.compile(
    r"FORECAST VALID (\d{2})/(\d{4})Z\s+([\d.]+)([NS])\s+([\d.]+)([EW])"
)

# Lat/lon are optional: "OUTLOOK VALID 03/0900Z...DISSIPATED" has none.
OUTLOOK_VALID_RE = re.compile(
    r"OUTLOOK VALID (\d{2})/(\d{4})Z(?:\s+([\d.]+)([NS])\s+([\d.]+)([EW]))?"
)

MAX_WIND_RE = re.compile(r"MAX WIND\s+(\d+)\s*KT")
MAX_SUSTAINED_RE = re.compile(r"MAX SUSTAINED WINDS\s+(\d+)\s*KT")


def _to_signed(value: str, hemisphere: str) -> float:
    v = float(value)
    return -v if hemisphere in ("S", "W") else v


def strip_html(raw: str) -> str:
    """Extract the <pre> product text if present, else strip all tags -- NHC
    advisory pages wrap the actual bulletin in a single <pre>; without this,
    the huge nav/header cruft around it would pollute every regex search."""
    pre_match = re.search(r"<pre[^>]*>(.*?)</pre>", raw, re.DOTALL | re.IGNORECASE)
    body = pre_match.group(1) if pre_match else re.sub(r"<[^>]+>", "", raw)
    return html_module.unescape(body)


def parse_issuance(text: str) -> datetime | None:
    m = ISSUANCE_RE.search(text)
    if not m:
        return None
    hour, minute, mon, day, year = m.groups()
    try:
        return datetime(int(year), MONTHS[mon], int(day), int(hour), int(minute), tzinfo=UTC)
    except ValueError:
        return None


def reconstruct_datetime(anchor: datetime, day: int, hhmm: str) -> datetime | None:
    """A forecast day earlier in the calendar than the issuance day means the
    date rolled into the next month (and possibly year) -- e.g. issued Jan 30,
    a "01/0900Z" forecast point is Feb 1, not a nonsensical Jan 1 in the past."""
    try:
        hour, minute = int(hhmm[:2]), int(hhmm[2:])
    except ValueError:
        return None
    month, year = anchor.month, anchor.year
    if day < anchor.day:
        month += 1
        if month > 12:
            month = 1
            year += 1
    try:
        return datetime(year, month, day, hour, minute, tzinfo=UTC)
    except ValueError:
        return None


def _wind_after(text: str, pos: int, pattern: re.Pattern = MAX_WIND_RE) -> int | None:
    """MAX WIND appears on the line(s) right after a VALID line -- search a
    bounded window forward rather than the whole remaining document, so a
    later point's wind can never be misattributed to an earlier one."""
    window = text[pos:pos + 200]
    m = pattern.search(window)
    return int(m.group(1)) if m else None


def parse_advisory(raw: str) -> list[dict]:
    """Returns track points sorted by time, each
    {valid_at: datetime, lat: float, lon: float, wind_kt: int|None, kind: str}.
    Returns [] on anything unparseable -- the caller falls back to the current
    JSON position, never raises.
    """
    text = strip_html(raw)
    issuance = parse_issuance(text)
    if issuance is None:
        return []

    points: list[dict] = []

    m = CURRENT_POS_RE.search(text)
    if m:
        lat_s, lat_h, lon_s, lon_h, day_s, hhmm = m.groups()
        valid_at = reconstruct_datetime(issuance, int(day_s), hhmm)
        if valid_at is not None:
            wind = None
            sustained = MAX_SUSTAINED_RE.search(text)
            if sustained:
                wind = int(sustained.group(1))
            points.append(
                {
                    "valid_at": valid_at, "lat": _to_signed(lat_s, lat_h),
                    "lon": _to_signed(lon_s, lon_h), "wind_kt": wind, "kind": "current",
                }
            )

    for fm in FORECAST_VALID_RE.finditer(text):
        day_s, hhmm, lat_s, lat_h, lon_s, lon_h = fm.groups()
        valid_at = reconstruct_datetime(issuance, int(day_s), hhmm)
        if valid_at is None:
            continue
        points.append(
            {
                "valid_at": valid_at, "lat": _to_signed(lat_s, lat_h),
                "lon": _to_signed(lon_s, lon_h),
                "wind_kt": _wind_after(text, fm.end()), "kind": "forecast",
            }
        )

    for om in OUTLOOK_VALID_RE.finditer(text):
        day_s, hhmm, lat_s, lat_h, lon_s, lon_h = om.groups()
        if lat_s is None:
            continue  # "...DISSIPATED" with no coordinates -- track ends here
        valid_at = reconstruct_datetime(issuance, int(day_s), hhmm)
        if valid_at is None:
            continue
        points.append(
            {
                "valid_at": valid_at, "lat": _to_signed(lat_s, lat_h),
                "lon": _to_signed(lon_s, lon_h),
                "wind_kt": _wind_after(text, om.end()), "kind": "outlook",
            }
        )

    points.sort(key=lambda p: p["valid_at"])
    return points
