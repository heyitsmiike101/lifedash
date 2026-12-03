"""Phase 254: hurricane model tracks ("spaghetti") on the Weather page.

Why these tests exist: the feature takes a 15,000-row ATCF a-deck full of
partial, repeated and overlapping runs and has to draw ONE honest picture from
it. The rules that make it honest -- whole runs only, nothing splicing two
cycles, nothing stale, the GEFS members as their own layer -- are all in
app/services/nhc_models.py, and each is pinned here on a trimmed real deck
(tests/fixtures/nhc_adeck_al092026.dat, Isaias, 2026-10-08) or a synthetic one.
The other half is isolation: model data is a nice-to-have and must never be
the reason a storm card, or the page, fails to render.

No test touches the network: `weather._fetch_live_bytes` is replaced here (and
fails closed for everyone else, see tests/conftest.py).
"""

from __future__ import annotations

import gzip
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.models import StormSnapshot, WeatherCache
from app.services import geo, model_map, nhc_models, weather

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "nhc_adeck_al092026.dat"
STORM_ID = "al092026"


def _deck_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def _deck_gz() -> bytes:
    return gzip.compress(_deck_text().encode("utf-8"))


def _row(cycle, tech, tau, lat="250N", lon="800W", rad="34"):
    return f"AL, 09, {cycle}, 03, {tech}, {tau}, {lat}, {lon}, 50, 990, TS, {rad}"


def _run(cycle, tech, taus=(0, 12, 24, 36), lat0=25.0, lon0=-80.0):
    """A synthetic, viable run drifting north-west."""
    rows = []
    for i, tau in enumerate(taus):
        lat, lon = lat0 + i * 1.0, lon0 - i * 0.5
        rows.append(_row(cycle, tech, tau, f"{int(lat * 10)}N", f"{int(abs(lon) * 10)}W"))
    return rows


def _select(rows):
    return nhc_models.reduce_text("\n".join(rows) + "\n")


def _by_key(payload):
    return {ln["key"]: ln for ln in payload["lines"] if ln["group"] != "ensemble"}


# --------------------------------------------------------------- parser


def test_fixture_is_small_enough_to_live_in_the_repo():
    assert FIXTURE.stat().st_size < 60_000


def test_a_wind_radius_repeat_collapses_to_one_point_per_hour():
    parsed = nhc_models.parse_adeck(_deck_text())
    ofcl = parsed[("2026100718", "OFCL")]
    # The fixture repeats OFCL's hour-12 row for the 34, 50 and 64 kt radii.
    raw = [ln for ln in _deck_text().splitlines()
           if ", 2026100718," in ln and ", OFCL," in ln and ", 12," in ln]
    assert len(raw) == 3
    assert sorted(ofcl) == sorted(set(ofcl))
    assert ofcl[12] == (23.1, -91.8)       # 231N 918W: tenths, W is negative


def test_invalid_coordinates_and_blank_hours_are_rejected():
    rows = [
        _row("2026100800", "OFCL", 12, "0N", "0W"),        # the deck's "no position"
        _row("2026100800", "OFCL", 24, "", "800W"),
        _row("2026100800", "OFCL", 36, "950N", "800W"),    # latitude out of range
        _row("2026100800", "OFCL", 48, "250N", "1900W"),   # longitude out of range
        _row("2026100800", "OFCL", "", "250N", "800W"),    # blank TAU
        _row("2026100800", "OFCL", -24, "250N", "800W"),   # CARQ-style negative hour
        _row("2026100800", "OFCL", 240, "250N", "800W"),   # beyond the 168 h cap
        _row("2026100800", "OFCL", 0, "250N", "800W"),
    ]
    parsed = nhc_models.parse_adeck("\n".join(rows))
    assert parsed == {("2026100800", "OFCL"): {0: (25.0, -80.0)}}


def test_east_longitude_is_positive():
    parsed = nhc_models.parse_adeck(_row("2026100800", "OFCL", 0, "150N", "1750E"))
    assert parsed[("2026100800", "OFCL")][0] == (15.0, 175.0)


# ------------------------------------------------------------- selection


