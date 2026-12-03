// The Files page: NAS browsing that behaves like a file manager rather than a
// web page.
//
// Three things live here that nothing else in this app has needed -- a view
// toggle, a right-click menu, and an upload queue -- and each is here rather
// than in app.js because each is meaningless anywhere else.
//
// Everything that CHANGES something goes through htmx.ajax rather than fetch,
// so a delete started from the context menu and a delete started from a button
// land in exactly the same swap of #files-pane. Two code paths to one endpoint
// is two ways for the view to end up stale. The one exception is upload, which
// needs XHR for progress -- see below.
(function () {
  "use strict";

  var root = document.getElementById("files-root");
  if (!root) return;

  var VIEW_COOKIE = "lifedash_files_view";
  // Written here, read server-side by ui.py's _resolve_sort -- same split as
  // VIEW_COOKIE above. Unlike the view toggle, a sort click DOES need a round
  // trip (the order comes from nas.sort_entries, not CSS), so the chip itself
  // is a plain hx-get link in the template; this listener's only job is to
  // keep the cookie in sync so the NEXT render that doesn't ask for a specific
  // sort -- a rename, a move, a plain folder click -- still opens this way.
  var SORT_COOKIE = "lifedash_files_sort";
  var MAX_FILES = 500;
  var CONCURRENCY = 2;

  function pane() { return document.getElementById("files-pane"); }
  function currentPath() {
    var p = pane();
    return p ? (p.dataset.path || "") : "";
  }
  // Every request this file makes has to name the NAS, the same way every
  // link does. A request that omits it is answered from the DEFAULT one,
  // which on the second NAS looks like the folder losing its contents.
  function currentHost() {
    var p = pane();
    return p ? (p.dataset.host || "") : "";
  }
  function toast(message) {
    if (window.lifedash && window.lifedash.toast) window.lifedash.toast(message);
  }

  // ------------------------------------------------------------ view toggle

  // A cookie, not localStorage, for one reason: the SERVER reads it and stamps
  // the right class onto the pane in the initial HTML. With localStorage the
  // page paints in grid view and snaps to list a frame later, on every load.
  // Written from JS rather than posted because flipping a view isn't worth a
  // round trip, and unlike the sidebar's hidden-sections cookie there is
  // nothing here the server needs to enforce.
  function setView(mode) {
    var p = pane();
    if (p) {
      p.classList.toggle("files-view-grid", mode === "grid");
      p.classList.toggle("files-view-list", mode === "list");
      p.dataset.view = mode;
    }
    document.cookie = VIEW_COOKIE + "=" + mode + ";path=/;max-age=" +
                      (10 * 365 * 24 * 3600) + ";samesite=lax";
    root.querySelectorAll("[data-view-toggle]").forEach(function (btn) {
      btn.classList.toggle("is-on", btn.dataset.viewToggle === mode);
    });
  }

  root.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-view-toggle]");
    if (!btn) return;
    e.preventDefault();
    setView(btn.dataset.viewToggle);
  });

  // ------------------------------------------------------- filter and sort
  //
  // Both run over the rows already in the DOM rather than asking the server.
  // A folder here can hold 604 entries and the whole point is that typing
  // narrows it as fast as you type -- a round trip per keystroke would be
  // slower than scrolling, which is the thing being replaced.
  //
  // The filter input and its result count live in section_files.html's
  // .page-header now, OUTSIDE #files-root -- next to the title, not the
  // toolbar (see CLAUDE.md's note on why). That means they survive every
  // #files-pane swap untouched instead of being torn down and rebuilt each
  // time, which is what makes the listeners below bind to `document` rather
  // than `root`: an element outside root never bubbles a click or a keydown
  // up through it. `activeColumn`/`rowsOf`/`applyFilter` still read and write
  // through `root` (#files-root), which is NOT the swap target -- only
  // #files-pane, root's child, gets replaced -- so they keep working exactly
  // as before against whatever pane is currently there.

  function activeColumn() {
    return root.querySelector(".files-column.is-active");
  }

  function rowsOf(column) {
    return column ? Array.prototype.slice.call(column.querySelectorAll(".file-entry")) : [];
  }

  var filterTerm = "";
  // Kept across navigations; see the afterSwap handler for why.
  var showHiddenPreference = false;

  function applyFilter() {
    var column = activeColumn();
    if (!column) return;
    var rows = rowsOf(column);
    var term = filterTerm;
    var shown = 0;

    rows.forEach(function (row) {
      // data-key is the name pre-lowercased by the template, so this is a
      // substring test per row rather than 604 toLowerCase() per keystroke.
      var match = !term || (row.dataset.key || "").indexOf(term) !== -1;
      row.hidden = !match;
      if (match && row.dataset.hidden !== "1") shown += 1;
    });

    var count = document.querySelector("[data-files-count]");
    if (count) {
      var total = column.querySelector("[data-column-count]");
      var totalN = total ? total.dataset.total : rows.length;
      count.hidden = !term;
      count.textContent = term ? shown + " of " + totalN : "";
    }

    var none = column.querySelector(".files-no-match");
    if (none) none.hidden = !(term && shown === 0);
  }

  document.addEventListener("input", function (e) {
    if (!e.target.matches("[data-files-filter]")) return;
    filterTerm = e.target.value.trim().toLowerCase();
    applyFilter();
  });

  root.addEventListener("change", function (e) {
    if (e.target.matches("[data-files-show-hidden]")) {
      showHiddenPreference = e.target.checked;
      var pane = document.getElementById("files-pane");
      if (pane) pane.classList.toggle("show-hidden", e.target.checked);
      applyFilter();
    }
  });

  // ---------------------------------------------------------------- sorting
  //
  // The chip itself is a plain hx-get link built server-side (files_pane.html
  // already knows the next sort+dir for every key -- see _sort_chip_options in
  // ui.py) -- htmx does the actual request and swap. This listener only keeps
  // the cookie in step, so a folder click, a rename, a move or an upload's
  // post-refresh -- none of which ask for a specific sort -- land back on
  // whatever was last chosen instead of resetting to "Name".
  root.addEventListener("click", function (e) {
    var chip = e.target.closest("[data-sort-chip]");
    if (!chip) return;
    document.cookie = SORT_COOKIE + "=" + chip.dataset.sortKey + "," + chip.dataset.sortDir +
                      ";path=/;max-age=" + (10 * 365 * 24 * 3600) + ";samesite=lax";
  });

  // Escape clears the filter before it closes anything else -- when a filter
  // is active that is nearly always what it was meant for. On `document`,
  // not `root`: the input lives in the page header now, outside root.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var input = e.target.closest("[data-files-filter]");
    if (!input || !input.value) return;
    e.stopPropagation();
    input.value = "";
    filterTerm = "";
    applyFilter();
  });

  // "/" focuses the filter, the same key every list-heavy app uses for it.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
    var tag = (document.activeElement || {}).tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    var input = document.querySelector("[data-files-filter]");
    if (!input) return;
    e.preventDefault();
    input.focus();
  });

  // ------------------------------------------------------------ select mode
  //
  // Checkboxes to move/delete/zip several files at once. Selection is
  // client-only and transient -- reset in the htmx:afterSwap handler below on
  // every #files-pane swap (navigation, a plain write, a batch move or
  // delete's own re-render all swap the pane, and a path selected in a
  // folder you already left is not a selection worth keeping).
  //
  // Scoped to the ACTIVE column only: that is the one column whose filter and
  // keyboard already work this way (see ancestor columns dimmed in app.css,
  // and _files_context's own "only the last one takes the filter, the
  // keyboard and the drop" comment in ui.py) -- an ancestor column showing a
  // different folder is not part of "the current selection" by the same
  // reasoning the filter box already applies to it.

  var selectMode = false;
  var selected = Object.create(null);    // path -> true
  var selectedOrder = [];                // insertion order: shift-range needs it, so do the batch requests
  var lastSelectPath = null;             // anchor for a shift-click range

  function batchBar() { return root.querySelector("[data-files-batch-bar]"); }

  function updateBatchBar() {
    var bar = batchBar();
    if (!bar) return;
    var n = selectedOrder.length;
    bar.hidden = n === 0;
    var label = bar.querySelector("[data-files-batch-count]");
    if (label) label.textContent = n + (n === 1 ? " selected" : " selected");
  }

  function setEntrySelected(entry, on) {
    var path = entry.dataset.path;
    if (!path) return;
    entry.classList.toggle("is-selected", on);
    var box = entry.querySelector("[data-file-select]");
    if (box) box.checked = on;
    if (on && !selected[path]) {
      selected[path] = true;
      selectedOrder.push(path);
    } else if (!on && selected[path]) {
      delete selected[path];
      var idx = selectedOrder.indexOf(path);
      if (idx !== -1) selectedOrder.splice(idx, 1);
    }
    updateBatchBar();
  }

  function toggleEntrySelected(entry) {
    setEntrySelected(entry, !entry.classList.contains("is-selected"));
  }

  function clearSelection() {
    root.querySelectorAll(".file-entry.is-selected").forEach(function (entry) {
      setEntrySelected(entry, false);
    });
    lastSelectPath = null;
    updateBatchBar();
  }

  // Range-select reads the rows in DOM order, filtered to what the CURRENT
  // filter is showing -- shift-clicking past rows a filter hid would select
  // things the person can't see and didn't ask for.
  function rangeSelectTo(entry) {
    var column = entry.closest(".files-column.is-active");
    if (!column || !lastSelectPath) { toggleEntrySelected(entry); return; }
    var rows = rowsOf(column).filter(function (r) { return !r.hidden; });
    var fromIdx = rows.findIndex(function (r) { return r.dataset.path === lastSelectPath; });
    var toIdx = rows.indexOf(entry);
    if (fromIdx === -1 || toIdx === -1) { toggleEntrySelected(entry); return; }
    var lo = Math.min(fromIdx, toIdx), hi = Math.max(fromIdx, toIdx);
    for (var i = lo; i <= hi; i++) setEntrySelected(rows[i], true);
  }

  function setSelectMode(on) {
    selectMode = on;
    var p = pane();
    if (p) p.classList.toggle("is-selecting", on);
    var toggle = root.querySelector("[data-files-select-toggle]");
    if (toggle) {
      toggle.classList.toggle("is-on", on);
      toggle.textContent = on ? "Cancel" : "Select";
    }
    if (!on) clearSelection();
  }

  root.addEventListener("click", function (e) {
    if (e.target.closest("[data-files-select-toggle]")) { setSelectMode(!selectMode); return; }
    if (e.target.closest("[data-files-batch-clear]")) { clearSelection(); return; }
  });

  root.addEventListener("click", function (e) {
    if (!e.target.closest("[data-files-batch-zip]")) return;
    if (!selectedOrder.length) return;
    var params = new URLSearchParams();
    selectedOrder.forEach(function (p) { params.append("path", p); });
    if (currentHost()) params.set("host", currentHost());
    // A plain navigation, same as the context menu's own Download item --
    // Content-Disposition: attachment turns this into a save-file prompt
    // rather than actually leaving the page.
    window.location.href = "/ui/files/zip?" + params.toString();
  });

  root.addEventListener("click", function (e) {
    if (!e.target.closest("[data-files-batch-delete]")) return;
    if (!selectedOrder.length) return;
    var params = new URLSearchParams();
    params.set("action", "delete");
    params.set("count", String(selectedOrder.length));
    params.set("host", currentHost());
    window.htmx.ajax("GET", "/ui/files/prompt?" + params.toString(), {
      target: "#files-modal", swap: "innerHTML",
    });
  });

  // The confirm dialog's own submit is bound on `document`, not `root`:
  // #files-modal is #files-root's SIBLING in section_files.html, not its
  // descendant, so nothing delegated from root ever sees a click inside it
  // (same reason the prompt-cancel/backdrop listeners below are on document
  // too). It reads selectedOrder at click time rather than the dialog
  // carrying a baked-in hx-vals the way every other prompt submit here does,
  // because the server was never told what is selected -- see
  // files_prompt.html's own comment on this button.
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-files-batch-delete-submit]")) return;
    if (!selectedOrder.length) return;
    var values = { host: currentHost() };
    values.path = selectedOrder.length === 1 ? selectedOrder[0] : selectedOrder.slice();
    window.htmx.ajax("POST", "/ui/files/delete", {
      target: "#files-pane", swap: "outerHTML", values: values,
    });
    closePrompt();
  });

  // Capture phase, deliberately -- the same "topmost wins" shape palette.js
  // uses for Escape against a note's own bubble-phase handler (grep either
  // file for "capture phase" for the fuller argument). The conflict here is a
  // CLICK, not a keystroke: every row already has an hx-get or href wired
  // directly onto it, and htmx's own click listener sits on that same
  // element, in the bubble phase. A plain bubble-phase listener added here on
  // `root` would lose that race -- a target's own listeners always run before
  // an ancestor's bubble-phase listener gets a turn -- and a folder row would
  // navigate AND toggle in response to one click. Registering with
  // capture:true runs before the event ever reaches the row, so
  // stopPropagation here keeps it from reaching htmx, or the plain href, at
  // all.
  root.addEventListener("click", function (e) {
    if (!selectMode) return;
    var entry = e.target.closest(".file-entry");
    if (!entry || entry.classList.contains("is-up") || !entry.dataset.path) return;
    // A click that landed on the checkbox itself is the one case that must
    // NOT call preventDefault(). Two things are true about a checkbox nested
    // inside an <a>: clicking it directly never also navigates the anchor --
    // a native click picks ONE activation target, and an element that is
    // itself activatable (the checkbox) wins over an activatable ancestor --
    // so there is nothing here for preventDefault() to suppress. But calling
    // it anyway is not a no-op: per spec a checkbox's OWN click toggles
    // `checked` in a "pre-click activation" step that runs before ANY
    // listener does, including this one, and if the click ends up
    // defaultPrevented, that toggle is silently UNDONE once every listener
    // has run -- after setEntrySelected below has already set `checked`
    // itself, which is exactly what was clobbering it. stopPropagation()
    // alone is enough to keep htmx's own click listener on the row from
    // ever seeing the click.
    var onCheckbox = e.target.matches("[data-file-select]");
    if (!onCheckbox) e.preventDefault();
    e.stopPropagation();
    if (e.shiftKey) rangeSelectTo(entry);
    else toggleEntrySelected(entry);
    lastSelectPath = entry.dataset.path;
  }, true);

  // Choosing anything from the overflow menu closes it. <details> has no
  // notion of "an item was picked".
  root.addEventListener("click", function (e) {
    if (!e.target.closest(".files-menu")) return;
    if (e.target.matches("input")) return;   // the checkbox stays put
    var open = root.querySelector(".files-more[open]");
    if (open) open.open = false;
  });

  root.addEventListener("click", function (e) {
    if (!e.target.closest("[data-files-upload-folder]")) return;
    var input = root.querySelector("[data-files-dir-input]");
    if (input) input.click();
  });

  // ----------------------------------------------------------- context menu

  // Built once and moved, not rebuilt per click: rebuilding means the menu
  // that is currently open is a different element from the one the
  // outside-click handler was bound against.
  var menu = null;

  function buildMenu() {
    if (menu) return menu;
    menu = document.createElement("div");
    menu.className = "ctx-menu";
    menu.setAttribute("role", "menu");
    menu.hidden = true;
    // On body, not in the pane: the pane's own overflow would clip a menu
    // opened near its edge, and an htmx swap of the pane would delete the menu
    // out from under the click that opened it.
    document.body.appendChild(menu);
    return menu;
  }

  function addItem(m, label, handler, cls) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ctx-item" + (cls ? " " + cls : "");
    b.setAttribute("role", "menuitem");
    b.textContent = label;
    b.addEventListener("click", function () {
      closeMenu();
      handler();
    });
    m.appendChild(b);
  }

  function closeMenu() {
    if (menu) { menu.hidden = true; menu.innerHTML = ""; }
  }

  // `folderPath` is for the actions that make something NEW: those act on a
  // folder rather than on an entry, and the folder is whichever column was
  // right-clicked, which on a three-column screen is often not the active one.
  function prompt_(action, entry, folderPath) {
    var params = new URLSearchParams();
    params.set("action", action);
    params.set("path", entry ? entry.dataset.path
      : (folderPath != null ? folderPath : currentPath()));
    params.set("host", currentHost());
    if (entry) {
      params.set("name", entry.dataset.name || "");
      params.set("is_dir", entry.dataset.isDir || "0");
    }
    window.htmx.ajax("GET", "/ui/files/prompt?" + params.toString(), {
      target: "#files-modal", swap: "innerHTML",
    });
  }

  // Same copy ladder as notes.js's note-id chip (the data-note-link IIFE) and
  // bookmarks.js's [data-bm-copy]: the async clipboard API needs a secure
  // context, this dashboard is plain HTTP on the LAN and never getting a
  // certificate, so execCommand("copy") through an off-screen textarea is the
  // path that actually runs. No window.prompt on total failure here either
  // (see notes.js's comment on why) -- the menu item is already gone by the
  // time either promise settles, so there is no tile left to flash "copied"
  // into and a toast is the only feedback that still makes sense.
  function copyFileLink(entry) {
    var url = location.origin + "/files?path=" + encodeURIComponent(entry.dataset.path) +
      (currentHost() ? "&host=" + encodeURIComponent(currentHost()) : "");

    function manual() {
      var box = document.createElement("textarea");
      box.value = url;
      box.setAttribute("readonly", "");
      box.style.position = "fixed";
      box.style.top = "-1000px";
      document.body.appendChild(box);
      box.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      box.remove();
      toast(ok ? "Link copied" : "Couldn't copy — the link is " + url);
    }

    var done = null;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        done = navigator.clipboard.writeText(url);
      }
    } catch (err) { done = null; }

    if (done && done.then) {
      done.then(function () { toast("Link copied"); }, manual);
      return;
    }
    manual();
  }

  function openMenu(entry, x, y) {
    var m = buildMenu();
    m.innerHTML = "";
    var isDir = entry.dataset.isDir === "1";
    var isZip = entry.dataset.isZip === "1";

    // First in the menu, and offered for a folder as readily as a file: a
    // link back into Files at this path is a read, not a mutation, so unlike
    // everything below it this needs no readOnly() gate.
    addItem(m, "Copy a link", function () { copyFileLink(entry); });

    // Right-click is how a touchpad or a phone starts a selection without
    // hunting for the Select button first -- same reasoning as long-press
    // opening this same menu below. Not gated by readOnly(): selecting is
    // client-only state, not a write.
    addItem(m, "Select", function () {
      if (!selectMode) setSelectMode(true);
      setEntrySelected(entry, true);
      lastSelectPath = entry.dataset.path;
    });

    if (!isDir && window.lifedash.TEXT_ATTACHMENT_EXT[fileExt(entry)]) {
      // Same overlay notes.js opens for an attachment chip -- see
      // fileview.js's own header for why this is shared rather than a
      // second implementation. Offered for a read-only share too: the
      // overlay's Edit affordance is what's gated on readOnly(), not
      // whether the file can be looked at.
      addItem(m, "Preview", function () { openNasFileViewer(entry); });
    }
    if (!isDir) {
      addItem(m, "Download", function () {
        window.location.href = "/ui/files/download?path=" +
          encodeURIComponent(entry.dataset.path) +
          "&host=" + encodeURIComponent(currentHost());
      });
    }
    if (isZip && !readOnly()) {
      addItem(m, "Extract here", function () {
        window.htmx.ajax("POST", "/ui/files/unzip", {
          target: "#files-pane", swap: "outerHTML",
          values: { path: entry.dataset.path, host: currentHost() },
        });
      });
    }
    if (isDir) {
      addItem(m, "Pin to shortcuts", function () {
        window.htmx.ajax("POST", "/ui/files/shortcut", {
          target: "#files-pane", swap: "outerHTML",
          values: { path: entry.dataset.path, label: entry.dataset.name,
                    host: currentHost() },
        });
      });
    }
    if (!readOnly()) {
      addItem(m, "Rename…", function () { prompt_("rename", entry); });
      addItem(m, "Delete", function () { prompt_("delete", entry); }, "is-danger");
    }
    placeMenu(m, x, y);
  }

  // Positioned AFTER it has content, because clamping needs the real size.
  // Opening at the pointer and then discovering the menu runs off the bottom of
  // a phone screen is the whole reason this is measured, not guessed.
  function placeMenu(m, x, y) {
    m.hidden = false;
    m.style.left = "0px";
    m.style.top = "0px";
    var box = m.getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(x, window.innerWidth - box.width - 8)) + "px";
    m.style.top = Math.max(8, Math.min(y, window.innerHeight - box.height - 8)) + "px";
    var first = m.querySelector("button");
    if (first) first.focus();
  }

  // The menu for the FOLDER, not for anything in it. Right-clicking the empty
  // area below the files is how every file manager offers "new thing here",
  // and it was previously left to the browser's own menu.
  function openFolderMenu(folderPath, x, y) {
    var m = buildMenu();
    m.innerHTML = "";
    addItem(m, "New folder…", function () { prompt_("mkdir", null, folderPath); });
    addItem(m, "New text file…", function () { prompt_("newfile", null, folderPath); });
    addItem(m, "Upload here…", function () {
      var input = root.querySelector("[data-files-file-input]");
      if (input) input.click();
    });
    placeMenu(m, x, y);
  }

  // Delegated, so it survives every pane swap without rebinding.
  root.addEventListener("contextmenu", function (e) {
    var entry = e.target.closest(".file-entry");
    if (entry && entry.classList.contains("is-up")) return;
    // The empty area of a column counts as "this folder". Right-clicking the
    // toolbar or the breadcrumb still gets the browser's own menu, where
    // Reload and Paste are the useful ones.
    var column = e.target.closest(".files-column");
    if (!entry && !column) return;
    e.preventDefault();
    if (entry) openMenu(entry, e.clientX, e.clientY);
    else openFolderMenu(column.dataset.columnPath || "", e.clientX, e.clientY);
  });

  // Long-press is the only way to reach this on a phone, and this dashboard
  // gets opened on a phone constantly.
  var touchTimer = null;
  var touchStart = null;

  root.addEventListener("touchstart", function (e) {
    var entry = e.target.closest(".file-entry");
    if (!entry || entry.classList.contains("is-up")) return;
    var touch = e.touches[0];
    touchStart = { x: touch.clientX, y: touch.clientY };
    touchTimer = setTimeout(function () {
      touchTimer = null;
      openMenu(entry, touchStart.x, touchStart.y);
    }, 500);
  }, { passive: true });

  function cancelTouch() {
    if (touchTimer) { clearTimeout(touchTimer); touchTimer = null; }
  }
  root.addEventListener("touchmove", function (e) {
    if (!touchTimer || !touchStart) return;
    var touch = e.touches[0];
    if (Math.abs(touch.clientX - touchStart.x) > 10 ||
        Math.abs(touch.clientY - touchStart.y) > 10) cancelTouch();
  }, { passive: true });
  root.addEventListener("touchend", cancelTouch);
  root.addEventListener("touchcancel", cancelTouch);

  document.addEventListener("click", function (e) {
    if (menu && !menu.hidden && !e.target.closest(".ctx-menu")) closeMenu();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    // Select mode only gives up the keystroke when nothing else was above it
    // -- checked BEFORE closing either overlay, since closeMenu/closePrompt
    // below would otherwise always report "nothing was open" a line later.
    // No capture-phase listener needed here (contrast the click listener
    // select mode registers above, and palette.js's own Escape handler): this
    // is the one existing place both the context menu and the prompt modal
    // already react to Escape, so extending it is enough -- there is nothing
    // to race.
    var menuWasOpen = !!(menu && !menu.hidden);
    var modal = document.getElementById("files-modal");
    var promptWasOpen = !!(modal && modal.innerHTML.trim());
    closeMenu();
    closePrompt();
    if (!menuWasOpen && !promptWasOpen && selectMode) setSelectMode(false);
  });
  window.addEventListener("scroll", closeMenu, true);
  window.addEventListener("resize", closeMenu);
  document.body.addEventListener("htmx:beforeSwap", closeMenu);

  // ----------------------------------------------------------------- prompt

  function closePrompt() {
    var modal = document.getElementById("files-modal");
    if (modal) modal.innerHTML = "";
  }

  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-files-prompt-cancel]")) { closePrompt(); return; }
    // Only a click that lands on the backdrop itself, not one that bubbled up
    // from inside the panel.
    var backdrop = e.target.closest("[data-files-prompt]");
    if (backdrop && e.target === backdrop) closePrompt();
  });

  // The prompt's own submit re-renders #files-pane, so the dialog has to be
  // dismissed by hand afterwards -- htmx only ever touches its target.
  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (!e.detail || !e.detail.target || e.detail.target.id !== "files-pane") return;
    closePrompt();
    // Selection belongs to the pane instance it was made in -- an outerHTML
    // swap destroys that instance whether the swap was a navigation, a plain
    // write, or a batch move/delete's own re-render, and in every one of
    // those cases the selection it acted on (or the one you'd have been
    // looking at in the folder you just left) is not worth keeping. The new
    // pane already renders "Select"/not-selecting/the batch bar hidden by
    // default, so there is nothing to reset in the DOM, only in this state.
    selectMode = false;
    selected = Object.create(null);
    selectedOrder = [];
    lastSelectPath = null;
    // The filter box lives OUTSIDE #files-pane now (section_files.html's
    // page-header), so this swap never touches it or clears what's typed in
    // it -- and leaving stale-looking, unfiltered rows under an un-cleared
    // box would be worse than what it replaces. filterTerm is deliberately
    // NOT reset here: applyFilter() below re-runs it against whatever rows
    // the new pane just brought in, so a filter typed before a sort click or
    // a folder click is still narrowing the list after one. The show-hidden
    // preference gets the same treatment for the same reason -- both are
    // "how you like to look at things", not "which folder you're in", and
    // resetting either on every navigation would be maddening. Sort needs no
    // equivalent here at all: it is rendered server-side from the cookie or
    // an explicit ?sort=, so the swapped-in pane already reflects it without
    // any client-side reapplying.
    var hidden = root.querySelector("[data-files-show-hidden]");
    if (hidden && showHiddenPreference) {
      hidden.checked = true;
      var pane = document.getElementById("files-pane");
      if (pane) pane.classList.add("show-hidden");
    }
    applyFilter();
  });

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter") return;
    var input = e.target.closest("[data-files-prompt-input]");
    if (!input) return;
    e.preventDefault();
    var submit = document.querySelector("[data-files-prompt-submit]");
    if (submit) submit.click();
  });

  // Focus the input as soon as the dialog lands, so a rename is type-and-enter.
  // The dialog itself opts into app.js's generic [data-focus-trap] here in JS,
  // not in files_prompt.html -- files.js is the only file this slice owns,
  // and the attribute works identically whichever side adds it, same as the
  // note modal and the help drawer already use it (see app.js ~590). It also
  // gets Tab trapping and focus-restore-to-opener on close for free the
  // moment the attribute lands: app.js watches the whole body with a
  // MutationObserver, not just htmx swaps.
  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (!e.detail || !e.detail.target || e.detail.target.id !== "files-modal") return;
    var backdrop = document.querySelector("#files-modal [data-files-prompt]");
    if (backdrop) {
      backdrop.setAttribute("data-focus-trap", "");
      backdrop.setAttribute("role", "dialog");
      backdrop.setAttribute("aria-modal", "true");
      var titleEl = backdrop.querySelector(".files-prompt-title");
      if (titleEl) {
        if (!titleEl.id) titleEl.id = "files-prompt-title";
        backdrop.setAttribute("aria-labelledby", titleEl.id);
      }
    }
    // Don't focus the input here: app.js's own MutationObserver reacts to
    // the same swap and moves focus to the panel's first control (the input,
    // for rename/new-folder) as part of opening the trap. Focusing it
    // ourselves first would make app.js read the input itself as the
    // "opener" to return focus to on close, instead of whatever button
    // actually opened this dialog. Queue the selection for the microtask
    // after that -- MutationObserver callbacks run as a microtask, and this
    // one is queued after the mutation the swap above already made.
    Promise.resolve().then(function () {
      var input = document.querySelector("[data-files-prompt-input]");
      if (input && document.activeElement === input) input.select();
    });
  });

  root.addEventListener("click", function (e) {
    // Pin/rename: a chip carries its own path, the toolbar button means "the
    // folder I am looking at".
    var pin = e.target.closest("[data-files-pin]");
    if (pin) {
      var params = new URLSearchParams();
      params.set("action", "pin");
      params.set("path", pin.dataset.pinPath || currentPath());
      params.set("name", pin.dataset.pinLabel || "");
      window.htmx.ajax("GET", "/ui/files/prompt?" + params.toString(), {
        target: "#files-modal", swap: "innerHTML",
      });
      return;
    }
    if (e.target.closest("[data-files-new-folder]")) { prompt_("mkdir", null); return; }
    if (e.target.closest("[data-files-upload]")) {
      var input = root.querySelector("[data-files-file-input]");
      if (input) input.click();
    }
  });

  root.addEventListener("change", function (e) {
    var input = e.target.closest("[data-files-file-input], [data-files-dir-input]");
    if (!input || !input.files || !input.files.length) return;
    var items = Array.prototype.map.call(input.files, function (f) {
      return { file: f, path: f.webkitRelativePath || f.name };
    });
    input.value = "";
    upload(items);
  });

  // What the server learned from the NAS, carried on the pane. The buttons are
  // already gone from a read-only share; this covers the ways in that are not
  // buttons -- the context menu and a dropped file -- so the answer is the same
  // whichever way you try it.
  function readOnly() {
    var p = pane();
    return !!(p && p.hasAttribute("data-files-read-only"));
  }

  // -------------------------------------------------------------- preview
  //
  // The same overlay notes.js opens for an attachment chip (fileview.js) --
  // this page loads that file too (see section_files.html and
  // tests/test_phase50_speed.py's _NEEDS), so there is exactly one
  // implementation of the highlighted preview/edit surface, not two.
  function fileExt(entry) {
    var m = (entry.dataset.name || "").match(/\.([a-zA-Z0-9]+)$/);
    return m ? m[1].toLowerCase() : "";
  }

  function openNasFileViewer(entry) {
    var path = entry.dataset.path;
    var host = currentHost();
    var qs = "path=" + encodeURIComponent(path) + "&host=" + encodeURIComponent(host);

    window.lifedashFileView.open({
      name: entry.dataset.name || "",
      ext: fileExt(entry),
      // Gated on the share's own read-only state, not on this file in
      // particular -- the server refuses a save on a read-only share with a
      // 403 regardless, this only decides whether to offer the button.
      editable: !readOnly(),
      getPreviewUrl: function () { return "/ui/files/preview?" + qs; },
      // Raw source for editing: the same download route a plain "Download"
      // click uses. Its Content-Disposition only matters to a real browser
      // navigation -- a fetch() reads the body regardless -- so there is no
      // second "give me the raw bytes" route to keep in step with this one.
      getRawUrl: function () { return "/ui/files/download?" + qs; },
      onSave: function (text) {
        // A write, saved IN PLACE (see /ui/files/preview's POST docstring for
        // why this route, unlike /ui/media's, never mints a new name). Same
        // cross-origin guard every other files write goes through: the
        // HX-Request header is what _files_guard checks for.
        return fetch("/ui/files/preview", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
          body: new URLSearchParams({ path: path, host: host, content: text }).toString(),
        }).then(function (r) { return r.ok ? r.json() : Promise.reject(new Error(r.status)); });
      },
    });
  }

  // --------------------------------------------------------- image viewer
  //
  // Kept in FILES.js rather than reusing notes.js's own image lightbox
  // (window-scoped `lightbox` var there): that one opens for an <img> already
  // sitting inside a note body, this one opens for a NAS row that has never
  // been fetched yet -- the two have no DOM in common to hand off, and
  // notes.js isn't loaded on this page at all (see tests/test_phase50_speed.py's
  // _NEEDS). Same CSS classes as that lightbox (.lightbox-backdrop and its
  // children, in app.css) so the two read as the same control to look at,
  // just two small independent instances of it -- exactly the "closed
  // vocabulary shared by the renderer, not by every JS file that draws it"
  // shape fileview.js's own header describes for the preview overlay.
  var IMAGE_EXT = { jpg: 1, jpeg: 1, png: 1, gif: 1, webp: 1 };

  function isImageEntry(entry) {
    return entry.dataset.isDir !== "1" && !entry.classList.contains("is-link") &&
      !!IMAGE_EXT[fileExt(entry)];
  }

  var imageViewer = null;

  function closeImageViewer() {
    if (!imageViewer) return;
    document.removeEventListener("keydown", imageViewer._onKey, true);
    imageViewer.remove();
    imageViewer = null;
  }

  function paintImageViewer(entries, index) {
    var entry = entries[index];
    var qs = "path=" + encodeURIComponent(entry.dataset.path) +
      "&host=" + encodeURIComponent(currentHost());
    imageViewer.querySelector(".lightbox-img").src = "/ui/files/download?" + qs;
    // The filename, not alt text -- a NAS file has no alt to carry, and the
    // caption's whole job here (feature 4) is "which file am I looking at".
    imageViewer.querySelector(".lightbox-caption").textContent = entry.dataset.name || "";
    var multi = entries.length > 1;
    imageViewer.querySelector(".lightbox-prev").hidden = !multi;
    imageViewer.querySelector(".lightbox-next").hidden = !multi;
  }

  function openImageViewer(entries, index) {
    closeImageViewer();
    var backdrop = document.createElement("div");
    backdrop.className = "lightbox-backdrop";
    backdrop.innerHTML =
      '<button type="button" class="lightbox-close" aria-label="Close image">&times;</button>' +
      '<button type="button" class="lightbox-prev" aria-label="Previous image">&#8249;</button>' +
      '<button type="button" class="lightbox-next" aria-label="Next image">&#8250;</button>' +
      '<div class="lightbox-frame">' +
      '<img class="lightbox-img" alt="">' +
      '<div class="lightbox-caption"></div>' +
      '</div>';
    document.body.appendChild(backdrop);
    imageViewer = backdrop;
    paintImageViewer(entries, index);

    function step(delta) {
      index = (index + delta + entries.length) % entries.length;
      paintImageViewer(entries, index);
    }

    // Capture phase for the same "topmost wins" reason as fileview.js's own
    // onKey and notes.js's lightbox: whatever else on this page is listening
    // for Escape on `document` (the context menu, the prompt modal) was
    // registered first, and only capture runs ahead of bubble-phase
    // listeners regardless of registration order.
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeImageViewer(); return; }
      if (entries.length < 2) return;
      if (e.key === "ArrowLeft") step(-1);
      else if (e.key === "ArrowRight") step(1);
    }
    backdrop._onKey = onKey;
    document.addEventListener("keydown", onKey, true);

    // A plain click-on-the-backdrop-itself check, deliberately NOT the
    // down-then-up tracking fileview.js's/notes.js's own wireBackdropClose
    // use. This page has its own hard rule (see
    // test_phase80_files_fixes.py's own guard test) that no listener for
    // either of the two DOM events that precede a click may exist anywhere
    // in this file, because one very nearly broke native HTML5 drag-and-drop
    // initiation here once already -- see this file's own header comment on
    // "drag to move". A plain image with no selectable text has nothing for
    // a down/up distinction to guard against in the first place.
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) closeImageViewer();
    });
    backdrop.querySelector(".lightbox-close").addEventListener("click", closeImageViewer);
    backdrop.querySelector(".lightbox-prev").addEventListener("click", function () { step(-1); });
    backdrop.querySelector(".lightbox-next").addEventListener("click", function () { step(1); });
  }

  // A click on an image row opens the viewer instead of downloading it --
  // the href is still a plain /ui/files/download link underneath (a browser
  // with JS disabled, or a middle-click/open-in-new-tab, still gets the
  // file). Bubble phase, registered after the select-mode listener above:
  // that one runs in CAPTURE and calls stopPropagation() the moment
  // selectMode is on, so this never even fires while selecting -- a click on
  // an image row in select mode toggles its checkbox, exactly like every
  // other row.
  root.addEventListener("click", function (e) {
    var entry = e.target.closest(".file-entry");
    if (!entry || !isImageEntry(entry)) return;
    e.preventDefault();
    var column = entry.closest(".files-column");
    var images = rowsOf(column).filter(isImageEntry);
    var index = images.indexOf(entry);
    if (index === -1) { images = [entry]; index = 0; }
    openImageViewer(images, index);
  });

  // ------------------------------------------------------------ drag to move
  //
  // A row can be dropped on a directory row (a child at the same level -- any
  // folder shown in any column, not just the one the drag started in) or on
  // the up arrow / a breadcrumb (an ancestor). A custom mimetype keeps this
  // from ever being confused with the OS-file drop below: that one only ever
  // reacts to a dataTransfer type of "Files", which a row dragged from inside
  // this page never carries, and this one only ever reacts to MOVE_TYPE,
  // which a file dragged in from the Finder never carries either. Same
  // "true" gate as the touch long-press: draggable="true" is on every row in
  // the markup regardless of input type, but real touches never fire HTML5
  // drag events at all, so this is desktop-only for free.
  var MOVE_TYPE = "text/lifedash-path";
  // A batch payload is this prefix plus a JSON array of paths. Safe to tell
  // apart from a single plain path with a substring check: ':' is one of the
  // characters nas.normalize_rel's check_component refuses in any real path
  // component (app/services/nas.py's _ILLEGAL_CHARS), so no dragged row's
  // own path can ever start with it.
  var MOVE_BATCH_PREFIX = "lifedash-batch:";
  var dropTargetEl = null;

  function clearDropTarget() {
    if (dropTargetEl) dropTargetEl.classList.remove("is-drop-target");
    dropTargetEl = null;
  }

  function isInternalDrag(e) {
    return !!(e.dataTransfer &&
      Array.prototype.indexOf.call(e.dataTransfer.types, MOVE_TYPE) !== -1);
  }

  // The directory this drag would land in, if `target` (or an ancestor of it)
  // is something that accepts a drop -- null otherwise. A file row, a link
  // row, and the row currently being dragged are all not drop targets: only
  // a real, writable-looking folder is.
  function moveTargetEl(target) {
    var entry = target.closest(".file-entry");
    if (entry) {
      if (entry.dataset.isDir !== "1" || entry.classList.contains("is-link")) return null;
      return entry;
    }
    return target.closest("[data-drop-path]");
  }

  function moveTargetPath(el) {
    if (el.classList.contains("file-entry")) return el.dataset.path || "";
    return el.dataset.dropPath || "";
  }

  root.addEventListener("dragstart", function (e) {
    var entry = e.target.closest(".file-entry");
    if (!entry || readOnly()) return;
    var path = entry.dataset.path || "";
    if (!path) return;   // the configured root itself is never a row
    // The dragged row carries the WHOLE selection only when it is itself
    // part of one that has more than one item -- dragging a row that isn't
    // selected, or a lone selected row, still moves just that one row, same
    // as before select mode existed.
    var batch = selectMode && selected[path] && selectedOrder.length > 1
      ? selectedOrder : null;
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      try {
        e.dataTransfer.setData(MOVE_TYPE, batch ? MOVE_BATCH_PREFIX + JSON.stringify(batch) : path);
      } catch (err) { /* ignored */ }
      // Kept for anything reading the drag from outside this page; this app
      // never reads it back, only MOVE_TYPE.
      e.dataTransfer.setData("text/plain", batch ? batch.join("\n") : path);
    }
    entry.classList.add("is-dragging");
  });

  root.addEventListener("dragover", function (e) {
    if (!isInternalDrag(e)) return;
    var el = moveTargetEl(e.target);
    if (!el) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
    if (el !== dropTargetEl) {
      clearDropTarget();
      el.classList.add("is-drop-target");
      dropTargetEl = el;
    }
  });

  root.addEventListener("dragleave", function (e) {
    // relatedTarget, not e.target: the row has child spans (icon, name,
    // meta), and moving between two of them fires a leave-then-enter pair
    // that would otherwise flicker the highlight the whole time the pointer
    // drifts across one row -- the same flicker the upload veil's depth
    // counter above exists to avoid, solved here without one because a
    // single "am I still inside the same element" check is enough.
    if (dropTargetEl && !dropTargetEl.contains(e.relatedTarget)) clearDropTarget();
  });

  root.addEventListener("dragend", function (e) {
    var entry = e.target.closest(".file-entry");
    if (entry) entry.classList.remove("is-dragging");
    clearDropTarget();
  });

  root.addEventListener("drop", function (e) {
    if (!isInternalDrag(e)) return;
    var el = moveTargetEl(e.target);
    if (!el) return;
    e.preventDefault();
    clearDropTarget();

    var raw = (e.dataTransfer.getData(MOVE_TYPE) || e.dataTransfer.getData("text/plain") || "").trim();
    if (!raw) return;
    var srcs;
    if (raw.indexOf(MOVE_BATCH_PREFIX) === 0) {
      try { srcs = JSON.parse(raw.slice(MOVE_BATCH_PREFIX.length)); } catch (err) { srcs = null; }
      if (!Array.isArray(srcs) || !srcs.length) return;
    } else {
      srcs = [raw];
    }
    var dest = moveTargetPath(el);

    // Onto itself, or onto the folder that already contains it: both are
    // exactly where the row already is, so it drops out of the batch rather
    // than asking the server to say so for that one item. A single-item drag
    // that fails this check is now an empty batch, same as the plain `return`
    // the pre-batch version of this handler had here.
    srcs = srcs.filter(function (src) {
      var srcParent = src.indexOf("/") === -1 ? "" : src.slice(0, src.lastIndexOf("/"));
      return dest !== src && dest !== srcParent;
    });
    if (!srcs.length) return;

    var values = { dest: dest, host: currentHost() };
    // A single path is sent exactly as the route looked before batching --
    // one `path` field, not a one-element array -- so the wire format for the
    // common case (drag one row, not in select mode) is unchanged.
    values.path = srcs.length === 1 ? srcs[0] : srcs;

    window.htmx.ajax("POST", "/ui/files/move", {
      target: "#files-pane", swap: "outerHTML", values: values,
    });
  });

  // ------------------------------------------------------------------ drops

  // Depth counter rather than a bare class toggle: dragging over a child fires
  // dragleave on the parent, and the naive version flickers the entire time
  // the pointer is moving.
  var depth = 0;

  function showVeil(on) {
    var p = pane();
    if (p) p.classList.toggle("is-dropping", on);
    if (!on) depth = 0;
  }

  root.addEventListener("dragenter", function (e) {
    if (!e.dataTransfer || readOnly()) return;
    if (Array.prototype.indexOf.call(e.dataTransfer.types, "Files") === -1) return;
    e.preventDefault();
    depth += 1;
    showVeil(true);
  });
  root.addEventListener("dragover", function (e) {
    if (e.dataTransfer &&
        Array.prototype.indexOf.call(e.dataTransfer.types, "Files") !== -1) {
      e.preventDefault();
    }
  });
  root.addEventListener("dragleave", function () {
    depth -= 1;
    if (depth <= 0) showVeil(false);
  });
  root.addEventListener("dragend", function () { showVeil(false); });

  root.addEventListener("drop", function (e) {
    if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
    e.preventDefault();
    showVeil(false);
    // Dropped on a share the NAS has already refused a write on. Uploading it
    // file by file to watch each one fail is a slower way of saying this.
    if (readOnly()) {
      toast("This share is read-only -- nothing can be uploaded to it.");
      return;
    }

    // The DataTransferItemList is emptied the moment this event finishes
    // dispatching, so entries have to be pulled out SYNCHRONOUSLY. Anything
    // read after the first await is null, and the failure looks like "folders
    // don't work" rather than like a bug.
    var entries = [];
    var items = e.dataTransfer.items;
    if (items && items.length && items[0].webkitGetAsEntry) {
      for (var i = 0; i < items.length; i++) {
        var entry = items[i].webkitGetAsEntry();
        if (entry) entries.push(entry);
      }
    }

    if (!entries.length) {
      upload(Array.prototype.map.call(e.dataTransfer.files, function (f) {
        return { file: f, path: f.name };
      }));
      return;
    }

    var collected = [];
    entries.reduce(function (chain, entry) {
      return chain.then(function () { return walkEntry(entry, "", collected); });
    }, Promise.resolve()).then(function () { upload(collected); });
  });

  // readEntries() hands back a BATCH, not the whole directory (Chrome returns
  // 100 at a time). Calling it once is how a 300-file folder uploads 100 files
  // and reports success.
  function readAllEntries(reader) {
    return new Promise(function (resolve, reject) {
      var all = [];
      (function pump() {
        reader.readEntries(function (batch) {
          if (!batch.length) { resolve(all); return; }
          all = all.concat(batch);
          pump();
        }, reject);
      })();
    });
  }

  function walkEntry(entry, prefix, out) {
    if (out.length >= MAX_FILES) return Promise.resolve();
    if (entry.isFile) {
      return new Promise(function (resolve) {
        entry.file(function (file) {
          out.push({ file: file, path: prefix + entry.name });
          resolve();
        }, function () { resolve(); });
      });
    }
    if (!entry.isDirectory) return Promise.resolve();
    return readAllEntries(entry.createReader()).then(function (children) {
      // Sequential: a few thousand simultaneous file handles is a stalled tab.
      return children.reduce(function (chain, child) {
        return chain.then(function () {
          return walkEntry(child, prefix + entry.name + "/", out);
        });
      }, Promise.resolve());
    });
  }

  // ----------------------------------------------------------- upload queue

  // One bar per file, from the shared helper -- see static/uploads.js for why
  // it is XHR and why it hangs off body rather than off this pane.
  function sendOne(item, destPath, destHost) {
    var body = new FormData();
    body.append("path", destPath);
    // Captured when the drop was accepted, not read now: a long upload can
    // outlive the folder it started from, and a queue that reads the current
    // NAS would move the rest of the batch to wherever you browsed next.
    body.append("host", destHost || "");
    body.append("relative_path", item.path);
    body.append("file", item.file, item.file.name);
    // item.handle was created when the drop was accepted, so the row for a
    // file waiting its turn is already on screen.
    return window.lifedashUploads.send(
      "/ui/files/upload", body, item.handle || item.path || item.file.name
    );
  }

  function upload(items) {
    if (!items.length) return;
    if (items.length > MAX_FILES) {
      items = items.slice(0, MAX_FILES);
      toast("Only the first " + MAX_FILES + " files were uploaded.");
    }

    var destPath = currentPath();
    var destHost = currentHost();
    var failures = [];

    // A row per file immediately, queued, so a 40-file drop looks like 40
    // files rather than like the two that happen to be in flight.
    items.forEach(function (item) {
      item.handle = window.lifedashUploads.start(item.path || item.file.name, true);
    });

    var index = 0;
    function next() {
      if (index >= items.length) return Promise.resolve();
      var item = items[index++];
      return sendOne(item, destPath, destHost).then(function (result) {
        // The bar for this file already said so and removed itself; this only
        // collects the failures worth summarising once at the end. A cancel
        // is not a failure -- the row is already gone silently, and the
        // queue just moves on to the next file, same as any other result.
        if (!result.ok && !result.cancelled) failures.push(item.path + ": " + result.error);
        return next();
      });
    }

    // Two at a time. One is needlessly slow on a LAN; more than three saturates
    // a single-worker uvicorn's threadpool with blocking SMB writes and makes
    // the rest of the dashboard unresponsive mid-upload.
    var lanes = [];
    for (var i = 0; i < Math.min(CONCURRENCY, items.length); i++) lanes.push(next());

    Promise.all(lanes).then(function () {
      if (failures.length) {
        toast(failures.length + " file" + (failures.length === 1 ? "" : "s") +
              " didn't upload: " + failures[0]);
      }
      window.htmx.ajax("GET", "/ui/files/list?path=" + encodeURIComponent(destPath) +
                       "&host=" + encodeURIComponent(destHost), {
        target: "#files-pane", swap: "outerHTML",
      });
    });
  }
})();
