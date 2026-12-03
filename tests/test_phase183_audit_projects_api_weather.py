"""Phase 183: slice 18B's fix-round for five findings the v1.44.0 audit
pass turned up (AUDIT_FINDINGS_a/b/c/d.md):

1. Projects' Start column borrowed Due's "Nd overdue" wording for a date
   that simply started in the past -- `due_label()` gains a `kind` param
   (and `start_label()` sibling filter) so Start reads "started Nd ago"
   instead.
2. `plain_text()` (inbox excerpts, ntfy bodies, search snippets) turned
   every literal `_`/`-` in a word into a space, not just markdown markup --
   `@auditor_c` read back as `@auditor c`.
3. `?since=` silently did nothing on `GET /api/v1/lists`, `/api/v1/projects`
   and `/api/v1/actors`, unlike notes/posts/inbox/project-items, despite
   CLAUDE.md's old blanket claim that "list endpoints accept `?since=`".
4. `/weather` (and the Home weather card) rendered a full personalised-
   looking forecast for the seeded placeholder location (the geographic
   centre of the US) with only a small hint as the tell -- now an empty
   state instead, gated on `home_location_state == "unset"`.
5. Doc-only fixes: Home's "Using it" help copy now lists Lists among the
   per-section cards, and CLAUDE.md's manifest bullet names the real
   `/api/v1/health` / `/api/v1/version` paths.
"""

from __future__ import annotations

import os
from datetime import date, timedelta

import pytest
from sqlalchemy import text

from app.models import KVSetting
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import markdown as md
from app.services.docs_content import LLMS_TXT
from app.templating import due_label, start_label

MARK = "p183"


# --------------------------------------------------------------- fix 1: due_label kind


def test_a_past_start_date_reads_started_ago_not_overdue():
    today = date(2026, 9, 19)
    started = today - timedelta(days=14)
    assert start_label(started, today) == "Started 14d ago"
    # The Due filter, unchanged, still says "overdue" for the same delta.
    assert due_label(started, today) == "14d overdue"


def test_a_start_label_today_tomorrow_future_wording():
    today = date(2026, 9, 19)
    assert start_label(today, today) == "Starts today"
    assert start_label(today + timedelta(days=1), today) == "Starts tomorrow"
    assert start_label(today - timedelta(days=1), today) == "Started yesterday"
    assert start_label(today + timedelta(days=3), today) == "Starts in 3d"


def test_a_due_label_kind_due_is_unchanged_by_the_new_parameter():
    today = date(2026, 9, 19)
    assert due_label(today, today) == "Today"
    assert due_label(today - timedelta(days=2), today) == "2d overdue"
    assert due_label(today, today, kind="due") == "Today"


def test_a_projects_table_partial_uses_start_label_for_the_start_column():
    """Guards against the bug recurring silently: the template must call the
    new filter, not fall back to due_label's overdue wording."""
    src = (open("app/templates/partials/projects_table.html", encoding="utf-8").read())
    assert "row.start_date | start_label(today_date)" in src
    assert "row.start_date | due_label(today_date)" not in src


def test_a_gantt_phone_range_label_uses_start_label_for_the_start_end():
    src = open("app/templates/partials/projects_gantt.html", encoding="utf-8").read()
    assert "t.start | start_label(today_date)" in src
    # The end/due side of the range keeps due_label's wording.
    assert "t.end | due_label(today_date)" in src


# ------------------------------------------------------------- fix 2: plain_text()


def test_b_plain_text_survives_a_handle_with_an_underscore():
    assert md.plain_text("MCP mention @auditor_c test") == "MCP mention @auditor_c test"


def test_b_plain_text_survives_a_hyphenated_word():
    assert md.plain_text("This is a well-known fact") == "This is a well-known fact"


def test_b_plain_text_still_strips_bold_markup():
    assert md.plain_text("**bold**") == "bold"
    assert md.plain_text("__bold__") == "bold"


def test_b_plain_text_still_strips_heading_markup():
    assert md.plain_text("# Heading") == "Heading"


def test_b_plain_text_still_strips_inline_code_backticks():
    assert md.plain_text("`code`") == "code"


def test_b_plain_text_still_strips_strikethrough():
    assert md.plain_text("~~gone~~") == "gone"


def test_b_plain_text_still_strips_blockquote_and_hr_markers():
    assert md.plain_text("> quoted line") == "quoted line"
    assert md.plain_text("body\n---\nmore") == "body more"