def test_priority_inside_a_cycle_prefers_the_interpolated_code():
    rows = _run("2026100800", "AVNO") + _run("2026100800", "AVNI")
    assert _by_key(_select(rows))["gfs"]["model"] == "AVNI"
    assert _by_key(_select(_run("2026100800", "AVNO")))["gfs"]["model"] == "AVNO"


def test_a_partial_newest_run_falls_back_to_the_older_complete_run_without_splicing():
    older = _run("2026100718", "AVNI", taus=(0, 12, 24, 36, 48), lat0=20.0)
    newer = _run("2026100800", "AVNI", taus=(0, 12), lat0=30.0)      # 2 points: not viable
    ofcl = _run("2026100800", "OFCL")                                 # sets newest = 00Z
    line = _by_key(_select(older + newer + ofcl))["gfs"]
    assert line["cycle"] == "2026100718"
    assert [p[0] for p in line["points"]] == [0, 12, 24, 36, 48]
    assert line["points"][0][1] == 20.0     # all of it from the older run


def test_a_newest_run_with_only_hour_zero_points_is_not_viable():
    rows = _run("2026100718", "AVNI") + [_row("2026100800", "AVNI", 0)] * 5 + _run("2026100800", "OFCL")
    assert _by_key(_select(rows))["gfs"]["cycle"] == "2026100718"


def test_runs_more_than_18_hours_behind_the_newest_cycle_are_dropped():
    rows = (
        _run("2026100800", "OFCL")
        + _run("2026100712", "AVNI")      # 12 h old: kept
        + _run("2026100706", "UKXI")      # 18 h old: kept (the cut is "more than")
        + _run("2026100618", "HMNI")      # 30 h old: dropped
    )
    keys = _by_key(_select(rows))
    assert "gfs" in keys and "ukmet" in keys
    assert "hmon" not in keys


def test_the_newest_cycle_is_judged_from_model_rows_not_the_carq_analysis():
    rows = _run("2026100718", "OFCL") + _run("2026100718", "AVNI") + [_row("2026100800", "CARQ", 0)]
    assert _by_key(_select(rows))["gfs"]["cycle"] == "2026100718"
    assert _select(rows)["newest_cycle"] == "2026100718"


def test_nothing_viable_means_no_payload():
    assert _select([_row("2026100800", "AVNI", 0)]) is None
    assert _select([]) is None
    with pytest.raises(ValueError):
        nhc_models.reduce_gz(gzip.compress(b"AL, 09, 2026100800, 03, AVNI, 0, 250N, 800W, 50\n"))


def _members(cycle, n):
    rows = []
    for i in range(1, n + 1):
        rows += _run(cycle, f"AP{i:02d}", taus=(0, 12, 24, 36), lat0=25 + i * 0.1)
    return rows


def test_the_ensemble_uses_the_newest_cycle_with_ten_viable_members():
    rows = _run("2026100800", "OFCL") + _members("2026100718", 12) + _members("2026100800", 6)
    ens = [ln for ln in _select(rows)["lines"] if ln["group"] == "ensemble"]
    assert len(ens) == 12
    assert {ln["cycle"] for ln in ens} == {"2026100718"}
    assert ens[0]["label"] == "GEFS member 01"


def test_fewer_than_ten_members_anywhere_means_no_ensemble_layer():
    rows = _run("2026100800", "OFCL") + _members("2026100800", 9)
    assert not [ln for ln in _select(rows)["lines"] if ln["group"] == "ensemble"]


def test_the_gefs_mean_is_a_separate_labelled_line_not_a_member():
    rows = _run("2026100800", "OFCL") + _run("2026100800", "AEMN") + _members("2026100800", 10)
    payload = _select(rows)
    mean = _by_key(payload)["gefsmean"]
    assert mean["label"] == "GEFS mean" and mean["group"] == "model"
    assert all(ln["model"] != "AEMN" for ln in payload["lines"] if ln["group"] == "ensemble")


def test_statistical_aids_are_their_own_group():
    rows = _run("2026100800", "OFCL") + _run("2026100800", "XTRP") + _run("2026100800", "TABS")
    stat = {k for k, ln in _by_key(_select(rows)).items() if ln["group"] == "stat"}
    assert stat == {"xtrp", "tabs"}


