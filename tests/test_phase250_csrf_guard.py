"""One global cross-site write guard over every state-changing /ui/ route."""

import pytest

KEY_REVOKE = "/ui/settings/api-keys/999999/revoke"
NOTE_EDIT = "/ui/notes/999999/edit"
PATHS = [KEY_REVOKE, NOTE_EDIT, "/ui/notes/999999/pin"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_cross_site_fetch_metadata_refused(client, path, site):
    r = client.post(path, headers={"Sec-Fetch-Site": site})
    assert r.status_code == 403
    assert r.json()["code"] == "forbidden"


@pytest.mark.parametrize("path", PATHS)
def test_same_origin_passes_the_guard(client, path):
    r = client.post(path, headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code != 403


def test_origin_mismatch_refused(client):
    r = client.post(KEY_REVOKE, headers={"Origin": "https://evil.example", "Host": "lifedash.example.lan"})
    assert r.status_code == 403
    r = client.post(KEY_REVOKE, headers={"Origin": "null"})
    assert r.status_code == 403
    r = client.post(KEY_REVOKE, headers={"Origin": "http://lifedash.example.lan:8080", "Host": "lifedash.example.lan"})
    assert r.status_code == 403


def test_origin_matching_host_passes_any_scheme(client):
    for origin, host in [
        ("http://lifedash.example.lan", "lifedash.example.lan"),
        ("https://lifedash.example.com", "lifedash.example.com"),
        ("http://lifedash.example.lan:8000", "lifedash.example.lan:8000"),
        ("https://LIFEDASH.EXAMPLE.LAN:443", "lifedash.example.lan"),
    ]:
        r = client.post(KEY_REVOKE, headers={"Origin": origin, "Host": host})
        assert r.status_code != 403, (origin, host)


def test_htmx_header_allows_even_with_foreign_origin_headers(client):
    r = client.post(KEY_REVOKE, headers={"HX-Request": "true", "Origin": "http://other"})
    assert r.status_code != 403


def test_no_headers_passes_and_get_is_unaffected(client):
    assert client.post(KEY_REVOKE).status_code != 403
    r = client.get("/", headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    assert r.status_code != 403


def test_api_and_mcp_not_covered(client):
    r = client.get("/api/v1/health", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 200
