// The Kanban board's own drag: two SortableJS instances per board --
// one per column's card list (group: "board", so a card can cross columns)
// and one over the column strip itself (reordering the columns), plus a
// keyboard fallback (Alt+Left/Right on a focused card) for anyone who can't
// or would rather not drag.
//
// #projects-body is replaced wholesale on every write (see
// partials/projects_body.html) -- htmx destroys and rebuilds the DOM
// underneath a live Sortable instance every time that happens, so this
// re-initialises on every htmx:afterSettle rather than once at load, the
// same "re-init after every swap" rule notes.js's own wireAll follows for
// the note editor.
(function () {
  "use strict";

  if (!window.Sortable) return;

  var cardInstances = [];
  var colInstances = [];

  function destroyAll() {
    cardInstances.forEach(function (s) { s.destroy(); });
    cardInstances = [];
    colInstances.forEach(function (s) { s.destroy(); });
    colInstances = [];
  }

  function projectAndView(strip) {
    return {
      project: strip ? strip.dataset.projectId : "",
      view: strip ? strip.dataset.view : "board",
    };
  }

  // A keyboard move swaps the whole board, which destroys the card the user
  // was focused on; remember which item to hand focus back to afterwards.
  // The board can be swapped more than once for one move (the move response
  // plus a pulse/refresh settle), so the id stays armed for a short window and
  // every settle re-checks; focus is only taken when nothing else holds it.
  var refocusItemId = "";
  var refocusUntil = 0;

  function armRefocus(id) {
    refocusItemId = id;
    refocusUntil = Date.now() + 3000;
  }

  function restoreFocus() {
    if (!refocusItemId) return;
    if (Date.now() > refocusUntil) { refocusItemId = ""; return; }
    var card = document.querySelector('.board-card[data-item-id="' + refocusItemId + '"]');
    if (!card) return; // swap not landed yet; try again on the next settle
    var ae = document.activeElement;
    if (ae && ae !== document.body && ae !== card &&
        ae.closest && !ae.closest(".board-card")) {
      refocusItemId = ""; // user moved focus elsewhere; leave it alone
      return;
    }
    if (ae !== card) card.focus();
  }

  function moveItem(itemId, bucketId, beforeId, strip) {
    var pv = projectAndView(strip);
    window.htmx.ajax("POST", "/ui/projects/items/" + itemId + "/move", {
      target: "#projects-body",
      swap: "outerHTML",
      values: {
        bucket_id: bucketId, before_id: beforeId || "",
        project: pv.project, view: pv.view,
      },
    });
  }

  function reorderBucket(bucketId, beforeId, strip) {
    var pv = projectAndView(strip);
    window.htmx.ajax("POST", "/ui/projects/buckets/reorder", {
      target: "#projects-body",
      swap: "outerHTML",
      values: {
        bucket_id: bucketId, before_id: beforeId || "",
        project: pv.project, view: pv.view,
      },
    });
  }

  // Slice 9A's swimlanes: a group_by of "priority" or "assignee" means each
  // `.board-lane`'s own `data-lane-key` IS the value that field should carry
  // for any card sitting inside it -- a card dragged into a DIFFERENT lane
  // needs that field set (via the strip's own /field route) on top of the
  // ordinary /move a bucket change already gets, or the card would land in
  // the right column but the wrong lane the moment the board next re-renders
  // (position alone doesn't say "and also change my priority"). Tag lanes
  // are read-only for this -- see _board_lanes' own docstring in ui.py for
  // why an item with several tags can't have "the" lane it belongs to.
  function setLaneField(itemId, groupBy, laneKey) {
    var value = laneKey === "__unassigned__" ? "" : laneKey;
    return fetch("/ui/projects/items/" + itemId + "/field", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "field=" + encodeURIComponent(groupBy) + "&value=" + encodeURIComponent(value),
    });
  }

  function wire() {
    destroyAll();
    var strips = document.querySelectorAll(".board-col-strip");
    if (!strips.length) return;
    restoreFocus();

    strips.forEach(function (strip) {
      strip.querySelectorAll(".board-list[data-sortable]").forEach(function (list) {
        cardInstances.push(new window.Sortable(list, {
          group: "board",
          // The inline title editor (below) lives inside a card; mousedown
          // in it must place the caret, not start a drag.
          filter: ".title-edit-input",
          preventOnFilter: false,
          animation: 150,
          delay: 120,
          delayOnTouchOnly: true,
          ghostClass: "board-card-ghost",
          chosenClass: "board-card-chosen",
          // BRIEF_10H: real-WebKit testing (check_board_drag.mjs's own
          // phone-autoscroll pass) found that `scroll-snap-type` on THIS
          // strip -- `mandatory` or `proximity`, doesn't matter which --
          // silently defeats SortableJS's own autoscroll in this engine: a
          // card dragged toward the edge simply never scrolls the strip at
          // all while snapping is active. `.is-dragging-card` (app.css,
          // phone breakpoint only) turns snapping off for exactly the
          // window a card drag is in progress, restored the instant it
          // ends -- the snap behavior a tap-and-scroll gets the rest of the
          // time is completely unaffected.
          onStart: function () {
            strip.classList.add("is-dragging-card");
            // A drag closes the card context menu (a touch long-press can
            // open it while Sortable's own touch delay has already started).
            document.dispatchEvent(new CustomEvent("projects:close-card-menu"));
          },
          onEnd: function (evt) {
            strip.classList.remove("is-dragging-card");
            // Dropped where it started (a touch long-press for the context
            // menu ends this way): nothing moved, so nothing to write.
            if (evt.from === evt.to && evt.oldIndex === evt.newIndex) return;
            var itemId = evt.item.dataset.itemId;
            var bucketId = evt.to.dataset.bucketId;
            var beforeEl = evt.item.nextElementSibling;
            var beforeId = beforeEl ? beforeEl.dataset.itemId : "";
            var boardView = document.querySelector(".board-view");
            var groupBy = boardView ? boardView.dataset.groupBy : "none";
            var fromLane = evt.from.closest(".board-lane");
            var toLane = evt.to.closest(".board-lane");
            var laneChanged = fromLane && toLane && fromLane !== toLane;
            if (laneChanged && !toLane.hasAttribute("data-lane-readonly")
                && (groupBy === "priority" || groupBy === "assignee")) {
              setLaneField(itemId, groupBy, toLane.dataset.laneKey).then(
                function () { moveItem(itemId, bucketId, beforeId, strip); },
                function () { moveItem(itemId, bucketId, beforeId, strip); }
              );
              return;
            }
            moveItem(itemId, bucketId, beforeId, strip);
          },
        }));
      });

      // Column reordering only makes sense once, on the un-grouped strip --
      // a lane's own strip repeats the SAME buckets every other lane already
      // shows, and "reorder" dragged inside one copy would only reshuffle
      // that copy's own DOM order, not the buckets themselves.
      if (!strip.dataset.laneStrip) {
        colInstances.push(new window.Sortable(strip, {
          handle: ".board-col-head",
          filter: ".col-edit-input",
          preventOnFilter: false,
          animation: 150,
          draggable: ".board-col",
          onEnd: function (evt) {
            var bucketId = evt.item.dataset.bucketId;
            var beforeEl = evt.item.nextElementSibling;
            var beforeId = (beforeEl && beforeEl.dataset.bucketId) || "";
            reorderBucket(bucketId, beforeId, strip);
          },
        }));
      }
    });
  }

  // Alt+Left/Right on a focused card moves it into the previous/next column,
  // landing at the bottom of it; Alt+Up/Down moves it one place within its
  // own column. The keyboard-only equivalents of a drag, same server move.
  document.addEventListener("keydown", function (e) {
    if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].indexOf(e.key) < 0) return;
    var card = e.target.closest && e.target.closest(".board-card");
    if (!card || e.target !== card) return; // not while typing in the card's own title editor
    var strip = card.closest(".board-col-strip");
    var col = card.closest(".board-col");
    if (!strip || !col) return;
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      var list = card.parentElement;
      var cards = Array.prototype.filter.call(list.children, function (c) {
        return c.classList.contains("board-card");
      });
      var i = cards.indexOf(card);
      var beforeId;
      if (e.key === "ArrowUp") {
        if (i <= 0) return;
        beforeId = cards[i - 1].dataset.itemId;
      } else {
        if (i < 0 || i >= cards.length - 1) return;
        beforeId = cards[i + 2] ? cards[i + 2].dataset.itemId : "";
      }
      e.preventDefault();
      armRefocus(card.dataset.itemId);
      moveItem(card.dataset.itemId, list.dataset.bucketId, beforeId, strip);
      return;
    }
    var target = e.key === "ArrowLeft" ? col.previousElementSibling : col.nextElementSibling;
    if (!target || !target.classList.contains("board-col")) return;
    e.preventDefault();
    var tlist = target.querySelector(".board-list");
    var bucketId = target.dataset.bucketId;
    if (!tlist || !bucketId) return;
    armRefocus(card.dataset.itemId);
    moveItem(card.dataset.itemId, bucketId, "", strip);
  });

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// --------------------------------------------------------- column indicator
//
// BRIEF_10H's phone-only "which column am I on" strip
// (partials/projects_filter_bar.html's own `.board-col-indicator`, one pill per
// bucket): an IntersectionObserver watches whichever `.board-col-strip`
// comes first in the DOM (the plain strip when the board isn't grouped into
// swimlanes, otherwise the first lane's -- see that template's own comment)
// and keeps exactly one pill's `aria-pressed` in sync with whichever column
// is actually in view, so the indicator answers "where am I" even for
// someone who scrolled the strip by hand instead of tapping a pill. Torn
// down and rebuilt on every `htmx:afterSettle`, same "the DOM is disposable"
// rule the board's own Sortable instances above follow -- an observer whose
// target elements were just replaced would otherwise sit there watching
// nodes no longer attached to anything.
(function () {
  "use strict";

  if (!window.IntersectionObserver) return;

  var observer = null;

  function destroy() {
    if (observer) { observer.disconnect(); observer = null; }
  }

  function setActive(bucketId) {
    document.querySelectorAll(".board-col-indicator-pill").forEach(function (pill) {
      pill.setAttribute("aria-pressed", String(pill.dataset.indicatorBucket === bucketId));
    });
  }

  function wire() {
    destroy();
    var indicator = document.querySelector(".board-col-indicator");
    var strip = document.querySelector(".board-col-strip");
    if (!indicator || !strip) return;

    var columns = strip.querySelectorAll(":scope > .board-col");
    if (!columns.length) return;

    // threshold 0.5 -- a column has to be at least half in view before it
    // "counts" as the one you're on, which is what keeps two adjacent
    // columns from both claiming the active pill mid-scroll.
    observer = new window.IntersectionObserver(function (entries) {
      var mostVisible = null;
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        if (!mostVisible || entry.intersectionRatio > mostVisible.intersectionRatio) {
          mostVisible = entry;
        }
      });
      if (mostVisible) setActive(mostVisible.target.dataset.bucketId);
    }, { root: strip, threshold: [0.5, 0.75, 1] });

    columns.forEach(function (col) { observer.observe(col); });
  }

  // Tap-to-jump: not scoped to `wire()`'s own re-init because a plain
  // document-level delegated listener survives the board's own re-renders
  // without needing to be torn down and re-added on every htmx:afterSettle.
  document.addEventListener("click", function (e) {
    var pill = e.target.closest && e.target.closest(".board-col-indicator-pill");
    if (!pill) return;
    var strip = document.querySelector(".board-col-strip");
    if (!strip) return;
    var col = strip.querySelector('.board-col[data-bucket-id="' + pill.dataset.indicatorBucket + '"]');
    if (!col) return;
    col.scrollIntoView({ inline: "start", behavior: "smooth", block: "nearest" });
    setActive(pill.dataset.indicatorBucket);
  });

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// ---------------------------------------------------------------- gantt
//
// The chart itself is drawn over #gantt-chart from JSON (see
// /ui/projects/{id}/gantt.json's own docstring in ui.py for why fetched
// rather than embedded) -- everything server-rendered around it (toolbar,
// dependency form, Unscheduled tray) is already in the DOM by the time this
// runs. #gantt-chart is destroyed and recreated wholesale on every
// #projects-body swap, same as the board's own Sortable instances above, so
// this re-inits on every htmx:afterSettle rather than tracking a live
// reference across swaps.
(function () {
  "use strict";

  if (!window.Gantt) return;

  function toast(message) {
    if (window.lifedash && window.lifedash.toast) window.lifedash.toast(message);
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function refreshBoard(projectId, view) {
    window.htmx.ajax("GET", "/ui/projects/" + projectId + "/body?view=" + (view || "gantt"), {
      target: "#projects-body", swap: "outerHTML",
    });
  }

  // projects.js's own `on_date_change` write -- a plain fetch, not
  // htmx.ajax: Frappe has already redrawn the bar the drag just moved by
  // the time this fires, so a full #projects-body swap would be visible
  // whiplash for the one bar that already looks right. A failure (422, a
  // start-after-due 400, a network error) reverts by re-fetching the whole
  // board instead of hand-computing the bar back to its old position.
  function postDates(view, projectId, itemId, startIso, endIso) {
    var body = new URLSearchParams({ start_date: startIso, due_date: endIso });
    fetch("/ui/projects/items/" + itemId + "/dates", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body.toString(),
    }).then(function (resp) {
      if (resp.ok) return;
      return resp.json().catch(function () { return {}; }).then(function (payload) {
        toast((payload && payload.detail) || "Couldn't move that item.");
        refreshBoard(projectId, view);
      });
    }, function () {
      toast("Couldn't reach the server.");
      refreshBoard(projectId, view);
    });
  }

  function initChart(view, modeOverride) {
    var container = document.getElementById("gantt-chart");
    if (!container) return;
    // wire() calls this on EVERY body-level htmx:afterSettle, including ones
    // that have nothing to do with the Gantt view (opening a note, a list
    // popover, anything else on the page) -- without this guard each of those
    // re-fetched gantt.json and threw the chart away just to rebuild the
    // identical thing. `dataset.ganttDrawn` marks the CURRENT #gantt-chart
    // element once it's been drawn; a swap that actually replaces the Gantt
    // DOM (a fresh #projects-body from the dependency form, or refreshBoard()
    // after a failed drag) brings a brand-new element with no flag, so those
    // redraws still happen. modeOverride (the mode buttons, which call this
    // directly rather than through wire()) always redraws -- that's the one
    // case where the same element legitimately needs a fresh chart.
    if (!modeOverride && container.dataset.ganttDrawn) return;
    var root = container.closest(".gantt-view");
    var projectId = root ? root.dataset.projectId : "";
    // The device's saved zoom (section_projects.html's own `gantt_mode`,
    // via _projects_context) unless a mode button was just clicked --
    // that write is fire-and-forget (see wireToolbar below), so the chart
    // re-inits with the NEW mode immediately rather than waiting on it.
    var mode = modeOverride || (root && root.dataset.mode) || "Day";

    fetch(container.dataset.jsonUrl)
      .then(function (r) { return r.json(); })
      .then(function (data) {
        container.innerHTML = "";
        container.dataset.ganttDrawn = "1";
        if (!data.tasks.length) {
          container.innerHTML =
            '<p class="gantt-chart-empty">Nothing scheduled yet &mdash; give an item a start or due ' +
            "date (the editor's own strip, or Schedule below) to put a bar here.</p>";
          return;
        }
        var byId = {};
        data.tasks.forEach(function (t) { byId[t.id] = t; });

        var chart = new window.Gantt(container, data.tasks, {
          view_mode: mode,
          view_mode_select: false,
          today_button: false,
          readonly: window.matchMedia("(max-width: 600px)").matches,
          // Progress is derived from the note's own checklist (see
          // services/projects.py's task_progress), never hand-set -- the
          // one thing on a bar that stays inert under a drag.
          readonly_progress: true,
          on_click: function (task) {
            var t = byId[task.id];
            if (!t) return;
            window.htmx.ajax("POST", "/ui/notes/" + t._note_id + "/editing", {
              target: "#note-modal", swap: "innerHTML",
            });
          },
          on_date_change: function (task, start, end) {
            postDates(view, projectId, task.id, isoDate(start), isoDate(end));
          },
          popup: function (ctx) {
            var task = ctx.task;
            ctx.set_title(escapeHtml(task.name));
            ctx.set_subtitle(
              (task.bucket ? escapeHtml(task.bucket) + " &middot; " : "") +
              task.start + " &rarr; " + task.end
            );
            var lines = ["Progress: " + task.progress + "%"];
            if (task.priority && task.priority !== "none") lines.push("Priority: " + escapeHtml(task.priority));
            ctx.set_details(lines.join("<br>"));
            // "dependencies" is Frappe Gantt's OWN reserved field (its arrow
            // renderer reads it too) -- data.tasks hands it in as our own
            // comma-joined string (see gantt.json's own docstring), but
            // Frappe normalises it to an ARRAY internally, and a
            // dependency-carrying task redrawn after a drag/resize comes
            // back through here with that array already in place, not the
            // string this line used to assume. Array.isArray first, so a
            // hover right after a drag doesn't throw on `.split` and take
            // the rest of this popup down with it.
            (Array.isArray(task.dependencies) ? task.dependencies
              : task.dependencies ? String(task.dependencies).split(",") : []
            ).filter(Boolean).forEach(function (blockerId) {
              var blocker = byId[blockerId];
              var label = "Remove blocker: " + escapeHtml(blocker ? blocker.name : "item " + blockerId);
              ctx.add_action(label, function () {
                window.htmx.ajax(
                  "POST", "/ui/projects/items/" + task.id + "/deps/" + blockerId + "/delete",
                  {
                    target: "#projects-body", swap: "outerHTML",
                    values: { project: projectId, view: view },
                  }
                );
              });
            });
          },
        });

        var todayBtn = document.querySelector(".gantt-today-btn");
        if (todayBtn) todayBtn.onclick = function () { chart.scroll_current(); };

        // The chart used to open wherever its FIRST task happened to fall
        // (often months before whatever you actually came here to look
        // at) -- scrolling to today on every init, the same call Today
        // itself makes above, is what the brief's "opens on August with no
        // bars in view" finding asks for. Harmless on a chart with nothing
        // scheduled near today either -- it just lands where "today" would
        // be, same as the Today button always has.
        chart.scroll_current();
      });
  }

  function isoDate(d) {
    // Frappe hands `on_date_change` real Date objects in local time; a
    // plain toISOString() would UTC-shift a late-evening drag onto the
    // wrong calendar day for anyone west of Greenwich, so this reads the
    // LOCAL year/month/day instead.
    var y = d.getFullYear(), m = d.getMonth() + 1, day = d.getDate();
    return y + "-" + (m < 10 ? "0" : "") + m + "-" + (day < 10 ? "0" : "") + day;
  }

  function wireToolbar(view) {
    var root = document.querySelector(".gantt-view");
    if (!root) return;
    var projectId = root.dataset.projectId;

    // wire() (below) runs on every body-level htmx:afterSettle, not just a
    // #projects-body swap -- notes.js's own editor opening elsewhere on the
    // page fires the same event. Without this guard each unrelated settle
    // added a second (third, fourth...) click/submit listener on top of the
    // ones already here, so one real click posted N times by the time
    // someone had opened a few notes. `dataset.ganttWired`, same one-time
    // marker lists.js uses for the same reason.
    root.querySelectorAll(".gantt-mode-btn").forEach(function (btn) {
      if (btn.dataset.ganttWired) return;
      btn.dataset.ganttWired = "1";
      btn.addEventListener("click", function () {
        var mode = btn.dataset.mode;
        root.dataset.mode = mode;
        root.querySelectorAll(".gantt-mode-btn").forEach(function (b) {
          b.classList.toggle("is-active", b === btn);
        });
        fetch("/ui/projects/gantt-mode", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: "mode=" + encodeURIComponent(mode),
        });
        initChart(view, mode);
      });
    });

    var depForm = document.getElementById("gantt-dep-form");
    if (depForm && !depForm.dataset.ganttWired) {
      depForm.dataset.ganttWired = "1";
      depForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var from = depForm.elements.from_item.value;
        var to = depForm.elements.to_item.value;
        if (!from || !to) return;
        if (from === to) {
          toast("An item can't block itself.");
          return;
        }
        window.htmx.ajax("POST", "/ui/projects/items/" + to + "/deps", {
          target: "#projects-body", swap: "outerHTML",
          values: { blocker_id: from, project: projectId, view: view },
        });
      });
    }
  }

  // A toast for any htmx write inside the Gantt view that comes back 4xx --
  // the dependency form's own cycle/duplicate 409, mainly (see
  // ui_add_item_dependency in ui.py). The chart's own drag has no htmx
  // element to hang this off of, which is exactly why postDates() above
  // handles its own failure instead of relying on this listener.
  document.body.addEventListener("htmx:responseError", function (e) {
    if (!e.target.closest || !e.target.closest(".gantt-view")) return;
    var message = "That didn't work.";
    try {
      var body = JSON.parse(e.detail.xhr.responseText);
      if (body && body.detail) message = body.detail;
    } catch (err) { /* non-JSON error body -- keep the generic message */ }
    toast(message);
  });

  function wire() {
    var view = document.querySelector(".gantt-view") ? "gantt" : null;
    if (!view) return;
    wireToolbar(view);
    initChart(view);
  }

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// -------------------------------------------------------------- calendar
//
// One SortableJS instance per day cell's chip list (partials/
// projects_calendar.html's `.calendar-chip-list[data-sortable][data-date]`),
// all sharing `group: "calendar"` so a chip can cross from one day into
// another's list -- same "destroy and re-init on every htmx:afterSettle"
// rule the board and gantt sections above follow, since #projects-body (and
// therefore the whole grid) is swapped wholesale on every write.
//
// onEnd posts due_date = the list it landed IN (not the one it started in)
// plus keep_duration=1, so the server computes the matching start_date shift
// itself (see ui_set_item_dates in ui.py) -- never a client-guessed
// start_date, which would race a second drag landing before this one's
// response comes back.
(function () {
  "use strict";

  if (!window.Sortable) return;

  var chipInstances = [];

  function destroyAll() {
    chipInstances.forEach(function (s) { s.destroy(); });
    chipInstances = [];
  }

  function moveChip(itemId, dueDate, grid) {
    window.htmx.ajax("POST", "/ui/projects/items/" + itemId + "/dates", {
      target: "#projects-body",
      swap: "outerHTML",
      values: {
        due_date: dueDate, keep_duration: "1",
        project: grid.dataset.projectId, view: grid.dataset.view,
      },
    });
  }

  function wire() {
    destroyAll();
    var grid = document.querySelector(".calendar-grid");
    if (!grid) return;

    grid.querySelectorAll(".calendar-chip-list[data-sortable]").forEach(function (list) {
      chipInstances.push(new window.Sortable(list, {
        group: "calendar",
        animation: 150,
        delay: 120,
        delayOnTouchOnly: true,
        ghostClass: "calendar-chip-ghost",
        onStart: function () { document.dispatchEvent(new CustomEvent("projects:close-card-menu")); },
        onEnd: function (evt) {
          if (evt.from === evt.to && evt.oldIndex === evt.newIndex) return; // dropped where it began
          var itemId = evt.item.dataset.itemId;
          var dueDate = evt.to.dataset.date;
          if (!itemId || !dueDate) return;
          moveChip(itemId, dueDate, grid);
        },
      }));
    });
  }

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// ------------------------------------------------------------------ list
//
// The List view's own inline edit: every bucket/priority/start/due cell is
// a plain `.table-edit-chip` button in the server's own HTML -- no
// `<select>` or `<input type=date>` exists on the page until one is
// clicked. A click hides the chip, builds the real control from its own
// `data-field`/`data-value`/`data-options` (JSON, bucket/priority chips
// only -- a date chip just wants an `<input type=date>`), and wires a
// `change` straight to the same /ui/projects/items/{id}/field route the
// old always-visible controls posted to (see partials/projects_table.html).
// Losing focus with nothing changed just swaps the chip back -- no write,
// no #projects-body swap, same as never having clicked it.
(function () {
  "use strict";

  function optionsFor(chip) {
    try { return JSON.parse(chip.dataset.options || "[]"); } catch (e) { return []; }
  }

  function closeEditor(control, chip) {
    if (control.parentNode) control.replaceWith(chip);
    chip.hidden = false;
  }

  function openEditor(chip) {
    var table = chip.closest(".projects-table");
    var row = chip.closest("tr");
    if (!table || !row) return;
    var itemId = row.dataset.itemId;
    var projectId = table.dataset.projectId;
    var field = chip.dataset.field;
    var kind = chip.dataset.kind || "select";
    var control;

    if (kind === "date") {
      control = document.createElement("input");
      control.type = "date";
      control.value = chip.dataset.value || "";
    } else {
      control = document.createElement("select");
      optionsFor(chip).forEach(function (opt) {
        var o = document.createElement("option");
        o.value = opt.value;
        o.textContent = opt.label;
        if (String(opt.value) === String(chip.dataset.value)) o.selected = true;
        control.appendChild(o);
      });
    }
    control.className = "table-edit-control";

    var committed = false;
    control.addEventListener("change", function () {
      committed = true;
      window.htmx.ajax("POST", "/ui/projects/items/" + itemId + "/field", {
        target: "#projects-body",
        swap: "outerHTML",
        values: { field: field, value: control.value, project: projectId, view: "list" },
      });
    });
    control.addEventListener("blur", function () {
      // A committed change is about to swap the whole table anyway (see
      // above) -- closing the editor here too would just be a flash of the
      // stale chip a moment before that swap lands.
      if (!committed) closeEditor(control, chip);
    });
    control.addEventListener("keydown", function (e) {
      if (e.key === "Escape") closeEditor(control, chip);
    });

    chip.hidden = true;
    chip.after(control);
    control.focus();
    if (control.showPicker) { try { control.showPicker(); } catch (e) { /* not every browser offers one */ } }
  }

  document.addEventListener("click", function (e) {
    var chip = e.target.closest && e.target.closest(".table-edit-chip");
    if (!chip) return;
    openEditor(chip);
  });
})();

// --------------------------------------------------------- multi-select
//
// Slice 9A: Shift+click or the checkbox a card grows on hover (app.css)
// selects it; the floating bar at the bottom (projects_board.html's own
// `[data-bulk-bar]`) shows a count and the five bulk verbs
// (move/priority/assign/tag/archive), each a straight POST to
// /ui/projects/items/bulk with every selected id joined into one
// comma-separated `ids` field -- see that route in ui.py for why a bad id
// in the middle of a selection is skipped rather than failing the batch.
//
// The List view feeds the same Set and the same bar (a `.row-select-checkbox`
// per `tr[data-item-id]`; partials/projects_bulk_bar.html is shared).
//
// `selection` is a plain Set of item ids (strings -- dataset values always
// are), kept at module scope so it SURVIVES a board re-render that has
// nothing to do with it (a pulse refresh noticing someone else's edit) --
// only a bulk action itself, the bar's own Clear, or switching to a different
// project or view (see `bodyKey`) empties it. Every
// checkbox and `.is-selected` class is rebuilt from this Set on every
// `htmx:afterSettle`, the same "the DOM is disposable, the JS state isn't"
// rule the board's own Sortable instances already follow above.
(function () {
  "use strict";

  var selection = {};
  var selectionSize = 0;

  function isSelected(id) { return Object.prototype.hasOwnProperty.call(selection, id); }

  function setSelected(id, on) {
    if (on && !isSelected(id)) { selection[id] = true; selectionSize++; }
    else if (!on && isSelected(id)) { delete selection[id]; selectionSize--; }
  }

  function clearSelection() {
    selection = {};
    selectionSize = 0;
    reflect();
  }

  function reflect() {
    document.querySelectorAll(".board-card[data-item-id], .projects-table tr[data-item-id]").forEach(function (card) {
      var on = isSelected(card.dataset.itemId);
      card.classList.toggle("is-selected", on);
      var box = card.querySelector(".board-card-checkbox, .row-select-checkbox");
      if (box) box.checked = on;
    });
    var boardView = document.querySelector(".board-view, .projects-table");
    if (boardView) boardView.classList.toggle("has-selection", selectionSize > 0);
    var bar = document.querySelector("[data-bulk-bar]");
    if (!bar) return;
    bar.hidden = selectionSize === 0;
    var countEl = bar.querySelector("[data-bulk-count]");
    if (countEl) countEl.textContent = selectionSize + " selected";
    disarmDelete(bar);
  }

  var DELETE_ARM_MS = 4000;
  function disarmDelete(bar) {
    var del = bar && bar.querySelector("[data-bulk-delete]");
    if (!del || !del.dataset.armed) return;
    clearTimeout(Number(del.dataset.armed));
    delete del.dataset.armed;
    del.textContent = "Delete";
  }

  function toggleCard(card) {
    setSelected(card.dataset.itemId, !isSelected(card.dataset.itemId));
    reflect();
  }

  // Clicks on these never clear a selection: they act on it (the bar, its
  // menus, the card context menu, the Undo toast) or sit on top of it (an
  // open card's editor).
  var KEEPS_SELECTION = "[data-bulk-bar], [data-card-menu], #toast-root, #note-modal";

  // Capture phase, ahead of htmx's own bubble-phase click listener on
  // `.board-card` (hx-trigger="click" opens the editor) -- this is what lets
  // a checkbox click or a Shift+click toggle selection INSTEAD of opening a
  // card, without touching the editor's own hx-trigger wiring at all.
  // Any other click on a card opens it, selection or not; a click anywhere
  // outside the selection (an unselected card included) clears it.
  document.addEventListener("click", function (e) {
    if (!e.target.closest) return;
    var row = e.target.closest(".row-select");
    if (row) {
      // List view: only the row's own box selects (the chips and the title
      // keep their meaning). Same preventDefault rule as the board's box
      // below: never on the input itself, but on the label or it forwards a
      // second click to the input and the row toggles twice.
      if (!(e.target.classList && e.target.classList.contains("row-select-checkbox"))) e.preventDefault();
      e.stopPropagation();
      toggleCard(row.closest("tr"));
      return;
    }
    var card = e.target.closest(".board-card");
    if (card) {
      var onCheckbox = !!e.target.closest(".board-card-select");
      if (onCheckbox || e.shiftKey) {
        // Never preventDefault a click whose target IS the checkbox: the
        // browser restores a cancelled checkbox's old state AFTER every
        // listener has run, which undid reflect()'s `checked = true` and left
        // each box one click behind the selection. On the label (or the card)
        // it IS needed, or the label forwards a second click to the box.
        var onInput = e.target.classList && e.target.classList.contains("board-card-checkbox");
        if (!onInput) e.preventDefault();
        e.stopPropagation();
        toggleCard(card);
        return;
      }
    }
    if (selectionSize === 0 || e.target.closest(KEEPS_SELECTION)) return;
    // Opening (or clicking into) a card that is itself selected keeps the
    // selection; anything else is a click outside it.
    var host = card || e.target.closest(".projects-table tr[data-item-id]");
    if (host && isSelected(host.dataset.itemId)) return;
    clearSelection();
  }, true);

  // The open project/view, read off #projects-body (every view carries it,
  // unlike `.board-col-strip`, which only the Board has).
  function currentPV() {
    var body = document.getElementById("projects-body");
    return {
      project: body ? body.dataset.projectId || "" : "",
      view: body ? body.dataset.view || "board" : "board",
    };
  }

  function postBulk(ids, action, value, pv) {
    return window.htmx.ajax("POST", "/ui/projects/items/bulk", {
      target: "#projects-body",
      swap: "outerHTML",
      values: { ids: ids, action: action, value: value || "", project: pv.project, view: pv.view },
    });
  }

  // Bulk Delete is Trash, so it offers a short Undo: the "restore" verb
  // un-trashes the same ids. If the user has moved to another project in the
  // meantime the restore still goes to the project the cards came from, but
  // without swapping that project's board into the page they're now on.
  var UNDO_MS = 6000;
  function offerUndo(ids, count, pv) {
    if (!window.lifedash || !window.lifedash.toast) return;
    var noun = count === 1 ? " card" : " cards";
    window.lifedash.toast("Deleted " + count + noun, UNDO_MS, { label: "Undo", onClick: function () {
      if (currentPV().project === pv.project) { postBulk(ids, "restore", "", pv); return; }
      fetch("/ui/projects/items/bulk", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: "ids=" + encodeURIComponent(ids) + "&action=restore&project=" + encodeURIComponent(pv.project) +
              "&view=" + encodeURIComponent(pv.view),
      }).then(function () { window.lifedash.toast("Restored " + count + noun); });
    } });
  }

  function runBulkAction(action, value) {
    var pv = currentPV();
    var ids = Object.keys(selection).join(",");
    if (!ids) return;
    var count = selectionSize;
    postBulk(ids, action, value, pv);
    selection = {};
    selectionSize = 0;
    if (action === "archive") offerUndo(ids, count, pv);
  }

  function closeBarMenus(except) {
    document.querySelectorAll("[data-bulk-bar] details[open]").forEach(function (d) {
      if (d !== except) d.open = false;
    });
  }

  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-bulk-clear]")) { clearSelection(); return; }
    var del = e.target.closest("[data-bulk-delete]");
    if (del) {
      closeBarMenus();
      if (del.dataset.armed) {
        disarmDelete(del.closest("[data-bulk-bar]"));
        runBulkAction("archive", "");
      } else {
        del.textContent = "Delete " + selectionSize + "? Click again";
        del.dataset.armed = String(setTimeout(function () {
          disarmDelete(del.closest("[data-bulk-bar]"));
        }, DELETE_ARM_MS));
      }
      return;
    }
    // Only one bar menu open at a time.
    var summary = e.target.closest("[data-bulk-bar] summary");
    if (summary) { closeBarMenus(summary.parentElement); return; }
    var btn = e.target.closest("[data-bulk-action]");
    if (!btn) return;
    closeBarMenus();
    runBulkAction(btn.dataset.bulkAction, btn.dataset.bulkValue);
  });

  // The bar's Assign box (static/assignee_picker.js) reports its pick as an
  // event; run it like any other bar verb.
  document.addEventListener("assignee:pick", function (e) {
    if (!e.target.closest || !e.target.closest("[data-bulk-bar]")) return;
    closeBarMenus();
    runBulkAction("assign", e.detail.handle);
  });

  // Escape clears a selection (unless an editor or a bar menu is open --
  // those handle Escape themselves / close first).
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || selectionSize === 0) return;
    if (document.querySelector("[data-note-modal]")) return;
    if (document.querySelector("[data-bulk-bar] details[open]")) { closeBarMenus(); return; }
    clearSelection();
  });

  document.addEventListener("submit", function (e) {
    var form = e.target.closest("[data-bulk-tag-form]");
    if (!form) return;
    e.preventDefault();
    var input = form.querySelector("[data-bulk-tag-input]");
    var tag = input && input.value.trim();
    if (!tag) return;
    runBulkAction("tag", tag);
    input.value = "";
  });

  // ------------------------------------------------------ card context menu
  //
  // Right-click (or Shift+F10 / the ContextMenu key on a focused card, or a
  // long-press on touch) opens a small menu of quick actions on a card, a
  // List row or a Calendar chip. Its actions are READ OFF the bulk bar the
  // view already renders (partials/projects_bulk_bar.html), so every bar
  // action is here by construction and they all post the same bulk verbs;
  // Open and Rename are the card-only extras. Right-clicking a selected card
  // acts on the whole selection; an unselected card acts on just that card
  // and leaves the selection alone. The menu lives on <body>, outside
  // #projects-body, so a pulse swap underneath it doesn't close it.
  var HOST_SEL = ".board-card[data-item-id], .projects-table tr[data-item-id], .calendar-chip[data-item-id]";
  var menu = null;            // { el, host, itemId, ids, fromSelection, pv, openedAt }
  var swallowClickUntil = 0;  // the click a touch long-press can leave behind

  function menuItem(label, onPick, opts) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "card-menu-item" + (opts && opts.cls ? " " + opts.cls : "");
    b.setAttribute("role", "menuitem");
    b.textContent = label;
    if (opts && opts.sub) b.setAttribute("aria-haspopup", "true");
    b.addEventListener("click", function (e) { e.preventDefault(); onPick(); });
    return b;
  }

  function menuSep() {
    var s = document.createElement("div");
    s.className = "card-menu-sep";
    s.setAttribute("role", "separator");
    return s;
  }

  // The bar's actions as plain data: Mark done (a bare button on the bar),
  // one submenu per <details> (Move to / Set priority / Assign), the tag
  // field, and Delete.
  function barActions(bar) {
    var acts = { done: null, subs: [], tag: !!bar.querySelector("[data-bulk-tag-form]"),
                 del: !!bar.querySelector("[data-bulk-delete]") };
    Array.prototype.forEach.call(bar.children, function (child) {
      if (child.matches("[data-bulk-action]")) {
        acts.done = { label: child.textContent.trim(), action: child.dataset.bulkAction,
                      value: child.dataset.bulkValue || "" };
      } else if (child.matches("details.board-bulk-action")) {
        var summary = child.querySelector("summary");
        acts.subs.push({
          picker: !!child.querySelector("[data-assignee-picker]"),
          label: summary ? summary.textContent.replace(/▾/g, "").trim() : "",
          items: Array.prototype.map.call(child.querySelectorAll("[data-bulk-action]"), function (b) {
            return { label: b.textContent.trim(), action: b.dataset.bulkAction, value: b.dataset.bulkValue || "" };
          }),
        });
      }
    });
    return acts;
  }

  function closeMenu(refocus) {
    if (!menu) return;
    var m = menu;
    menu = null;
    if (m.el.parentNode) m.el.remove();
    if (refocus) {
      var host = document.querySelector('.board-card[data-item-id="' + m.itemId + '"]') ||
                 (m.host.isConnected ? m.host : null);
      var target = host && (host.matches(".board-card") ? host : host.querySelector("button"));
      if (target) target.focus();
    }
  }

  function runMenuAction(action, value) {
    var m = menu;
    if (!m) return;
    closeMenu(false);
    var ids = m.ids.join(",");
    postBulk(ids, action, value, m.pv);
    if (m.fromSelection) { selection = {}; selectionSize = 0; }
    if (action === "archive") offerUndo(ids, m.ids.length, m.pv);
  }

  function focusFirst() {
    var first = menu && menu.el.querySelector("[role=menuitem], input");
    if (first) first.focus();
  }

  function renderMenu(panel) {
    var m = menu;
    var el = m.el;
    el.innerHTML = "";
    if (m.ids.length > 1) {
      var head = document.createElement("div");
      head.className = "card-menu-head";
      head.textContent = m.ids.length + " cards";
      el.appendChild(head);
    }
    var acts = barActions(m.bar);
    if (panel !== "main") {
      el.appendChild(menuItem("‹ Back", function () { renderMenu("main"); focusFirst(); }, { cls: "card-menu-back" }));
      if (panel === "tag") {
        var input = document.createElement("input");
        input.type = "text";
        input.maxLength = 32;
        input.placeholder = "Tag name";
        input.className = "card-menu-input";
        input.setAttribute("aria-label", "Tag to add");
        input.addEventListener("keydown", function (e) {
          if (e.key !== "Enter") return;
          e.preventDefault();
          e.stopPropagation();
          var tag = input.value.trim();
          if (tag) runMenuAction("tag", tag);
        });
        el.appendChild(input);
      } else if (acts.subs[panel].picker && window.lifedashAssignee) {
        el.appendChild(window.lifedashAssignee.create({
          onPick: function (handle) { runMenuAction("assign", handle); },
        }));
      } else {
        acts.subs[panel].items.forEach(function (it) {
          el.appendChild(menuItem(it.label, function () { runMenuAction(it.action, it.value); }));
        });
      }
      return;
    }
    var single = m.ids.length === 1;
    if (single) {
      var opener = m.host.matches("[hx-post*='/editing']") ? m.host : m.host.querySelector("[hx-post*='/editing']");
      if (opener) {
        el.appendChild(menuItem("Open", function () {
          var url = opener.getAttribute("hx-post");
          closeMenu(false);
          window.htmx.ajax("POST", url, { target: "#note-modal", swap: "innerHTML" });
        }));
      }
      if (m.host.querySelector("[data-title-edit]")) {
        el.appendChild(menuItem("Rename", function () {
          closeMenu(false);
          // Re-found by id: a pulse refresh may have swapped the card since.
          var live = document.querySelector('.board-card[data-item-id="' + m.itemId + '"] [data-title-edit], ' +
                                            'tr[data-item-id="' + m.itemId + '"] [data-title-edit]');
          if (live) live.dispatchEvent(new CustomEvent("projects:rename", { bubbles: true }));
        }));
      }
      if (el.lastChild) el.appendChild(menuSep());
    }
    if (acts.done) {
      el.appendChild(menuItem(acts.done.label, function () { runMenuAction(acts.done.action, acts.done.value); }));
    }
    acts.subs.forEach(function (sub, i) {
      el.appendChild(menuItem(sub.label + " ›", function () { renderMenu(i); focusFirst(); }, { sub: true }));
    });
    if (acts.tag) {
      el.appendChild(menuItem("Add tag… ›", function () { renderMenu("tag"); focusFirst(); }, { sub: true }));
    }
    if (acts.del) {
      el.appendChild(menuSep());
      el.appendChild(menuItem("Delete", function () { runMenuAction("archive", ""); }, { cls: "is-danger" }));
    }
  }

  function placeMenu(x, y) {
    var el = menu.el;
    var w = el.offsetWidth, h = el.offsetHeight;
    var vw = document.documentElement.clientWidth, vh = window.innerHeight;
    el.style.left = Math.max(4, Math.min(x, vw - w - 4)) + "px";
    el.style.top = Math.max(4, Math.min(y, vh - h - 4)) + "px";
  }

  function openMenu(host, x, y) {
    var bar = document.querySelector("[data-bulk-bar]");
    if (!bar) return false;
    closeMenu(false);
    var id = host.dataset.itemId;
    var fromSelection = selectionSize > 0 && isSelected(id);
    var el = document.createElement("div");
    el.className = "card-menu";
    el.setAttribute("role", "menu");
    el.setAttribute("data-card-menu", "");
    menu = {
      el: el, host: host, itemId: id, bar: bar, pv: currentPV(), openedAt: Date.now(),
      ids: fromSelection ? Object.keys(selection) : [id], fromSelection: fromSelection,
    };
    el.setAttribute("aria-label", menu.ids.length > 1 ? menu.ids.length + " cards" : "Card actions");
    renderMenu("main");
    document.body.appendChild(el);
    placeMenu(x, y);
    focusFirst();
    return true;
  }

  function hostOf(target) {
    if (!target || !target.closest) return null;
    // Text fields keep the browser's own menu (copy/paste in a rename box).
    if (target.closest("input, textarea, select, [contenteditable]")) return null;
    return target.closest(HOST_SEL);
  }

  function openAtHost(host) {
    var r = host.getBoundingClientRect();
    return openMenu(host, r.left + 12, r.top + Math.min(r.height, 28));
  }

  document.addEventListener("contextmenu", function (e) {
    if (e.target.closest && e.target.closest("[data-card-menu]")) { e.preventDefault(); return; }
    var host = hostOf(e.target);
    if (!host) { closeMenu(false); return; }
    if (!document.querySelector("[data-bulk-bar]")) return;
    e.preventDefault();
    // Already opened for this card a moment ago (the keyboard handler below,
    // or a touch long-press that Android also reports as a contextmenu).
    if (menu && menu.host === host && Date.now() - menu.openedAt < 800) return;
    // A keyboard-generated contextmenu has no pointer position.
    if (e.clientX === 0 && e.clientY === 0) openAtHost(host);
    else openMenu(host, e.clientX, e.clientY);
  });

  // Shift+F10 / the ContextMenu key on a focused card (or a List row's title).
  document.addEventListener("keydown", function (e) {
    if (!(e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey))) return;
    var host = hostOf(e.target);
    if (!host) return;
    e.preventDefault();
    openAtHost(host);
  });

  // Keys inside the open menu: arrows walk the items, Escape backs out of a
  // submenu then closes, Tab closes. Window capture, ahead of the page's own
  // Escape handling (which would otherwise also clear the selection).
  window.addEventListener("keydown", function (e) {
    if (!menu) return;
    // The assignee picker's own box handles its own arrows, Enter and (while
    // its list is open) Escape.
    var pk = document.activeElement && document.activeElement.closest && document.activeElement.closest(".assignee-picker");
    if (pk && (e.key === "ArrowUp" || e.key === "ArrowDown" || e.key === "Enter" ||
               (e.key === "Escape" && pk.querySelector(".assignee-list:not([hidden])")))) return;
    var inMenu = menu.el.contains(document.activeElement);
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      if (menu.el.querySelector(".card-menu-back")) { renderMenu("main"); focusFirst(); }
      else closeMenu(true);
      return;
    }
    if (!inMenu) return;
    if (e.key === "Tab") { e.preventDefault(); closeMenu(true); return; }
    var items = Array.prototype.slice.call(menu.el.querySelectorAll("[role=menuitem], input"));
    var i = items.indexOf(document.activeElement);
    var inInput = document.activeElement.tagName === "INPUT";
    var next = null;
    if (e.key === "ArrowDown") next = items[(i + 1) % items.length];
    else if (e.key === "ArrowUp") next = items[(i - 1 + items.length) % items.length];
    else if (inInput) return;   // the tag field keeps Home/End/Left/Right for its caret
    else if (e.key === "Home") next = items[0];
    else if (e.key === "End") next = items[items.length - 1];
    else if (e.key === "ArrowRight" && document.activeElement.getAttribute("aria-haspopup")) {
      document.activeElement.click();
    } else if (e.key === "ArrowLeft" && menu.el.querySelector(".card-menu-back")) {
      renderMenu("main"); focusFirst();
    } else return;
    e.preventDefault();
    e.stopPropagation();
    if (next) next.focus();
  }, true);

  // A click outside the open menu only closes it (it never also opens a card
  // or clears the selection underneath). Window capture runs ahead of every
  // other click listener on the page.
  window.addEventListener("click", function (e) {
    if (!menu) return;
    if (menu.el.contains(e.target)) return;
    e.preventDefault();
    e.stopPropagation();
    if (Date.now() < swallowClickUntil) { swallowClickUntil = 0; return; }
    closeMenu(false);
  }, true);

  window.addEventListener("resize", function () { closeMenu(false); });
  window.addEventListener("blur", function () { closeMenu(false); });
  document.addEventListener("projects:close-card-menu", function () { closeMenu(false); });

  // Touch: a long-press opens the same menu. Android Chrome also reports one
  // as a `contextmenu` (deduped above); iOS Safari never does, hence this.
  // The card's Sortable drag has a 120ms touch delay, so a held finger has
  // already "started" a drag by now -- it drops where it began, which the
  // board's onEnd treats as a no-op, and any real drag closes the menu.
  var LONG_PRESS_MS = 550;
  var press = null;
  function cancelPress() {
    if (press && press.timer) clearTimeout(press.timer);
    press = null;
  }
  document.addEventListener("pointerdown", function (e) {
    cancelPress();
    if (e.pointerType !== "touch") return;
    var host = hostOf(e.target);
    if (!host || e.target.closest("button.title-edit-btn, .board-card-select, .row-select")) return;
    if (!document.querySelector("[data-bulk-bar]")) return;
    press = { x: e.clientX, y: e.clientY, opened: false };
    press.timer = setTimeout(function () {
      if (!press) return;
      press.timer = null;
      if (openMenu(host, press.x, press.y)) {
        press.opened = true;
        swallowClickUntil = Date.now() + 1000;
      }
    }, LONG_PRESS_MS);
  }, true);
  document.addEventListener("pointermove", function (e) {
    if (!press) return;
    if (Math.abs(e.clientX - press.x) > 10 || Math.abs(e.clientY - press.y) > 10) {
      if (press.opened) closeMenu(false);
      cancelPress();
    }
  }, true);
  document.addEventListener("pointerup", cancelPress, true);
  document.addEventListener("pointercancel", cancelPress, true);

  // A different project or view means the selected ids are not on screen any
  // more, so the bar must not keep acting on them. The 10s pulse refresh and
  // every write swap #projects-body for the SAME project/view, which keeps the
  // selection: compare the new body's project/view with the last one seen.
  var bodyKey = null;
  function syncBodyKey() {
    var body = document.getElementById("projects-body");
    if (!body) return;
    var key = (body.dataset.projectId || "") + "|" + (body.dataset.view || "");
    if (bodyKey !== null && key !== bodyKey) {
      selection = {};
      selectionSize = 0;
      closeMenu(false);
    }
    bodyKey = key;
  }

  document.body.addEventListener("htmx:afterSettle", function () { syncBodyKey(); reflect(); });
  document.addEventListener("DOMContentLoaded", function () { syncBodyKey(); reflect(); });
})();