def test_caps_on_hours_points_and_line_count():
    taus = range(0, 240, 6)
    rows = _run("2026100800", "OFCL", taus=taus)
    for _key, _label, _group, codes in nhc_models.FAMILIES:
        rows += _run("2026100800", codes[0], taus=taus)
    rows += _members("2026100800", 30)
    payload = _select(rows)
    others = [ln for ln in payload["lines"] if ln["group"] != "ensemble"]
    ens = [ln for ln in payload["lines"] if ln["group"] == "ensemble"]
    assert len(others) <= nhc_models.MAX_OTHER_LINES
    assert len(ens) == 30
    assert max(p[0] for ln in payload["lines"] for p in ln["points"]) <= 168
    assert all(p[0] % 12 == 0 for ln in ens for p in ln["points"])
    # the cap sheds the statistical aids before it sheds any model
    assert others[0]["group"] == "official"


def test_the_real_isaias_deck_selects_one_whole_run_per_family():
    payload = nhc_models.reduce_text(_deck_text())
    lines = _by_key(payload)
    assert payload["newest_cycle"] == "2026100800"
    assert lines["ofcl"]["model"] == "OFCL" and lines["ofcl"]["cycle"] == "2026100800"
    # The 00Z cycle is partial (no AVNO/HWRF/members): every line it does have
    # is the whole 00Z run, and a family missing there is not borrowed from 18Z
    # unless 18Z has a complete run of its own.
    assert lines["gfs"]["model"] == "AVNI"
    assert lines["cmcens"]["cycle"] == "2026100718"      # CEMI absent at 00Z: older complete run
    for ln in lines.values():
        taus = [p[0] for p in ln["points"]]
        assert taus == sorted(set(taus)) and len(taus) >= 3
    ens = [ln for ln in payload["lines"] if ln["group"] == "ensemble"]
    assert len(ens) == 12 and {ln["cycle"] for ln in ens} == {"2026100718"}


# ------------------------------------------------------- cache + fetching


@pytest.fixture
def clean_models_cache(client, session):
    def wipe():
        for row in session.query(WeatherCache).filter(WeatherCache.key.like("models:%")).all():
            session.delete(row)
        session.commit()
    wipe()
    yield
    wipe()


def _expire(session, key):
    row = session.get(WeatherCache, key)
    row.fetched_at = datetime.now(UTC) - timedelta(seconds=999_999)
    session.commit()


def _serve(monkeypatch, data):
    calls = []

    def fake(url, headers):
        calls.append(url)
        if isinstance(data, Exception):
            raise data
        return data

    monkeypatch.setattr(weather, "_fetch_live_bytes", fake)
    return calls


def test_invalid_storm_ids_never_become_a_url(session, monkeypatch, clean_models_cache):
    calls = _serve(monkeypatch, _deck_gz())
    for bad in (None, "", "AL09", "al09202", "xx092026", "al092026/../../etc", "al0920266",
                "../al092026", 12345, "al09 2026"):
        assert nhc_models.adeck_url(bad) is None
        assert weather.fetch_model_tracks(session, bad) is None
    assert calls == []
    assert nhc_models.adeck_url("AL092026") == "https://ftp.nhc.noaa.gov/atcf/aid_public/aal092026.dat.gz"
    assert nhc_models.adeck_url("ep012026").endswith("/aep012026.dat.gz")
    assert nhc_models.adeck_url("cp012026").endswith("/acp012026.dat.gz")


def test_a_cold_fetch_stores_only_the_reduced_json_under_a_versioned_key(session, monkeypatch, clean_models_cache):
    calls = _serve(monkeypatch, _deck_gz())
    payload = weather.fetch_model_tracks(session, STORM_ID)
    session.commit()
    assert calls == [nhc_models.adeck_url(STORM_ID)]
    row = session.get(WeatherCache, "models:v1:al092026")
    assert row is not None and row.ttl_s == nhc_models.MODELS_TTL == 1800
    stored = json.loads(row.payload)
    assert stored["v"] == 1 and stored["lines"]
    assert len(row.payload) < 60_000                  # not the 45 KB deck, let alone the 220 KB gzip
    assert payload["source_url"] == nhc_models.adeck_url(STORM_ID)
    assert "source_url" not in stored


