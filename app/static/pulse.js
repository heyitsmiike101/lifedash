// A wall, seen from more than one machine -- generalised out of
// notes_sync.js so Posts doesn't grow a second bespoke poller sitting next
// to the one Notes already has. Same idea, same shape: poll a small
// fingerprint rather than the content itself, so asking often is cheap and
// asking wrong is the only failure mode that matters.
//
// Driven entirely by data attributes on a host element (no markup of its
// own, see section_posts.html), so a future page can get the same
// behaviour by adding a div, not by copying this file:
//   data-pulse-url       the JSON endpoint to poll ({count, latest_id,
//                         latest_updated_at, unseen})
//   data-pulse-target    CSS selector for the element to refresh
//   data-pulse-refresh   GET URL whose response replaces that element
//   data-pulse-interval  poll period in ms (default 10000)
//   data-pulse-badge     id of a sidebar badge element to paint `unseen` into
//   data-pulse-editing   "true" to paint "editing: <name>" onto whichever
//                         [data-note-id] element the poll's own `editing`
//                         map names -- Projects' own board cards, the same
//                         idea as notes_sync.js's paintEditing but written
//                         generically here rather than copied a second time
//                         for a page that isn't the notes wall.
//
// Deliberately not a websocket or SSE -- see notes_sync.js's own note on why:
// a single uvicorn worker and a dashboard somebody glances at do not want a
// long-lived connection per open tab.
(function () {
  "use strict";

  document.querySelectorAll("[data-pulse-url]").forEach(function (host) {
    var url = host.dataset.pulseUrl;
    var targetSel = host.dataset.pulseTarget;
    var refreshUrl = host.dataset.pulseRefresh;
    var pollMs = parseInt(host.dataset.pulseInterval, 10) || 10000;
    var badgeId = host.dataset.pulseBadge || "";
    var wantsEditing = host.dataset.pulseEditing === "true";
    if (!url || !targetSel || !refreshUrl) return;

    var stamp = null;        // what we last saw; null until the first poll
    var stale = false;       // a change we know about but have not applied
    var timer = null;
    var inFlight = false;
    var applying = false;    // apply()'s own fetch is in flight -- see its use below

    function target() {
      return document.querySelector(targetSel);
    }

    // Same reasons as notes_sync.js's own busy(): don't rebuild the DOM out
    // from under something being typed into or selected right now.
    function busy() {
      var active = document.activeElement;
      if (active && (active.isContentEditable
          || ["INPUT", "TEXTAREA", "SELECT"].indexOf(active.tagName) !== -1)) return true;
      var sel = window.getSelection();
      if (sel && !sel.isCollapsed && sel.rangeCount) {
        var node = sel.getRangeAt(0).commonAncestorContainer;
        var el = node.nodeType === 1 ? node : node.parentNode;
        var live = target();
        if (live && el && live.contains(el)) return true;
      }
      // A popover mid-edit (Lists' own settings/edit/section-delete popovers,
      // all sharing the `.list-popover` class) is exactly the kind of thing a
      // foreign-change apply() would be rudest to yank out from under --
      // same reasoning as the focused-input/selection checks above, just for
      // a control that isn't itself INPUT/TEXTAREA/SELECT/contenteditable.
      var live2 = target();
      if (live2 && live2.querySelector(".list-popover:not([hidden])")) return true;
      return false;
    }

    // True when `e` is an htmx:afterSettle for a swap that landed ON or
    // INSIDE our own target -- i.e. OUR OWN write just landed, not some
    // unrelated swap elsewhere on the page bubbling past document.body.
    function isOwnSwap(e) {
      var el = target();
      var t = e && e.target;
      return !!(el && t && (t === el || el.contains(t)));
    }

    // Our own write (a real htmx swap of the target, or a hand-rolled one
    // like lists.js's own applyBoardBodyUpdate) just replaced the target
    // with exactly what the server has -- that response IS fresh server
    // state, so treat it as ground truth right away instead of waiting for
    // the next poll to notice the fingerprint moved and wrongly flag it
    // "stale" (poll() has no way to tell "we did this" from "someone else
    // did"). Left uncorrected, that false-stale plus busy()==true (an input
    // focused -- e.g. Lists' own add box) meant the very next
    // focusout/click/keyup anywhere queued a real apply() that could land
    // WHILE that same click was still in flight, occasionally winning the
    // race and swapping the very element being clicked out from under it
    // (see Lists' own `...` menu, which showed this as the popover never
    // opening once 8s had passed since the last write).
    function rebaseline() {
      fetch(url, { cache: "no-store", headers: { "HX-Request": "true" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data || data.count === undefined) return;
          paintBadge(data.unseen);
          paintEditing(data.editing);
          stamp = fingerprint(data);
          stale = false;
        })
        .catch(function () {});
    }

    // The three numbers folded into one comparable string -- see
    // notes_sync.js's own fingerprint() for why these three fields rather
    // than a single opaque `stamp` the route also happens to send.
    // The Lists pulse also sends board_updated_at and a sections stamp so a
    // section or board-settings change refreshes other devices; routes that
    // don't send them fold in as empty strings.
    function fingerprint(data) {
      return data.count + "|" + data.latest_id + "|" + data.latest_updated_at +
        "|" + (data.board_updated_at || "") + "|" + (data.sections || "");
    }

    function paintBadge(unseen) {
      if (!badgeId || unseen === undefined) return;
      var badge = document.getElementById(badgeId);
      if (!badge) return;
      badge.textContent = unseen ? String(unseen) : "";
      badge.classList.toggle("badge-empty", !unseen);
    }

    // "Being edited by <name>" badges, painted straight onto whatever is on
    // screen right now -- not through apply()/refreshUrl, on purpose, same
    // reasoning as notes_sync.js's own paintEditing: presence moves on its
    // own clock, independent of the fingerprint this file otherwise waits
    // on, and a card somebody is mid-edit in is exactly the one a full
    // target rebuild would be rudest to.
    function paintEditing(editing) {
      if (!wantsEditing) return;
      var map = editing || {};
      var host2 = target();
      if (!host2) return;
      host2.querySelectorAll("[data-note-id]").forEach(function (card) {
        var id = card.dataset.noteId;
        var names = map[id];
        var badge = card.querySelector(".card-live");
        if (!names || !names.length) {
          if (badge) badge.remove();
          return;
        }
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "card-live";
          card.appendChild(badge);
        }
        badge.textContent = "editing: " + names.join(", ");
      });
    }

    function apply() {
      stale = false;
      applying = true;
      var el = target();
      if (!el) { applying = false; return; }
      fetch(refreshUrl, { cache: "no-store", headers: { "HX-Request": "true" } })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) {
          if (html == null) return;
          var live = target();
          if (!live) return;
          var tmp = document.createElement("div");
          tmp.innerHTML = html;
          var fresh = tmp.firstElementChild;
          if (!fresh) return;
          live.replaceWith(fresh);
          // The fresh markup carries its own hx-post/hx-get attributes --
          // htmx only wires elements it has already processed once, so a
          // swap made by plain DOM replacement (not htmx itself) has to be
          // handed back to htmx explicitly or every button in it is inert.
          if (window.htmx) window.htmx.process(fresh);
          // And tell everything ELSE that re-wires on swaps (projects.js's
          // Sortable instances, collab presence painters) that a swap just
          // happened -- htmx only fires afterSettle for swaps it made itself,
          // so a plain replaceWith() leaves the fresh board undraggable until
          // the next real htmx request. notes.js's swapWall does the same.
          fresh.dispatchEvent(new CustomEvent("htmx:afterSettle", { bubbles: true }));
          // Anything ELSE the response carried tagged hx-swap-oob (the
          // sidebar's own posts badge, see posts_badge_oob.html) -- a real
          // htmx-triggered request applies these itself, but this fetch is
          // plain DOM surgery on ONE node (`fresh`, above) and never hands
          // the whole response to htmx, so a sibling sitting next to `fresh`
          // in `tmp` would otherwise be quietly thrown away with it. `fresh`
          // has already been moved out of `tmp` by replaceWith() above (a
          // node lives in one place at a time), so whatever is left in
          // `tmp.children` here is exactly the OOB tail and nothing else.
          // Snapshot first: tmp.children is a LIVE collection and the
          // replaceWith below moves each node out of it, so iterating it
          // directly would skip every second sibling the moment a response
          // carries more than one OOB fragment.
          Array.prototype.slice.call(tmp.children).forEach(function (node) {
            if (!node.hasAttribute || !node.hasAttribute("hx-swap-oob") || !node.id) return;
            var target2 = document.getElementById(node.id);
            if (!target2) return;
            target2.replaceWith(node);
            if (window.htmx) window.htmx.process(node);
          });
        })
        .catch(function () {})
        // apply() dispatches its own htmx:afterSettle above (from `fresh`),
        // which bubbles right back into this same instance's afterSettle
        // listener below -- `applying` is still true at that point (this
        // .then hasn't run yet), so that listener's own isOwnSwap() branch
        // recognises it as "apply() mid-flight, not a fresh foreign write"
        // and skips rebaseline()/apply() rather than re-triggering either
        // one from its own swap.
        .then(function () { applying = false; });
    }

    function poll() {
      if (inFlight || document.hidden) return;
      inFlight = true;
      fetch(url, { cache: "no-store", headers: { "HX-Request": "true" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data || data.count === undefined) return;
          // Independent of the fingerprint check below -- the badge can
          // move (an item got marked seen elsewhere) with the feed's own
          // content held perfectly still.
          paintBadge(data.unseen);
          paintEditing(data.editing);
          var next = fingerprint(data);
          if (stamp === null) { stamp = next; return; }   // first look
          if (next === stamp) return;
          stamp = next;
          if (busy()) { stale = true; return; }
          apply();
        })
        .catch(function () {})
        .then(function () { inFlight = false; });
    }

    function start() {
      if (timer) return;
      poll();
      timer = setInterval(poll, pollMs);
    }
    function stop() {
      if (!timer) return;
      clearInterval(timer);
      timer = null;
    }

    // A backgrounded tab polls nothing -- see notes_sync.js's own note.
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) { stop(); return; }
      start();
      poll();
    });
    ["focusout", "mouseup", "keyup"].forEach(function (name) {
      document.addEventListener(name, function () {
        if (stale && !busy()) apply();
      }, true);
    });
    document.body.addEventListener("htmx:afterSettle", function (e) {
      if (applying) return;          // apply() settling its own dispatch -- see its own comment
      if (isOwnSwap(e)) { rebaseline(); return; }
      if (stale && !busy()) apply();
    });

    if (!document.hidden) start();
  });
})();
