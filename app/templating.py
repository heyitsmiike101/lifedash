"""Jinja2 environment shared by every UI route."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app.config import settings
from app.services import model_map as model_map_svc
from app.services.markdown import render as render_markdown
from app.services.notes import task_progress
from app.util import ensure_utc, local_today, strftime
from app.version import APP_VERSION, BUILD_ID, BUILT_AT

_LOCAL_TZ = ZoneInfo(settings.tz)

_TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=_TEMPLATES_DIR)

# BUILD_ID (process-start stamp) doubles as the cache-busting query param on
# static asset URLs: every redeploy restarts the process, so every redeploy
# busts the browser's cache -- no manual bump, and no repeat of a fix being
# deployed correctly server-side while a browser keeps serving stale JS/CSS.
# It's also the value the client-side version watcher polls against.
templates.env.globals["static_version"] = BUILD_ID
templates.env.globals["model_map"] = model_map_svc.safe_model_map
templates.env.globals["build_id"] = BUILD_ID
templates.env.globals["app_version"] = APP_VERSION
templates.env.globals["build_time"] = BUILT_AT


def money(cents: int | None) -> str:
    if cents is None:
        return "—"
    return f"${cents / 100:,.2f}"


def miles(m: float | None) -> str:
    if m is None:
        return "—"
    return f"{m:.0f} mi"


def relative_time(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    # A datetime loaded fresh from SQLite comes back naive even though we only
    # ever store UTC (no native tz-aware storage). Uncaught, `datetime.now(None)`
    # would silently compute against naive LOCAL time instead, producing a
    # "time ago" wrong by the server's UTC offset with no error to catch it --
    # this filter never had a test to catch that before it shipped.
    dt = ensure_utc(dt)
    delta = datetime.now(UTC) - dt
    secs = delta.total_seconds()
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)}m ago"
    if secs < 86400:
        return f"{int(secs // 3600)}h ago"
    return f"{int(secs // 86400)}d ago"


# Keyword -> emoji, checked in order (first match wins). Self-contained --
# no hotlinked icon images, matching the rest of the app's no-external-CDN rule.
_WEATHER_ICON_RULES = [
    ("thunder", "⛈️"), ("tstorm", "⛈️"),
    ("snow", "🌨️"), ("sleet", "🌨️"), ("ice", "🌨️"),
    ("rain", "🌧️"), ("shower", "🌧️"),
    ("fog", "🌫️"), ("haze", "🌫️"), ("smoke", "🌫️"),
    ("wind", "💨"),
    ("mostly cloudy", "☁️"), ("cloudy", "☁️"), ("overcast", "☁️"),
    ("partly", "⛅"), ("mostly sunny", "🌤️"), ("mostly clear", "🌤️"),
    ("clear", "☀️"), ("sunny", "☀️"),
]


def weather_icon(short_forecast: str | None) -> str:
    if not short_forecast:
        return "🌡️"
    text = short_forecast.lower()
    for keyword, icon in _WEATHER_ICON_RULES:
        if keyword in text:
            return icon
    return "⛅"


def day_name(iso_date: str | None) -> str:
    if not iso_date:
        return "—"
    try:
        return datetime.fromisoformat(iso_date).strftime("%a")
    except ValueError:
        return "—"


def short_date(iso_date: str | None) -> str:
    """"Tue 2 Sep" -- a month-long strip needs the date as well as the weekday,
    because "Tue" alone stops meaning anything once there are four of them."""
    if not iso_date:
        return "—"
    try:
        return strftime(datetime.fromisoformat(iso_date), "%a %-d %b")
    except ValueError:
        return iso_date


def long_date(iso_date: str | None) -> str:
    """"Tue 28 Jul 2026" -- a wrap is filed by day, and a bare "2026-07-28"
    makes you do the weekday arithmetic yourself every time you scan the list."""
    if not iso_date:
        return "—"
    try:
        return strftime(datetime.fromisoformat(iso_date), "%a %-d %b %Y")
    except ValueError:
        return iso_date


def due_label(value: date | str | None, today: date, kind: str = "due") -> str:
    """An item's due (or start) date the way a person reads it, not the ISO a
    card's own dict hands back: "Today"/"Tomorrow"/"Yesterday" for the three
    days nobody wants to do date math on, otherwise a bare month/day, falling
    back to month/day/year once the date isn't in `today`'s own year. `today`
    is taken as an argument rather than read off the clock in here so every
    caller agrees on the same "now" -- the one `_projects_context`/`overview()`
    already computed via `utcnow().date()` -- and so a test can hand this a
    fixed day instead of racing the real one.

    `kind="due"` (the default) is a deadline: colour already carries "is this
    bad" via `due_status`, so this filter's job for a past date is just "how
    bad" ("3d overdue") without making a reader subtract two dates. `kind=
    "start"` is not a deadline -- a start date in the past isn't a problem,
    so it reads "started Nd ago" / "starts today" / "starts in Nd" instead of
    borrowing Due's "overdue" wording, which used to make a task that simply
    started on schedule look like something was wrong with it.
    """
    if value is None:
        return "—"
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return value
    if not isinstance(today, date):
        # A template variable named `today` is easy to shadow (overview.html
        # sets one for the weather forecast), and a wrong "now" should never
        # be a 500 on the homepage -- read the clock instead.
        today = local_today()
    delta = (value - today).days
    if kind == "start":
        if delta == 0:
            return "Starts today"
        if delta == 1:
            return "Starts tomorrow"
        if delta == -1:
            return "Started yesterday"
        if delta < -1:
            return f"Started {-delta}d ago"
        if delta > 1:
            return f"Starts in {delta}d"
    else:
        if delta == 0:
            return "Today"
        if delta == 1:
            return "Tomorrow"
        if delta == -1:
            return "Yesterday"
        if delta <= -2:
            return f"{-delta}d overdue"
    fmt = "%b %-d" if value.year == today.year else "%b %-d, %Y"
    return strftime(value, fmt)


def start_label(value: date | str | None, today: date) -> str:
    """`due_label(..., kind="start")` as its own filter name so a template
    reads `row.start_date | start_label(today_date)` instead of a bare
    `due_label` call that looks (and used to be) identical to the Due
    column's own filter use."""
    return due_label(value, today, kind="start")


def file_date(dt: datetime | None) -> str:
    """"Sep 5, 2026" for a file's mtime on the files browser and its Recent
    list. A plain `dt.strftime('%b %-d, %Y')` in the template worked in Docker
    but raised ValueError on Windows -- glibc's no-zero-pad extension isn't
    portable -- and took every /files request down with it. Routed through
    the same portable `strftime` the other date filters use."""
    if dt is None:
        return ""
    return strftime(dt, "%b %-d, %Y")


def relative_time_iso(iso_ts: str | None) -> str:
    """`relative_time`, but for an ISO string -- the shape weather.cache's
    own `fetched_at` carries (services/weather.py::cache_badge_info), same
    convention `local_time` just below already reads NWS/NHC timestamps in.
    The cache badge's "fetched 14m ago" wording rides this rather than a
    second age calculation living in the template."""
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts)
    except (ValueError, TypeError):
        return "—"
    return relative_time(dt)


def local_time(iso_ts: str | None, fmt: str = "%a %-I:%M %p") -> str:
    """Render an ISO timestamp (NWS/NHC give tz-aware ISO strings) in the home
    timezone, e.g. "Wed 3:00 PM". Used for alert effective/expires and the wind
    timeline, where UTC would be actively misleading during an emergency."""
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts)
    except (ValueError, TypeError):
        return "—"
    dt = ensure_utc(dt).astimezone(_LOCAL_TZ)
    return strftime(dt, fmt)


# NWS gives wind direction as a compass point ("SSW") -- the direction the wind
# comes FROM. The arrow has to point where it's BLOWING TO (180 degrees round),
# which is the whole reason this is a lookup table and not a naive mapping.
_WIND_ARROWS = {
    "N": "↓", "NNE": "↓", "NE": "↙", "ENE": "←",
    "E": "←", "ESE": "←", "SE": "↖", "SSE": "↑",
    "S": "↑", "SSW": "↑", "SW": "↗", "WSW": "→",
    "W": "→", "WNW": "→", "NW": "↘", "NNW": "↓",
}


def wind_arrow(direction: str | None) -> str:
    if not direction:
        return ""
    return _WIND_ARROWS.get(direction.strip().upper(), "")


def slug_class(value: str | None) -> str:
    """"Low-Medium" -> "low-medium", for a CSS class. Keeps the colour rule in
    the stylesheet keyed off the level's own words rather than duplicating the
    numeric bands in two places."""
    if not value:
        return "unknown"
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "unknown"


def note_markdown(body: str | None) -> Markup:
    """Render a note body.

    Marked safe deliberately and safely: services/markdown.py escapes the source
    before it builds a single tag, and refuses any URL scheme it doesn't
    recognise, so the string arriving here contains no markup the renderer did
    not construct itself. Without the Markup wrapper Jinja would escape the
    renderer's own tags and every note would display as its own HTML source.
    """
    return Markup(render_markdown(body))


def filesize(n: int | None) -> str:
    """Bytes as something a person reads. Binary units, one decimal above KB --
    a file manager saying "1.4 GB" is more useful than one saying "1503238553"
    and more honest than one rounding it to "1 GB"."""
    if n is None:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"



def isoformat_utc(value) -> str:
    """A timestamp the way this app's own JavaScript reads it back.

    SQLite hands these back naive -- it has no timezone storage -- and a naive
    string parsed in a browser is read as LOCAL time, which is silently wrong
    by however many hours the machine is from UTC. Everything written here is
    UTC, so the label is restored before it is printed.
    """
    if value is None:
        return ""
    return ensure_utc(value).isoformat()

templates.env.filters["filesize"] = filesize
templates.env.filters["isoformat_utc"] = isoformat_utc
def post_markdown(body: str | None) -> Markup:
    """Same renderer as a note, except an inline #tag filters the FEED. A tag
    written in a post that jumped to the notes wall would land on a tag with
    no notes behind it.

    Cards are ON here. A post is read-only -- there is no editor behind it to
    keep a closed vocabulary for -- and "here is a link worth keeping" is most
    of what the feed is for, which makes it the surface that wants them most.
    """
    return Markup(render_markdown(body, tag_base="/posts", link_cards=True))


def note_markdown_cards(body: str | None) -> Markup:
    """A note as it appears on a TILE, where a link on its own line becomes a
    preview card.

    Separate from note_markdown because the editor must not get cards: what is
    inside the contenteditable is walked back into markdown by notes.js, and a
    card is markup that no markdown describes. A tile is read-only, so this is
    the only surface where one can safely exist.
    """
    return Markup(render_markdown(body, link_cards=True))


templates.env.filters["note_markdown"] = note_markdown
templates.env.filters["note_markdown_cards"] = note_markdown_cards
templates.env.filters["task_progress"] = task_progress
templates.env.filters["post_markdown"] = post_markdown
templates.env.filters["slug_class"] = slug_class
templates.env.filters["wind_arrow"] = wind_arrow
templates.env.filters["money"] = money
templates.env.filters["miles"] = miles
templates.env.filters["relative_time"] = relative_time
templates.env.filters["relative_time_iso"] = relative_time_iso
templates.env.filters["weather_icon"] = weather_icon
templates.env.filters["day_name"] = day_name
templates.env.filters["short_date"] = short_date
templates.env.filters["long_date"] = long_date
templates.env.filters["local_time"] = local_time
templates.env.filters["file_date"] = file_date
templates.env.filters["due_label"] = due_label
templates.env.filters["start_label"] = start_label