def test_cold_and_background_refresh_store_the_same_shape(session, monkeypatch, clean_models_cache):
    _serve(monkeypatch, _deck_gz())
    key = nhc_models.cache_key(STORM_ID)
    url = nhc_models.adeck_url(STORM_ID)

    weather.fetch_with_cache(session, key, url, 1800, reducer=nhc_models.reduce_gz)
    session.commit()
    cold = session.get(WeatherCache, key).payload

    # Same key, now holding something old and expired: REFRESH_IN_BACKGROUND is
    # False under test, so the refresh path runs inline on this call.
    session.get(WeatherCache, key).payload = '{"v":1,"newest_cycle":"x","lines":[]}'
    session.commit()
    _expire(session, key)
    weather.fetch_with_cache(session, key, url, 1800, reducer=nhc_models.reduce_gz)
    session.expire_all()
    background = session.get(WeatherCache, key).payload

    assert background == cold
    assert json.loads(background)["lines"]


def test_a_bad_download_keeps_the_previous_good_payload(session, monkeypatch, clean_models_cache):
    _serve(monkeypatch, _deck_gz())
    first = weather.fetch_model_tracks(session, STORM_ID)
    session.commit()
    key = nhc_models.cache_key(STORM_ID)
    good = session.get(WeatherCache, key).payload
    _expire(session, key)

    for garbage in (b"this is not gzip", gzip.compress(b""), gzip.compress(b"AL, 09, junk\n"), b""):
        _serve(monkeypatch, garbage)
        again = weather.fetch_model_tracks(session, STORM_ID)
        session.expire_all()
        assert session.get(WeatherCache, key).payload == good
        assert again is not None and again["lines"] == first["lines"]
        _expire(session, key)

    _serve(monkeypatch, httpx.ConnectError("down"))
    assert weather.fetch_model_tracks(session, STORM_ID)["lines"] == first["lines"]
    session.expire_all()
    assert session.get(WeatherCache, key).payload == good


def test_a_bad_download_with_nothing_cached_stores_nothing(session, monkeypatch, clean_models_cache):
    _serve(monkeypatch, b"not gzip at all")
    assert weather.fetch_model_tracks(session, STORM_ID) is None
    session.commit()
    assert session.get(WeatherCache, nhc_models.cache_key(STORM_ID)) is None


def test_a_cold_model_fetch_never_blocks_the_request(session, monkeypatch, clean_models_cache):
    """Codex review, v1.49.0: model guidance is optional, so with nothing
    cached the download runs behind the response instead of holding /weather
    and the API for the HTTP timeout. The map shows up on a later load."""
    import threading
    release = threading.Event()
    started = threading.Event()

    def slow(url, headers):
        started.set()
        release.wait(5)
        raise httpx.ConnectError("still down")

    monkeypatch.setattr(weather, "_fetch_live_bytes", slow)
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", True)
    try:
        assert weather.fetch_model_tracks(session, STORM_ID) is None
        assert started.wait(2)          # the download did start, just not on this thread
    finally:
        release.set()
        # Let the background attempt finish and forget it, so its in-flight
        # mark and failure cooldown can't leak into the next test.
        import time
        deadline = time.monotonic() + 5
        while nhc_models.cache_key(STORM_ID) in weather._refresh_in_flight and time.monotonic() < deadline:
            time.sleep(0.01)
        weather._cold_retry_after.clear()


def test_a_failed_cold_model_fetch_is_not_retried_on_every_load(session, monkeypatch, clean_models_cache):
    calls = []

    def down(url, headers):
        calls.append(url)
        raise httpx.ConnectError("NHC unreachable")

    monkeypatch.setattr(weather, "_fetch_live_bytes", down)
    assert weather.fetch_model_tracks(session, STORM_ID) is None
    assert weather.fetch_model_tracks(session, STORM_ID) is None
    assert len(calls) == 1              # second load is inside the cooldown


