"""Phase 255: NHC GIS layers (cone, track, watches/warnings, wind field, past
track) on the combined storm map.

Real KMZ files for Hurricane Isaias advisory 7A live in tests/fixtures/nhc_gis/.
The parsers are tested on them; hostile input (DOCTYPE/ENTITY, zip bombs, a
non-NHC URL) is refused; each layer is independent; and the map must draw from
ANY subset of layers, prefer the KMZ official track over the a-deck OFCL
without ever drawing both, and hide NHC's own images only for layers it drew.

No test touches the network: `weather._fetch_live_bytes` is replaced here (and
fails closed for everyone else, see tests/conftest.py).
"""

from __future__ import annotations

import gzip
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from app.models import StormSnapshot, WeatherCache
from app.services import geo, model_map, nhc_gis, nhc_models, weather

FIX = Path(__file__).parent / "fixtures" / "nhc_gis"
DECK = Path(__file__).parent / "fixtures" / "nhc_adeck_al092026.dat"
STORM_ID = "al092026"
FILES = {
    "cone": "AL092026_007Aadv_CONE.kmz", "track": "AL092026_007Aadv_TRACK.kmz",
    "ww": "AL092026_007Aadv_WW.kmz", "wind": "AL092026_initialradii_007Aadv.kmz",
    "best": "al092026_best_track.kmz",
}
BASE = "https://www.nhc.noaa.gov/storm_graphics/api/"
URLS = {
    "cone": BASE + "AL092026_007Aadv_CONE.kmz", "track": BASE + "AL092026_007Aadv_TRACK.kmz",
    "ww": BASE + "AL092026_007Aadv_WW.kmz", "wind": BASE + "AL092026_initialradii_007Aadv.kmz",
    "best": "https://www.nhc.noaa.gov/gis/best_track/al092026_best_track.kmz",
}


def _kmz(layer) -> bytes:
    return (FIX / FILES[layer]).read_bytes()


def _reduced(layer) -> dict:
    return json.loads(nhc_gis.reducer_for(layer)(_kmz(layer)))


def _layers(*names, advisory="7A") -> dict:
    out = {n: nhc_gis.load_layer(n, nhc_gis.reducer_for(n)(_kmz(n))) for n in names}
    out["advisory"] = advisory
    return out


ALL = ("cone", "track", "ww", "wind", "best")


def _models() -> dict:
    p = nhc_models.load_payload(nhc_models.reduce_gz(gzip.compress(DECK.read_bytes())))
    p["source_url"] = nhc_models.adeck_url(STORM_ID)
    return p


def _make_kmz(kml: str | bytes, name="x.kml") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, kml)
    return buf.getvalue()


# ------------------------------------------------------------------ parsers


def test_fixtures_are_small_enough_to_live_in_the_repo():
    assert sum(p.stat().st_size for p in FIX.glob("*.kmz")) < 100_000


def test_the_cone_is_one_ring_rounded_to_two_decimals_and_thinned():
    cone = _reduced("cone")
    assert cone["v"] == 1 and len(cone["rings"]) == 1
    ring = cone["rings"][0]
    assert 20 < len(ring) <= nhc_gis.MAX_CONE_POINTS
    assert ring[0] == [-90.67, 23.44]                        # -90.66512,23.44482 -> 2 dp
    assert all(len(str(c).split(".")[-1]) <= 2 for p in ring for c in p)


def test_the_track_has_points_with_types_intensity_and_valid_labels():
    t = _reduced("track")
    pts = t["points"]
    assert [p["tau"] for p in pts] == [0, 12, 24, 36, 48, 60, 72]
    assert pts[0] == {"lon": -90.6, "lat": 23.7, "tau": 0, "label": "Thu 7 AM CDT", "kt": 70, "type": "initial"}
    assert [p["type"] for p in pts[1:]] == ["h", "h", "h", "s", "xd", "xd"]
    assert pts[2]["kt"] == 95 and pts[2]["label"] == "Fri 1 AM CDT"
    assert len(t["line"]) >= 7 and t["line"][0] == [-90.6, 23.7]     # the longest (120 h) line


def test_watches_and_warnings_map_names_to_kinds_and_keep_the_lines():
    ww = _reduced("ww")["items"]
    assert [i["kind"] for i in ww] == ["ts_warning", "hurricane_warning"] or \
        {i["kind"] for i in ww} == {"ts_warning", "hurricane_warning"}
    by = {i["kind"]: i for i in ww}
    assert len(by["ts_warning"]["lines"]) == 2
    assert by["hurricane_warning"]["lines"][0][0] == [-88.82, 30.4]


