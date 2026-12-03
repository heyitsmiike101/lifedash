// Notes, seen from more than one machine.
//
// The wall is a picture of the database, and until now it was a picture taken
// once when the page loaded. Write a note on the laptop and the phone in the
// kitchen went on showing yesterday.
//
// Poll a STAMP, not the notes. Most polls find nothing, and asking "has
// anything changed" has to be cheap enough that asking often is better than
// being wrong -- so /ui/notes/pulse answers with one aggregate string and the
// expensive request only happens when that string moves.
//
// Deliberately not a websocket or SSE. This is a LAN dashboard behind a single
// uvicorn worker; a long-lived connection per open tab costs a worker slot
// each, and what is being synchronised is a wall of notes somebody glances at.
// Ten seconds is well inside "I didn't notice it was stale".
//
// The open note is NOT handled here. This only says "something moved"; the
// editor decides what that means, because only the editor knows whether there
// is unsaved work in it. See onRemoteChange in notes.js.
(function () {
  "use strict";

  var POLL_MS = 10000;

  var wall = document.getElementById("notes-wall");
  if (!wall) return;              // every page that is not the notes wall

  var stamp = null;               // what we last saw; null until the first poll
  var stale = false;              // a change we know about but have not applied
  var timer = null;
  var inFlight = false;
  // The last `editing` map the pulse handed us -- {noteId: [names]}, note id
  // as a string because that is what a JSON object's keys always are. Kept
  // around (not just applied and forgotten) because a wall swap rebuilds
  // every tile from scratch and would otherwise wipe the badge until the
  // NEXT poll happened to notice it was still true.
  var lastEditing = {};

  function url() {
    return "/ui/notes/pulse"
      + (/[?&]archived=1\b/.test(window.location.search) ? "?archived=1" : "");
  }

  // The three numbers /ui/notes/pulse answers with (count, latest_id,
  // latest_updated_at -- see ui.py's own docstring on why all three), folded
  // into one string so the rest of this file can keep doing a plain `!==`
  // instead of comparing three fields by hand. Deliberately NOT `data.stamp`
  // even though the server still sends one that means the same thing: this
  // reads the split fields so a server that ever dropped `stamp` (or changed
  // its exact formatting) would not silently stop this file noticing
  // changes, and so a test can assert this file is actually looking at the
  // named fields the route promises rather than an opaque string it happens
  // to forward.
  //
  // Blind to this device's own filters on purpose -- see the route's own
  // docstring. A device hiding a tag still moves this fingerprint when a
  // hidden note changes; what changes for THAT device is answered fresh, by
  // refreshWall's own request, which carries this device's cookies. This
  // file only ever decides WHETHER to ask again, never WHAT the answer is.
  function fingerprint(data) {
    return data.count + "|" + data.latest_id + "|" + data.latest_updated_at;
  }

  // Reasons not to pull the wall out from under somebody, all of them the same
  // reason: the page is being USED right now.
  function busy() {
    // A note is open. Its own tiles are behind it and cannot be seen, and
    // rebuilding them would fight the editor's own close-and-refresh.
    var modal = document.getElementById("note-modal");
    if (modal && modal.firstElementChild) return true;

    // Something is being typed -- the composer, the search box, a tag field.
    var active = document.activeElement;
    if (active && (active.isContentEditable
        || ["INPUT", "TEXTAREA", "SELECT"].indexOf(active.tagName) !== -1)) return true;

    // Text is selected on the wall. Swapping the DOM under a selection loses
    // it, which is the same rudeness as reloading mid-edit.
    var sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.rangeCount) {
      var node = sel.getRangeAt(0).commonAncestorContainer;
      var el = node.nodeType === 1 ? node : node.parentNode;
      var live = document.getElementById("notes-wall");
      if (live && el && live.contains(el)) return true;
    }
    return false;
  }

  function apply() {
    stale = false;
    if (window.lifedashNotes && window.lifedashNotes.refreshWall) {
      window.lifedashNotes.refreshWall();
    }
  }

  // "Being edited by <name>" badges, painted straight onto the tiles already
  // on the page -- this does NOT go through refreshWall/apply, on purpose.
  // Presence moves on its own clock (a cursor appears and disappears with no
  // change to any note's own content, which is the only thing that moves the
  // pulse's stamp) and a note somebody is mid-sentence in is exactly the tile
  // a full wall rebuild would be rudest to. One span per tile, added,
  // updated or removed -- never a reason to touch anything else about the
  // tile it sits in.
  function paintEditing(editing) {
    lastEditing = editing || {};
    document.querySelectorAll(".note-tile").forEach(function (tile) {
      var id = tile.id.replace(/^note-/, "");
      var names = lastEditing[id];
      var foot = tile.querySelector(".note-tile-foot");
      if (!foot) return;
      var badge = foot.querySelector(".note-live");
      if (!names || !names.length) {
        if (badge) badge.remove();
        return;
      }
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "note-live";
        foot.appendChild(badge);
      }
      badge.textContent = "editing: " + names.join(", ");
    });
  }

  function poll() {
    if (inFlight || document.hidden) return Promise.resolve();
    inFlight = true;
    return fetch(url(), { cache: "no-store", headers: { "HX-Request": "true" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || data.count === undefined) return;
        // Independent of the fingerprint check below -- presence can change
        // with the note's CONTENT held perfectly still (somebody just
        // clicked into it), which is precisely the case the fingerprint
        // comparison exists to skip.
        paintEditing(data.editing);
        var next = fingerprint(data);
        if (stamp === null) { stamp = next; return; }   // first look
        if (next === stamp) return;
        stamp = next;

        // Tell the open note first, if there is one. It answers for itself.
        var modal = document.getElementById("note-modal");
        if (modal && modal.firstElementChild) {
          document.dispatchEvent(new CustomEvent("lifedash:remote-change"));
        }
        if (busy()) { stale = true; return; }
        apply();
      })
      // Offline, mid-deploy, a dropped wifi: try again on the next tick. There
      // is nothing to report and nothing to undo.
      .catch(function () {})
      .then(function () { inFlight = false; });
  }

  function start() {
    if (timer) return;
    // Baseline NOW, not at the first tick. Setting it on the first interval
    // instead left a ten-second hole at the top of every page load: anything
    // written during it was folded into the baseline as though it had always
    // been there, and the wall then sat stale until the NEXT change came
    // along to move the stamp again.
    poll();
    timer = setInterval(poll, POLL_MS);
  }

  function stop() {
    if (!timer) return;
    clearInterval(timer);
    timer = null;
  }

  // A backgrounded tab polls nothing. On a phone that is the difference
  // between a dashboard and a thing that eats the battery in a pocket -- and
  // the moment it comes back is exactly when the answer matters most, so that
  // gets an immediate look rather than waiting out the interval.
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { stop(); return; }
    start();
    poll();
  });

  // Whatever we were waiting to apply, apply it once the page is free again.
  // Checked on the events that mean "the user just stopped doing the thing"
  // rather than on a timer of its own.
  ["focusout", "mouseup", "keyup"].forEach(function (name) {
    document.addEventListener(name, function () {
      if (stale && !busy()) apply();
    }, true);
  });
  // A note closing is the big one: the wall behind it is exactly what was
  // being kept still, and it is free the instant the modal goes.
  //
  // Every swap of #notes-wall -- this one included, and refreshWall's own --
  // rebuilds every tile from the server's markup, which has no idea who is
  // looking at what. Repainting the badges here is what keeps a wall refresh
  // from being the one thing that makes an "editing: Alice" badge blink out
  // until the next poll happens to notice it is still true.
  document.body.addEventListener("htmx:afterSettle", function () {
    paintEditing(lastEditing);
    if (stale && !busy()) apply();
  });

  if (!document.hidden) start();

  // A closing note's own presence is gone from the server almost the instant
  // its closing sync lands (collab.py's leaveSession-triggered handle_sync
  // pops the cursor synchronously) -- what was actually stale was this
  // poller, which had no reason to ask again until its next tick, up to
  // POLL_MS later. collab.js calls this the moment that sync resolves, so
  // the tab that just closed a note sees its OWN wall's "editing" badge
  // clear at once instead of waiting out the interval. Other tabs still
  // learn it from their own next tick -- see collab.js's own comment on why
  // that gap is left alone.
  //
  // window.lifedashNotes already exists by the time this file runs (notes.js
  // loads first, sets it up, and section_notes.html loads this file right
  // after -- see test_phase61_collab_client.py's own load-order check).
  // Exposed as a function, not fired here, because notes_sync.js has no idea
  // when a note closes; collab.js does.
  if (window.lifedashNotes) window.lifedashNotes.pulseNow = poll;
})();
