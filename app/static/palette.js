// The command palette: Ctrl+K (Cmd+K on macOS) from ANY page. One bare
// input, live results across notes, posts, bookmarks and the app's own fixed
// pages, arrow keys + Enter to open, Escape to close. Loaded on every page
// from base.html -- see tests/test_phase50_speed.py's "shared three" -- so
// the DOM it needs is built here, lazily, rather than shipped in every
// page's own template: a page that never presses Ctrl+K costs one closure
// and nothing else.
//
// Modeled on notes.js's "Link to..." picker (openLinkToPanel and friends):
// same fixed PAGES list for the app's own pages, same debounce-then-discard-
// stale-replies shape for the server half, same arrow-key/is-active walk.
// The one thing that picker didn't need and this does is a GLOBAL open
// shortcut and a GLOBAL Escape that has to win against whatever else might
// be open underneath it -- see onKeyCapture below.
(function () {
  "use strict";

  // Fixed, like notes.js's own LINK_PAGES: these are the pages the app HAS,
  // not a menu that has to track Settings' own configurable sidebar order
  // (see Section rows in bootstrap.py). Home included -- the sidebar omits
  // it (the brand title links there instead) but it is still a page worth
  // jumping to from here.
  var PAGES = [
    { label: "Home", url: "/" },
    { label: "Notes", url: "/notes" },
    { label: "Posts", url: "/posts" },
    { label: "Projects", url: "/projects" },
    { label: "Lists", url: "/lists" },
    { label: "Bookmarks", url: "/bookmarks" },
    { label: "Files", url: "/files" },
    { label: "Weather", url: "/weather" },
    { label: "Settings", url: "/settings" },
  ];

  var KIND_LABEL = {
    note: "note", post: "post", bookmark: "bookmark", page: "page",
    item: "item", project: "project", list: "list",
  };
  var KIND_GROUP = {
    note: "Notes", post: "Posts", bookmark: "Bookmarks",
    item: "Items", project: "Projects", list: "Lists",
  };

  var backdrop = null;
  var input = null;
  var results = null;
  var onKeyCapture = null;
  var debounceTimer = null;
  var seq = 0;
  // This visit's actual page list -- recomputed each time the palette opens
  // (see open() below), not once at load: PAGES above is fixed, but Files is
  // missing from the sidebar entirely on an install with no NAS configured
  // (see ui.py's own nav-building for that gate), and the palette offering a
  // dead link a click away from Ctrl+K is worse than the small cost of
  // re-checking the DOM on every open.
  var visiblePages = PAGES;

  function isOpen() {
    return !!backdrop && !backdrop.hidden;
  }

  function build() {
    if (backdrop) return;

    backdrop = document.createElement("div");
    backdrop.className = "palette-backdrop";
    backdrop.hidden = true;

    var panel = document.createElement("div");
    panel.className = "palette-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-label", "Command palette");

    input = document.createElement("input");
    input.type = "text";
    input.className = "palette-input";
    input.placeholder = "Search notes, posts, bookmarks, pages…";
    input.autocomplete = "off";
    input.spellcheck = false;

    results = document.createElement("div");
    results.className = "palette-results";
    results.setAttribute("role", "listbox");

    panel.appendChild(input);
    panel.appendChild(results);
    backdrop.appendChild(panel);
    document.body.appendChild(backdrop);

    // Only the backdrop itself, not a click bubbling up from the panel --
    // same rule as .file-viewer-backdrop and .files-prompt.
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) close();
    });

    input.addEventListener("input", onInput);
    input.addEventListener("keydown", onKeydown);
  }

  // A page is offered only if the sidebar actually rendered a row for it --
  // Home is special-cased present because it is the brand link at the top of
  // the sidebar (_sidebar.html), not a .nav-link row at all, and every other
  // section already sits behind DOM introspection here rather than a second
  // copy of the "does this device have a NAS configured" (or any future
  // per-install gate) logic plumbed all the way from config into this file.
  // One source of truth -- the sidebar the server just rendered -- beats a
  // second one this script would have to keep in step with it by hand.
  function computeVisiblePages() {
    return PAGES.filter(function (page) {
      if (page.url === "/") return true;
      return !!document.querySelector('.sidebar .nav-link[href="' + page.url + '"]');
    });
  }

  function open() {
    build();
    if (isOpen()) { input.focus(); input.select(); return; }
    visiblePages = computeVisiblePages();
    backdrop.hidden = false;
    input.value = "";
    renderResults([], "");
    input.focus();

    // Capture phase, deliberately -- the same "topmost wins" shape notes.js
    // uses for its attach-pop and file-viewer overlays against the note
    // modal's own bubble-phase Escape handler (see confirmRemoval and
    // buildFileViewer in notes.js, both grep-able for "capture"). A plain
    // bubble-phase listener registered here would lose the registration-
    // order race to that handler whenever a note happens to be open
    // underneath, and Escape would close the note instead of (or as well
    // as) the palette. Capture always runs before any bubble-phase listener
    // regardless of when either was added, which is what makes the palette
    // -- opened last, sitting on top of everything -- the thing that
    // actually eats the keystroke. Registered only while open, and removed
    // in close(): a listener left behind after every Ctrl+K would mean every
    // later Escape press on the page runs through this function for nothing.
    onKeyCapture = function (e) {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      close();
    };
    document.addEventListener("keydown", onKeyCapture, true);
  }

  function close() {
    if (!isOpen()) return;
    backdrop.hidden = true;
    if (onKeyCapture) {
      document.removeEventListener("keydown", onKeyCapture, true);
      onKeyCapture = null;
    }
    // Invalidate anything still in flight so a slow reply from before this
    // close can't paint results into a box nobody can see.
    seq++;
    if (debounceTimer) { clearTimeout(debounceTimer); debounceTimer = null; }
  }

  function matchingPages(query) {
    var lower = query.toLowerCase();
    return visiblePages.filter(function (page) {
      return !lower || page.label.toLowerCase().indexOf(lower) !== -1;
    });
  }

  // textContent only, never innerHTML, for the kind label and the title --
  // a note or post title (or a bookmark name) is content somebody else
  // wrote, not markup, exactly the rule notes.js's own
  // note-link-picker-item follows for the same reason.
  function addItem(kind, label, go) {
    var item = document.createElement("button");
    item.type = "button";
    item.className = "palette-item";

    var kindEl = document.createElement("span");
    kindEl.className = "palette-item-kind";
    kindEl.textContent = KIND_LABEL[kind] || kind;

    var titleEl = document.createElement("span");
    titleEl.className = "palette-item-title";
    titleEl.textContent = label;

    item.appendChild(kindEl);
    item.appendChild(titleEl);
    item.addEventListener("click", function () {
      close();
      go();
    });
    results.appendChild(item);
    return item;
  }

  function addGroup(label) {
    var head = document.createElement("div");
    head.className = "palette-group";
    head.textContent = label;
    results.appendChild(head);
  }

  function renderResults(serverRows, query) {
    results.innerHTML = "";

    var byKind = { note: [], post: [], bookmark: [], item: [], project: [] };
    (serverRows || []).forEach(function (row) {
      if (byKind[row.kind]) byKind[row.kind].push(row);
    });

    ["note", "item", "project", "post", "bookmark"].forEach(function (kind) {
      var rows = byKind[kind];
      if (!rows.length) return;
      addGroup(KIND_GROUP[kind]);
      rows.forEach(function (row) {
        var label = row.title || (kind + " " + row.id);
        if (kind === "bookmark") {
          // A new tab, same as every other bookmark tile on the wall
          // (bookmark_tile.html) and the homepage's own search box
          // (search_results.html) -- opening a bookmark should not navigate
          // this tab away from wherever Ctrl+K was pressed. INFO bookmarks
          // (no url) never reach here: the server already left them out of
          // kind=all, see /ui/search's docstring for why.
          addItem(kind, label, function () {
            window.open(row.url, "_blank", "noopener,noreferrer");
          });
        } else {
          addItem(kind, label, function () {
            window.location.href = row.url;
          });
        }
      });
    });

    var pages = matchingPages(query || "");
    if (pages.length) {
      addGroup("Pages");
      pages.forEach(function (page) {
        addItem("page", page.label, function () {
          window.location.href = page.url;
        });
      });
    }

    if (!results.children.length) {
      var empty = document.createElement("div");
      empty.className = "palette-empty";
      empty.textContent = query
        ? "Nothing matches “" + query + "”."
        : "Nothing to show.";
      results.appendChild(empty);
      return;
    }

    var first = results.querySelector(".palette-item");
    if (first) first.classList.add("is-active");
  }

  function runSearch(query) {
    var mySeq = ++seq;
    fetch("/ui/search?kind=all&format=json&q=" + encodeURIComponent(query))
      .then(function (r) { return r.ok ? r.json() : []; })
      .then(function (rows) {
        if (mySeq !== seq) return;   // a newer keystroke (or a close) already moved on
        renderResults(rows, query);
      })
      .catch(function () {
        if (mySeq !== seq) return;
        renderResults([], query);
      });
  }

  function onInput() {
    if (debounceTimer) { clearTimeout(debounceTimer); debounceTimer = null; }
    var query = input.value.trim();
    if (!query) {
      // Empty query shows the pages list -- the box's resting state, not a
      // search that came back empty -- and there is nothing to fetch, so no
      // debounce and nothing left in flight to race against.
      seq++;
      renderResults([], "");
      return;
    }
    debounceTimer = setTimeout(function () { runSearch(query); }, 150);
  }

  function onKeydown(e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      var items = Array.prototype.slice.call(results.querySelectorAll(".palette-item"));
      if (!items.length) return;
      var active = results.querySelector(".palette-item.is-active");
      var index = items.indexOf(active);
      var next = items[(index + (e.key === "ArrowDown" ? 1 : items.length - 1) + items.length) % items.length];
      if (active) active.classList.remove("is-active");
      next.classList.add("is-active");
      next.scrollIntoView({ block: "nearest" });
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      var activeItem = results.querySelector(".palette-item.is-active");
      if (activeItem) activeItem.click();
    }
    // Escape is handled by the capture-phase listener registered in open(),
    // not here -- see its comment for why that has to be the one place this
    // key is caught.
  }

  // Ctrl+K / Cmd+K, from anywhere on the page. preventDefault fires
  // unconditionally on the combination, whatever currently has focus: there
  // is no reliable way for page script to tell "a browser chrome shortcut
  // (address bar, browser-native search) is about to win this keystroke"
  // apart from "an ordinary keydown a page listener could also want", so the
  // only binding that actually wins every time is one that never asks the
  // question. The palette's own input is a plain <input>, which already
  // satisfies app.js's and files.js's own single-key-shortcut guards (both
  // check tagName for INPUT/TEXTAREA/SELECT before doing anything), so "/"
  // and friends stay quiet while this is open without this file having to
  // coordinate with either of them.
  document.addEventListener("keydown", function (e) {
    if ((e.key || "").toLowerCase() !== "k") return;
    // Inside a rich-text editor (.note-rich, a contenteditable) Ctrl+K is the
    // editor's own "add link": notes.js handles it in capture phase. The
    // palette must not also open, so it stands aside here. Everywhere else the
    // combination is swallowed unconditionally (see above).
    var active = document.activeElement;
    if (active && active.closest && active.closest('[contenteditable="true"]')) return;
    if (!(e.metaKey || e.ctrlKey)) return;
    e.preventDefault();
    if (isOpen()) { input.focus(); input.select(); return; }
    open();
  });
})();