// ------------------------------------------------------------ quick add
//
// The header's own "+ Add" popover (slice 9A, partials/projects_body.html) --
// a native <details>, so opening/closing it needs no script at all. This
// only wires the "n" keyboard shortcut (open it and focus the title field,
// same as Ctrl+K's own palette shortcut in app.js) and the fresh-card flash
// after a successful add, via the HX-Trigger header ui.py's own
// ui_quick_add_item sets rather than a bespoke afterRequest parse.
(function () {
  "use strict";

  document.addEventListener("keydown", function (e) {
    if (e.key !== "n" && e.key !== "N") return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var tag = (e.target && e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || (e.target && e.target.isContentEditable)) return;
    var details = document.querySelector("[data-quick-add]");
    var strip = document.querySelector(".board-col-strip");
    if (!details || !strip) return; // the brief's own shortcut is board-only
    e.preventDefault();
    details.open = true;
    var titleInput = details.querySelector("[data-quick-add-title]");
    if (titleInput) titleInput.focus();
  });

  // Quick add behaves like a Notion "new row": after an add the popover
  // stays open, the title is empty and focused, and the bucket/due the
  // person picked are still selected, so a run of cards is one gesture each.
  // The whole #projects-body is swapped on every add (the new popover is a
  // fresh, closed <details>), so the state is carried across by hand.
  var pending = null;     // {bucket, due} captured when an add is submitted
  var lastAddedId = "";

  function flash(id) {
    var card = id && document.querySelector('.board-card[data-item-id="' + id + '"]');
    if (!card) return;
    card.classList.add("is-fresh");
    setTimeout(function () { card.classList.remove("is-fresh"); }, 1500);
  }

  document.body.addEventListener("htmx:beforeRequest", function (e) {
    var form = e.target && e.target.closest && e.target.closest(".quick-add-form");
    if (!form) return;
    var bucket = form.querySelector('[name="bucket_id"]');
    var due = form.querySelector('[name="due_date"]');
    pending = { bucket: bucket ? bucket.value : "", due: due ? due.value : "" };
  });

  // HX-Trigger events fire before the swap, so this only records the id; the
  // flash itself happens once the new card exists (afterSettle below).
  document.body.addEventListener("projects:quick-added", function (e) {
    lastAddedId = (e.detail && e.detail.value) || "";
  });

  document.body.addEventListener("htmx:afterSettle", function () {
    if (!pending) return;
    var state = pending;
    pending = null;
    var details = document.querySelector("[data-quick-add]");
    if (!details) return;
    details.open = true;
    var bucket = details.querySelector('[name="bucket_id"]');
    var due = details.querySelector('[name="due_date"]');
    if (bucket && state.bucket) bucket.value = state.bucket;
    if (due) due.value = state.due;
    var titleInput = details.querySelector("[data-quick-add-title]");
    if (titleInput) { titleInput.value = ""; titleInput.focus(); }
    flash(lastAddedId);
    lastAddedId = "";
  });

  // Escape inside the popover closes it and hands focus back to its button.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var details = e.target.closest && e.target.closest("[data-quick-add]");
    if (!details || !details.open) return;
    e.preventDefault();
    e.stopPropagation();
    details.open = false;
    var summary = details.querySelector("summary");
    if (summary) summary.focus();
  });
})();