def test_ww_names_and_styles_classify_and_unknowns_are_skipped():
    def kml(name, style):
        return (f'<kml xmlns="http://earth.google.com/kml/2.1"><Document><Placemark><name>{name}</name>'
                f'<styleUrl>#{style}</styleUrl><LineString><coordinates>-80,25,0 -81,26,0</coordinates>'
                f'</LineString></Placemark></Document></kml>')

    def kinds(name, style=""):
        return [i["kind"] for i in nhc_gis.parse_ww(_make_kmz(kml(name, style)))["items"]]

    assert kinds("Hurricane Watch", "HWA") == ["hurricane_watch"]
    assert kinds("Tropical Storm Watch", "TWA") == ["ts_watch"]
    assert kinds("Hurricane Warning") == ["hurricane_warning"]
    assert kinds("Tropical Storm Warning") == ["ts_warning"]
    assert kinds("", "HWR") == ["hurricane_warning"]          # style as the fallback
    assert kinds("Storm Surge Warning", "TWR") == []          # not a wind product
    assert kinds("Something odd", "zzz") == []


def test_a_storm_with_no_warnings_is_a_valid_empty_ww_layer():
    empty = _make_kmz('<kml xmlns="http://earth.google.com/kml/2.1"><Document/></kml>')
    assert json.loads(nhc_gis.reducer_for("ww")(empty))["items"] == []
    assert nhc_gis.load_layer("ww", nhc_gis.reducer_for("ww")(empty)) is None    # nothing to draw


def test_the_wind_field_has_the_three_radii():
    w = _reduced("wind")["rings"]
    assert set(w) == {"34", "50", "64"}
    assert all(len(r) == 1 and 20 < len(r[0]) <= nhc_gis.MAX_RING_POINTS for r in w.values())


def test_the_best_track_has_points_with_categories_and_stamps():
    b = _reduced("best")["points"]
    assert len(b) == 15
    assert b[0] == {"lon": -96.5, "lat": 22.0, "label": "1800 UTC OCT 04", "cat": "ex", "kt": 15, "t": "2026100418"}
    assert [p["cat"] for p in b[8:]] == ["td", "td", "ts", "ts", "ts", "ts", "cat1"]


def test_multigeometry_and_multiple_rings_are_all_read():
    kml = ('<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><MultiGeometry>'
           '<Polygon><outerBoundaryIs><LinearRing><coordinates>0,0 1,0 1,1 0,1</coordinates></LinearRing></outerBoundaryIs></Polygon>'
           '<Polygon><outerBoundaryIs><LinearRing><coordinates>5,5 6,5 6,6 5,6</coordinates></LinearRing></outerBoundaryIs></Polygon>'
           '</MultiGeometry></Placemark></Document></kml>')
    assert len(nhc_gis.parse_cone(_make_kmz(kml))["rings"]) == 2


def test_long_rings_are_thinned_but_keep_both_ends():
    ring = [[float(i) / 100, 20.0 + (i % 7) / 100] for i in range(2000)]
    thin = nhc_gis._thin(ring, 140)
    assert len(thin) == 140 and thin[0] == ring[0] and thin[-1] == ring[-1]


@pytest.mark.parametrize("layer", ALL)
def test_each_reducer_raises_on_a_file_with_nothing_usable(layer):
    if layer == "ww":
        pytest.skip("an empty ww file is valid")
    junk = _make_kmz('<kml xmlns="http://earth.google.com/kml/2.1"><Document/></kml>')
    with pytest.raises(ValueError):
        nhc_gis.reducer_for(layer)(junk)
    with pytest.raises(ValueError):
        nhc_gis.reducer_for(layer)(b"not a zip at all")


# ------------------------------------------------------------------ security


@pytest.mark.parametrize("payload", [
    '<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY a "x">]><kml><Document/></kml>',
    '<?xml version="1.0"?><!doctype kml><kml><Document/></kml>',
    '<kml><!ENTITY b "y"><Document/></kml>',
])
def test_a_doctype_or_entity_declaration_is_refused_before_parsing(payload):
    for layer in ALL:
        with pytest.raises(ValueError, match="DOCTYPE|ENTITY"):
            nhc_gis.reducer_for(layer)(_make_kmz(payload))


def test_a_utf16_document_cannot_hide_a_doctype():
    evil = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE kml []><kml/>'.encode("utf-16")
    with pytest.raises(ValueError, match="DOCTYPE"):
        nhc_gis.read_kml(_make_kmz(evil))


def test_oversized_downloads_and_zip_bombs_are_refused():
    with pytest.raises(ValueError, match="too large"):
        nhc_gis.read_kml(b"\0" * (nhc_gis.MAX_DOWNLOAD_BYTES + 1))
    bomb = _make_kmz(b"<kml>" + b"A" * (nhc_gis.MAX_KML_BYTES + 10) + b"</kml>")
    assert len(bomb) < nhc_gis.MAX_DOWNLOAD_BYTES          # tiny on the wire, huge when unzipped
    with pytest.raises(ValueError, match="too large"):
        nhc_gis.read_kml(bomb)