def test_the_download_uses_the_configured_user_agent(monkeypatch):
    seen = {}

    def handler(request):
        seen["ua"] = request.headers["user-agent"]
        return httpx.Response(200, content=b"bytes")

    real = httpx.Client
    monkeypatch.setattr(weather.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert weather._http_get("https://example.invalid/a.gz", None).content == b"bytes"
    from app.config import settings
    assert seen["ua"] == settings.user_agent


# ---------------------------------------------------- assessment + the API


def _storm_json(lat, lon):
    return {
        "id": STORM_ID, "name": "Isaias", "classification": "HU", "intensity": "70",
        "pressure": "985", "latitudeNumeric": lat, "longitudeNumeric": lon,
        "movementDir": 10, "movementSpeed": 8, "lastUpdate": "2026-10-08T00:00:00Z",
    }


def test_assess_one_storm_carries_model_tracks_but_the_snapshot_does_not(session, monkeypatch, clean_models_cache):
    _serve(monkeypatch, _deck_gz())
    result = weather._assess_one_storm(session, _storm_json(22.5, -93.3), 34.23, -77.94)
    assert result["model_tracks"]["lines"]
    assert result["model_tracks"]["newest_cycle"] == "2026100800"
    assert "model_tracks" not in {c.name for c in StormSnapshot.__table__.columns}
    session.commit()


def test_a_model_feed_failure_leaves_the_storm_assessment_intact(session, monkeypatch, clean_models_cache):
    def boom(*a, **kw):
        raise RuntimeError("a-deck exploded")

    monkeypatch.setattr(weather, "fetch_model_tracks", boom)
    result = weather._assess_one_storm(session, _storm_json(22.5, -93.3), 34.23, -77.94)
    assert result is not None and result["name"] == "Isaias"
    assert result["model_tracks"] is None


def test_the_api_gains_model_tracks_additively(client, session, monkeypatch, clean_models_cache):
    hlat, hlon = geo.home_coords(session)
    storms = {"activeStorms": [_storm_json(hlat - 6.0, hlon + 1.0)]}
    reduced = nhc_models.reduce_gz(_deck_gz())

    def fake_fetch(sess, key, url, *args, **kwargs):
        if "CurrentStorms" in url:
            return json.dumps(storms), False, True
        if "aid_public" in url:
            return reduced, False, True
        return "{}", False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(weather, "fetch_allergens",
                        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True})
    body = client.get("/api/v1/weather/current").json()
    storm = body["storms"][0]
    mt = storm["model_tracks"]
    assert set(mt) >= {"v", "newest_cycle", "lines", "source_url"}
    assert {"model", "label", "group", "cycle", "points"} <= set(mt["lines"][0])
    assert storm["name"] == "Isaias" and "threat_level" in storm     # nothing else moved


# -------------------------------------------------------------- rendering


def _payload():
    p = nhc_models.load_payload(nhc_models.reduce_gz(_deck_gz()))
    p["source_url"] = nhc_models.adeck_url(STORM_ID)
    return p


def test_build_map_draws_the_layers_and_a_legend_row_per_line():
    ctx = model_map.build_map(_payload(), 22.5, -93.3, (34.23, -77.94))
    svg = str(ctx["svg"])
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert 'viewBox="0 0 800 ' in svg
    assert 'class="wx-line wx-ofcl"' in svg and "wx-ofcl-dot" in svg
    assert svg.count('class="wx-ens"') == 12
    assert 'class="wx-land"' in svg and "wx-grat" in svg
    assert "wx-home" in svg and ">Home<" in svg and "wx-now" in svg
    assert "<title>OFCL (Official NHC) — 00Z Oct 8</title>" in svg
    assert "<title>AVNI (GFS) — 00Z Oct 8</title>" in svg
    assert ctx["legend"][0]["official"] is True and ctx["legend"][0]["cycle"] == "00Z Oct 8"
    assert len(ctx["legend"]) == sum(1 for ln in _payload()["lines"] if ln["group"] in ("official", "model"))
    assert ctx["ensemble_count"] == 12 and ctx["newest_label"] == "00Z Thu Oct 8"
    assert svg.count("<") < 400                       # bounded node count


def test_the_isaias_svg_size_is_modest():
    svg = str(model_map.build_map(_payload(), 22.5, -93.3, (34.23, -77.94))["svg"])
    assert len(svg.encode()) < 40_000