// ---------------------------------------------------------- colour picker
//
// The "New project" composer's own colour swatches (partials/
// projects_body.html's `[data-project-color-pick]`) -- swatch buttons, same
// markup/CSS as the note editor's picker (notes.js::wireColorPicker), but
// this form is a REAL htmx form submit rather than a fire-and-forget write,
// so a click here only has to update the hidden `color` input and the
// on-screen state; the actual save rides the form's own submit. Delegated
// on `document` (not re-wired per htmx:afterSettle) because the compose
// form is part of the grid, which is swapped wholesale on every project
// write same as everything else in this file -- a plain listener would go
// stale the first time that happened.
(function () {
  "use strict";

  document.addEventListener("click", function (e) {
    var pick = e.target.closest && e.target.closest("[data-project-color-pick]");
    if (!pick) return;
    var swatch = e.target.closest("[data-project-color]");
    if (!swatch) return;

    var colour = swatch.dataset.projectColor;
    pick.querySelectorAll("[data-project-color]").forEach(function (other) {
      var on = other === swatch;
      other.classList.toggle("is-on", on);
      other.setAttribute("aria-pressed", on ? "true" : "false");
    });

    var input = pick.parentElement && pick.parentElement.querySelector("[data-project-color-input]");
    if (input) input.value = colour;
  });
})();

