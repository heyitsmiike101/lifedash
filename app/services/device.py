"""Per-device view preferences: what this browser shows of the app.

Deliberately a cookie rather than a row in the database. "Per device" is the
whole requirement -- the work laptop hides the job hunt while the phone doesn't
-- and the database is shared by every device that opens the dashboard, so
anything stored there is by definition the wrong scope. A cookie belongs to the
browser holding it, which is exactly the unit being configured.

Read server-side rather than applied with CSS, so a hidden section is genuinely
absent from the sidebar and the Dashboard rather than present-but-invisible in a
page anyone could read with view-source.

It is a VIEW preference, not access control. A hidden section's own URL still
works if you type it: the point is that a glance at this screen doesn't show the
job hunt, not that the job hunt is locked. Anything needing the second thing
needs authentication, which this LAN-only app does not have.
"""

from __future__ import annotations

import json

COOKIE_NAME = "lifedash_view"
# Ten years. The preference belongs to the device and should outlive any
# reasonable session; there is nothing sensitive in it to expire.
COOKIE_MAX_AGE = 10 * 365 * 24 * 3600

# Unnamed devices used to show as "device 3f2a", which tells you nothing when
# two of them are open side by side. A fresh device now draws a name from the
# household's own naming register instead. Renameable from the sidebar footer
# or Settings; the pool only has to be big enough that two devices RARELY
# collide, and familiar enough that "Dobby is editing" reads instantly.
DEFAULT_NAMES = [
    "Harry", "Ron", "Hermione", "Albus", "Severus", "Fred", "George",
    "Ginny", "Dudley", "Dobby", "Luna", "Neville", "Hagrid", "Minerva",
    "Sirius", "Draco", "Molly", "Tonks",
]

_MAX_ITEMS = 40          # a menu and a tag list, not a data store
_MAX_LEN = 64
_MAX_NAME_LEN = 40       # device name display limit


def _clean_list(values: object) -> list[str]:
    """Whatever came back from the cookie, reduced to a short list of slugs.

    The cookie is client-owned and trivially editable, so nothing from it is
    trusted for shape -- it only ever selects from things the server already
    knows about, and a malformed value degrades to "hide nothing".
    """
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for value in values[:_MAX_ITEMS]:
        if isinstance(value, str):
            cleaned = value.strip().lower()[:_MAX_LEN]
            if cleaned and cleaned not in out:
                out.append(cleaned)
    return out


def _clean_name(value: object) -> str:
    """Whatever came back from the cookie, reduced to a trimmed name string.

    The cookie is client-owned and trivially editable. The name identifies this
    browser for presence in the UI ("being edited on the owner's laptop"), so it stays
    in the cookie with the view preferences it names -- same scope as the rest of
    the file. A non-string value degrades to empty string; whitespace-only becomes
    empty. Excess length is trimmed.
    """
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()[:_MAX_NAME_LEN]
    return cleaned



# Board | List | Gantt | Calendar -- Projects' own "remember the last view a
# device looked at" preference, same shape as everything else in this file:
# a per-device courtesy read fresh from the cookie, never a database row (a
# board glanced at from the phone shouldn't yank the laptop's own tab back to
# it). Kept as one string rather than one per project -- a single "last view
# used, anywhere" is a simpler promise to keep than "last view used on THIS
# project", and matches how the notes wall's own order cookie works.
PROJECT_VIEWS = ("board", "list", "gantt", "calendar")


def _clean_project_view(value: object) -> str:
    if isinstance(value, str) and value in PROJECT_VIEWS:
        return value
    return "board"


# Day | Week | Month -- the Gantt view's own zoom level, same "one per
# device, not one per board" scope as PROJECT_VIEWS above (see that
# constant's own comment): a device that zoomed a board out to Month
# shouldn't have another device's phone yanked to match it. Frappe Gantt's
# own view_mode strings (see app/static/vendor/frappe-gantt.umd.js) are used
# verbatim so this needs no translation at the call site.
GANTT_MODES = ("Day", "Week", "Month")


def _clean_gantt_mode(value: object) -> str:
    if isinstance(value, str) and value in GANTT_MODES:
        return value
    return "Day"