def test_b_plain_text_handle_and_tag_together_matches_the_audit_repro():
    # AUDIT_FINDINGS_c.md's exact repro: only the underscore was wrong before
    # this fix; the leading '#' on an inline (not line-start) tag was never
    # heading markup, so it always survived and still does.
    out = md.plain_text("Updated body @auditor_c #audit")
    assert out == "Updated body @auditor_c #audit"


# -------------------------------------------------------------- fix 3: ?since=


def _key_for(session, handle, *, scopes):
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title())
    key, plaintext = api_keys_svc.create_key(session, name=f"{handle}-key", actor=actor, scopes=scopes)
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _auth(plaintext):
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _clean(session):
    def _wipe():
        session.execute(text("DELETE FROM list_item"))
        session.execute(text("DELETE FROM list_section"))
        session.execute(text("DELETE FROM list_board WHERE name LIKE :m"), {"m": f"{MARK}%"})
        session.execute(text("DELETE FROM project WHERE name LIKE :m"), {"m": f"{MARK}%"})
        session.execute(text("DELETE FROM api_key WHERE name LIKE '%-key'"))
        session.execute(text("DELETE FROM actor WHERE handle LIKE :m"), {"m": f"{MARK}%"})
        session.commit()

    _wipe()
    yield
    _wipe()


def test_c_lists_since_filters_to_boards_updated_at_or_after(client, session):
    _, plaintext = _key_for(session, f"{MARK}-a", scopes={"lists": "rw"})
    r = client.get("/api/v1/lists", headers=_auth(plaintext), params={"since": "2099-01-01T00:00:00Z"})
    assert r.status_code == 200
    assert r.json() == []

    r = client.post("/api/v1/lists", headers=_auth(plaintext), json={"name": f"{MARK}-board", "kind": "todo"})
    assert r.status_code == 201
    r = client.get("/api/v1/lists", headers=_auth(plaintext), params={"since": "2099-01-01T00:00:00Z"})
    assert r.json() == []
    r = client.get("/api/v1/lists", headers=_auth(plaintext), params={"since": "2000-01-01T00:00:00Z"})
    assert any(b["name"] == f"{MARK}-board" for b in r.json())


def test_c_projects_since_filters_to_boards_updated_at_or_after(client, session):
    _, plaintext = _key_for(session, f"{MARK}-b", scopes={"projects": "rw"})
    r = client.post("/api/v1/projects", headers=_auth(plaintext), json={"name": f"{MARK}-project"})
    assert r.status_code == 201
    r = client.get("/api/v1/projects", headers=_auth(plaintext), params={"since": "2099-01-01T00:00:00Z"})
    assert r.status_code == 200
    assert not any(p["name"] == f"{MARK}-project" for p in r.json())
    r = client.get("/api/v1/projects", headers=_auth(plaintext), params={"since": "2000-01-01T00:00:00Z"})
    assert any(p["name"] == f"{MARK}-project" for p in r.json())


def test_c_actors_since_filters_to_actors_created_at_or_after(client, session):
    _, plaintext = _key_for(session, f"{MARK}-c", scopes={"posts": "rw"})
    r = client.get("/api/v1/actors", headers=_auth(plaintext), params={"since": "2099-01-01T00:00:00Z"})
    assert r.status_code == 200
    assert not any(a["handle"] == f"{MARK}-c" for a in r.json())
    r = client.get("/api/v1/actors", headers=_auth(plaintext), params={"since": "2000-01-01T00:00:00Z"})
    assert any(a["handle"] == f"{MARK}-c" for a in r.json())


def test_c_since_garbage_is_a_422_with_a_code(client, session):
    _, plaintext = _key_for(session, f"{MARK}-d", scopes={"lists": "r", "projects": "r", "posts": "r"})
    for path in ("/api/v1/lists", "/api/v1/projects", "/api/v1/actors"):
        r = client.get(path, headers=_auth(plaintext), params={"since": "not-a-date"})
        assert r.status_code == 422, path
        assert "since" in r.json()["detail"].lower()


def test_c_route_table_purposes_mention_since_on_the_three_routes():
    from app.services.docs_content import ROUTE_TABLE
    by_path = {(r.method, r.path): r.purpose for r in ROUTE_TABLE}
    assert "since" in by_path[("GET", "/api/v1/lists")]
    assert "since" in by_path[("GET", "/api/v1/projects")]
    assert "since" in by_path[("GET", "/api/v1/actors")]


