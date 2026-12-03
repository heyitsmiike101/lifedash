// Auto hard-refresh so an open tab is never stuck on a stale build.
//
// The page is stamped with the build it was served from (<meta name="app-build">).
// We poll /api/v1/version; when the server's build differs, the process was
// redeployed and this tab is out of date -- reload to pull the new HTML, which
// in turn references CSS/JS at the new ?v= build id (an effective hard refresh).
//
// Safety: this dashboard is mostly a read-only review surface, but Settings has
// forms. We never yank the page out from under someone mid-edit -- reload is
// deferred while a form field is focused or typing happened recently, and fires
// on a later tick once they're idle. "Never stuck" still holds; it's just polite.
(function () {
  var meta = document.querySelector('meta[name="app-build"]');
  var loadedBuild = meta ? meta.getAttribute("content") : null;
  if (!loadedBuild) return;

  var CHECK_MS = 60000;   // once a minute is plenty; a deploy isn't time-critical
  var IDLE_MS = 45000;    // treat "typed within the last 45s" as still-editing
  var lastInput = 0;

  document.addEventListener("input", function () { lastInput = Date.now(); }, true);

  function editingNow() {
    var a = document.activeElement;
    if (a && ["INPUT", "TEXTAREA", "SELECT"].indexOf(a.tagName) !== -1) return true;
    if (Date.now() - lastInput < IDLE_MS) return true;
    return false;
  }

  function check() {
    fetch("/api/v1/version", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (!j || !j.build) return;
        if (j.build === loadedBuild) return;   // still current
        if (editingNow()) return;              // defer; next tick will catch it
        window.location.reload();
      })
      .catch(function () { /* offline or mid-deploy: just retry next tick */ });
  }

  // The sidebar footer's "updated N ago" (see _sidebar.html) is rendered
  // server-side once, on the load that painted this page -- left alone, it
  // reads "just now" (or "3m ago") forever for whoever leaves the tab open,
  // which is exactly the kind of stale-looking number this file already
  // exists to chase down for the BUILD id. Same rewrite relative_time()
  // (app/templating.py) does server-side, in JS, off the build time this
  // page was actually served with (data-built-at, isoformat_utc) rather
  // than re-fetching it -- that timestamp never changes without a reload,
  // only how long ago it reads does. Riding the same setInterval as check()
  // rather than a second timer of its own.
  function relativeTime(iso) {
    var secs = (Date.now() - new Date(iso).getTime()) / 1000;
    if (secs < 60) return "just now";
    if (secs < 3600) return Math.floor(secs / 60) + "m ago";
    if (secs < 86400) return Math.floor(secs / 3600) + "h ago";
    return Math.floor(secs / 86400) + "d ago";
  }

  function tickBuildAge() {
    var el = document.querySelector(".app-updated-ago[data-built-at]");
    if (!el) return;
    el.textContent = relativeTime(el.getAttribute("data-built-at"));
  }

  function tick() {
    check();
    tickBuildAge();
  }

  tickBuildAge();   // don't wait a full CHECK_MS for the first update
  setInterval(tick, CHECK_MS);
})();