# Hot | New | Top -- the Posts feed's own sort chips, same "one per device"
# scope as PROJECT_VIEWS/GANTT_MODES above: a laptop sorted by Top shouldn't
# yank a phone glancing at the same feed to match it. "new" is the default --
# the feed's own long-standing order, unchanged for a device that has never
# touched a chip.
POSTS_SORT_VALUES = ("new", "top", "hot")


def _clean_posts_sort(value: object) -> str:
    if isinstance(value, str) and value in POSTS_SORT_VALUES:
        return value
    return "new"


# None | Priority | Assignee | Tag -- the board's own swimlane grouping
# (slice 9A), one per device like PROJECT_VIEWS/GANTT_MODES above rather than
# one per project: a device that grouped one board by Assignee almost
# certainly wants every OTHER board it opens grouped the same way too, the
# same "one setting, not one per thing it applies to" call POSTS_SORT_VALUES
# already makes for the feed.
BOARD_GROUP_VALUES = ("none", "priority", "assignee", "tag")


def _clean_board_group(value: object) -> str:
    if isinstance(value, str) and value in BOARD_GROUP_VALUES:
        return value
    return "none"


# Comfortable | Compact -- the board's own card density toggle (slice 9A),
# same one-per-device scope as BOARD_GROUP_VALUES just above.
DENSITY_VALUES = ("comfortable", "compact")


def _clean_density(value: object) -> str:
    if isinstance(value, str) and value in DENSITY_VALUES:
        return value
    return "comfortable"


# The filter bar's own five keys, see services/projects.py's own
# _item_matches_filters docstring for what each one means. Stored per
# PROJECT (unlike BOARD_GROUP_VALUES/DENSITY_VALUES above) because a filter
# set is a statement about which cards on THIS board you're looking for, not
# a display preference that should follow you to every other board you open
# -- keyed by project id (as a string; JSON object keys are always strings)
# so opening a different board doesn't inherit -- or clobber -- this one's
# filters.
_MAX_FILTER_VALUE_LEN = 64
_MAX_FILTERED_PROJECTS = 30  # a device filtering more boards than that is not being courteous to its own cookie


def _clean_board_filters(value: object) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for project_id, filters in list(value.items())[:_MAX_FILTERED_PROJECTS]:
        if not (isinstance(project_id, str) and project_id.isdigit()):
            continue
        if not isinstance(filters, dict):
            continue
        cleaned: dict[str, str] = {}
        for key in ("assignee", "priority", "tag", "due", "q"):
            raw = filters.get(key)
            if isinstance(raw, str) and raw.strip():
                cleaned[key] = raw.strip()[:_MAX_FILTER_VALUE_LEN]
        if cleaned:
            out[project_id] = cleaned
    return out


# RETIRED: the homepage no longer has draggable/collapsible cards (it is a
# two-column feed now, see services/recent.py), so nothing reads or writes
# these two keys any more. They stay parsed, and round-tripped by
# serialize_view, so an existing cookie that carries them keeps loading and a
# rollback to the old homepage finds its saved arrangement intact.
#
# The homepage's own card order (slice 9F) -- one list per device, like
# PROJECT_VIEWS/GANTT_MODES/POSTS_SORT_VALUES above, since "which card sits
# on top" is a preference about the homepage itself, not about any one
# section. Reuses _clean_list wholesale: a card order is exactly what that
# helper already produces -- a short, deduped list of lowercase slugs -- and
# a value it can't make sense of (a card kind removed since, a hand-edited
# cookie) degrades to "no order recorded", which ui.py's own resolver reads
# as "render every current card in its default order". home_collapsed is the
# phone's own "which cards are collapsed" set, same shape and same reuse.
def _clean_home_order(value: object) -> list[str]:
    return _clean_list(value)


def _clean_home_collapsed(value: object) -> list[str]:
    return _clean_list(value)


