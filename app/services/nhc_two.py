"""The NHC Tropical Weather Outlook -- the invests.

CurrentStorms.json only carries systems NHC has started issuing advisories on.
The thing you actually want to see days earlier is the Tropical Weather
Outlook: the areas of disturbed weather it is watching, each with a formation
chance over 48 hours and 7 days. Those never appear in the storms feed at all,
because they have no id, no position record and no forecast track.

The product is plain text inside an RSS item, and it is a WRITTEN FORECAST --
NHC changes the prose constantly and the only stable parts are the section
headers and the "Formation chance through N...word...N percent" lines. So this
parses those two things and keeps everything else as the paragraph it was,
rather than pretending to extract structure that isn't reliably there.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger("lifedash.two")

TWO_TTL = 1800

# NHC issues a separate Tropical Weather Outlook -- separate feed, separate
# map -- per basin. This used to be hardcoded to the Atlantic one alone, on
# the assumption that home would always be somewhere the Atlantic can reach.
# That assumption broke the moment Settings -> Location moved home to the
# Pacific side of the country: the tracked storms (CurrentStorms.json, a
# single worldwide feed filtered by distance from home at READ time) followed
# the move correctly, but this panel kept showing Atlantic disturbances no
# matter where home was, because the URL was a module constant instead of a
# function of where home is. See basin_for_home() below.
#
# The 7-day graphic rather than the 48-hour one: it is a superset (everything
# in the 2-day map is in it, shaded the same way) and it is a third the size
# on the wire, 75KB against 210KB.
BASINS: dict[str, dict[str, str]] = {
    "atl": {
        "cache_key": "nhc_two_atl",
        "url": "https://www.nhc.noaa.gov/xml/TWOAT.xml",
        "graphic": "https://www.nhc.noaa.gov/xgtwo/two_atl_7d0.png",
        "page": "https://www.nhc.noaa.gov/gtwo.php?basin=atl&fdays=7",
        "label": "Atlantic",
    },
    "epac": {
        "cache_key": "nhc_two_epac",
        "url": "https://www.nhc.noaa.gov/xml/TWOEP.xml",
        # Yes, "pac" not "epac" in the graphic filename -- confirmed against
        # the live NHC gtwo.php?basin=epac page, which links this exact path.
        "graphic": "https://www.nhc.noaa.gov/xgtwo/two_pac_7d0.png",
        "page": "https://www.nhc.noaa.gov/gtwo.php?basin=epac&fdays=7",
        "label": "Eastern Pacific",
    },
    "cpac": {
        "cache_key": "nhc_two_cpac",
        "url": "https://www.nhc.noaa.gov/xml/TWOCP.xml",
        "graphic": "https://www.nhc.noaa.gov/xgtwo/two_cpac_7d0.png",
        "page": "https://www.nhc.noaa.gov/gtwo.php?basin=cpac&fdays=7",
        "label": "Central Pacific",
    },
}

# Backward-compatible aliases -- the Atlantic feed, for anything (none, as of
# this change, but a script or a REPL session might) importing the old names.
TWO_URL = BASINS["atl"]["url"]
TWO_GRAPHIC = BASINS["atl"]["graphic"]
TWO_PAGE = BASINS["atl"]["page"]


def basin_for_home(home_lon: float) -> str:
    """Which of NHC's three outlook feeds covers home, by longitude.

    Deliberately rough, in the same spirit as MAX_STORM_DISTANCE_MI over in
    weather.py ("don't bother parsing a storm nowhere near Florida") -- NHC's
    actual areas of responsibility follow coastlines, not meridians, but a
    longitude split is right everywhere that matters here: the Gulf and
    Atlantic seaboard (including Texas, around -95 to -106) fall on the
    Atlantic side of -100, the Pacific seaboard (California, Baja, Mexico's
    west coast) falls in the Eastern Pacific band, and -140 is NHC's own
    published boundary between the Eastern and Central Pacific (Hawaii).
    """
    if home_lon <= -140:
        return "cpac"
    if home_lon <= -100:
        return "epac"
    return "atl"

_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
_BR = re.compile(r"<br\s*/?>", re.I)

# "Central Tropical Atlantic (AL92):" or "Eastern Tropical Atlantic:"
_HEADER = re.compile(r"^(?P<title>[A-Z][^:\n]{3,80}?)(?:\s*\((?P<id>[A-Z]{2}\d{2})\))?:\s*$")
# "* Formation chance through 48 hours...high...80 percent."
_CHANCE = re.compile(
    r"formation chance through\s+(?P<window>48\s*hours|7\s*days)"
    r"\s*\.{2,}\s*(?P<level>\w+)\s*\.{2,}\s*(?P<pct>\d{1,3})\s*percent",
    re.I,
)

# Headers that are prose about named storms, not a disturbance being watched.
_SKIP_HEADERS = {"active systems", "special features", "forecaster"}


def _plain_text(xml: str) -> str:
    match = _CDATA.search(xml or "")
    body = match.group(1) if match else (xml or "")
    return _BR.sub("\n", body)


def parse_outlook(xml: str) -> list[dict]:
    """The disturbances in one Tropical Weather Outlook.

    Returns [] for anything it doesn't recognise rather than raising -- during
    a quiet week the product says "Tropical cyclone formation is not expected
    during the next 7 days" and there is nothing to find, which is a normal
    answer and not an error.
    """
    text = _plain_text(xml)
    if not text.strip():
        return []

    # Everything after "&&" is WMO header boilerplate about the named storms.
    body = text.split("\n&&", 1)[0]

    out: list[dict] = []
    current: dict | None = None
    lines: list[str] = []

    def flush() -> None:
        if current is None:
            return
        prose = " ".join(
            line.strip() for line in lines
            if line.strip() and not line.strip().startswith("*")
        )
        prose = re.sub(r"\s+", " ", prose).strip()
        chances = {}
        for match in _CHANCE.finditer("\n".join(lines)):
            key = "48h" if "48" in match.group("window") else "7d"
            chances[key] = {
                "percent": int(match.group("pct")),
                "level": match.group("level").lower(),
            }
        # A section with no formation chance at all is narrative, not a system
        # being watched -- the "Active Systems" paragraph is the usual one.
        if chances:
            current["text"] = prose
            current["chance_48h"] = chances.get("48h")
            current["chance_7d"] = chances.get("7d")
            out.append(current)

    for raw in body.split("\n"):
        header = _HEADER.match(raw.strip())
        if header and header.group("title").strip().lower() not in _SKIP_HEADERS:
            flush()
            current = {
                "id": header.group("id"),
                "title": header.group("title").strip(),
                "text": "",
                "chance_48h": None,
                "chance_7d": None,
            }
            lines = []
            continue
        if header:  # a skipped header still ends the previous section
            flush()
            current = None
            lines = []
            continue
        if current is not None:
            lines.append(raw)

    flush()
    return out


def _fetch_one_basin(session, fetch, basin_key: str) -> dict:  # noqa: ANN001
    """{"available", "stale", "invests", "graphic", "page", "basin_label",
    "basin"} for one named basin. The shared body behind both fetch_invests()
    (still the single-basin, home-only caller) and fetch_invests_multi() (the
    v1.25 addition for Settings -> "also show me the Atlantic/Pacific"), so
    there is exactly one place that knows how to degrade a dead feed."""
    info = BASINS[basin_key]
    try:
        raw, stale, _fresh = fetch(session, info["cache_key"], info["url"], TWO_TTL)
    except Exception as exc:  # noqa: BLE001 -- never worth a 500
        log.warning("tropical weather outlook fetch failed for %s: %s", info["label"], exc)
        return {"available": False, "stale": True, "invests": [],
                "graphic": info["graphic"], "page": info["page"],
                "basin_label": info["label"], "basin": basin_key}

    if raw is None:
        return {"available": False, "stale": True, "invests": [],
                "graphic": info["graphic"], "page": info["page"],
                "basin_label": info["label"], "basin": basin_key}

    try:
        invests = parse_outlook(raw)
    except Exception as exc:  # noqa: BLE001 -- a reworded product must not break the page
        log.warning("could not parse the tropical weather outlook: %s", exc)
        invests = []

    return {
        "available": True,
        "stale": bool(stale),
        "invests": invests,
        "graphic": info["graphic"],
        "page": info["page"],
        # So the template can say which basin's outlook this is, instead of
        # a hardcoded "the Atlantic" that stopped being true the moment home
        # could be anywhere else.
        "basin_label": info["label"],
        "basin": basin_key,
    }


def fetch_invests(session, fetch, home_lat: float, home_lon: float) -> dict:  # noqa: ANN001
    """{"available", "stale", "invests", "graphic", "page", "basin_label",
    "basin"}, for whichever basin's outlook actually covers home right now.

    Takes the caching fetcher rather than importing it, so weather.py stays the
    only module that knows how fetching and caching work here. Takes home's
    coordinates (not a cached/stored basin) for the same reason every other
    location-dependent read in weather.py does: resolved fresh per call, so a
    location change takes effect on the very next read, never on some
    invalidation that has to remember to happen. `home_lat` isn't used by
    basin_for_home() (longitude alone separates the three) but stays in the
    signature to match every other location-taking function in this file's
    sibling module, rather than being the one exception that takes half a
    coordinate.

    Kept as its own function (rather than making every caller spell out
    fetch_invests_multi(session, fetch, [basin_for_home(home_lon)])) because it
    is still the whole story for anyone who has never touched the new
    Settings -> "also show me..." checkboxes -- see fetch_invests_multi below
    for the additive, several-basins version those checkboxes turn on.
    """
    return _fetch_one_basin(session, fetch, basin_for_home(home_lon))


def fetch_invests_multi(session, fetch, basin_keys: list[str]) -> dict[str, dict]:  # noqa: ANN001
    """{basin_key: outlook_dict} for several basins at once -- one dict per
    key, in the same shape fetch_invests() returns for one.

    This is what lets Settings' "East coast hurricanes (Atlantic)" / "West
    coast hurricanes (Pacific)" checkboxes work: home's own basin always shows
    (that part never changes), and each checked basin is fetched ADDITIONALLY
    here, each under its own cache_key (BASINS[*]["cache_key"] was already
    basin-specific before this existed -- "nhc_two_atl" vs "nhc_two_epac" vs
    "nhc_two_cpac" -- so two basins fetched in the same request were never at
    risk of sharing one cache slot). `basin_keys` is expected pre-deduplicated
    and in display order; this function does not reorder or dedupe it, so
    weather.py's active-basin ordering (home first) survives into the result
    only if the caller already put it there -- which is what a dict comprehension
    over an ordered list, then read back with that same order, gives you.
    """
    return {key: _fetch_one_basin(session, fetch, key) for key in basin_keys}
