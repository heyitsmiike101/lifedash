"""Phase 176 (slice 17C): the phone bottom bar shows only the sections you
pinned, plus a trailing More tab for whatever else Menu options still shows.

the owner's own words: "Add a global setting for what tools are directly available
in the mobile menu -- the mobile menu should have a more button that expands
for anything that's hidden."

`Section.mobile_pinned` (migration v33) is GLOBAL, the same shape as
`Section.hidden`/`custom_title` before it -- one bar layout for whoever's
phone opens the dashboard, not a per-device pin list on top of a shared menu
order. `overview`/`settings` can never be unpinned, same enforcement style as
`ui_toggle_menu_visibility` refusing to hide either. The desktop rail ignores
the column entirely: every row renders exactly as it always has, and only
app.css's compact-layout media query (<=860px/620px) hides an unpinned row's
own tab and turns on the trailing `.nav-more` details holding a second copy of
it -- see partials/nav_list.html's `_row` macro for why there are two copies
rather than one node moved between two containers.

Model default is True, but as of slice 18A `bootstrap.SEED_SECTIONS` carries
its own explicit `mobile_pinned` per row, matching the exact rule the v33
backfill applies to an upgrading install: overview/settings plus the first
FOUR others by sort_order (weather, bookmarks, lists, projects) pinned, the
rest (posts, notes, files) not. Before that fix, a brand-new install (this
suite's own DB included, see tests/conftest.py) took the bare model default
and pinned every section, so a fresh install's phone bar never showed a More
tab until the owner unpinned something by hand -- see audit finding d-P2. The
migration's own backfill (`_v32_db` below stands in for a pre-v33 table)
still exists for an install actually upgrading FROM before this column, and
now produces the identical pinned set a fresh install seeds -- see
test_phase146_notification_migration.py's own `v1_2_db` fixture for the same
upgrade-fixture pattern.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import create_engine, inspect, select, text

from app.migrations.versions import SCHEMA_VERSION, _v33_mobile_pinned
from app.models import Base, Section

# Bootstrap's own SEED_SECTIONS slugs and sort_order, minus the
# `mobile_pinned` column this migration adds -- a stand-in for a real
# pre-v33 install's `section` table.
_V32_SECTIONS = [
    ("overview", "Dashboard", "overview", "home", 10),
    ("weather", "Weather", "weather", "storm", 20),
    ("bookmarks", "Bookmarks", "bookmarks", "bookmark", 25),
    ("projects", "Projects", "projects", "board", 28),
    ("posts", "Posts", "posts", "feed", 30),
    ("notes", "Notes", "notes", "note", 64),
    ("files", "Files", "files", "folder", 66),
    ("settings", "Settings", "settings", "gear", 900),
]


@pytest.fixture
def v32_db(tmp_path):
    """A `section` table exactly as v32 (this migration's predecessor) leaves
    it -- no `mobile_pinned` column -- so `_v33_mobile_pinned`'s own ALTER +
    backfill actually has something to do. A fresh table built by create_all()
    already carries the column (see the no-op test below), so exercising the
    backfill body needs a table that predates it, the same way
    test_phase146_notification_migration.py's `v1_2_db` does for v30."""
    engine = create_engine(f"sqlite:///{tmp_path / 'v32.db'}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE section ("
            "id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, title VARCHAR(128), "
            "kind VARCHAR(32), template VARCHAR(128), icon VARCHAR(64), "
            "sort_order INTEGER, enabled BOOLEAN, pinnable BOOLEAN, config JSON, "
            "custom_title VARCHAR(128), hidden BOOLEAN NOT NULL DEFAULT 0)"
        ))
        for slug, title, kind, icon, sort_order in _V32_SECTIONS:
            conn.execute(text(
                "INSERT INTO section (slug, title, kind, icon, sort_order, "
                "enabled, pinnable, config, hidden) VALUES "
                "(:slug, :title, :kind, :icon, :sort_order, 1, 0, '{}', 0)"
            ), {"slug": slug, "title": title, "kind": kind, "icon": icon,
                "sort_order": sort_order})
    return engine