def read(raw_cookie: str | None) -> dict[str, object]:
    """Parse the cookie into {"hidden_sections": [...], "hidden_note_tags": [...], "name": "...", "project_view": "...", "gantt_mode": "...", "posts_sort": "...", "board_filters": {...}, "board_group": "...", "board_density": "...", "home_order": [...], "home_collapsed": [...]}."""
    empty: dict[str, object] = {
        "hidden_sections": [], "hidden_note_tags": [], "name": "", "project_view": "board",
        "gantt_mode": "Day", "posts_sort": "new", "board_filters": {}, "board_group": "none",
        "board_density": "comfortable",
        "home_order": [], "home_collapsed": [],
    }
    if not raw_cookie:
        return empty
    try:
        payload = json.loads(raw_cookie)
    except (json.JSONDecodeError, TypeError):
        return empty
    if not isinstance(payload, dict):
        return empty
    # `muted_handles`/`followed_handles` (the old follow/mute feature,
    # removed) are simply never read back -- an old cookie that still
    # carries them from a browser that hasn't saved anything since degrades
    # to "ignore them", the same "unknown keys are harmless" contract every
    # other stale field in this cookie already gets.
    return {
        "hidden_sections": _clean_list(payload.get("hidden_sections")),
        "hidden_note_tags": _clean_list(payload.get("hidden_note_tags")),
        "name": _clean_name(payload.get("name")),
        "project_view": _clean_project_view(payload.get("project_view")),
        "gantt_mode": _clean_gantt_mode(payload.get("gantt_mode")),
        "posts_sort": _clean_posts_sort(payload.get("posts_sort")),
        "board_filters": _clean_board_filters(payload.get("board_filters")),
        "board_group": _clean_board_group(payload.get("board_group")),
        "board_density": _clean_density(payload.get("board_density")),
        "home_order": _clean_home_order(payload.get("home_order")),
        "home_collapsed": _clean_home_collapsed(payload.get("home_collapsed")),
    }


def serialize(
    hidden_sections: list[str], hidden_note_tags: list[str], name: str = "",
    project_view: str = "", gantt_mode: str = "", posts_sort: str = "",
    board_filters: dict[str, dict[str, str]] | None = None,
    board_group: str = "", board_density: str = "",
    home_order: list[str] | None = None, home_collapsed: list[str] | None = None,
) -> str:
    payload = {
        "hidden_sections": _clean_list(hidden_sections),
        "hidden_note_tags": _clean_list(hidden_note_tags),
    }
    cleaned_name = _clean_name(name)
    if cleaned_name:
        payload["name"] = cleaned_name
    if project_view in PROJECT_VIEWS and project_view != "board":
        payload["project_view"] = project_view
    if gantt_mode in GANTT_MODES and gantt_mode != "Day":
        payload["gantt_mode"] = gantt_mode
    if posts_sort in POSTS_SORT_VALUES and posts_sort != "new":
        payload["posts_sort"] = posts_sort
    cleaned_filters = _clean_board_filters(board_filters)
    if cleaned_filters:
        payload["board_filters"] = cleaned_filters
    if board_group in BOARD_GROUP_VALUES and board_group != "none":
        payload["board_group"] = board_group
    if board_density in DENSITY_VALUES and board_density != "comfortable":
        payload["board_density"] = board_density
    cleaned_order = _clean_home_order(home_order)
    if cleaned_order:
        payload["home_order"] = cleaned_order
    cleaned_collapsed = _clean_home_collapsed(home_collapsed)
    if cleaned_collapsed:
        payload["home_collapsed"] = cleaned_collapsed
    return json.dumps(payload, separators=(",", ":"))


def is_active(view: dict[str, list[str] | str]) -> bool:
    """Whether this device is hiding anything at all -- drives the badge that
    stops a hidden section from looking like a section that was never built."""
    return bool(view["hidden_sections"] or view["hidden_note_tags"])


def serialize_view(view: dict[str, object], **overrides: object) -> str:
    """Re-serialize a whole read() dict with a few fields changed.

    Ten routes each rebuilt the cookie by hand, and every slice that added a
    field had to find all ten -- two of them missed one and quietly wiped the
    user's mute list or card order on an unrelated save. Callers should use
    this instead of serialize() with a positional list.
    """
    v = dict(view); v.update(overrides)
    return serialize(
        v.get("hidden_sections", []), v.get("hidden_note_tags", []), v.get("name", ""),
        v.get("project_view", ""), v.get("gantt_mode", ""), v.get("posts_sort", ""),
        v.get("board_filters"), v.get("board_group", ""), v.get("board_density", ""),
        home_order=v.get("home_order"), home_collapsed=v.get("home_collapsed"),
    )