def test_home_far_from_the_storm_is_left_off_with_a_note():
    ctx = model_map.build_map(_payload(), 22.5, -93.3, (47.6, -122.3))     # Seattle
    assert "wx-home" not in str(ctx["svg"])
    assert ctx["has_home"] is False and "mi away, off this map" in ctx["home_note"]


def test_home_near_the_storm_is_framed_and_labelled():
    ctx = model_map.build_map(_payload(), 22.5, -93.3, (34.23, -77.94))
    assert ctx["has_home"] is True and ctx["home_note"] is None


def test_the_frame_has_a_minimum_span_and_a_sane_aspect():
    f = model_map.make_frame([(-60.0, 20.0), (-59.5, 20.2)])
    assert f.lon1 - f.lon0 >= model_map.MIN_SPAN_DEG
    assert f.lat1 - f.lat0 >= model_map.MIN_SPAN_DEG
    assert model_map.MIN_ASPECT - 1e-6 <= f.h / f.w <= model_map.MAX_ASPECT + 1e-6


def test_longitudes_unwrap_across_the_dateline():
    assert model_map.unwrap(-178.0, 178.0) == 182.0
    assert model_map.unwrap(178.0, -178.0) == -182.0
    assert model_map.unwrap(-90.0, -80.0) == -90.0
    assert model_map.signed_lon(182.0) == -178.0


def test_a_track_crossing_the_dateline_gets_one_continuous_frame_and_the_far_land():
    pts = [[0, 55.0, 172.0], [12, 56.0, 176.0], [24, 57.0, -179.0], [36, 58.0, -175.0]]
    payload = {"v": 1, "newest_cycle": "2026100800", "lines": [
        {"key": "ofcl", "model": "OFCL", "label": "Official NHC", "group": "official",
         "cycle": "2026100800", "points": pts}]}
    ctx = model_map.build_map(payload, 55.0, 172.0, None)
    svg = str(ctx["svg"])
    # unwrapped track spans 172..185, not -179..172: the frame is ~17 deg wide
    height = float(svg.split('viewBox="0 0 800 ')[1].split('"')[0])
    assert height > 150
    # and land from BOTH sides of the dateline is in it (Kamchatka + Alaska side)
    land = svg.split('class="wx-land"')[1].split('d="')[1].split('"')[0]
    assert land.count("M") >= 2
    assert "E" in svg and "W" in svg                  # graticule labels on both sides


def test_a_cycle_label_reads_as_utc_run_time():
    assert model_map.cycle_label("2026100800") == "00Z Oct 8"
    assert model_map.cycle_label("2026100718", weekday=True) == "18Z Wed Oct 7"
    assert model_map.cycle_label("garbage") == "garbage"


def _page_fake(model_tracks, **extra):
    storm = {
        "storm_id": STORM_ID, "name": "Isaias", "classification": "HU", "intensity_kt": 70,
        "pressure_mb": 985, "lat": 22.5, "lon": -93.3, "movement_dir": 10, "movement_speed": 8,
        "closest_mi": 293.6, "effective_mi": 293.6, "lead_hours": 0.0,
        "closest_at": "2026-10-09T21:00:00+00:00", "threat_level": "watch",
        "cone_image_url": None, "graphics": {}, "raw_advisory": "TEST ADVISORY",
        "model_tracks": model_tracks, **extra,
    }
    return {
        "available": True, "stale": False, "storms": [storm],
        "coords": {"lat": 34.23, "lon": -77.94},
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "watch", "promote": False, "daily_forecast": {"available": False},
    }


def test_the_storm_card_shows_the_map_legend_toggles_and_copy(client, monkeypatch):
    fake = _page_fake(_payload())
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    html = client.get("/weather").text
    assert html.count('class="storm-card') == 1
    assert "Track, cone &amp; models" in html
    assert "Computer model guidance, not the forecast" in html
    assert "Models from 00Z Thu Oct 8." in html
    assert 'href="https://ftp.nhc.noaa.gov/atcf/aid_public/aal092026.dat.gz"' in html
    assert "Source: NHC ATCF" in html
    assert 'class="wx-legend"' in html and "Official NHC" in html and "GFS" in html
    assert "Show GEFS ensemble (12 members)" in html
    assert 'data-wx-toggle="ens"' in html and 'type="checkbox"' in html
    # map comes before the NHC graphics row in the card
    assert html.index("Track, cone &amp; models") < html.index("Raw advisory")
    assert "<form" not in html.split("Track, cone &amp; models")[1].split("Raw advisory")[0]


