// The Bookmarks page: filtering, collapsing, copying, and the one editor.
//
// Same shape as notes.js -- an IIFE per concern, delegated listeners on
// document so a wall replaced by htmx needs no re-wiring, and no framework.
(function () {
  "use strict";

  // ------------------------------------------------------------ filtering
  //
  // Over tiles that are already on the page. Nothing is fetched and nothing is
  // debounced: the whole wall is in the DOM, and a wall big enough to need
  // debouncing is a wall too big to scan by eye anyway.
  //
  // Two independent filters share this one pass: the text box (name, category
  // or host) and the "Recently added" chip (added within its window). Both
  // have to pass for a tile to show, same AND a search-then-chip combination
  // would expect.
  (function () {
    // Not persisted anywhere -- reset to off on every fresh render, same as
    // the search box itself starting empty. Module-scope rather than a class
    // on the button alone because the chip's own re-render (a save, a star)
    // would otherwise forget it was on.
    var recentOn = false;

    function apply() {
      var box = document.querySelector("[data-bm-search]");
      var chip = document.querySelector("[data-bm-recent]");
      var q = box ? box.value.trim().toLowerCase() : "";
      var windowSeconds = chip ? (parseInt(chip.dataset.days, 10) || 7) * 86400 : 0;
      var cutoff = Math.floor(Date.now() / 1000) - windowSeconds;
      var anything = false;

      // The server always renders the chip "off" (it has no idea what was
      // clicked before this render existed) -- put the client's own state
      // back onto the fresh node so a chip left on survives a save.
      if (chip) {
        chip.classList.toggle("is-active", recentOn);
        chip.setAttribute("aria-pressed", recentOn ? "true" : "false");
      }

      document.querySelectorAll("[data-bm-group]").forEach(function (group) {
        var shown = 0;
        group.querySelectorAll(".bm-slot").forEach(function (slot) {
          var tile = slot.querySelector(".bm-tile");
          if (!tile) return;
          // Name, category OR host, so typing a heading or a domain both
          // bring back everything under it. All three were lowercased when
          // the page was rendered.
          var textHit = !q
            || (tile.dataset.name || "").indexOf(q) !== -1
            || (tile.dataset.category || "").indexOf(q) !== -1
            || (tile.dataset.host || "").indexOf(q) !== -1;
          var added = parseInt(slot.dataset.added, 10) || 0;
          var recentHit = !recentOn || added >= cutoff;
          var hit = textHit && recentHit;
          slot.hidden = !hit;
          if (hit) shown++;
        });
        // A heading with nothing under it is a heading in the way.
        group.hidden = shown === 0;
        if (shown) anything = true;
      });

      var none = document.querySelector("[data-bm-nomatch]");
      if (none) none.hidden = (!q && !recentOn) || anything;
    }

    document.addEventListener("input", function (e) {
      if (e.target.matches("[data-bm-search]")) apply();
    });
    document.addEventListener("click", function (e) {
      var chip = e.target.closest("[data-bm-recent]");
      if (!chip) return;
      recentOn = !recentOn;
      chip.classList.toggle("is-active", recentOn);
      chip.setAttribute("aria-pressed", recentOn ? "true" : "false");
      apply();
    });
    // The wall is replaced whole on every write, which puts back every tile the
    // filter had hidden -- re-apply so a chip left on stays on through a save.
    document.body.addEventListener("htmx:afterSettle", apply);
    document.addEventListener("DOMContentLoaded", apply);
  })();

  // ----------------------------------------------------------- collapsing
  //
  // Remembered per device, and re-applied after every swap. The app this
  // borrows from forgot which groups were folded on every re-render, which on
  // a page that re-renders when you star something means it never held.
  (function () {
    var KEY = "lifedash_bm_collapsed";

    function collapsed() {
      try {
        var raw = JSON.parse(window.localStorage.getItem(KEY) || "[]");
        return Array.isArray(raw) ? raw : [];
      } catch (err) {
        return [];   // unreadable or disabled storage is not worth a broken page
      }
    }

    function remember(list) {
      try {
        window.localStorage.setItem(KEY, JSON.stringify(list));
      } catch (err) { /* private mode; folding just stops being sticky */ }
    }

    function apply() {
      var shut = collapsed();
      document.querySelectorAll("[data-bm-group]").forEach(function (group) {
        var on = shut.indexOf(group.dataset.category) !== -1;
        group.classList.toggle("is-collapsed", on);
        var head = group.querySelector("[data-bm-collapse]");
        if (head) head.setAttribute("aria-expanded", on ? "false" : "true");
      });
    }

    function toggle(head) {
      var group = head.closest("[data-bm-group]");
      if (!group) return;
      var name = group.dataset.category;
      var shut = collapsed();
      var at = shut.indexOf(name);
      if (at === -1) shut.push(name);
      else shut.splice(at, 1);
      remember(shut);
      apply();
    }

    // [data-bm-collapse] is a real <button> (UI review, [P2] Bookmark group
    // headings moved the collapse control off the <h2> itself) -- Enter and
    // Space both already fire a native `click` on a button, so this needs no
    // keydown listener of its own the way the old tabindex="0" div did; one
    // used to sit here calling toggle() directly, which would now double-fire
    // (native click + the manual call) and undo its own toggle on every
    // keyboard activation.
    document.addEventListener("click", function (e) {
      var head = e.target.closest("[data-bm-collapse]");
      if (head) toggle(head);
    });
    document.body.addEventListener("htmx:afterSettle", apply);
    document.addEventListener("DOMContentLoaded", apply);
    apply();
  })();

  // --------------------------------------------------------------- copying
  (function () {
    function flash(tile) {
      tile.classList.add("is-copied");
      window.setTimeout(function () { tile.classList.remove("is-copied"); }, 900);
    }

    function copy(tile) {
      var value = tile.dataset.bmCopy || "";
      // The async clipboard API needs a secure context, and this dashboard is
      // served over plain HTTP on the LAN and never getting a certificate --
      // so the fallback is the path that actually runs here, not the edge case.
      var done = null;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          done = navigator.clipboard.writeText(value);
        }
      } catch (err) { done = null; }

      if (done && done.then) {
        done.then(function () { flash(tile); }, function () { manual(value); });
        return;
      }
      manual(value);
    }

    // execCommand("copy") is deprecated and still the only thing that works on
    // an insecure origin. If even that fails, put the value where it can be
    // selected by hand rather than leaving a tile that does nothing.
    function manual(value) {
      var box = document.createElement("textarea");
      box.value = value;
      box.setAttribute("readonly", "");
      box.style.position = "fixed";
      box.style.top = "-1000px";
      document.body.appendChild(box);
      box.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      document.body.removeChild(box);
      if (!ok) window.prompt("Copy this value:", value);
    }

    document.addEventListener("click", function (e) {
      var tile = e.target.closest("[data-bm-copy]");
      if (!tile) return;
      copy(tile);
      if (tile.dataset.bmCopy) flash(tile);
    });
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" && e.key !== " ") return;
      var tile = e.target.closest("[data-bm-copy]");
      if (!tile) return;
      e.preventDefault();
      copy(tile);
      flash(tile);
    });
  })();

  // ---------------------------------------------------------------- editor
  (function () {
    function modal() { return document.querySelector("[data-bm-modal]"); }
    function editor() { return document.querySelector("[data-bm-editor]"); }

    function status(text, bad) {
      var el = document.querySelector("[data-bm-status]");
      if (!el) return;
      el.textContent = text || "";
      el.classList.toggle("is-bad", !!bad);
    }

    function open() {
      var m = modal();
      if (!m) return;
      m.hidden = false;
      status("");
      updateMoveButtons();
    }

    function close() {
      var m = modal();
      if (m) m.hidden = true;
      closeImportPreview();
    }

    // -------------------------------------------------------- move arrows
    //
    // Up/down beside the drag handle (slice 12F) -- disabled/aria-label are
    // right on first paint (bookmarks_editor.html's own loop.first/last and
    // category/bookmark name), but every structural change after that --
    // a drag, an add, a delete, or a move itself -- has to redo the same
    // computation: whichever row/category is now first or last loses its
    // "up"/"down" button, and the label has to track a name someone may
    // just have retyped. Called after every one of those, not persisted
    // anywhere -- always recomputed from the DOM that's actually on screen.
    function updateMoveButtons() {
      var ed = editor();
      if (!ed) return;
      var cats = [].slice.call(ed.querySelectorAll(":scope > [data-bm-cat]"));
      cats.forEach(function (cat, i) {
        var nameField = cat.querySelector(".bm-cat-name");
        var name = (nameField && nameField.value.trim()) || "this category";
        var up = cat.querySelector(':scope > .bm-cat-head [data-bm-cat-move="up"]');
        var down = cat.querySelector(':scope > .bm-cat-head [data-bm-cat-move="down"]');
        if (up) { up.disabled = i === 0; up.setAttribute("aria-label", "Move " + name + " up"); }
        if (down) { down.disabled = i === cats.length - 1; down.setAttribute("aria-label", "Move " + name + " down"); }

        var rows = [].slice.call(cat.querySelectorAll("[data-bm-row]"));
        rows.forEach(function (row, j) {
          var rowNameField = row.querySelector(".bm-row-name");
          var rowName = (rowNameField && rowNameField.value.trim()) || "this bookmark";
          var rup = row.querySelector('[data-bm-row-move="up"]');
          var rdown = row.querySelector('[data-bm-row-move="down"]');
          if (rup) { rup.disabled = j === 0; rup.setAttribute("aria-label", "Move " + rowName + " up"); }
          if (rdown) {
            rdown.disabled = j === rows.length - 1;
            rdown.setAttribute("aria-label", "Move " + rowName + " down");
          }
        });
      });
    }

    function moveCategory(cat, direction) {
      var ed = editor();
      if (!ed) return;
      if (direction === "up") {
        var prev = cat.previousElementSibling;
        if (prev) ed.insertBefore(cat, prev);
      } else {
        var next = cat.nextElementSibling;
        if (next) ed.insertBefore(next, cat);
      }
      updateMoveButtons();
    }

    function moveBookmark(row, direction) {
      var rows = row.closest("[data-bm-rows]");
      if (!rows) return;
      if (direction === "up") {
        var prev = row.previousElementSibling;
        if (prev) rows.insertBefore(row, prev);
      } else {
        var next = row.nextElementSibling;
        if (next) rows.insertBefore(next, row);
      }
      updateMoveButtons();
    }

    // -------------------------------------------------------- import
    //
    // The preview and confirm requests both carry the SAME File object --
    // kept here rather than re-read from the (now-cleared, see below) file
    // input -- so the export is only ever parsed twice server-side, never
    // round-tripped through the DOM as JSON. See /ui/bookmarks/import/preview
    // and .../confirm's own notes for why that is the simpler shape.
    var pickedFile = null;

    // Most failures here are the editor's own ValueError-as-plain-text (see
    // save() below); a 413 from FastAPI's default handler is JSON instead
    // ({"detail": "..."}), so this tries that shape before falling back to
    // whatever text came back.
    function errorText(text) {
      try {
        var parsed = JSON.parse(text);
        if (parsed && typeof parsed.detail === "string") return parsed.detail;
      } catch (err) { /* not JSON -- it's already the message */ }
      return text;
    }

    function importPreview() { return document.querySelector("[data-bm-import-preview]"); }

    function closeImportPreview() {
      var p = importPreview();
      if (p) { p.hidden = true; p.innerHTML = ""; }
      var input = document.querySelector("[data-bm-import-file]");
      if (input) input.value = "";
      pickedFile = null;
    }

    function showImportPreview(html) {
      var p = importPreview();
      if (!p) return;
      p.innerHTML = html;
      p.hidden = false;
    }

    function runImport(url, extra) {
      var body = new FormData();
      body.append("file", pickedFile);
      if (extra) {
        for (var key in extra) body.append(key, extra[key]);
      }
      return window.fetch(url, {
        method: "POST", headers: { "HX-Request": "true" }, body: body,
      });
    }

    function requestPreview() {
      if (!pickedFile) return;
      status("Reading " + pickedFile.name + "…");
      runImport("/ui/bookmarks/import/preview").then(function (res) {
        return res.text().then(function (text) {
          status("");
          if (!res.ok) {
            status(errorText(text) || "couldn't read that file", true);
            closeImportPreview();
            return;
          }
          showImportPreview(text);
        });
      }, function () {
        status("couldn't reach the server", true);
        closeImportPreview();
      });
    }

    function confirmImport() {
      var box = document.querySelector("[data-bm-import-include-dup]");
      status("Importing…");
      runImport("/ui/bookmarks/import/confirm", { include_duplicates: box && box.checked ? "1" : "" })
        .then(function (res) {
          return res.text().then(function (text) {
            if (!res.ok) {
              status(errorText(text) || "that didn't import", true);
              return;
            }
            var doc = new DOMParser().parseFromString(text, "text/html");
            var wall = doc.querySelector("#bm-wall");
            var rows = doc.querySelector("[data-bm-editor]");
            var here = document.querySelector("#bm-wall");
            if (wall && here) {
              here.replaceWith(wall);
              if (window.htmx) window.htmx.process(document.querySelector("#bm-wall"));
              document.body.dispatchEvent(new Event("htmx:afterSettle"));
            }
            if (rows && editor()) editor().replaceWith(rows);
            closeImportPreview();
            status("Imported");
            window.setTimeout(function () { status(""); }, 2000);
          });
        }, function () {
          status("couldn't reach the server", true);
        });
    }

    // -------------------------------------------------------- new rows
    //
    // Built here rather than cloned from a hidden template: a blank row has no
    // id, and "no id" is exactly what tells the server this one is new.
    function newRow() {
      var row = document.createElement("div");
      row.className = "bm-row";
      row.setAttribute("data-bm-row", "");
      row.dataset.type = "url";
      row.innerHTML =
        '<span class="bm-handle" draggable="true" data-bm-row-handle'
        + ' title="Drag to reorder" aria-hidden="true">&#10303;</span>'
        + '<span class="bm-move-group">'
        + '<button type="button" class="bm-move-btn" data-bm-row-move="up" aria-label="Move up">&#8593;</button>'
        + '<button type="button" class="bm-move-btn" data-bm-row-move="down" aria-label="Move down">&#8595;</button>'
        + '</span>'
        + '<input class="bm-row-name" type="text" placeholder="Name"'
        + ' aria-label="Bookmark name" autocomplete="off">'
        + '<input class="bm-row-value" type="text" placeholder="https://…"'
        + ' aria-label="Address or value" autocomplete="off" spellcheck="false">'
        + '<label class="bm-row-kind" title="Hold a value to copy instead of a link">'
        + '<input type="checkbox" data-bm-is-info> Value</label>'
        + '<button type="button" class="bm-x-small" data-bm-del-row'
        + ' title="Remove this bookmark" aria-label="Remove">&times;</button>';
      return row;
    }

    function newCategory() {
      var cat = document.createElement("div");
      cat.className = "bm-cat";
      cat.setAttribute("data-bm-cat", "");
      cat.innerHTML =
        '<div class="bm-cat-head">'
        + '<span class="bm-handle" draggable="true" data-bm-cat-handle'
        + ' title="Drag to reorder" aria-hidden="true">&#10303;</span>'
        + '<span class="bm-move-group">'
        + '<button type="button" class="bm-move-btn" data-bm-cat-move="up" aria-label="Move up">&#8593;</button>'
        + '<button type="button" class="bm-move-btn" data-bm-cat-move="down" aria-label="Move down">&#8595;</button>'
        + '</span>'
        + '<input class="bm-cat-name" type="text" placeholder="Category"'
        + ' aria-label="Category name" autocomplete="off">'
        + '<button type="button" class="btn btn-secondary bm-x" data-bm-del-cat'
        + ' title="Remove this category and its bookmarks">Remove</button>'
        + '</div>'
        + '<div class="bm-rows" data-bm-rows></div>'
        + '<button type="button" class="bm-add-row" data-bm-add-row>+ Bookmark</button>';
      cat.querySelector("[data-bm-rows]").appendChild(newRow());
      return cat;
    }

    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-bm-edit]")) return open();
      if (e.target.closest("[data-bm-close]")) return close();

      var m = modal();
      // The backdrop, but not the panel sitting on it.
      if (m && !m.hidden && e.target === m) return close();

      var addRow = e.target.closest("[data-bm-add-row]");
      if (addRow) {
        var rows = addRow.closest("[data-bm-cat]").querySelector("[data-bm-rows]");
        var row = newRow();
        rows.appendChild(row);
        row.querySelector(".bm-row-name").focus();
        updateMoveButtons();
        return;
      }

      if (e.target.closest("[data-bm-add-category]")) {
        var ed = editor();
        if (!ed) return;
        var cat = newCategory();
        ed.appendChild(cat);
        cat.querySelector(".bm-cat-name").focus();
        updateMoveButtons();
        return;
      }

      // No confirm() on either of these: nothing is written until Save, so the
      // undo is Close.
      var delRow = e.target.closest("[data-bm-del-row]");
      if (delRow) {
        delRow.closest("[data-bm-row]").remove();
        return updateMoveButtons();
      }

      var delCat = e.target.closest("[data-bm-del-cat]");
      if (delCat) {
        delCat.closest("[data-bm-cat]").remove();
        return updateMoveButtons();
      }

      var catMove = e.target.closest("[data-bm-cat-move]");
      if (catMove) {
        var moveCat = catMove.closest("[data-bm-cat]");
        if (moveCat) moveCategory(moveCat, catMove.dataset.bmCatMove);
        return;
      }

      var rowMove = e.target.closest("[data-bm-row-move]");
      if (rowMove) {
        var moveRow = rowMove.closest("[data-bm-row]");
        if (moveRow) moveBookmark(moveRow, rowMove.dataset.bmRowMove);
        return;
      }

      if (e.target.closest("[data-bm-save]")) save();

      if (e.target.closest("[data-bm-import]")) {
        var fileInput = document.querySelector("[data-bm-import-file]");
        if (fileInput) fileInput.click();
        return;
      }
      if (e.target.closest("[data-bm-import-cancel]")) return closeImportPreview();
      if (e.target.closest("[data-bm-import-confirm]")) return confirmImport();
    });

    document.addEventListener("change", function (e) {
      if (!e.target.matches("[data-bm-import-file]")) return;
      pickedFile = e.target.files && e.target.files[0];
      if (pickedFile) requestPreview();
    });

    document.addEventListener("keydown", function (e) {
      var m = modal();
      if (e.key === "Escape" && m && !m.hidden) close();
    });

    // The one checkbox that changes what the field beside it means.
    document.addEventListener("change", function (e) {
      var box = e.target.closest("[data-bm-is-info]");
      if (!box) return;
      var row = box.closest("[data-bm-row]");
      row.dataset.type = box.checked ? "info" : "url";
      row.querySelector(".bm-row-value").placeholder =
        box.checked ? "value to copy" : "https://…";
    });

    // ------------------------------------------------------------ saving
    function collect() {
      var out = [];
      document.querySelectorAll("[data-bm-cat]").forEach(function (cat) {
        var marks = [];
        cat.querySelectorAll("[data-bm-row]").forEach(function (row) {
          var value = row.querySelector(".bm-row-value").value.trim();
          var mark = {
            id: row.dataset.id ? parseInt(row.dataset.id, 10) : null,
            name: row.querySelector(".bm-row-name").value.trim()
          };
          if (row.dataset.type === "info") mark.info = value;
          else mark.url = value;
          marks.push(mark);
        });
        out.push({
          id: cat.dataset.id ? parseInt(cat.dataset.id, 10) : null,
          name: cat.querySelector(".bm-cat-name").value.trim(),
          bookmarks: marks
        });
      });
      return out;
    }

    function save() {
      status("Saving…");
      window.fetch("/ui/bookmarks/save", {
        method: "POST",
        headers: { "Content-Type": "application/json", "HX-Request": "true" },
        body: JSON.stringify(collect())
      }).then(function (res) {
        return res.text().then(function (text) {
          if (!res.ok) {
            // The editor stays open holding everything typed. A save refused
            // for one bad URL must not cost the other nineteen rows.
            status(text || "that didn't save", true);
            return;
          }
          var doc = new DOMParser().parseFromString(text, "text/html");
          var wall = doc.querySelector("#bm-wall");
          var rows = doc.querySelector("[data-bm-editor]");
          var here = document.querySelector("#bm-wall");
          if (wall && here) {
            here.replaceWith(wall);
            if (window.htmx) window.htmx.process(document.querySelector("#bm-wall"));
            document.body.dispatchEvent(new Event("htmx:afterSettle"));
          }
          // And the editor, so rows created a moment ago carry the ids they
          // were just given -- without this, saving twice files everything
          // twice.
          if (rows && editor()) editor().replaceWith(rows);
          status("Saved");
          window.setTimeout(function () { status(""); }, 2000);
        });
      }, function () {
        status("couldn't reach the server", true);
      });
    }

    // ------------------------------------------------------------- drag
    //
    // Handles only are draggable, so the text in a row stays selectable. A row
    // may be dropped into another category's list: the container is resolved
    // from wherever the pointer is, on every dragover, rather than captured
    // when the drag began.
    var dragging = null;

    document.addEventListener("dragstart", function (e) {
      var handle = e.target.closest("[data-bm-row-handle], [data-bm-cat-handle]");
      if (!handle) return;
      dragging = handle.closest("[data-bm-row], [data-bm-cat]");
      if (!dragging) return;
      dragging.classList.add("is-dragging");
      e.dataTransfer.effectAllowed = "move";
      // Firefox refuses to start a drag at all without something on the
      // transfer.
      try { e.dataTransfer.setData("text/plain", ""); } catch (err) { /* ok */ }
    });

    document.addEventListener("dragend", function () {
      if (dragging) dragging.classList.remove("is-dragging");
      dragging = null;
      updateMoveButtons();
    });

    document.addEventListener("dragover", function (e) {
      if (!dragging) return;
      var isRow = dragging.hasAttribute("data-bm-row");
      var container = isRow
        ? e.target.closest("[data-bm-rows]")
        : e.target.closest("[data-bm-editor]");
      if (!container) return;
      e.preventDefault();

      var siblings = [].slice.call(
        container.querySelectorAll(isRow ? "[data-bm-row]" : "[data-bm-cat]")
      ).filter(function (el) { return el !== dragging; });

      // Insert before the first sibling whose middle is below the pointer.
      var before = null;
      for (var i = 0; i < siblings.length; i++) {
        var box = siblings[i].getBoundingClientRect();
        if (e.clientY < box.top + box.height / 2) { before = siblings[i]; break; }
      }
      if (before) container.insertBefore(dragging, before);
      else container.appendChild(dragging);
    });
  })();
})();