// -------------------------------------------------------------- density
//
// Comfortable/Compact (slice 9A) -- toggling the class happens the instant
// the button is clicked (compact hides everything in a card's own chip row
// except the priority dot and due date, see app.css), the POST to
// /ui/projects/density is fire-and-forget persistence only, same "the UI
// already looks right, the request is just catching the cookie up" shape as
// the Gantt view's own mode buttons above.
(function () {
  "use strict";

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-density-btn]");
    if (!btn) return;
    var density = btn.dataset.densityBtn;
    var boardView = document.querySelector(".board-view");
    if (boardView) boardView.classList.toggle("is-compact", density === "compact");
    document.querySelectorAll("[data-density-btn]").forEach(function (b) {
      b.classList.toggle("is-active", b === btn);
    });
    fetch("/ui/projects/density", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: "density=" + encodeURIComponent(density),
    });
  });
})();

// ------------------------------------------------ drag-to-pan
//
// The board's column width is a saved project setting (project menu), rendered
// by the server as data-board-col-width on #projects-body; app.css sizes
// `.board-col` from it. Nothing is stored on the device.
//
// When the board is wider than its strip, the strip scrolls sideways with
// its own scrollbar, and a mouse drag on EMPTY space (a column's background,
// the gap between columns) pans it. Never from a card (Sortable's drag), a
// column header (column reorder, the `...` menu), or any control. Touch
// keeps the browser's native swipe scroll.
(function () {
  "use strict";

  function markPannable() {
    document.querySelectorAll(".board-col-strip").forEach(function (strip) {
      strip.classList.toggle("can-pan", strip.scrollWidth > strip.clientWidth + 1);
    });
  }

  document.body.addEventListener("htmx:afterSettle", markPannable);
  document.addEventListener("DOMContentLoaded", markPannable);
  window.addEventListener("resize", markPannable);
  markPannable();

  // ------------------------------------------------------------- the pan
  var NO_PAN = ".board-card, .board-col-head, a, button, input, select, textarea, label, " +
               "summary, details, form, [role=button], [contenteditable]";
  var pan = null;
  var pannedAt = 0;

  // A press on a scrollbar (the strip's own, or a column list's) is the
  // browser's to handle, not a pan.
  function onScrollbar(el, e) {
    var r = el.getBoundingClientRect();
    return e.clientX > r.left + el.clientLeft + el.clientWidth ||
           e.clientY > r.top + el.clientTop + el.clientHeight;
  }

  function panStrip(target, e) {
    if (e.button !== 0 || !target.closest) return null;
    var strip = target.closest(".board-col-strip");
    if (!strip || strip.scrollWidth <= strip.clientWidth + 1) return null;
    if (target.closest(NO_PAN) || onScrollbar(target, e)) return null;
    return strip;
  }

  // mousedown, not pointerdown: cancelling it is what stops the drag from
  // selecting card text on the way. Touch never sends one before its own
  // scroll, so phones keep the native swipe.
  document.addEventListener("mousedown", function (e) {
    var strip = panStrip(e.target, e);
    if (!strip) return;
    e.preventDefault();
    // preventDefault also keeps focus where it was; a click on empty space
    // would normally drop it (and commit an open rename), so do that by hand.
    var ae = document.activeElement;
    if (ae && ae !== document.body && ae.blur) ae.blur();
    pan = { strip: strip, x: e.clientX, left: strip.scrollLeft, moved: false };
  });

  window.addEventListener("mousemove", function (e) {
    if (!pan) return;
    var dx = e.clientX - pan.x;
    if (!pan.moved) {
      if (Math.abs(dx) < 4) return;
      pan.moved = true;
      pan.strip.classList.add("is-panning");
    }
    pan.strip.scrollLeft = pan.left - dx;
    e.preventDefault();
  });

  function endPan() {
    if (!pan) return;
    if (pan.moved) pannedAt = Date.now();
    pan.strip.classList.remove("is-panning");
    pan = null;
  }
  window.addEventListener("mouseup", endPan);
  window.addEventListener("blur", endPan);

  // The click that ends a pan is not a click: it must not clear a selection
  // or close anything. Window capture, ahead of every other click listener.
  window.addEventListener("click", function (e) {
    if (!pannedAt) return;
    var recent = Date.now() - pannedAt < 400;
    pannedAt = 0;
    if (!recent) return;
    e.preventDefault();
    e.stopPropagation();
  }, true);
})();

