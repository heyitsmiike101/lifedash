"""Link-preview fetches are pinned to the address that passed the SSRF check."""

import ipaddress
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpcore
import httpx
import pytest

from app.services import link_preview as lp

PUBLIC = ipaddress.ip_address("93.184.216.34")
LOOPBACK = ipaddress.ip_address("127.0.0.1")


def test_connection_goes_to_the_validated_ip_not_a_fresh_lookup(monkeypatch):
    dialed = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        dialed.append((host, port))
        raise httpcore.ConnectError("stubbed")

    monkeypatch.setattr(lp, "_addresses", lambda host: [PUBLIC])
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect)
    with lp.make_client(timeout=2) as client:
        with pytest.raises(httpx.ConnectError):
            client.get("https://pin.example/")
    assert dialed == [("93.184.216.34", 443)]


def test_rebinding_to_a_private_address_at_connect_time_is_refused(monkeypatch):
    answers = iter([[PUBLIC], [LOOPBACK], [LOOPBACK]])
    monkeypatch.setattr(lp, "_addresses", lambda host: next(answers))
    dialed = []
    monkeypatch.setattr(
        httpcore.SyncBackend, "connect_tcp",
        lambda self, *a, **k: dialed.append(a) or (_ for _ in ()).throw(AssertionError("dialed")),
    )
    # check_url sees the public answer; the connect-time lookup gets loopback.
    assert lp.check_url("https://rebind.example/") == "https://rebind.example/"
    result = lp.fetch("https://rebind.example/")
    assert result["ok"] is None
    assert "local" in (result["error"] or "")
    assert dialed == []


def test_a_mixed_answer_with_any_private_address_is_refused(monkeypatch):
    monkeypatch.setattr(lp, "_addresses", lambda host: [PUBLIC, LOOPBACK])
    with pytest.raises(lp.PreviewRefused):
        lp._validated_addresses("mixed.example")


def test_a_real_request_keeps_the_original_host_header(monkeypatch):
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["host"] = self.headers.get("Host")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><head><title>pinned ok</title></head></html>")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    # Pretend loopback is public for this one test so the pinned connect can
    # land on the local server; the name resolves nowhere real.
    monkeypatch.setattr(lp, "_addresses", lambda host: [LOOPBACK])
    monkeypatch.setattr(lp, "_is_public", lambda address: True)
    try:
        result = lp.fetch(f"http://pinned.example:{port}/")
    finally:
        server.shutdown()
    assert result["title"] == "pinned ok"
    assert seen["host"] == f"pinned.example:{port}"


def test_favicon_tick_builds_a_pinned_client():
    from app.services import bookmarks

    import inspect

    assert "make_client" in inspect.getsource(bookmarks.fetch_icons_tick)
    assert isinstance(lp.make_client()._transport, lp.PinnedTransport)


def test_favicon_get_treats_a_connect_time_refusal_as_a_failed_fetch(monkeypatch):
    from app.services import bookmarks

    answers = iter([[PUBLIC], [LOOPBACK]])
    monkeypatch.setattr(lp, "_addresses", lambda host: next(answers))
    # check_url passes on the public answer; the pinned connect then sees
    # loopback and refuses. That must come back as "no icon", not escape and
    # end the whole hourly sweep.
    with lp.make_client(timeout=2) as client:
        assert bookmarks._checked_get(client, "https://rebind.example/favicon.ico", max_bytes=1024) is None
