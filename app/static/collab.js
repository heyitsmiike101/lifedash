// Live co-editing: the same note open on two machines, both typing, watching
// each other's cursor move.
//
// notes_sync.js already answers "did anything on the WALL change" with a
// ten-second poll of one small stamp. This file answers the sharper version
// of that question -- while a note is actually open for editing, the stakes
// are a lost paragraph, not a stale tile -- and it answers it over TWO
// channels instead of one shared cadence:
//
//   * a PULL, which is a long-poll: the request sits at the server (see
//     app/services/collab.py's handle_sync, `wait: true`) until something
//     actually changes or ~20s passes, then this file re-arms it instantly.
//     A remote edit shows up the moment the server notices it, not on the
//     next tick of a timer.
//   * a PUSH, fired the instant this device has something to say -- a
//     keystroke (debounced DEBOUNCE_MS) or the caret moving (debounced
//     CARET_DEBOUNCE_MS) -- and answered immediately server-side, because a
//     pusher's own response IS the news; it never waits.
//
// The two are separate fetches, in flight at the same time, and the comment
// on pull()'s response handler below works through the one hazard that
// design buys: a pull that has been parked for several seconds can land
// AFTER a push that happened while it was waiting, carrying a body older
// than what is already on screen. Read that comment; it is the other
// correctness rule this file adds beyond what a single poller ever had to
// worry about.
//
// Read app/services/collab.py's module docstring before this one either way;
// it is the other half of the contract and it explains the merge policy this
// file only ever has to CARRY, never repeat.
//
// Why this is a separate file loaded after notes.js rather than folded into
// it: notes.js's autosave (flush/schedule/showConflict) is the WHOLE story
// for a note nobody else has open, and it has to keep being that story on
// its own -- a device with collab.js missing, or a page that never loads it,
// still has a working editor. Collab does not replace autosave; it stands in
// front of it. Two surgical changes to notes.js (see the comments there on
// flush() and onRemoteChange()) are the entire seam: flush() hands off to
// the event below instead of posting to /edit once a note has joined, and
// the old poller's remote-change handling stands down because this file now
// owns that job, with a real merge instead of a conflict popup.
(function () {
  "use strict";

  // How long a keystroke waits before its push goes out. Short: a keystroke
  // should be on the wire while the NEXT one is still being typed, not
  // batched up the way a save-oriented debounce would. 300ms was the right
  // number back when pushing and polling shared one timer; now that pushing
  // and pulling are separate channels, this only has to cover "don't fire a
  // request per keystroke", not "don't poll too often" -- so it drops to
  // 120ms.
  var DEBOUNCE_MS = 120;
  // Same idea, for the caret: a bare cursor move (no text typed) also gets
  // its own push, on a slightly longer debounce, so a remote cursor GLIDES
  // to its new spot on the next keystroke instead of jumping there only once
  // a body edit happens to carry it along.
  var CARET_DEBOUNCE_MS = 150;
  // A pull that fails outright (offline, a 5xx) waits this long before
  // trying again -- long enough not to hammer a server that is actually
  // down, short enough that reconnecting reads as automatic rather than
  // stuck.
  var PULL_RETRY_MS = 800;
  // The self-re-arming pull should never actually sit idle while a panel is
  // open and visible -- every path through its response handler re-arms
  // itself (see pull()'s own finally-shaped tail). This is the safety net
  // for the bug that proves that claim wrong someday: if neither a pull nor
  // a pending re-arm exists, kick one off. Five seconds is long enough that
  // this never fires during the long-poll's own (much longer) ordinary wait,
  // short enough that a real stall does not sit quiet for long.
  var WATCHDOG_MS = 5000;
  // Degrade detection. Two very different problems look identical from
  // here: collab.py refusing a wait outright because this note already has
  // MAX_WAITERS_PER_NOTE parked (see its own comment on why that is safe),
  // and a reverse proxy that will not hold a request open long enough for a
  // real long-poll to matter. Either way, a `wait: true` pull that answers
  // almost instantly, over and over, with nothing new to report is not
  // behaving like a 20s-capable long-poll. FAST_MS is "suspiciously fast
  // for that", FAST_STREAK is how many of those in a row before this file
  // stops trusting the long-poll and falls back to plain interval polling
  // for a while.
  var FAST_MS = 100;
  var FAST_STREAK = 5;
  // The fallback cadence, and how long to sit in it before trying the
  // long-poll again -- the exact numbers the old single-poller design used,
  // kept here as the safe floor underneath the new one.
  var DEGRADE_INTERVAL_MS = 1200;
  var DEGRADE_MS = 30000;
  // A remote patch never replaces the block holding the caret while the
  // writer is mid-word: if an `input` event landed on bodyEl less than
  // TYPING_QUIET_MS ago the patch (or just that block of it) waits and is
  // retried, at most MAX_PATCH_DEFERS times, after which it applies anyway
  // -- provided the full dirty guard in applyRemoteBody still passes.
  var TYPING_QUIET_MS = 1500;
  var MAX_PATCH_DEFERS = 3;

  // ------------------------------------------------------------- identity
  //
  // One id per BROWSER, not per note and not per tab reload -- it is what
  // lets the server tell "the same device, still typing" apart from "a
  // different device joined". localStorage, not a cookie: this never needs
  // to leave the browser, and a cookie would ride along on every request on
  // the page, collab sync included, for no reason.
  function randomId() {
    if (window.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
    // Older WebKit, or a page loaded over something crypto.randomUUID
    // refuses: good enough for a presence colour and a merge-ownership tag,
    // neither of which is a security boundary.
    return "dev-" + Math.random().toString(36).slice(2) + "-" + Date.now().toString(36);
  }

  function deviceId() {
    try {
      var id = localStorage.getItem("lifedash_device_id");
      if (!id) {
        id = randomId();
        localStorage.setItem("lifedash_device_id", id);
      }
      return id;
    } catch (e) {
      // Private browsing, or a quota already spent: sync still works for the
      // life of this tab, it just won't recognise itself after a reload --
      // smaller problem than sync not working at all.
      return randomId();
    }
  }
  var DEVICE_ID = deviceId();

  // Read live, not cached at load: the meta tag is what Settings' device-name
  // cookie renders into every page, and the honest answer to "what is this
  // device called" is whatever that says AT THE MOMENT a sync goes out, not
  // whatever it said when this script first ran.
  function deviceName() {
    var meta = document.querySelector('meta[name="device-name"]');
    return meta ? meta.content || "" : "";
  }

  // markdown.py's own tag/space rule for the tags hidden input, mirrored
  // client side because the collab payload wants a list where the /edit form
  // wants a string -- see ui_edit_note's identical replace/split in
  // routers/ui.py. One rule, stated in two languages, is still one rule.
  function splitTags(value) {
    return String(value || "").replace(/,/g, " ").split(/\s+/).filter(function (t) { return t; });
  }

  // ---------------------------------------------------- block-level caret
  //
  // The wire format for a cursor is not "an offset into the markdown" --
  // nobody on the other end has the markdown, they have a rendered DOM -- it
  // is "which top-level block, and how far into its text". bodyEl.children
  // IS that numbering: it is exactly the block list render() produced and
  // exactly what a same-shape patch below replaces item-for-item, so a block
  // index computed here means the same thing on every device without either
  // side needing to agree on markdown offsets at all.

  function isBR(node) {
    return node.nodeType === 1 && node.tagName === "BR";
  }

  // A <br> counts as one character of "position" here, same as notes.js's own
  // caretOffsetIn does for code blocks -- it is not text, but it is
  // definitely a place a caret can stand, and leaving it uncounted would make
  // every line after the first one in a block answer to the wrong offset.
  // Editor-only furniture (the code-language picker button and anything else
  // marked data-editor-chrome) is not text a writer typed and not something
  // the serializer sees; notes.js's textLengthOf skips it for the same reason,
  // and the two must agree or a remote caret lands a few characters off in
  // any block that carries chrome.
  function isChrome(node) {
    return node.nodeType === 1 && node.getAttribute("data-editor-chrome") !== null;
  }

  function textSpan(node) {
    if (node.nodeType === 3) return node.textContent.length;
    if (node.nodeType !== 1 || isChrome(node)) return 0;
    if (isBR(node)) return 1;
    var total = 0;
    for (var c = node.firstChild; c; c = c.nextSibling) total += textSpan(c);
    return total;
  }

  function topLevelIndex(bodyEl, node) {
    var child = node && node.nodeType === 1 ? node : (node ? node.parentNode : null);
    while (child && child.parentNode !== bodyEl) child = child.parentNode;
    if (!child) return 0;
    var at = Array.prototype.indexOf.call(bodyEl.children, child);
    return at === -1 ? 0 : at;
  }

  // How far `container`/`offsetInContainer` (a Range's own start, in DOM
  // terms) sits into `block`'s text, counted the same way textSpan counts it.
  function offsetWithinBlock(block, container, offsetInContainer) {
    var count = 0;
    var done = false;
    (function walk(node) {
      if (done) return;
      for (var c = node.firstChild; c && !done; c = c.nextSibling) {
        if (c === container) {
          if (c.nodeType === 3) count += Math.min(offsetInContainer, c.textContent.length);
          else {
            var idx = 0;
            for (var g = c.firstChild; g && idx < offsetInContainer; g = g.nextSibling, idx++) {
              count += textSpan(g);
            }
          }
          done = true;
          return;
        }
        if (c.nodeType === 3) { count += c.textContent.length; continue; }
        if (c.nodeType !== 1 || isChrome(c)) continue;
        if (isBR(c)) { count += 1; continue; }
        walk(c);
      }
    })(block);
    // container itself may BE the block (a caret in an otherwise-empty
    // block lands with container === block, offsetInContainer counting
    // children rather than characters -- handled the same way the inner
    // element branch above handles any other element container).
    if (!done && container === block) {
      var idx2 = 0, sum = 0;
      for (var g2 = block.firstChild; g2 && idx2 < offsetInContainer; g2 = g2.nextSibling, idx2++) {
        sum += textSpan(g2);
      }
      return sum;
    }
    return count;
  }

  // Where the caret is, in {block, offset} terms, or null when it is not in
  // this editor at all (focus in the title, or nothing selected) -- a null
  // caret is sent as-is; the server clamps a missing one to 0/0, which is a
  // fine answer for "not editing text right now".
  function currentCaret(bodyEl) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    var range = sel.getRangeAt(0);
    if (!bodyEl.contains(range.startContainer)) return null;
    var block = topLevelIndex(bodyEl, range.startContainer);
    var target = bodyEl.children[block];
    var offset = target ? offsetWithinBlock(target, range.startContainer, range.startOffset) : 0;
    return { block: block, offset: offset };
  }

  // The shared walk underneath both directions of {block, offset} <-> DOM:
  // given a remembered pair, find the actual (node, offset) a Range could
  // start at. Walks in the same units offsetWithinBlock counted in, so a
  // position measured before a patch (or sent by a remote device) lands in
  // the same visual spot here -- text node by text node, treating a <br>
  // crossed along the way as one more unit spent, same as it was one more
  // unit counted. Returns null only when bodyEl has no blocks at all to
  // point into; an out-of-range blockIndex is clamped rather than refused,
  // same as it always was.
  function resolveCaretPosition(bodyEl, blockIndex, charOffset) {
    var count = bodyEl.children.length;
    if (!count) return null;
    var block = bodyEl.children[Math.max(0, Math.min(blockIndex, count - 1))];
    var remaining = charOffset;
    var landed = null;
    (function walk(node) {
      if (landed) return;
      for (var c = node.firstChild; c && !landed; c = c.nextSibling) {
        if (c.nodeType === 3) {
          var len = c.textContent.length;
          if (remaining <= len) { landed = { node: c, offset: remaining }; return; }
          remaining -= len;
          continue;
        }
        if (c.nodeType !== 1 || isChrome(c)) continue;
        if (isBR(c)) {
          if (remaining <= 0) {
            var siblings = c.parentNode.childNodes;
            landed = { node: c.parentNode, offset: Array.prototype.indexOf.call(siblings, c) };
            return;
          }
          remaining -= 1;
          continue;
        }
        walk(c);
      }
    })(block);
    if (landed) return { block: block, node: landed.node, offset: landed.offset };
    // Nothing landed (an empty block, or an offset past the end of one that
    // isn't): the same place placeCaret always fell back to -- the end of
    // the block's own contents, expressed as a plain element offset so
    // Range#setStart takes it the same way it takes a text-node landing.
    return { block: block, node: block, offset: block.childNodes.length };
  }

  // A collapsed Range for a {block, offset} pair, built from the same walk
  // above -- for a caller that only wants to MEASURE a position
  // (getClientRects()) and never touches window.getSelection(). Never null
  // unless bodyEl has no blocks; document.createRange() only, so nothing
  // here can disturb whatever the user currently has selected.
  function caretRange(bodyEl, blockIndex, charOffset) {
    var pos = resolveCaretPosition(bodyEl, blockIndex, charOffset);
    if (!pos) return null;
    var range = document.createRange();
    range.setStart(pos.node, pos.offset);
    range.collapse(true);
    return range;
  }

  // The other direction: given a remembered {block, offset}, put the REAL
  // caret back -- the only one of the two callers of resolveCaretPosition
  // that is allowed to touch the live selection.
  function placeCaret(bodyEl, blockIndex, charOffset) {
    var range = caretRange(bodyEl, blockIndex, charOffset);
    if (!range) return;
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // The markdown of ONE top-level block, serialized on its own. Blocks are
  // compared by this and never by outerHTML: a live block carries editor-only
  // artefacts (&nbsp;, placeholder <br>, <b>/<i> for <strong>/<em>, hl-*
  // spans, data-editor-chrome buttons, `<p><br></p>` vs
  // `<p class="note-blank"><br></p>`) that a freshly rendered block never
  // has, so outerHTML said "different" about blocks the remote edit never
  // touched -- and replaced the one under the caret. The serializer takes a
  // root, so the clone goes into a throwaway container; the live block is
  // never moved.
  function blockMarkdown(block) {
    var host = document.createElement("div");
    host.appendChild(block.cloneNode(true));
    return window.lifedashSerialize.serialize(host);
  }

  // ---------------------------------------------------------------- panels

  function wireAll() {
    document.querySelectorAll("[data-note-panel]").forEach(wirePanel);
  }

  function wirePanel(panel) {
    // Same shape as notes.js's own modal.dataset.noteModalWired: an htmx
    // swap hands back the SAME #note-modal host across an open/close/open,
    // and without a flag every settle would start a second session racing
    // the first one's cursor onto the wire.
    if (panel.dataset.collabWired === "1") return;
    panel.dataset.collabWired = "1";

    var modal = panel.closest("[data-note-modal]");
    var bodyEl = panel.querySelector("[data-note-modal-body]");
    var titleEl = panel.querySelector("[data-note-modal-title]");
    var tagsHidden = panel.querySelector("[data-tag-input] input[type=hidden]");
    var statusEl = panel.querySelector("[data-note-modal-status]");
    var scrollHost = panel.querySelector("[data-note-modal-scroll]");
    if (!modal || !bodyEl) return;   // a modal shape collab does not recognise -- do nothing rather than guess

    var sess = {
      noteId: panel.dataset.noteId,
      version: 0,
      // Seeded from what bodyEl ALREADY holds, not null: the modal is
      // server-rendered before this script ever runs, so the DOM already
      // shows the note's real canonical body at this exact moment -- that
      // is what the join pull's sentSnapshot has to compare against. Null
      // would claim "nothing is canonical yet", which the join's own
      // applyRemoteBody call would then read as "the DOM has diverged from
      // nothing" (always true) and refuse to ever adopt data.version -- see
      // applyRemoteBody's own long comment on why that refusal is otherwise
      // exactly the right, deliberate behaviour, just not for a value that
      // was never real to begin with.
      lastCanonical: window.lifedashSerialize.serialize(bodyEl),
      // The newBody currently being turned into HTML by applyRemoteBody's
      // own /ui/notes/render round trip, or null between calls -- see that
      // function's dedup check for why: the pull channel's instant re-arm
      // (nextDelay 0) can, and normally does, ask again with the SAME
      // base_version before this settles (sess.version does not move until
      // it does), which would otherwise start a second identical render for
      // content already on its way.
      pendingRenderBody: null,
      // Whether the very first sync (the join) has landed. Gates whether a
      // push is allowed to send a body at all -- the join is a pure pull
      // (base_version 0, body null) precisely because there is no real base
      // yet to claim an edit against. See the docstring above handle_sync's
      // "body-return rule" for the other half of why.
      joined: false,
      // Set the instant the server answers lost_base, cleared the instant the
      // conflict bar is resolved. See the long comment in doPush() where
      // this is read for the whole story of why "Keep mine" is enough to
      // clear it on its own.
      holdBody: false,
      left: false,
      lastTitle: titleEl ? titleEl.value : "",
      lastTags: tagsHidden ? tagsHidden.value : "",
      lastCursors: [],
      // Pull channel: the long-poll. pullTimer is the re-arm setTimeout
      // handle (null while a pull is actually in flight rather than waiting
      // to start); pullInFlight is that channel's one-request-at-a-time
      // guard.
      pullTimer: null,
      pullInFlight: false,
      // Degrade bookkeeping -- see FAST_MS/FAST_STREAK/DEGRADE_* above.
      fastStreak: 0,
      degradeUntil: 0,
      // Push channel: dirtyDebounce/caretDebounce are the two triggers' own
      // timer handles; pushInFlight is this channel's one-at-a-time guard;
      // pushQueued is "something became dirty again while a push was
      // already in flight" -- a flag, not a queue, because only the LATEST
      // state is ever worth sending.
      dirtyDebounce: null,
      caretDebounce: null,
      pushInFlight: false,
      pushQueued: false,
      watchdog: null,
      // When the last `input` event hit bodyEl (ms epoch), for the typing
      // guard in patchBody; deferTimer is a pending deferred patch retry.
      lastInputAt: 0,
      deferTimer: null,
    };
    function onBodyInput() { sess.lastInputAt = Date.now(); }
    bodyEl.addEventListener("input", onBodyInput);
    var SYNC_URL = "/ui/notes/" + sess.noteId + "/collab/sync";

    // The remote-cursor overlay. Appended to the PANEL, never to bodyEl --
    // anything inside the contenteditable is something the serializer has to
    // recognise (see notes.js's own comment on why the code-language picker
    // is marked data-editor-chrome and this codebase does not add a second
    // exception the same way). Sibling of the editable surface, positioned
    // over it in CSS instead.
    var cursorsEl = document.createElement("div");
    cursorsEl.className = "collab-cursors";
    panel.appendChild(cursorsEl);
    var othersEl = null;   // the "also here: ..." line -- created on demand

    function paintOthers(names) {
      if (!names.length) {
        if (othersEl) { othersEl.remove(); othersEl = null; }
        return;
      }
      if (!othersEl) {
        othersEl = document.createElement("div");
        othersEl.className = "collab-others";
        // Slice 17A gave the title row exactly three occupants -- the title
        // input, the "..." menu button and Close -- and nothing else: this
        // used to squeeze in beside them (a v-16A/17A holdover, back when
        // it anchored on Close), which is what left it truncating to
        // "Molly, Lun…" on a phone once the row had no room left to give
        // it. Its own line right after .note-modal-titlebar instead, so the
        // title row stays exactly those three things at every width.
        var titlebar = panel.querySelector(".note-modal-titlebar");
        if (titlebar) titlebar.insertAdjacentElement("afterend", othersEl);
        else panel.appendChild(othersEl);
      }
      othersEl.textContent = "also here: " + names.join(", ");
    }

    // One bar and one label per OTHER device's cursor (the server already
    // excludes our own). Removed the moment a tick's cursor list stops
    // mentioning a device -- a closed tab's marker should not linger for a
    // TTL nobody watching this overlay knows about.
    function paintCursors(cursors) {
      var seen = {};
      cursors.forEach(function (c) {
        seen[c.device_id] = true;
        var bar = cursorsEl.querySelector('[data-collab-bar="' + c.device_id + '"]');
        var label = cursorsEl.querySelector('[data-collab-name="' + c.device_id + '"]');
        if (!bar) {
          bar = document.createElement("div");
          bar.className = "collab-cursor-bar";
          bar.setAttribute("data-collab-bar", c.device_id);
          cursorsEl.appendChild(bar);
        }
        if (!label) {
          label = document.createElement("div");
          label.className = "collab-cursor-name";
          label.setAttribute("data-collab-name", c.device_id);
          cursorsEl.appendChild(label);
        }
        var idx = Math.max(0, Math.min(c.block, bodyEl.children.length - 1));
        var block = bodyEl.children[idx];
        if (!block) { bar.style.display = "none"; label.style.display = "none"; return; }
        var panelBox = panel.getBoundingClientRect();
        var blockBox = block.getBoundingClientRect();

        // Where in the block, not just which block: resolve {block, offset}
        // to the same DOM position placeCaret would land the real caret at,
        // and measure IT -- a collapsed Range at a real character position
        // reports a caret-sized rect from getClientRects(), which is what
        // makes this a cursor showing where someone is typing instead of a
        // bar covering the whole paragraph from its top-left corner. Never
        // touches window.getSelection(); caretRange only ever builds a
        // throwaway document.createRange() to measure.
        var range = caretRange(bodyEl, c.block, c.offset);
        var rects = range ? range.getClientRects() : null;
        var caretBox = rects && rects.length ? rects[0] : null;
        var top, left, height;
        if (caretBox) {
          top = caretBox.top - panelBox.top;
          left = caretBox.left - panelBox.left;
          // A caret-sized rect is usually already line-height tall; a rect
          // with no height (some engines report 0 for a collapsed range
          // right at a block boundary) falls back to the block's own line
          // height rather than drawing an invisible sliver.
          height = caretBox.height || blockBox.height;
        } else {
          // No measurable rect at all -- an empty block is the normal case
          // (nothing for a collapsed range to hug), so fall back to the
          // block-level position this file always used before this fix.
          top = blockBox.top - panelBox.top;
          left = blockBox.left - panelBox.left;
          height = blockBox.height;
        }
        // Round 9: "the editing line with the colours floats above the
        // notes sometimes." .collab-cursors deliberately covers the whole
        // PANEL, not just bodyEl (see its own CSS comment -- a cursor near
        // the top of a long note has to be able to draw its name label
        // above the body's own scrolling clip), and neither it nor the
        // panel clips overflow, on purpose, for that same reason. That is
        // exactly what let an unclamped top/left escape the PANEL entirely
        // whenever the two rects this measures stopped agreeing on where
        // the panel actually is -- a stale block index the instant after a
        // browse-mode/split resize, or a position measured while a scroll
        // is still mid-flight. Clamping the bar itself into the panel's own
        // box (0..panelBox height/width, the same width -2px the caret-bar
        // is CSS-sized to need) is what keeps it "somewhere honest inside
        // this note" instead of loose over the wall or another panel. The
        // name label is left unclamped past this point on purpose: its own
        // translateY(-100%) is what lets it sit above the bar it labels,
        // which is the legitimate escape this whole overlay exists to
        // allow -- only the BAR position (and the label's, since it
        // inherits the same top/left before that transform) is what a bug
        // could fling outside the panel, and clamping the shared number
        // once covers both.
        // Only as honest as panelBox itself: slice 16A found split view's
        // own flex default (app.css's `.note-split-slot`, since fixed with
        // `align-items: flex-start`) was stretching panelBox.height to the
        // SLOT's height, not the note's real content height -- piling every
        // cursor below the fold onto the same clamped spot. Fixed upstream;
        // this file was always reading panelBox honestly.
        top = Math.max(0, Math.min(top, panelBox.height - height));
        left = Math.max(0, Math.min(left, panelBox.width - 2));
        bar.style.display = "";
        bar.style.top = top + "px";
        bar.style.left = left + "px";
        bar.style.height = height + "px";
        // Inline colour on OUR OWN overlay element, never on anything inside
        // bodyEl -- this node is not editable content, the serializer never
        // walks it, and a device's colour has nowhere else sensible to live
        // (it is per-device, not a class this stylesheet could own).
        bar.style.background = c.color;
        label.style.display = "";
        label.style.top = top + "px";
        label.style.left = left + "px";
        label.style.background = c.color;
        label.textContent = c.name;
      });
      Array.prototype.slice.call(cursorsEl.children).forEach(function (el) {
        var id = el.getAttribute("data-collab-bar") || el.getAttribute("data-collab-name");
        if (id && !seen[id]) el.remove();
      });
      paintOthers(cursors.map(function (c) { return c.name; }));
    }

    // A scroll does not hand us anything new to paint -- the server's cursor
    // list has not changed, only where the blocks it points at now sit on
    // screen. paintCursors already recomputes every bar/label's position
    // from the DOM on every call, so replaying it against the same list from
    // the last response (kept on sess rather than re-derived from the
    // overlay's own children) is the whole fix, not a second code path.
    function repositionCursors() {
      if (sess.lastCursors && sess.lastCursors.length) paintCursors(sess.lastCursors);
    }

    // The scroller differs by width: on a phone .note-modal-scroll is the
    // real scrolling box, on a desktop neither of these scrolls at all --
    // since slice 12A the whole panel moves inside .note-modal-backdrop as
    // one block (.note-modal-body is overflow:visible at both widths now, so
    // the head scrolls away with the content instead of sitting over it).
    // Both listeners stay because each is the live one at some width, and a
    // listener on a box that never scrolls costs nothing. The backdrop needs
    // none: it moves the panel bodily, so a cursor measured against the
    // panel keeps its offsets.
    if (scrollHost) scrollHost.addEventListener("scroll", repositionCursors, { passive: true });
    bodyEl.addEventListener("scroll", repositionCursors, { passive: true });

    // Once collab has joined (see `panel.dataset.collab`, set at the tail of
    // both doPush() and pull()'s success handlers below), notes.js's own
    // flush() stands down and hands every write to the push/pull channels
    // here instead -- so its own "saved" stamp on panel.dataset.saveState
    // (wirePanel's `schedule`/`flush` in notes.js) never fires for a
    // collab-joined note, and a real-browser check awaiting it would hang
    // until its own timeout rather than racing a guessed sleep. This is
    // collab's half of that same contract.
    //
    // Called after every place sess.lastCanonical can change rather than
    // wired into one specific branch of doPush/pull: a push's own response
    // and an overlapping pull's can both describe the SAME server-side
    // write (see pull()'s own long comment on why both channels run at
    // once), and whichever one loses that race takes doPush's
    // `data.version < sess.version` early return -- skipping every branch
    // below it, including one that only marked saveState from inside
    // doPush's own "accepted verbatim" case. Comparing the LIVE body against
    // whatever sess.lastCanonical the WINNING channel actually landed is the
    // truth these two channels agree the server is holding, no matter which
    // of them last touched it. Body only -- a title- or tag-only edit does
    // not move sess.lastCanonical (buildPayload tracks those separately), so
    // this is deliberately a narrower promise than notes.js's own "saved"
    // for the plain, non-collab path.
    function syncSaveState() {
      if (!panel.isConnected) return;
      var current = window.lifedashSerialize.serialize(bodyEl);
      panel.dataset.saveState = current === sess.lastCanonical ? "saved" : "pending";
    }

    // ------------------------------------------------------- applying r.body

    // Turn markdown back into the editor's own DOM shape via the one gate
    // everything else in this app uses for that (see the module comment in
    // notes.js on POST /ui/notes/render being the only door into the editable
    // surface), then splice it in without touching a block the remote write
    // never touched -- see the long comment inline below for the two cases.
    function applyRemoteBody(newBody, sentSnapshot, newVersion) {
      var current = window.lifedashSerialize.serialize(bodyEl);
      if (current !== sentSnapshot) {
        // Typed DURING the round trip -- what is in the DOM right now is
        // newer than either what we sent or what we last called canonical.
        // Applying newBody here would throw those keystrokes away to show
        // someone else's older-than-now write. Do nothing -- and, critically,
        // do NOT advance sess.version either (the caller leaves that to us
        // for exactly this reason). If it advanced anyway, the NEXT push
        // would claim a base_version whose canonical body already contains
        // newBody's edit while the DOM being pushed does not -- to the
        // server that reads as THIS device having just deleted newBody's
        // change, and merge3's "mine wins a contested region" would make
        // that deletion stick. Leaving sess.version at its old value keeps
        // the claim honest: the next sync still says "my body matches base
        // version sess.version", which is still true, so the server's merge
        // stays a genuine three-way merge instead of a false conflict.
        // lastCanonical is left alone for the same reason, so the NEXT sync
        // sees the DOM as dirty against it and pushes what is here now --
        // the server folds newBody into THAT push the same way it folds any
        // external write in (see _fold_external_write's docstring), so
        // nothing said in newBody is lost, it just takes one more lap to
        // land, honestly based.
        return;
      }
      if (newBody === sentSnapshot) {
        // Nothing actually CHANGED -- this is the join's own pull, whose
        // base_version (0) never matches the server's, so collab.py's
        // body-return rule hands back the full canonical body on version
        // alone, even when nobody has touched the note since it was opened
        // (see the "join" comment at the bottom of this file). Patching here
        // would be a no-op on the CONTENT but not on the DOM: render() only
        // ever sees markdown, and serialize() deliberately makes an empty
        // list item invisible to it (notes_serialize.js's "empty list rows
        // do not accrete") -- so a subbullet made by Enter-then-Tab and not
        // yet typed into round-trips as "nothing changed" here while still
        // being live, focused DOM. Running the patch anyway replaced the
        // whole block, evicted that still-empty <li>, and dropped the caret
        // back into the parent item by raw character offset -- the next
        // keystroke landed in the PARENT's text and the subbullet was simply
        // gone, with no further edit of anyone's to blame it on. Adopting
        // the version without touching bodyEl is what a join is actually
        // supposed to look like when it turns out there was nothing to join.
        sess.version = Math.max(sess.version, newVersion);
        sess.lastCanonical = newBody;
        syncSaveState();
        return;
      }
      if (sess.pendingRenderBody === newBody) {
        // Deferring sess.version until this resolves (above) means the pull
        // channel's own instant re-arm can, and normally does, ask again
        // before this fetch is back -- same base_version, so the same
        // newBody comes back again. Rather than starting a SECOND identical
        // render for content already on its way, let the one already in
        // flight speak for both; it applies the same newVersion either
        // pull learned about.
        return;
      }
      sess.pendingRenderBody = newBody;
      // Cleared only by whoever ends this attempt for good (applied, guard
      // failed, render failed) -- NOT after a deferral, so the pull channel's
      // instant re-ask for the same body does not start a second render
      // while a retry is already scheduled. Only our own claim is cleared.
      function finish() {
        if (sess.pendingRenderBody === newBody) sess.pendingRenderBody = null;
      }

      // `expected` is what the DOM must still serialize to for the patch to
      // be safe: sentSnapshot at first, and whatever a partial patch left
      // behind after one (see patchBody's false return).
      function commit(html, expected, attempt) {
        sess.deferTimer = null;
        if (sess.left || !panel.isConnected) { finish(); return; }
        // The DOM may have moved on again while render() was in flight (or
        // while a deferred patch waited). Same check, same reason, one more
        // time -- this is not paranoia, it is the same race at a further
        // checkpoint, and it is the full dirty guard a retry re-runs.
        if (window.lifedashSerialize.serialize(bodyEl) !== expected) { finish(); return; }
        var applied = patchBody(html, attempt >= MAX_PATCH_DEFERS);
        // The editor's undo history cannot see patchBody's DOM rewrites; this
        // is how it learns the document moved under it (notes.js rebases its
        // snapshots onto the new blocks). Fired for a partial patch too.
        bodyEl.dispatchEvent(new CustomEvent("lifedash:remote-patched", { bubbles: true }));
        if (!applied) {
          // The caret block still has to change but the writer is typing in
          // it: everything else is in, this block waits. Re-arm against what
          // the DOM serializes to NOW (the partial patch moved it).
          var now = window.lifedashSerialize.serialize(bodyEl);
          sess.deferTimer = setTimeout(function () { commit(html, now, attempt + 1); }, TYPING_QUIET_MS);
          return;
        }
        // lastCanonical is what the DOM serializes to after the patch, not
        // the server's string: the two are the same document but not always
        // the same bytes (merge3's line normalisation, escapeLead, blank-line
        // trimming), and a DOM that merely LOOKS different from the string
        // would read as dirty and push a no-op write back at the server on
        // the next tick. The server's own string stays the thing version
        // tracks; the DOM is what dirtiness is measured against.
        sess.lastCanonical = window.lifedashSerialize.serialize(bodyEl);
        syncSaveState();
        // The cursors this pull (or push) carried were painted against the
        // OLD DOM -- paintCursors runs from the response handler, while
        // this render round trip was still in flight. Re-resolve against
        // the DOM that now actually holds that text.
        repositionCursors();
        // sess.version only ever moves in lockstep with bodyEl actually
        // reflecting that version's content -- see the long comment above
        // on why advancing it any earlier is the bug, not an optimisation.
        // Math.max so it never moves BACKWARD.
        sess.version = Math.max(sess.version, newVersion);
        // Cards render with hx-get on them (see /ui/notes/render's own
        // docstring); a patched-in one needs the same wiring the wall's own
        // swap gives its tiles. notes.js's applyPendingWall does the
        // identical call for the same reason.
        if (window.htmx) window.htmx.process(bodyEl);
        finish();
      }

      fetch("/ui/notes/render", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ markdown: newBody }),
      })
        .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
        .then(function (html) { commit(html, sentSnapshot, 0); })
        .catch(function () { /* next sync asks again; nothing to apply yet */ finish(); });
    }

    // Splice newHtml's top-level blocks into bodyEl, touching as little of
    // the live DOM as possible so a caret sitting in an untouched block never
    // even notices. Blocks are compared by their serialized markdown (see
    // blockMarkdown), never outerHTML. Returns true when everything is in,
    // false when the one block holding the caret was left alone because the
    // writer typed in the last TYPING_QUIET_MS (`force` overrides that).
    function patchBody(newHtml, force) {
      var scratch = document.createElement("div");
      scratch.innerHTML = newHtml;
      // .children, not childNodes: whitespace text nodes between blocks are
      // not blocks.
      var oldAll = Array.prototype.slice.call(bodyEl.children);
      var newAll = Array.prototype.slice.call(scratch.children);
      var oldMd = oldAll.map(blockMarkdown);
      var newMd = newAll.map(blockMarkdown);

      // Trailing blocks that serialize to nothing are the browser's own
      // (the empty <p> parked after the last thing typed; the serializer
      // pops trailing blanks, so the server's render never has them). They
      // are not part of the comparison and are never removed by it.
      var oldN = oldAll.length, newN = newAll.length;
      while (oldN > 0 && oldMd[oldN - 1] === "") oldN--;
      while (newN > 0 && newMd[newN - 1] === "") newN--;

      // Only worth saving if the caret is actually IN this editor right now
      // -- otherwise there is nothing a patch could disturb.
      var caret = (document.activeElement === bodyEl) ? currentCaret(bodyEl) : null;
      var guardCaret = !!caret && !force && (Date.now() - sess.lastInputAt) < TYPING_QUIET_MS;

      if (oldN === newN) {
        // Same shape: swap only the blocks whose markdown actually differs,
        // each one in place. A block that says the same thing is never
        // touched, which is what lets a caret sitting in block 4 survive an
        // edit that only happened in block 1.
        var complete = true;
        for (var i = 0; i < oldN; i++) {
          if (oldMd[i] === newMd[i]) continue;
          if (guardCaret && caret.block === i) { complete = false; continue; }
          bodyEl.replaceChild(newAll[i], oldAll[i]);
          if (caret && caret.block === i) placeCaret(bodyEl, i, caret.offset);
        }
        return complete;
      }

      // Different block counts: a paragraph was added or removed somewhere.
      // Find the longest run of blocks that are IDENTICAL at the front and
      // at the back -- by markdown, the same test used above -- and touch
      // only what is left in between. This is the classic "someone added a
      // line at the top" case: without a prefix/suffix match, replacing
      // "block 3" by raw index would really be replacing block 2's content
      // under a caret that never moved.
      var prefix = 0;
      while (prefix < oldN && prefix < newN && oldMd[prefix] === newMd[prefix]) prefix++;
      var oldEnd = oldN, newEnd = newN;
      while (oldEnd > prefix && newEnd > prefix && oldMd[oldEnd - 1] === newMd[newEnd - 1]) {
        oldEnd--; newEnd--;
      }

      var caretInRun = !!caret && caret.block >= prefix && caret.block < oldEnd;
      if (caretInRun && guardCaret) return false;   // the whole run is the caret's; wait

      var caretMd = caretInRun ? oldMd[caret.block] : null;
      var anchor = oldAll[oldEnd] || null;   // null: the replaced run was the tail, append instead
      for (var k = prefix; k < oldEnd; k++) bodyEl.removeChild(oldAll[k]);
      for (var j = prefix; j < newEnd; j++) bodyEl.insertBefore(newAll[j], anchor);

      if (caretInRun) {
        // Inside the replaced run: the exact node the caret pointed at is
        // gone, so it is put back by CONTENT first -- the new block whose
        // markdown is the caret block's own, nearest the old relative
        // position -- and only then by NUMBER (same offset from the front of
        // the run, clamped into however many blocks the run became).
        var rel = caret.block - prefix;
        var target = -1, best = Infinity;
        for (var m = prefix; m < newEnd; m++) {
          if (newMd[m] !== caretMd) continue;
          var dist = Math.abs((m - prefix) - rel);
          if (dist < best) { best = dist; target = m; }
        }
        if (target === -1) {
          var runLen = Math.max(1, newEnd - prefix);
          target = prefix + Math.min(rel, runLen - 1);
        }
        placeCaret(bodyEl, target, caret.offset);
      }
      // Outside the replaced run: that block's own DOM node was never
      // touched, so whatever the selection was pointing at is still exactly
      // where it was. Nothing to do.
      return true;
    }

    // -------------------------------------------------------------- push

    function buildPayload(closing) {
      var current = window.lifedashSerialize.serialize(bodyEl);
      var dirty = sess.joined && current !== sess.lastCanonical;
      var wantPush = dirty && !sess.holdBody;
      var titleVal = titleEl ? titleEl.value : "";
      var tagsVal = tagsHidden ? tagsHidden.value : "";
      var titleChanged = titleVal !== sess.lastTitle;
      var tagsChanged = tagsVal !== sess.lastTags;
      return {
        wire: {
          device_id: DEVICE_ID,
          name: deviceName(),
          base_version: sess.version,
          body: wantPush ? current : null,
          title: titleChanged ? titleVal : null,
          tags: tagsChanged ? splitTags(tagsVal) : null,
          caret: currentCaret(bodyEl),
          closing: !!closing,
          // Never true here -- a pusher's own response IS the news, so it
          // has nothing to wait for. See collab.py's handle_sync docstring
          // on why a body-bearing (or closing) sync never enters the wait
          // branch at all.
          wait: false,
        },
        current: current, wantPush: wantPush, titleVal: titleVal, tagsVal: tagsVal,
        titleChanged: titleChanged, tagsChanged: tagsChanged,
      };
    }

    // Fired by a keystroke (via lifedash:collab-dirty, DEBOUNCE_MS) or a
    // caret move (via selectionchange, CARET_DEBOUNCE_MS) -- either way this
    // sends whatever is currently dirty (or nothing, if only the caret
    // moved) plus the fresh caret, and applies the answer.
    function doPush() {
      if (sess.left) return;
      if (sess.pushInFlight) { sess.pushQueued = true; return; }
      var built = buildPayload(false);
      // What we are claiming is canonical AS OF this request -- see
      // applyRemoteBody's own comment on why this has to be captured now
      // rather than read fresh once the response lands.
      var sentSnapshot = built.wantPush ? built.current : sess.lastCanonical;
      sess.pushInFlight = true;

      fetch(SYNC_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(built.wire),
      })
        .then(function (r) {
          if (r.status === 404) { leaveSession(false); return null; }
          if (!r.ok) return Promise.reject(new Error(r.status));
          return r.json();
        })
        .then(function (data) {
          if (!data) return;   // 404 already handled above
          // Same ordering guard the pull channel needs for real (see pull()
          // below, whose comment explains it at length) -- a push does not
          // sit in flight nearly long enough for this to matter in
          // practice, but it is the same one version comparison either way,
          // so there is no reason to trust a push's answer any less
          // carefully than a pull's.
          if (data.version < sess.version) return;

          sess.joined = true;
          if (built.titleChanged) sess.lastTitle = built.titleVal;
          if (built.tagsChanged) sess.lastTags = built.tagsVal;

          sess.lastCursors = data.cursors || [];
          paintCursors(sess.lastCursors);

          if (data.lost_base) {
            // The base this push claimed to be built on has fallen out of
            // the server's ring buffer (or never existed -- a fresh join
            // racing its own first push). Nothing was applied on either
            // side. Show the SAME conflict bar the old stale-save flow uses
            // -- notes.js's showConflict() -- and stop offering a body until
            // it is resolved.
            //
            // "Resolved" here only ever means "Keep mine": that button calls
            // flush(), which (once collab has joined) dispatches the very
            // event this file listens for below to trigger a push. So the
            // FIRST collab-dirty after a lost_base is, structurally, always
            // the "Keep mine" click -- ordinary typing cannot produce one
            // while the bar is up, because notes.js's own schedule() refuses
            // to run while its `conflicted` flag is set, and showConflict()
            // is what sets it. Clearing holdBody there (see onDirty below)
            // is therefore exactly "the next push wins by being the incoming
            // write" -- advancing sess.version to data.version RIGHT HERE,
            // without waiting for that retry push, is what makes it one: the
            // retry's base_version then equals the CURRENT server version,
            // so the server's own base==theirs invariant (see
            // _fold_external_write's docstring) makes that merge reduce to
            // "only mine changed" -- mine simply overwrites the contested
            // region whole, same as any other incoming write would. This is
            // the one place in this file version is deliberately advanced
            // WITHOUT the matching content -- because the human just said,
            // explicitly, to discard whatever that content was.
            sess.version = data.version;
            sess.holdBody = true;
            panel.dispatchEvent(new CustomEvent("lifedash:collab-conflict", { bubbles: true }));
          } else if (data.body != null) {
            // sess.version is NOT bumped here -- applyRemoteBody owns it,
            // and only once bodyEl actually reflects data.body. See its own
            // long comment on why bumping it any earlier corrupts the next
            // merge instead of merely delaying it.
            applyRemoteBody(data.body, sentSnapshot, data.version);
          } else if (built.wantPush) {
            // Accepted verbatim: what we sent IS canonical now, so the DOM
            // already matches data.version exactly -- safe to adopt at once.
            sess.version = data.version;
            sess.lastCanonical = built.current;
          } else {
            // A caret-only push (nothing dirty to send) with nothing new
            // back either -- the DOM never needed to move, so there is
            // nothing applyRemoteBody would have to guard.
            sess.version = data.version;
          }
          // One call covers every branch above, lost_base included: a
          // conflict never touches sess.lastCanonical, so the live body
          // (still whatever caused the conflict) correctly reads back as
          // "pending" here rather than needing its own explicit case.
          syncSaveState();

          if (!data.lost_base && statusEl) {
            if (data.rebased) statusEl.textContent = "Merged";
            else if (built.wantPush && data.body == null) statusEl.textContent = "Saved";
          }

          if (!panel.dataset.collab) panel.dataset.collab = "1";
        })
        .catch(function () {
          if (statusEl) statusEl.textContent = "Couldn't sync";
        })
        .then(function () {
          sess.pushInFlight = false;
          // Something else went dirty while this push was in flight -- send
          // it now rather than waiting for the NEXT keystroke or caret move
          // to notice; see sess.pushQueued's own comment on why this is a
          // flag and not a queue.
          if (!sess.left && sess.pushQueued) { sess.pushQueued = false; doPush(); }
        });
    }

    function onDirty() {
      if (sess.holdBody) sess.holdBody = false;   // see the long comment above in doPush()
      if (sess.dirtyDebounce) clearTimeout(sess.dirtyDebounce);
      sess.dirtyDebounce = setTimeout(function () {
        sess.dirtyDebounce = null;
        doPush();
      }, DEBOUNCE_MS);
    }
    document.addEventListener("lifedash:collab-dirty", onDirty);

    // A caret move with no text typed still deserves its own push -- it is
    // what makes a remote cursor GLIDE across the page instead of only
    // jumping to its new spot once the next keystroke happens to carry it
    // along. Scoped to selections inside THIS panel's editable body: the
    // listener has to sit on `document` (selectionchange does not bubble
    // and has no useful target to scope it by any other way), and without
    // the containment check every OTHER open note's caret channel would
    // fire on a click anywhere else on the page, note or not.
    function onSelectionChange() {
      var sel = window.getSelection();
      if (!sel || !sel.rangeCount) return;
      if (!bodyEl.contains(sel.getRangeAt(0).startContainer)) return;
      if (sess.caretDebounce) clearTimeout(sess.caretDebounce);
      sess.caretDebounce = setTimeout(function () {
        sess.caretDebounce = null;
        doPush();
      }, CARET_DEBOUNCE_MS);
    }
    document.addEventListener("selectionchange", onSelectionChange);

    // -------------------------------------------------------------- pull

    function armPull(delayMs) {
      if (sess.left) return;
      if (sess.pullTimer) { clearTimeout(sess.pullTimer); sess.pullTimer = null; }
      if (document.hidden) return;   // re-armed by onVisibilityChange below instead
      sess.pullTimer = setTimeout(function () {
        sess.pullTimer = null;
        pull();
      }, delayMs || 0);
    }

    function pull() {
      if (sess.left || sess.pullInFlight || document.hidden) return;
      // A panel this file was never told left (the "Load theirs" reopen
      // path replaces the whole modal without going through
      // closeModal/leave() -- see notes.js's reopen()) is caught here
      // instead: a pull that finds its panel disconnected tears the session
      // down rather than syncing a note nobody can see any more.
      if (!panel.isConnected) { leaveSession(false); return; }

      var degraded = Date.now() < sess.degradeUntil;
      var wire = {
        device_id: DEVICE_ID, name: deviceName(), base_version: sess.version,
        body: null, title: null, tags: null, caret: currentCaret(bodyEl),
        closing: false,
        // The long-poll flag. See collab.py's handle_sync: a sync that
        // pushed nothing and has nothing new to report right now PARKS here
        // (up to WAIT_TIMEOUT_S, currently 20s) instead of answering right
        // away, and this request re-arms itself the instant it returns --
        // this one flag is the entire difference between the old ~1.2s poll
        // and this file noticing a change as soon as the server does.
        // False while degraded: see FAST_MS/DEGRADE_* above.
        wait: !degraded,
      };
      var sentSnapshot = sess.lastCanonical;   // a pull never pushes a body -- see applyRemoteBody's own comment
      var priorVersion = sess.version;
      var startedAt = Date.now();
      var nextDelay = null;   // null: do not re-arm -- the session is ending
      sess.pullInFlight = true;

      fetch(SYNC_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wire),
      })
        .then(function (r) {
          if (r.status === 404) { leaveSession(false); return null; }
          if (!r.ok) return Promise.reject(new Error(r.status));
          return r.json();
        })
        .then(function (data) {
          if (!data) return;   // 404 already handled above; nextDelay stays null

          // The ordering race this design buys by running pull and push as
          // two independent, overlapping fetches: this request has been
          // sitting at the server for anywhere up to WAIT_TIMEOUT_S. In that
          // window THIS SAME DEVICE's own push channel can fire, land, and
          // move sess.version forward -- and there is nothing stopping a
          // stale answer to the OLDER question this pull asked from
          // arriving after that. Applying it now would visibly UNDO
          // whatever the push already put on screen with older words.
          //
          // Version is the only honest judge of which side is newer -- not
          // arrival order, and not a timestamp (clock skew between two
          // fetches on the SAME machine is not a real concern, but "which
          // one finished processing first on the server" is exactly what
          // the version counter already means and a wall-clock reading of
          // two requests does not reliably preserve). So: if what came back
          // describes an OLDER version than what this device already
          // knows, the answer -- body AND cursor list both -- is discarded
          // whole rather than applied. Nothing is lost: the fresher state
          // already came from the push, and the very next pull re-arms
          // with sess.version already current, so the server either has
          // more news by then or this device goes straight back to
          // waiting -- it never re-asks the same stale question twice.
          if (data.version < sess.version) {
            nextDelay = 0;
            return;
          }

          var elapsed = Date.now() - startedAt;
          // "Boring": answered fast AND had nothing new relative to what
          // THIS pull itself asked about. A single boring pull is normal --
          // that is what "nothing changed in 20s" looks like at the far end
          // of a real wait. Several in a row that are ALSO fast is not: see
          // FAST_MS/FAST_STREAK's own comment above on what that means.
          var boring = !degraded && data.version === priorVersion && !data.lost_base;

          sess.joined = true;
          sess.lastCursors = data.cursors || [];
          paintCursors(sess.lastCursors);

          if (data.lost_base) {
            // Never actually reachable from THIS channel in practice -- a
            // pull always sends body: null, and collab.py only ever sets
            // lost_base while merging a pushed body -- but handled the same
            // way doPush() handles it (see its own long comment) rather
            // than assumed impossible, in case that ever stops being true.
            sess.version = data.version;
            sess.holdBody = true;
            panel.dispatchEvent(new CustomEvent("lifedash:collab-conflict", { bubbles: true }));
          } else if (data.body != null) {
            // sess.version is NOT bumped here -- applyRemoteBody owns it,
            // and only once bodyEl actually reflects data.body. See its own
            // long comment, and doPush()'s identical structure, for why.
            applyRemoteBody(data.body, sentSnapshot, data.version);
          } else {
            // Nothing to apply: the DOM needs no change, so the version this
            // response describes is already, honestly, what bodyEl holds.
            sess.version = data.version;
          }
          // See doPush's identical call -- a pull can be the channel that
          // actually lands sess.lastCanonical if it wins the race described
          // in syncSaveState's own comment.
          syncSaveState();

          if (!panel.dataset.collab) panel.dataset.collab = "1";

          if (elapsed < FAST_MS && boring) {
            sess.fastStreak++;
            if (sess.fastStreak >= FAST_STREAK) {
              // Stop trusting the long-poll for a while and fall back to
              // the old fixed cadence -- see this function's own `wait`
              // comment on what changes while degraded.
              sess.degradeUntil = Date.now() + DEGRADE_MS;
              sess.fastStreak = 0;
            }
          } else {
            sess.fastStreak = 0;
          }

          nextDelay = degraded ? DEGRADE_INTERVAL_MS : 0;
        })
        .catch(function () {
          nextDelay = PULL_RETRY_MS;
        })
        .then(function () {
          sess.pullInFlight = false;
          if (!sess.left && nextDelay !== null) armPull(nextDelay);
        });
    }

    function onVisibilityChange() {
      // Same rule as the old interval poller had, restated for a long-poll:
      // a backgrounded tab sends nothing -- a phone in a pocket should not
      // spend battery (or hold open a 20s request) keeping a cursor alive
      // nobody can see. Coming back to the foreground re-arms at once.
      if (!document.hidden) armPull(0);
    }
    document.addEventListener("visibilitychange", onVisibilityChange);

    // ---------------------------------------------------------- lifecycle

    function leaveSession(sendFinal) {
      if (sess.left) return;
      sess.left = true;
      if (sess.watchdog) clearInterval(sess.watchdog);
      if (sess.pullTimer) clearTimeout(sess.pullTimer);
      if (sess.dirtyDebounce) clearTimeout(sess.dirtyDebounce);
      if (sess.caretDebounce) clearTimeout(sess.caretDebounce);
      if (sess.deferTimer) clearTimeout(sess.deferTimer);
      bodyEl.removeEventListener("input", onBodyInput);
      document.removeEventListener("lifedash:collab-dirty", onDirty);
      document.removeEventListener("selectionchange", onSelectionChange);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      if (scrollHost) scrollHost.removeEventListener("scroll", repositionCursors);
      bodyEl.removeEventListener("scroll", repositionCursors);
      if (cursorsEl.parentNode) cursorsEl.remove();
      if (othersEl && othersEl.parentNode) othersEl.remove();
      if (sendFinal === false) return;

      // The last word: whatever is dirty right now goes out with closing:
      // true, over keepalive so the browser finishes sending it even though
      // the page that started the request may be gone by the time it lands
      // -- the whole point of a tab close being survivable at all.
      var built = buildPayload(true);
      try {
        fetch(SYNC_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(built.wire),
          keepalive: true,
        })
          .catch(function () {})
          .then(function () {
            // This device's cursor is already gone server-side -- the sync
            // just above carried closing: true, and handle_sync pops it
            // before answering. What is NOT yet current is notes_sync.js's
            // own idea of who is editing what: it last asked up to POLL_MS
            // ago and has no reason to ask again on its own until its next
            // tick. Asked for right now, before the wall refetch below, so
            // that refetch's own htmx:afterSettle repaints the "editing"
            // badges (see notes_sync.js's own comment on that listener) from
            // presence that already reflects this device having left --
            // otherwise that repaint would use the stale map for the seconds
            // between now and the next tick, redrawing the very badge this
            // close was supposed to clear. Other tabs still learn it from
            // their own next tick; this only fixes the closing tab's own
            // wall, which notes_sync.js's own pulseNow docstring covers.
            var pulse = (window.lifedashNotes && window.lifedashNotes.pulseNow)
              ? window.lifedashNotes.pulseNow()
              : null;
            // The wall behind the note is exactly what was being kept still
            // while it was open (see notes_sync.js's own busy() check) --
            // free the moment this device's last word has actually landed.
            // notes.js's own plain-/edit path gets the new wall FOR FREE in
            // that save's own response body (see applyPendingWall); collab's
            // sync answers with presence, not markup, so there is no body to
            // reuse and this asks for the wall fresh instead, through the
            // one shared implementation notes.js exposes for exactly this
            // (see the comment on window.lifedashNotes.refreshWall). Waiting
            // for the sync to settle first, rather than firing this
            // alongside it, is what keeps a tag typed a heartbeat before
            // Close from being asked for before the write that added it.
            // Chained after the pulse above (not fired alongside it) so the
            // badge repaint on this refetch already has the fresh presence.
            Promise.resolve(pulse).then(function () {
              if (window.lifedashNotes && window.lifedashNotes.refreshWall) {
                window.lifedashNotes.refreshWall();
              }
            });
          });
      } catch (e) { /* nothing left to recover into on the way out */ }
    }

    // On the PANEL, not `modal` -- phase 86's split view can put two panels
    // under one shared backdrop, and notes.js now dispatches this event on
    // the panel that actually closed (see closeModal/closeSplitPanel there)
    // so that closing one split half never reads as "the whole backdrop is
    // gone" to the panel still open beside it.
    panel.addEventListener("lifedash:modal-gone", function () { leaveSession(true); });

    // The watchdog: see WATCHDOG_MS's own comment on why this exists at all
    // -- everything it checks for is redundant with pull()'s own re-arming
    // in the ordinary case.
    sess.watchdog = setInterval(function () {
      if (sess.left) return;
      if (!panel.isConnected) { leaveSession(false); return; }
      if (document.hidden) return;   // nothing to watchdog while backgrounded -- see onVisibilityChange
      if (!sess.pullInFlight && !sess.pullTimer) armPull(0);
    }, WATCHDOG_MS);

    // The join. Fired immediately as a pull rather than waiting out any
    // timer -- an open note should not sit for even a moment before anyone
    // else's cursor shows up in it. A fresh join's base_version (0) never
    // matches the server's, so this returns with the full canonical body at
    // once regardless of `wait: true` -- see collab.py's handle_sync on
    // exactly which syncs are even eligible to park.
    pull();
  }

  document.addEventListener("DOMContentLoaded", wireAll);
  document.body.addEventListener("htmx:afterSettle", wireAll);
  wireAll();
})();