// -------------------------------------------------------- phone sheets (12D)
//
// Three things on this page open as a BOTTOM SHEET below 700px: the project
// menu, "View options", and a calendar day. The first two are still native
// <details> -- they open with no script at all, exactly as they do on
// desktop -- but a sheet covers the summary that opened it, so each grows a
// scrim and a "Done" (partials/projects_body.html, partials/
// projects_filter_bar.html) and this is what those two close it with.
//
// Delegated on `document`, never re-wired per htmx:afterSettle: every one of
// these elements lives inside #projects-body, which is replaced wholesale on
// every write, so a listener bound to any of them would go stale the first
// time the board re-rendered.
(function () {
  "use strict";

  function closeSheet(el) {
    var details = el.closest("details");
    if (details) { details.open = false; return; }
    var sheet = el.closest("[data-day-sheet]");
    if (sheet) sheet.hidden = true;
  }

  document.addEventListener("click", function (e) {
    var closer = e.target.closest && e.target.closest("[data-sheet-close]");
    if (!closer) return;
    closeSheet(closer);
  });

  // Escape closes the day sheet, which is the one of the three that isn't a
  // <details> (a <details> already answers Escape on its own only when it is
  // a popover; these aren't, so the two disclosures get the same treatment
  // here for consistency rather than leaving one of the three different).
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var sheet = document.querySelector("[data-day-sheet]:not([hidden])");
    if (sheet) { sheet.hidden = true; return; }
    var open = document.querySelector(".project-menu[open], .view-options-sheet[open]");
    if (open) open.open = false;
  });

  // ------------------------------------------------------------ day sheet
  //
  // At 375 a calendar cell is 47px wide: a chip's title is unreadable in it,
  // and there is no room for the "+2 more" link the desktop cell uses. So
  // the chips render as priority dots (app.css) and the cell itself is the
  // tap target -- and what it opens is this sheet, filled by CLONING that
  // cell's own chip buttons. Clones, not a second server rendering of the
  // same day: each one keeps its hx-post to /ui/notes/{id}/editing, so the
  // sheet's rows open exactly what the grid's chips open. htmx only wires
  // markup it has processed, and a node put into the document by script
  // isn't that, hence the process() call -- same reason pulse.js makes one
  // after its own replaceWith().
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July",
                "August", "September", "October", "November", "December"];

  function prettyDate(iso) {
    var parts = String(iso).split("-");
    if (parts.length !== 3) return iso;
    var month = MONTHS[parseInt(parts[1], 10) - 1];
    return month ? month + " " + parseInt(parts[2], 10) : iso;
  }

  document.addEventListener("click", function (e) {
    var opener = e.target.closest && e.target.closest("[data-day-open]");
    if (!opener) return;
    var sheet = document.querySelector("[data-day-sheet]");
    if (!sheet) return;
    var cell = opener.closest(".calendar-cell");
    var list = sheet.querySelector("[data-day-sheet-list]");
    var title = sheet.querySelector("[data-day-sheet-title]");
    if (!cell || !list) return;

    list.innerHTML = "";
    cell.querySelectorAll(".calendar-chip").forEach(function (chip) {
      var clone = chip.cloneNode(true);
      // The cell hides everything past the third dot; the sheet is where
      // the whole day is meant to be readable, so the marker comes off.
      clone.classList.remove("calendar-chip-overflow");
      list.appendChild(clone);
    });
    if (window.htmx) window.htmx.process(list);
    if (title) title.textContent = prettyDate(opener.dataset.dayOpen);
    sheet.hidden = false;
  });

  // A tap on one of the cloned rows opens that item's editor over the top of
  // the sheet; leaving the sheet standing behind it would mean closing two
  // things to get back to the month.
  document.addEventListener("click", function (e) {
    var row = e.target.closest && e.target.closest("[data-day-sheet-list] .calendar-chip");
    if (!row) return;
    var sheet = row.closest("[data-day-sheet]");
    if (sheet) sheet.hidden = true;
  });
})();