def test_c_manifest_mcp_resource_note_documents_the_empty_base_url_hint():
    assert "base_url_hint" in LLMS_TXT or "base_url_hint" in API_DOCS_MARKDOWN


# -------------------------------------------------------------- fix 4: weather empty state


@pytest.fixture()
def _restore_home(session):
    """save/restore home_lat/lon/label around a test that changes them --
    the DB is shared session-wide across the whole suite."""
    keys = ("home_lat", "home_lon", "home_label")
    before = {k: session.get(KVSetting, k).value for k in keys}
    yield
    for k in keys:
        row = session.get(KVSetting, k)
        row.value = before[k]
    session.commit()


def _fake_forecast():
    # Same minimal always-available shape test_phase142_home_weather_nits.py's
    # own _forecast()/_weather_calm build -- a real payload, no network call,
    # so this module never touches weather_cache (test_phase31_leaks.py hard-
    # codes some of those keys and expects them absent at the top of its own
    # tests -- a real geocode+fetch from here previously collided with one).
    return {
        "available": True, "stale": False, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [], "alerts": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {
            "available": True, "stale": False,
            "current": {"temp": 84, "feels_like": 84, "humidity": 60, "short": "Sunny",
                        "pop": 0, "wind_speed": "5 mph", "wind_direction": "N"},
            "days": [{"date": "2026-09-19", "high": 88, "low": 74, "pop": 0,
                      "short": "Sunny", "wind_mph": 5, "wind_dir": "N"}],
            "hourly": [{"time": "2026-09-19T10:00:00-04:00", "temp": 84, "pop": 0,
                        "humidity": 60, "wind_mph": 5, "wind_dir": "N", "short": "Sunny"}],
        },
    }


@pytest.fixture()
def _weather_available(monkeypatch):
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _fake_forecast(),
    )


def test_d_weather_page_shows_empty_state_for_the_placeholder_location(
    client, session, _restore_home, _weather_available,
):
    # A fresh test DB is seeded with the placeholder itself (app/config.py's
    # defaults), so no write is even needed for this half of the check --
    # but set it explicitly so the test doesn't depend on suite ordering.
    session.get(KVSetting, "home_lat").value = 39.8283
    session.get(KVSetting, "home_lon").value = -98.5795
    session.get(KVSetting, "home_label").value = "Set your location in Settings"
    session.commit()

    r = client.get("/weather")
    assert r.status_code == 200
    assert "No location yet" in r.text
    assert 'class="wx-hero' not in r.text
    assert "Next 24 hours" not in r.text
    assert "Next 7 days" not in r.text


def test_d_weather_page_shows_full_forecast_for_a_real_location(
    client, session, _restore_home, _weather_available,
):
    # A real, deliberately-chosen location (home_coords_set() true) -- the
    # forecast itself is mocked (see _weather_available above) so this stays
    # a template/gating test, not a live-network one.
    session.get(KVSetting, "home_lat").value = 25.7617
    session.get(KVSetting, "home_lon").value = -80.1918
    session.get(KVSetting, "home_label").value = "Miami, FL"
    session.commit()

    r = client.get("/weather")
    assert r.status_code == 200
    assert "No location yet" not in r.text
    assert "Next 24 hours" in r.text
    assert "Next 7 days" in r.text


def test_d_home_weather_card_empty_state_for_the_placeholder_location(
    client, session, _restore_home, _weather_available,
):
    session.get(KVSetting, "home_lat").value = 39.8283
    session.get(KVSetting, "home_lon").value = -98.5795
    session.get(KVSetting, "home_label").value = "Set your location in Settings"
    session.commit()

    r = client.get("/")
    assert r.status_code == 200
    assert "No location yet" in r.text


# -------------------------------------------------------------- fix 5: docs


def test_e_home_help_using_it_mentions_lists():
    src = open("app/templates/help/_using_home.html", encoding="utf-8").read()
    assert "Lists" in src


@pytest.mark.skipif(
    not os.path.exists("CLAUDE.md"),
    reason="CLAUDE.md isn't copied into the Docker test image (only app/, "
           "tests/, tools/webkit/*.mjs are, per the Dockerfile's `test` "
           "stage) -- this only runs against a host checkout.",
)
def test_e_claude_md_manifest_bullet_names_the_real_health_version_paths():
    src = open("CLAUDE.md", encoding="utf-8").read()
    assert "/api/v1/health" in src
    assert "/api/v1/version" in src