def test_the_map_is_in_the_oob_refresh_reply_too(client, monkeypatch):
    fake = _page_fake(_payload())
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    html = client.post("/ui/weather/refresh").text
    assert 'id="wx-storms"' in html and "Track, cone &amp; models" in html


def test_a_storm_without_model_data_renders_its_card_and_no_section(client, monkeypatch):
    fake = _page_fake(None)
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200
    assert r.text.count('class="storm-card') == 1 and "Isaias" in r.text
    assert "Model tracks" not in r.text and "wx-map" not in r.text.split("</style>")[-1]


@pytest.mark.parametrize("junk", [
    {"v": 1, "newest_cycle": "x", "lines": [{"key": "ofcl", "group": "official"}]},
    {"v": 1, "newest_cycle": "x", "lines": [{"key": "ofcl", "model": "OFCL", "label": "x", "group": "official",
                                             "cycle": "2026100800", "points": "nope"}]},
    {"lines": "bad"},
    "just a string",
])
def test_a_rendering_failure_omits_only_the_section(client, monkeypatch, junk):
    fake = _page_fake(junk)
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200
    assert r.text.count('class="storm-card') == 1 and "Isaias" in r.text
    assert "Track, cone &amp; models" not in r.text


def test_a_renderer_exception_is_swallowed_per_storm(client, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(model_map, "build_map", boom)
    fake = _page_fake(_payload())
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200 and "Isaias" in r.text and "Track, cone &amp; models" not in r.text


def test_older_fake_assessments_without_coords_or_model_data_still_render(client, monkeypatch):
    fake = _page_fake(None)
    del fake["coords"]
    del fake["storms"][0]["lat"]
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    assert client.get("/weather").status_code == 200


def test_the_toggle_handler_is_delegated_in_app_js():
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert 'document.addEventListener("change"' in js and "data-wx-toggle" in js
    css = (ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
    assert ".wx-map.wx-show-ens .wx-layer-ens" in css and ".wx-ens {" in css


# ---------------------------------------------------------------- basemap


def test_the_shipped_basemap_is_compact_and_covers_florida_and_the_dateline():
    path = ROOT / "app" / "data" / "basemap.json"
    assert path.stat().st_size < 250_000
    bm = model_map.basemap()
    assert any(x0 < -77.9 < x1 and y0 < 34.2 < y1 for x0, y0, x1, y1, _ in bm["land"])
    assert any(x1 > 175 for _x0, _y0, x1, _y1, _ in bm["land"])
    assert bm["borders"]


def test_build_basemap_output_round_trips_through_the_runtime_decoder(tmp_path):
    spec = importlib.util.spec_from_file_location("build_basemap", ROOT / "tools" / "build_basemap.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    land = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": {
        "type": "Polygon", "coordinates": [[[-90, 20], [-80, 20], [-80, 30], [-90, 30], [-90, 20]]]}}]}
    adm = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"ADM0_A3": "USA"}, "geometry": {
            "type": "LineString", "coordinates": [[-90, 25], [-85, 25.5], [-80, 25]]}},
        {"type": "Feature", "properties": {"ADM0_A3": "BRA"}, "geometry": {
            "type": "LineString", "coordinates": [[-60, 0], [-59, 1]]}},
    ]}
    (tmp_path / "land.json").write_text(json.dumps(land))
    (tmp_path / "adm.json").write_text(json.dumps(adm))
    data = tool.build(tmp_path / "land.json", tmp_path / "adm.json")
    assert len(data["borders"]) == 1                       # Brazil is not kept
    ring = model_map._decode(data["land"][0][0])
    assert (-90.0, 20.0) in ring and (-80.0, 30.0) in ring
    assert model_map._decode(data["borders"][0])[0] == (-90.0, 25.0)