// ------------------------------------------------------- inline title edit
//
// Notion-style rename in place, three surfaces, no modal:
//   * a card's title on the Board and a row's title in the List view -- F2 on
//     a focused card, or the pencil button (always visible on touch). A click
//     on the card opens it at once; there is no double-click rename, because
//     telling the two apart meant holding every click back (~260ms) first.
//   * a column's title on the Board -- one click.
// Enter or blur saves, Escape reverts. Cards save through the same
// /ui/projects/items/{id}/field route the list view's chips use (field
// "title"); columns through /ui/projects/buckets/{id}/rename. Nothing here
// submits a real form -- both are htmx.ajax posts, and the editor is a bare
// <input>, not a <form>.
//
// Every key the input handles is stopped at the input: app.js's generic
// [data-kbd-activate] listener would otherwise turn Enter/Space typed into a
// card's title into a click that opens the card.
(function () {
  "use strict";

  // Shared in-place text editor. `onSave(value)` returns a promise (htmx.ajax)
  // or nothing; the input stays, disabled, until the swap replaces it.
  function editInPlace(textEl, cls, label, maxlength, onSave) {
    if (textEl.nextElementSibling && textEl.nextElementSibling.classList.contains(cls)) return;
    var original = textEl.textContent.trim();
    var input = document.createElement("input");
    input.type = "text";
    input.className = cls;
    input.value = original;
    input.maxLength = maxlength;
    input.setAttribute("aria-label", label);
    var done = false;

    function close() {
      done = true;
      if (input.parentNode) input.remove();
      textEl.hidden = false;
    }
    function commit() {
      if (done) return;
      var v = input.value.trim();
      if (!v || v === original) { close(); return; }
      done = true;
      input.disabled = true;
      var p = onSave(v);
      if (p && p.then) {
        // Success swaps the board (this input goes with it); a refused write
        // leaves the page as it was, so put the old title back.
        p.then(function () { if (input.parentNode) close(); },
               function () { if (input.parentNode) close(); });
      }
    }

    ["click", "dblclick", "mousedown", "keyup", "keypress", "pointerdown"].forEach(function (t) {
      input.addEventListener(t, function (e) { e.stopPropagation(); });
    });
    input.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (e.key === "Enter") { e.preventDefault(); commit(); }
      else if (e.key === "Escape") { e.preventDefault(); close(); }
    });
    input.addEventListener("blur", commit);

    textEl.hidden = true;
    textEl.after(input);
    input.focus();
    input.select();
  }

  function startItemEdit(titleEl) {
    var host = titleEl.closest(".board-card") || titleEl.closest("tr");
    if (!host || !host.dataset.itemId) return;
    var itemId = host.dataset.itemId;
    var strip = host.closest(".board-col-strip");
    var table = host.closest(".projects-table");
    var project = strip ? strip.dataset.projectId : (table ? table.dataset.projectId : "");
    var view = strip ? strip.dataset.view : "list";
    editInPlace(titleEl, "title-edit-input", "Card title", 200, function (value) {
      return window.htmx.ajax("POST", "/ui/projects/items/" + itemId + "/field", {
        target: "#projects-body", swap: "outerHTML",
        values: { field: "title", value: value, project: project, view: view },
      });
    });
  }

  function startColumnEdit(nameEl) {
    var strip = nameEl.closest(".board-col-strip");
    var bucketId = nameEl.dataset.bucketRename;
    if (!strip || !bucketId) return;
    editInPlace(nameEl, "col-edit-input", "Column title", 80, function (value) {
      return window.htmx.ajax("POST", "/ui/projects/buckets/" + bucketId + "/rename", {
        target: "#projects-body", swap: "outerHTML",
        values: { name: value, view: strip.dataset.view || "board" },
      });
    });
  }

  function titleFor(el) {
    var host = el.closest(".board-card") || el.closest("td");
    return host && host.querySelector("[data-title-edit]");
  }

  // Capture phase, so it runs ahead of htmx's own click listener on the card /
  // title button (both hx-trigger="click" openers). Only the pencil and the
  // column name are intercepted: a click anywhere else opens the card.
  document.addEventListener("click", function (e) {
    var btn = e.target.closest && e.target.closest("[data-title-edit-btn]");
    if (btn) {
      e.preventDefault(); e.stopPropagation();
      var t = titleFor(btn);
      if (t) startItemEdit(t);
      return;
    }
    var col = e.target.closest && e.target.closest("[data-bucket-rename]");
    if (col) {
      e.preventDefault(); e.stopPropagation();
      startColumnEdit(col);
      return;
    }
  }, true);

  // The card context menu's Rename (multi-select section above).
  document.addEventListener("projects:rename", function (e) {
    if (e.target && e.target.matches && e.target.matches("[data-title-edit]")) startItemEdit(e.target);
  });

  // F2 on a focused card renames it (spreadsheet / Notion convention).
  document.addEventListener("keydown", function (e) {
    if (e.key !== "F2") return;
    var card = e.target.closest && e.target.closest(".board-card");
    if (!card || e.target !== card) return;
    var t = card.querySelector("[data-title-edit]");
    if (!t) return;
    e.preventDefault();
    startItemEdit(t);
  });
})();

// ------------------------------------------------- refresh on editor close
//
// A card edited in the editor (bucket, done box, title, Delete) used to sit
// unchanged on the board until the next 10s pulse. Re-fetch the board the
// moment an editor closes. `lifedash:modal-gone` doesn't bubble, so this
// listens in capture phase; the short delay lets the closing editor's last
// autosave land first.
(function () {
  "use strict";
  document.addEventListener("lifedash:modal-gone", function () {
    setTimeout(function () {
      var body = document.getElementById("projects-body");
      var url = body && body.dataset.pulseRefresh;
      if (!url || !window.htmx || document.querySelector("[data-note-modal]")) return;
      window.htmx.ajax("GET", url, { target: "#projects-body", swap: "outerHTML" });
    }, 400);
  }, true);
})();