def _pinned(engine) -> dict[str, bool]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT slug, mobile_pinned FROM section")).all()
    return {slug: bool(pinned) for slug, pinned in rows}


def _columns(engine) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns("section")}


# --------------------------------------------------------------- migration


def test_schema_is_at_v33():
    assert SCHEMA_VERSION == 38


def test_the_migration_adds_the_column_and_backfills_exactly_six_pinned(v32_db):
    with v32_db.begin() as conn:
        _v33_mobile_pinned(conn)
    assert "mobile_pinned" in _columns(v32_db)
    pinned = _pinned(v32_db)
    # overview + settings + the first four others by sort_order: weather,
    # bookmarks, projects, posts. notes(64) and files(66) land behind More.
    assert {slug for slug, is_pinned in pinned.items() if is_pinned} == {
        "overview", "settings", "weather", "bookmarks", "projects", "posts",
    }
    assert {slug for slug, is_pinned in pinned.items() if not is_pinned} == {
        "notes", "files",
    }


def test_running_it_twice_backfills_only_once(v32_db):
    with v32_db.begin() as conn:
        _v33_mobile_pinned(conn)
    pinned_after_first = _pinned(v32_db)

    # A second run must not re-run the backfill and stomp a pin someone (or
    # Settings) has since changed by hand.
    with v32_db.begin() as conn:
        conn.execute(text(
            "UPDATE section SET mobile_pinned = 1 WHERE slug = 'notes'"
        ))
    with v32_db.begin() as conn:
        _v33_mobile_pinned(conn)
    pinned_after_second = _pinned(v32_db)

    assert pinned_after_second["notes"] is True  # the hand-edit survived
    assert pinned_after_second != pinned_after_first
    # Nothing else moved -- only the column the manual UPDATE touched changed.
    for slug in pinned_after_first:
        if slug != "notes":
            assert pinned_after_second[slug] == pinned_after_first[slug]


def test_it_is_a_no_op_against_a_current_table(tmp_path):
    """A fresh install's `section` comes from create_all() with the column
    already present (default True for every row) -- the migration must be
    safe to run over it anyway, since run_migrations() runs the whole chain
    in version order for any DB that isn't brand new."""
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO section (slug, title, kind, icon, sort_order, enabled, "
            "pinnable, hidden, mobile_pinned, config) VALUES "
            "('weather', 'Weather', 'weather', 'storm', 20, 1, 0, 0, 1, '{}')"
        ))
    before = _columns(engine)
    with engine.begin() as conn:
        _v33_mobile_pinned(conn)
    assert _columns(engine) == before
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT mobile_pinned FROM section WHERE slug = 'weather'"
        )).one()
    assert bool(row[0]) is True  # untouched, not reset by a stray backfill


def test_section_model_carries_the_column(session):
    row = session.scalar(select(Section).where(Section.slug == "weather"))
    assert row is not None
    assert hasattr(row, "mobile_pinned")


# ------------------------------------------------------------------ routes


def _set_pinned(client, slug: str, pinned: bool):
    return client.post(
        f"/ui/settings/menu/{slug}/phone",
        data={"pinned": "1" if pinned else ""},
        follow_redirects=False,
    )


@pytest.fixture(autouse=True)
def _restore_notes_default_pin(client):
    """Every test below that uses "notes" as its scratch toggle target
    restores it to True in its own `finally` -- a leftover from before
    slice 18A, when every section (including notes) started pinned. Now
    that notes' own seeded default is False (see module docstring), a
    True-restoring test would otherwise permanently flip notes to pinned
    for the rest of the suite the first time any of them ran. This fixture
    is the one place that puts it back to its REAL default after every test
    in this module, regardless of what an individual test's own cleanup
    left it at."""
    yield
    _set_pinned(client, "notes", False)


