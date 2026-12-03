// The offline shell. Minimal on purpose -- this is not an offline-first app
// (every read and write here is a live SQLite row or a live SMB share), it is
// "the LAN dropped for a second and the tab shouldn't go blank": a cached copy
// of the shells you're most likely to be looking at, plus a small page that
// says so, so a phone that lost the WiFi for a minute shows something instead
// of the browser's own connection-error interstitial.
//
// Registered from app.js with `?v=<build-id>` on the URL (see app.js's own
// comment on why): a new build means the browser sees a different script URL,
// fetches it, and runs install/activate again. The cache name is built from
// that same query string, which is what lets activate() below tell "this
// deploy's cache" apart from every deploy before it and drop the rest --
// otherwise a phone that visited every build since this shipped would be
// carrying one shell cache per deploy forever.
"use strict";

const VERSION = new URL(self.location.href).searchParams.get("v") || "dev";
const CACHE_NAME = "lifedash-shell-" + VERSION;

// Only the shells worth having something to show for. Not the whole app --
// /files and /weather talk to a live NAS/API and a stale copy of either would
// be actively misleading rather than merely behind.
const SHELL_URLS = ["/", "/notes"];

// Static assets are the one thing genuinely safe to serve cache-first: every
// reference already carries ?v=<BUILD_ID> (see _VersionedStatic in
// app/main.py), so a URL that's in this cache is, by construction, the exact
// bytes for that URL and nothing ever needs to invalidate it -- a new deploy
// asks for a new URL instead.
function isVersionedStatic(url) {
  return url.pathname.startsWith("/static/") && url.searchParams.has("v");
}

// Inline, not fetched -- a page that exists specifically for the case where
// fetching anything fails cannot itself depend on a network round trip (or on
// this exact route having been visited and cached before the drop happened).
const OFFLINE_HTML = `<!doctype html><html lang="en" data-theme="dark">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark"><title>Life Dash -- offline</title>
<style>
  body { background:#0f1115; color:#e6e8ec; font:16px/1.5 -apple-system,system-ui,sans-serif;
         display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; }
  main { text-align:center; padding:2rem; }
  h1 { font-size:1.1rem; font-weight:600; margin:0 0 .5rem; }
  p { color:#9aa0ab; margin:0; }
</style></head>
<body><main><h1>You're offline -- reconnecting&hellip;</h1>
<p>Life Dash needs the LAN. This page will retry on its own.</p></main>
<script>setTimeout(function(){ location.reload(); }, 5000);</script>
</body></html>`;

self.addEventListener("install", (event) => {
  // Activate immediately rather than waiting for every open tab of the OLD
  // worker to close -- there is exactly one person on this LAN, and making
  // them close every tab before a bugfix takes effect is the opposite of
  // what an offline shell is for.
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      // best-effort: a shell that fails to pre-cache (first boot, briefly
      // offline already) still gets cached the first time it's actually
      // visited, via the fetch handler below.
      cache.addAll(SHELL_URLS).catch(() => undefined)
    )
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    Promise.all([
      caches.keys().then((names) =>
        Promise.all(
          names
            .filter((name) => name.startsWith("lifedash-shell-") && name !== CACHE_NAME)
            .map((name) => caches.delete(name))
        )
      ),
      self.clients.claim(),
    ])
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;   // never intercept a write
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (isVersionedStatic(url)) {
    event.respondWith(
      caches.open(CACHE_NAME).then((cache) =>
        cache.match(req).then(
          (hit) =>
            hit ||
            fetch(req).then((res) => {
              if (res.ok) cache.put(req, res.clone());
              return res;
            })
        )
      )
    );
    return;
  }

  // Network-first for everything else that looks like a page (htmx fragments
  // included -- they ask for the same URLs a full page load would, just with
  // an HX-Request header, and caching a fragment under its plain URL would
  // make the NEXT full load of that URL render just the fragment).
  if (req.headers.get("accept")?.includes("text/html")) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok && SHELL_URLS.includes(url.pathname)) {
            const copy = res.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(() =>
          caches.match(req).then(
            (hit) => hit || caches.match("/") || new Response(OFFLINE_HTML, {
              headers: { "Content-Type": "text/html; charset=utf-8" },
            })
          )
        )
    );
  }
});