def test_a_zip_without_a_kml_or_with_too_many_files_is_refused():
    with pytest.raises(ValueError, match="no .kml"):
        nhc_gis.read_kml(_make_kmz("hi", name="readme.txt"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(nhc_gis.MAX_ZIP_ENTRIES + 1):
            z.writestr(f"f{i}.png", b"x")
    with pytest.raises(ValueError, match="too many"):
        nhc_gis.read_kml(buf.getvalue())


@pytest.mark.parametrize("url", [
    "http://www.nhc.noaa.gov/storm_graphics/api/a.kmz",             # not https
    "https://evil.example/storm_graphics/api/a.kmz",
    "https://www.nhc.noaa.gov.evil.example/a.kmz",
    "https://www.nhc.noaa.gov@evil.example/a.kmz",
    "https://www.nhc.noaa.gov/../etc/a.kmz",
    "https://www.nhc.noaa.gov/a.kmz?x=1",
    "https://www.nhc.noaa.gov/a.zip",
    "https://ftp.nhc.noaa.gov/a.kmz",
    "https://www.nhc.noaa.gov/a b.kmz",
    "https://www.nhc.noaa.gov/%2e%2e/a.kmz",
    "https://www.nhc.noaa.gov\\@evil.example/a.kmz",
    "https://www.nhc.noaa.gov/",
    "file:///etc/passwd", "", None, 5, ["x"],
])
def test_only_https_www_nhc_kmz_urls_are_ever_fetched(url):
    assert nhc_gis.valid_url(url) is None


def test_a_real_nhc_url_is_accepted():
    for u in URLS.values():
        assert nhc_gis.valid_url(u) == u


def _storm_json(lat=23.7, lon=-90.6, **products):
    storm = {
        "id": STORM_ID, "name": "Isaias", "classification": "HU", "intensity": "70",
        "pressure": "975", "latitudeNumeric": lat, "longitudeNumeric": lon,
        "movementDir": 70, "movementSpeed": 8, "lastUpdate": "2026-10-08T12:00:00Z",
    }
    storm.update(products)
    return storm


def _products(skip=(), urls=None):
    names = {"cone": "trackCone", "track": "forecastTrack", "ww": "windWatchesWarnings",
             "wind": "initialWindExtent", "best": "bestTrackGIS"}
    urls = urls or URLS
    return {names[k]: {"advNum": "007A", "kmzFile": urls[k]} for k in ALL if k not in skip}


def test_a_non_nhc_url_in_the_feed_is_never_requested(session, monkeypatch, clean_gis_cache):
    calls = _serve(monkeypatch, lambda url: _kmz("cone"))
    evil = {k: "https://evil.example/" + Path(v).name for k, v in URLS.items()}
    assert weather.fetch_storm_layers(session, _storm_json(**_products(urls=evil))) is None
    assert calls == []


def test_a_bad_storm_id_fetches_nothing(session, monkeypatch, clean_gis_cache):
    calls = _serve(monkeypatch, lambda url: _kmz("cone"))
    for bad in (None, "", "al09", "al092026/../x", 7):
        assert weather.fetch_storm_layers(session, _storm_json(id=bad, **_products())) is None
    assert calls == []


# ------------------------------------------------------- fetching + caching


@pytest.fixture
def clean_gis_cache(client, session):
    def wipe():
        for row in session.query(WeatherCache).filter(WeatherCache.key.like("gis:%")).all():
            session.delete(row)
        session.commit()
    wipe()
    yield
    wipe()


def _serve(monkeypatch, responder):
    """`responder(url)` returns bytes or raises. Returns the list of URLs fetched."""
    calls = []

    def fake(url, headers):
        calls.append(url)
        return responder(url)

    monkeypatch.setattr(weather, "_fetch_live_bytes", fake)
    return calls


def _by_url(url):
    for layer, u in URLS.items():
        if u == url:
            return _kmz(layer)
    raise AssertionError(url)


def test_every_layer_is_fetched_reduced_and_cached_under_a_versioned_key(session, monkeypatch, clean_gis_cache):
    calls = _serve(monkeypatch, _by_url)
    out = weather.fetch_storm_layers(session, _storm_json(**_products()))
    assert set(out) == {"cone", "track", "ww", "wind", "best", "advisory"} and out["advisory"] == "007A"
    assert len(calls) == 5
    row = session.get(WeatherCache, "gis:v1:cone:al092026:007A")
    assert row is not None and row.payload.startswith('{"v":1,"rings"')      # reduced JSON, not a KMZ
    best = session.get(WeatherCache, "gis:v1:best:al092026:best")
    assert best is not None
    calls.clear()
    assert weather.fetch_storm_layers(session, _storm_json(**_products())) == out
    assert calls == []                                       # all served from cache


def test_advisory_layers_cache_for_hours_and_the_best_track_for_minutes():
    assert nhc_gis.ADVISORY_TTL == 6 * 3600 and nhc_gis.BEST_TRACK_TTL == 1800
    assert nhc_gis.cache_key("cone", "AL092026", "007A") == "gis:v1:cone:al092026:007A"


def test_one_failing_layer_leaves_the_others_and_the_card(session, monkeypatch, clean_gis_cache):
    def responder(url):
        if url == URLS["ww"]:
            raise httpx.ConnectError("ww down")
        if url == URLS["wind"]:
            return b"garbage, not a zip"
        return _by_url(url)

    _serve(monkeypatch, responder)
    out = weather.fetch_storm_layers(session, _storm_json(**_products()))
    assert set(out) == {"cone", "track", "best", "advisory"}
    result = weather._assess_one_storm(session, _storm_json(**_products()), 34.23, -77.94)
    assert result is not None and set(result["storm_layers"]) == {"cone", "track", "best", "advisory"}


def test_a_storm_without_a_warnings_product_just_omits_that_layer(session, monkeypatch, clean_gis_cache):
    calls = _serve(monkeypatch, _by_url)
    out = weather.fetch_storm_layers(session, _storm_json(**_products(skip=("ww",))))
    assert "ww" not in out and {"cone", "track", "wind", "best"} <= set(out)
    assert URLS["ww"] not in calls


def test_a_bad_download_keeps_the_previous_good_layer(session, monkeypatch, clean_gis_cache):
    _serve(monkeypatch, _by_url)
    weather.fetch_storm_layers(session, _storm_json(**_products()))
    row = session.get(WeatherCache, "gis:v1:cone:al092026:007A")
    good = row.payload
    from datetime import UTC, datetime, timedelta
    row.fetched_at = datetime.now(UTC) - timedelta(seconds=999_999)
    session.commit()
    _serve(monkeypatch, lambda url: b"junk")
    out = weather.fetch_storm_layers(session, _storm_json(**_products()))
    assert out["cone"] == nhc_gis.load_layer("cone", good)
    session.expire_all()
    assert session.get(WeatherCache, "gis:v1:cone:al092026:007A").payload == good


def test_a_cold_gis_fetch_never_blocks_the_request(session, monkeypatch, clean_gis_cache):
    import threading
    import time
    release, started = threading.Event(), threading.Event()

    def slow(url, headers):
        started.set()
        release.wait(5)
        raise httpx.ConnectError("still down")

    monkeypatch.setattr(weather, "_fetch_live_bytes", slow)
    monkeypatch.setattr(weather, "REFRESH_IN_BACKGROUND", True)
    t0 = time.monotonic()
    try:
        assert weather.fetch_storm_layers(session, _storm_json(**_products())) is None
        assert time.monotonic() - t0 < 2.5            # five slow downloads did not run inline
        assert started.wait(2)
    finally:
        release.set()
        deadline = time.monotonic() + 5
        while weather._refresh_in_flight and time.monotonic() < deadline:
            time.sleep(0.01)
        weather._cold_retry_after.clear()


def test_a_failed_cold_gis_fetch_is_not_retried_on_every_load(session, monkeypatch, clean_gis_cache):
    calls = _serve(monkeypatch, lambda url: (_ for _ in ()).throw(httpx.ConnectError("down")))
    for _ in range(2):
        assert weather.fetch_storm_layers(session, _storm_json(**_products())) is None
    assert len(calls) == 5                         # one try per layer, none on the second load


def test_storm_layers_ride_on_the_storm_but_not_in_the_snapshot(session, monkeypatch, clean_gis_cache):
    _serve(monkeypatch, _by_url)
    result = weather._assess_one_storm(session, _storm_json(**_products()), 34.23, -77.94)
    assert set(result["storm_layers"]) >= {"cone", "track", "ww", "wind", "best"}
    cols = {c.name for c in StormSnapshot.__table__.columns}
    assert "storm_layers" not in cols and "model_tracks" not in cols
    session.commit()


def test_a_gis_feed_failure_leaves_the_storm_assessment_intact(session, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("gis exploded")

    monkeypatch.setattr(weather, "fetch_storm_layers", boom)
    result = weather._assess_one_storm(session, _storm_json(), 34.23, -77.94)
    assert result is not None and result["name"] == "Isaias" and result["storm_layers"] is None


def test_the_api_gains_storm_layers_additively(client, session, monkeypatch, clean_gis_cache):
    hlat, hlon = geo.home_coords(session)
    storms = {"activeStorms": [_storm_json(hlat - 6.0, hlon + 1.0, **_products())]}

    def fake_fetch(sess, key, url, *args, reducer=None, **kwargs):
        if "CurrentStorms" in url:
            return json.dumps(storms), False, True
        if url in URLS.values():
            return reducer(_by_url(url)), False, True
        return "{}", False, True

    monkeypatch.setattr(weather, "fetch_with_cache", fake_fetch)
    monkeypatch.setattr(weather, "fetch_daily_forecast", lambda *a, **kw: {"available": False})
    monkeypatch.setattr(weather, "fetch_allergens",
                        lambda *a, **kw: {"available": False, "pollen": None, "air": None, "stale": True})
    storm = client.get("/api/v1/weather/current").json()["storms"][0]
    sl = storm["storm_layers"]
    assert set(sl) >= {"cone", "track", "ww", "wind", "best", "advisory"}
    assert sl["track"]["points"][0]["type"] == "initial" and sl["ww"]["items"]
    assert storm["name"] == "Isaias" and "threat_level" in storm and "model_tracks" in storm


# ------------------------------------------------------------------ rendering


def _svg(ctx) -> str:
    return str(ctx["svg"])


def test_the_map_renders_from_gis_layers_alone():
    ctx = model_map.build_map(None, 23.7, -90.6, (34.23, -77.94), _layers(*ALL))
    svg = _svg(ctx)
    for cls in ("wx-layer-cone", "wx-layer-wind", "wx-layer-ww", "wx-layer-past", "wx-ofcl-halo",
                "wx-w34", "wx-w50", "wx-w64", "wx-ww-hurricane_warning", "wx-ww-ts_warning",
                "wx-bt-cat1", "wx-fc-h", "wx-now"):
        assert cls in svg, cls
    assert "wx-layer-models" not in svg and "wx-layer-ens" not in svg
    assert ctx["has_models"] is False and ctx["official_source"] == "kmz"
    assert ctx["redrawn"] == ["cone", "current_wind", "wind_history"]
    assert [i["kt"] for i in ctx["wind_legend"]] == ["34", "50", "64"]
    assert {i["kind"] for i in ctx["ww_legend"]} == {"hurricane_warning", "ts_warning"}
    assert ctx["track_legend"] and ctx["past_legend"]


@pytest.mark.parametrize("layer", ALL)
def test_each_single_layer_is_enough_to_draw_a_map(layer):
    ctx = model_map.build_map(None, 23.7, -90.6, None, _layers(layer))
    assert ctx is not None and 'viewBox="0 0 800 ' in _svg(ctx)


def test_the_map_renders_from_models_alone_and_keeps_the_guidance_note_data():
    ctx = model_map.build_map(_models(), 22.5, -93.3, (34.23, -77.94), None)
    svg = _svg(ctx)
    assert "wx-layer-models" in svg and ctx["official_source"] == "adeck"
    assert "wx-layer-cone" not in svg and ctx["redrawn"] == [] and ctx["has_models"] is True


def test_nothing_at_all_means_no_map():
    assert model_map.build_map(None, 23.7, -90.6, None, None) is None
    assert model_map.build_map(None, 23.7, -90.6, None, {"advisory": "7A"}) is None
    assert model_map.build_map({"lines": []}, 23.7, -90.6, None, {}) is None
    assert model_map.build_map(None, None, -90.6, None, _layers("cone")) is None


def test_junk_layers_are_ignored_not_fatal():
    junk = {"cone": {"rings": "nope"}, "track": 5, "ww": {"items": [{"kind": "x"}]},
            "wind": {"rings": []}, "best": {"points": [{"lon": "a"}]}}
    assert model_map.build_map(None, 23.7, -90.6, None, junk) is None
    layers = {**junk, **_layers("cone")}
    assert model_map.build_map(None, 23.7, -90.6, None, layers) is not None


def test_a_malformed_model_payload_does_not_cost_the_gis_layers():
    bad = {"lines": [{"key": "ofcl", "group": "official"}, {"points": "nope"}]}
    ctx = model_map.build_map(bad, 23.7, -90.6, None, _layers("cone", "track"))
    assert ctx is not None and "wx-layer-cone" in _svg(ctx)
    assert model_map.build_map("junk", 23.7, -90.6, None, _layers("cone")) is not None


def test_the_kmz_official_track_is_preferred_and_never_drawn_twice():
    ctx = model_map.build_map(_models(), 23.7, -90.6, (34.23, -77.94), _layers(*ALL))
    svg = _svg(ctx)
    assert svg.count('class="wx-ofcl-halo"') == 1
    assert svg.count('class="wx-line wx-ofcl"') == 1
    assert "OFCL (Official NHC)" not in svg and "wx-ofcl-dot" not in svg      # no a-deck OFCL
    assert "Official NHC forecast track (advisory 7A)" in svg
    assert "wx-layer-models" in svg                                            # models still drawn
    assert sum(1 for i in ctx["legend"] if i["official"]) == 1
    assert ctx["legend"][0]["cycle"] == "Advisory 7A"


def test_without_the_kmz_track_the_adeck_ofcl_is_the_fallback():
    ctx = model_map.build_map(_models(), 22.5, -93.3, None, _layers("cone", "ww"))
    svg = _svg(ctx)
    assert ctx["official_source"] == "adeck"
    assert svg.count('class="wx-ofcl-halo"') == 1 and "OFCL (Official NHC)" in svg and "wx-ofcl-dot" in svg
    assert "wx-fc-ltr" not in svg


def test_forecast_markers_carry_letters_and_day_labels():
    svg = _svg(model_map.build_map(None, 23.7, -90.6, None, _layers("track")))
    assert ">H</text>" in svg and ">S</text>" in svg and ">D</text>" in svg
    assert ">Fri 1AM</text>" in svg and ">Sat 1AM</text>" in svg


def test_the_frame_includes_the_cone_the_track_and_the_storm():
    ctx = model_map.build_map(None, 23.7, -90.6, None, _layers("cone", "track"))
    cone = nhc_gis.clean("cone", _layers("cone")["cone"])
    lons = [p[0] for r in cone["rings"] for p in r]
    lats = [p[1] for r in cone["rings"] for p in r]
    vb = [float(x) for x in _svg(ctx).split('viewBox="')[1].split('"')[0].split()]
    assert vb[2] == 800 and vb[3] > 0
    # Rebuild the frame the same way and check every cone vertex sits inside it.
    pts = [(-90.6, 23.7)] + [(lo, la) for r in cone["rings"] for lo, la in r]
    pts += [(p["lon"], p["lat"]) for p in _layers("track")["track"]["points"]]
    fr = model_map.make_frame(pts)
    assert fr.lon0 < min(lons) and fr.lon1 > max(lons) and fr.lat0 < min(lats) and fr.lat1 > max(lats)
    assert vb[3] == pytest.approx(fr.h, abs=1)


def _best(points):
    return {"best": {"points": points}}


def test_only_the_last_five_days_of_past_track_widen_the_frame():
    # 40 days of history marching 40 degrees east, 6-hourly.
    from datetime import datetime, timedelta
    t0 = datetime(2026, 8, 29, 0)
    hist = []
    for i in range(160):
        t = t0 + timedelta(hours=6 * i)
        hist.append({"lon": -130.0 + i * 0.25, "lat": 15.0 + i * 0.05, "label": f"h{i}",
                     "cat": "ts", "kt": 50, "t": t.strftime("%Y%m%d%H")})
    last = hist[-1]                                       # about -90.25, 23.0
    long_ctx = model_map.build_map(None, last["lat"], last["lon"], None, _best(hist))
    short_ctx = model_map.build_map(None, last["lat"], last["lon"], None, _best(hist[-20:]))
    # Same frame as if only the last 5 days existed (20 points): the old track clips instead.
    assert long_ctx["svg"].split(">", 1)[0] == short_ctx["svg"].split(">", 1)[0]
    # Without the cap the frame would span ~40 deg of longitude: it does not.
    uncapped = model_map.make_frame([(p["lon"], p["lat"]) for p in hist])
    assert uncapped.lon1 - uncapped.lon0 > 35


def test_dots_outside_the_frame_are_not_emitted_and_dots_are_capped():
    from datetime import datetime, timedelta
    t0 = datetime(2026, 8, 1, 0)
    hist = [{"lon": -100.0 + i * 0.1, "lat": 22.0, "label": f"h{i}", "cat": "td", "kt": 30,
             "t": (t0 + timedelta(hours=6 * i)).strftime("%Y%m%d%H")} for i in range(300)]
    svg = _svg(model_map.build_map(None, 22.0, -70.0, None, _best(hist)))
    assert svg.count('class="wx-bt ') <= model_map.MAX_PAST_DOTS


def test_the_past_track_without_timestamps_still_frames_sensibly():
    pts = [{"lon": -80.0 + i, "lat": 20.0, "label": str(i), "cat": "ts", "kt": 40, "t": ""} for i in range(60)]
    ctx = model_map.build_map(None, 20.0, -20.0, None, _best(pts))
    assert ctx is not None


def test_every_layer_survives_the_dateline():
    cone = {"rings": [[[178.0, 20.0], [179.5, 22.0], [-179.0, 23.0], [-177.0, 21.0], [179.0, 19.0]]]}
    track = {"points": [{"lon": 178.0, "lat": 20.0, "tau": 0, "label": "", "kt": 40, "type": "initial"},
                        {"lon": -178.0, "lat": 22.0, "tau": 24, "label": "Fri 1 AM CDT", "kt": 60, "type": "s"}],
             "line": [[178.0, 20.0], [-178.0, 22.0]]}
    wind = {"rings": {"34": [[[177.0, 19.0], [179.0, 19.0], [179.0, 21.0], [177.0, 21.0]]]}}
    ww = {"items": [{"kind": "ts_warning", "lines": [[[179.0, 20.0], [-179.0, 21.0]]]}]}
    best = {"points": [{"lon": 176.0 + i, "lat": 19.0, "label": "x", "cat": "ts", "kt": 40,
                        "t": f"20261001{6 * i:02d}"} for i in range(4)]}
    layers = {"cone": cone, "track": track, "wind": wind, "ww": ww, "best": best, "advisory": "1"}
    ctx = model_map.build_map(None, 20.0, 178.0, None, layers)
    vb = [float(x) for x in _svg(ctx).split('viewBox="')[1].split('"')[0].split()]
    assert vb[3] < 800 * 1.7        # one continuous frame, not a world-wide smear
    assert "wx-layer-cone" in _svg(ctx) and "wx-layer-ww" in _svg(ctx) and "wx-fc-s" in _svg(ctx)


def test_the_svg_with_every_layer_stays_small():
    ctx = model_map.build_map(_models(), 23.7, -90.6, (34.23, -77.94), _layers(*ALL))
    svg = _svg(ctx)
    assert len(svg.encode()) < 60_000
    assert svg.count("<") < 600


# ------------------------------------------------------------- the card


def _page_fake(model_tracks=None, storm_layers=None, graphics=None, **extra):
    storm = {
        "storm_id": STORM_ID, "name": "Isaias", "classification": "HU", "intensity_kt": 70,
        "pressure_mb": 975, "lat": 23.7, "lon": -90.6, "movement_dir": 70, "movement_speed": 8,
        "closest_mi": 293.6, "effective_mi": 293.6, "lead_hours": 0.0,
        "closest_at": "2026-10-09T21:00:00+00:00", "threat_level": "watch",
        "cone_image_url": None, "raw_advisory": "TEST ADVISORY",
        "graphics": graphics if graphics is not None else _graphics(),
        "model_tracks": model_tracks, "storm_layers": storm_layers, **extra,
    }
    return {
        "available": True, "stale": False, "storms": [storm],
        "coords": {"lat": 34.23, "lon": -77.94},
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "watch", "promote": False, "daily_forecast": {"available": False},
    }


def _graphics():
    return {k: {"url": f"https://www.nhc.noaa.gov/x/{k}.png", "label": f"label-{k}"}
            for k in ("cone", "current_wind", "key_messages", "arrival_of_winds",
                      "wind_probabilities", "peak_surge", "wind_history")}


def _page(client, monkeypatch, fake):
    monkeypatch.setattr("app.routers.ui.weather_svc.get_weather_assessment", lambda session: fake)
    r = client.get("/weather")
    assert r.status_code == 200
    return r.text


def _row(html):
    return html.split('class="storm-graphics"')[1].split("</div>")[0] if 'class="storm-graphics"' in html else ""


def test_the_card_shows_all_toggles_and_legend_keys_for_the_layers_present(client, monkeypatch):
    html = _page(client, monkeypatch, _page_fake(_models(), _layers(*ALL)))
    assert "Track, cone &amp; models" in html
    for box in ('data-wx-layer="cone"', 'data-wx-layer="ww"', 'data-wx-layer="wind"',
                'data-wx-layer="past"', 'data-wx-layer="models"',
                'data-wx-toggle="ens"', 'data-wx-toggle="stat"'):
        assert box in html, box
    for lbl in ("> Cone<", "Watches &amp; warnings", "Wind field", "Past track", "> Models<"):
        assert lbl in html, lbl
    # on by default: GIS layers + models checked, ensemble and statistical not
    assert 'data-wx-layer="models" checked' in html and 'data-wx-toggle="ens" checked' not in html
    assert "34 kt winds now" in html and "Hurricane warning" in html and "Cat 1 (past)" in html
    assert "Computer model guidance, not the forecast" in html
    assert "Cone, track and warnings: NHC advisory 7A." in html
    assert "<form" not in html.split("Track, cone &amp; models")[1].split("Raw advisory")[0]


def test_the_guidance_note_and_models_toggle_only_appear_when_model_lines_are_shown(client, monkeypatch):
    html = _page(client, monkeypatch, _page_fake(None, _layers(*ALL)))
    assert "Track, cone &amp; models" in html
    assert "Computer model guidance" not in html and 'data-wx-layer="models"' not in html
    assert 'data-wx-toggle="ens"' not in html and "GEFS" not in html.split("Raw advisory")[0]


def test_a_models_only_card_has_no_gis_toggles(client, monkeypatch):
    html = _page(client, monkeypatch, _page_fake(_models(), None))
    assert "Computer model guidance, not the forecast" in html and 'data-wx-layer="models"' in html
    for name in ("cone", "ww", "wind", "past"):
        assert f'data-wx-layer="{name}"' not in html
    assert "Cone, track and warnings" not in html


def test_the_graphics_row_drops_only_the_images_our_map_redraws(client, monkeypatch):
    row = _row(_page(client, monkeypatch, _page_fake(_models(), _layers(*ALL))))
    for gone in ("label-cone", "label-current_wind", "label-wind_history"):
        assert gone not in row, gone
    for kept in ("label-key_messages", "label-arrival_of_winds", "label-wind_probabilities",
                 "label-peak_surge"):
        assert kept in row, kept


def test_a_missing_layer_keeps_its_nhc_image_as_the_fallback(client, monkeypatch):
    row = _row(_page(client, monkeypatch, _page_fake(_models(), _layers("cone", "track", "ww"))))
    assert "label-cone" not in row                       # cone drew
    assert "label-current_wind" in row and "label-wind_history" in row     # wind/best did not


def test_when_our_map_fails_every_nhc_image_stays(client, monkeypatch):
    from app.services import model_map as mm_mod

    def boom(*a, **kw):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(mm_mod, "build_map", boom)
    html = _page(client, monkeypatch, _page_fake(_models(), _layers(*ALL)))
    assert "Track, cone &amp; models" not in html
    row = _row(html)
    for k in ("cone", "current_wind", "wind_history", "key_messages"):
        assert f"label-{k}" in row


def test_no_map_at_all_keeps_every_nhc_image(client, monkeypatch):
    row = _row(_page(client, monkeypatch, _page_fake(None, None)))
    for k in _graphics():
        assert f"label-{k}" in row


def test_a_layer_whose_json_is_garbage_does_not_hide_the_nhc_image(client, monkeypatch):
    junk = {"cone": {"rings": "nope"}, "advisory": "7A"}
    html = _page(client, monkeypatch, _page_fake(None, junk))
    assert "Track, cone &amp; models" not in html and "label-cone" in _row(html)


def test_the_toggle_handler_covers_default_on_and_default_off_layers():
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "data-wx-layer" in js and '"wx-hide-"' in js and '"wx-show-"' in js
    css = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.css").read_text(encoding="utf-8")
    for name in ("cone", "ww", "wind", "past", "models"):
        assert f".wx-map.wx-hide-{name} .wx-layer-{name}" in css
    for token in ("--wx-bt-td", "--wx-bt-cat5", "--wx-wind-34", "--wx-wind-64",
                  "--wx-ww-hurricane-warning", "--wx-ww-ts-watch"):
        assert token in css


# ------------------------------------------------- download size, while reading
# Codex review, v1.49.0: the caps in nhc_gis/nhc_models only run after the body
# is buffered, so the binary fetch itself must stop reading past its ceiling.


def _mock_bytes_client(monkeypatch, handler):
    import httpx as _httpx
    from app.services import weather as _w
    real = _httpx.Client
    monkeypatch.setattr(_w.httpx, "Client", lambda **kw: real(transport=_httpx.MockTransport(handler), **kw))
    # conftest makes _fetch_live_bytes offline; use the real one here
    monkeypatch.setattr(_w, "_fetch_live_bytes", _REAL_FETCH_LIVE_BYTES)
    return _w


def test_binary_download_stops_once_past_the_ceiling(monkeypatch):
    import httpx as _httpx

    def endless():
        block = b"x" * 65536
        for _ in range(200):           # ~13 MB if read to the end
            yield block

    w = _mock_bytes_client(monkeypatch, lambda req: _httpx.Response(200, content=endless()))
    with pytest.raises(ValueError):
        w._fetch_live_bytes("https://www.nhc.noaa.gov/x.kmz", None)


def test_binary_download_refuses_an_oversized_content_length(monkeypatch):
    import httpx as _httpx
    w = _mock_bytes_client(monkeypatch, lambda req: _httpx.Response(
        200, headers={"content-length": str(50 * 1024 * 1024)}, content=b"tiny"))
    with pytest.raises(ValueError):
        w._fetch_live_bytes("https://www.nhc.noaa.gov/x.kmz", None)


def test_binary_download_returns_a_normal_body(monkeypatch):
    import httpx as _httpx
    w = _mock_bytes_client(monkeypatch, lambda req: _httpx.Response(200, content=b"PKok"))
    assert w._fetch_live_bytes("https://www.nhc.noaa.gov/x.kmz", None) == b"PKok"


# Captured at import, before conftest's autouse fixture swaps in the offline stub.
from app.services import weather as _weather_at_import  # noqa: E402
_REAL_FETCH_LIVE_BYTES = _weather_at_import._fetch_live_bytes