def test_toggling_the_phone_pin_flips_the_column(client, session):
    r = _set_pinned(client, "notes", False)
    try:
        assert r.status_code == 200
        row = session.scalar(select(Section).where(Section.slug == "notes"))
        assert row.mobile_pinned is False
    finally:
        _set_pinned(client, "notes", True)
    # The route commits through a DIFFERENT session (the app's own,
    # per-request one) -- this test's own `session` fixture won't see that
    # write on a re-SELECT of an object it already loaded unless its
    # identity map is told to drop the stale copy first.
    session.expire_all()
    row = session.scalar(select(Section).where(Section.slug == "notes"))
    assert row.mobile_pinned is True


def test_toggling_the_phone_pin_returns_both_oob_fragments(client):
    r = _set_pinned(client, "notes", False)
    try:
        assert r.status_code == 200
        assert "HX-Redirect" not in r.headers
        assert 'id="menu-order"' in r.text
        assert 'hx-swap-oob="true"' in r.text
        assert 'id="nav-list"' in r.text
    finally:
        _set_pinned(client, "notes", True)


def test_overview_and_settings_refuse_the_phone_toggle(client, session):
    r = _set_pinned(client, "settings", False)
    assert r.status_code == 404
    r = _set_pinned(client, "overview", False)
    assert r.status_code == 404

    row = session.scalar(select(Section).where(Section.slug == "settings"))
    assert row.mobile_pinned is True
    row = session.scalar(select(Section).where(Section.slug == "overview"))
    assert row.mobile_pinned is True


def test_a_missing_section_404s(client):
    r = _set_pinned(client, "not-a-real-slug", True)
    assert r.status_code == 404


# --------------------------------------------------------------------- nav


def _li_classes_for(html: str, slug: str) -> list[str]:
    """The `class` attribute of every `<li>` wrapping a `data-slug="{slug}"`
    link, in document order. An unpinned section renders TWICE (the main-list
    copy app.css hides on a phone, plus a second copy inside the More
    details) -- see nav_list.html's `_row` macro."""
    pattern = re.compile(
        r'<li class="([^"]*)">\s*<a[^>]*data-slug="' + re.escape(slug) + r'"',
        re.DOTALL,
    )
    return pattern.findall(html)


def test_a_fresh_install_already_overflows_into_more(client):
    """As of slice 18A, `bootstrap.SEED_SECTIONS` seeds `mobile_pinned` with
    the same rule the v33 backfill applies to an upgrade (see module
    docstring) -- so a brand-new install (this suite's own DB) shows the
    More tab from the very first boot, not only after the owner unpins something
    by hand.

    "files" is left out of the nav-rendering half of this check on purpose:
    `section_page`'s own sidebar builder (app/routers/ui.py) drops the Files
    row entirely until a NAS is configured (`files_svc.settings_view(...)
    ["configured"]`) -- unrelated to mobile_pinned, and this suite's own
    `client` fixture never configures one, so Files never appears in `/`'s
    nav at all here. Its own `mobile_pinned` DEFAULT is still asserted
    directly (no nav rendering involved) in
    tests/test_phase182_audit_lists.py's own bootstrap-level check.
    """
    html = client.get("/").text
    nav = html[html.index('id="nav-list"'):]
    assert "nav-more-item" in nav
    assert "nav-more-menu" in nav
    # overview/settings + the first four others by sort_order stay single-tab.
    for slug in ("weather", "bookmarks", "lists", "projects"):
        classes = _li_classes_for(html, slug)
        assert len(classes) == 1
        assert "nav-phone-hidden" not in classes[0]
    # posts/notes land behind More by default (files: see docstring above).
    for slug in ("posts", "notes"):
        classes = _li_classes_for(html, slug)
        assert len(classes) == 2
        assert "nav-phone-hidden" in classes[0]
        assert "nav-phone-hidden" not in classes[1]


def test_unpinning_a_section_renders_it_twice_main_hidden_more_visible(client):
    _set_pinned(client, "notes", False)
    try:
        html = client.get("/").text
        classes = _li_classes_for(html, "notes")
        assert len(classes) == 2
        assert "nav-phone-hidden" in classes[0]       # the main-list copy
        assert "nav-phone-hidden" not in classes[1]   # the More copy

        nav = html[html.index('id="nav-list"'):]
        assert "nav-more-item" in nav
        more = nav[nav.index("nav-more-menu"):]
        assert 'data-slug="notes"' in more
        # Weather stayed pinned -- only a single, ordinary tab, not in More.
        weather_classes = _li_classes_for(html, "weather")
        assert len(weather_classes) == 1
        assert "nav-phone-hidden" not in weather_classes[0]
    finally:
        _set_pinned(client, "notes", True)


def test_a_hidden_section_appears_in_neither_bar_nor_more(client):
    """Section.hidden (Menu options' Show checkbox) is filtered out of
    `nav_sections` before this slice's split ever runs -- a hidden section
    was never a candidate for a phone tab OR a More entry, whether pinned or
    not."""
    _set_pinned(client, "weather", False)
    client.post("/ui/settings/menu/weather/show", data={"show": ""},
                follow_redirects=False)
    try:
        html = client.get("/").text
        nav = html[html.index('id="nav-list"'):html.index("</ul>")]
        assert 'data-slug="weather"' not in nav
    finally:
        client.post("/ui/settings/menu/weather/show", data={"show": "1"},
                    follow_redirects=False)
        _set_pinned(client, "weather", True)


def test_active_section_highlighting_targets_both_copies(client):
    """app.js has to `querySelectorAll` (not `querySelector`) the current
    slug's `.nav-link`s now that an unpinned section has two of them -- this
    only pins the DOM shape the script depends on; the script itself isn't
    executed by a TestClient."""
    _set_pinned(client, "notes", False)
    try:
        html = client.get("/notes").text
        nav = html[html.index('id="nav-list"'):]
        assert nav.count('data-slug="notes"') == 2
    finally:
        _set_pinned(client, "notes", True)


def test_escaping_of_a_custom_title_inside_the_more_list(client):
    _set_pinned(client, "notes", False)
    client.post("/ui/settings/menu/notes/rename",
                data={"title": "<b>Scratch</b>"}, follow_redirects=False)
    try:
        html = client.get("/").text
        nav = html[html.index('id="nav-list"'):]
        more = nav[nav.index('nav-more-menu'):]
        assert "<b>Scratch</b>" not in more
        assert "&lt;b&gt;Scratch&lt;/b&gt;" in more
    finally:
        client.post("/ui/settings/menu/notes/rename", data={"title": ""},
                    follow_redirects=False)
        _set_pinned(client, "notes", True)


# ------------------------------------------------------------- Menu options


def test_menu_options_row_carries_the_phone_checkbox(client):
    # "lists" is one of the first four others by sort_order, so it's pinned
    # by default (see module docstring) -- "notes" is not, as of slice 18A.
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    row = panel[panel.index('data-slug="lists"'):]
    row = row[:row.index("</div>")]
    assert 'hx-post="/ui/settings/menu/lists/phone"' in row
    assert 'name="pinned"' in row
    # Pinned by default -- the checkbox's own `checked` attribute, not just
    # any "checked" text elsewhere in the row (the Show checkbox has one too).
    assert re.search(r'name="pinned" value="1"\s*checked', row)


def test_menu_options_row_for_an_unpinned_by_default_section_has_no_checked(client):
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    row = panel[panel.index('data-slug="notes"'):]
    row = row[:row.index("</div>")]
    assert 'hx-post="/ui/settings/menu/notes/phone"' in row
    assert not re.search(r'name="pinned" value="1"\s*checked', row)


def test_settings_row_has_no_phone_checkbox(client):
    """settings is always on the bar -- no checkbox to turn that off, same
    convention as its own missing Show checkbox."""
    html = client.get("/settings").text
    panel = html[html.index('id="menu-order"'):]
    row = panel[panel.index('data-slug="settings"'):]
    row = row[:row.index("</div>")]
    assert 'name="pinned"' not in row


def test_settings_menu_options_hint_mentions_the_more_tab(client):
    html = client.get("/settings").text
    assert "More tab" in html
