// Lists: the grid ("+ New list"), the board (settings popover, add box with
// autocomplete, drag-and-drop, right-click/long-press edit popover). Most
// plain writes (checkbox, rename, settings radios/colours, archive) are
// declared straight on the markup as hx-post -- see partials/list_*.html --
// so this file only does what htmx attributes can't: SortableJS, popover
// positioning, the autocomplete dropdown, and the inline
// "+ section" field.
//
// Items also edit IN PLACE (click the text, Enter/Backspace/Tab/arrows like a
// Notion list) -- see the "inline item editing" section below.
//
// Re-run on every htmx:afterSettle (a write swaps #list-board wholesale) and
// on pulse.js's own synthetic afterSettle after a cross-device refresh --
// same "re-init after every swap" rule projects.js's own Sortable wiring
// follows for the Kanban board.
(function () {
  "use strict";

  // ---------------------------------------------------------------- helpers

  function boardRoot() {
    return document.querySelector("[data-list-board]");
  }

  function boardId() {
    var root = boardRoot();
    return root ? root.dataset.listBoard : null;
  }

  function csrfSafePost(url, values, afterSwap) {
    // Fire-and-refresh through htmx's own machinery (so the response's OOB
    // tail and #list-board swap are handled exactly like a declared
    // hx-post), for the handful of writes only JS can trigger (drag,
    // autocomplete pick, popover Save).
    if (!window.htmx) return;
    var promise = window.htmx.ajax("POST", url, {
      target: "#list-board", swap: "outerHTML", values: values || {},
    });
    // #list-board is destroyed and rebuilt on every one of these (outerHTML),
    // so anything typed a beat after the request fires -- the next item in a
    // fast "type, Enter, type, Enter" grocery run -- would otherwise land on
    // an element that is about to be thrown away and lose the keystrokes.
    if (afterSwap && promise && promise.then) promise.then(afterSwap);
    return promise;
  }

  function postNoSwap(url, values, afterSwap) {
    // Same fire-through-htmx idea as csrfSafePost above, but for the tile
    // grid (/lists, /lists?archived=1, /lists?trashed=1) -- there's no
    // #list-board on that page to target, and there's nothing to swap: every
    // caller here is a write whose response is either an HX-Redirect (a
    // 303/204 the server sends, same _post_redirect() every plain hx-post
    // button on this page already relies on) or nothing worth rendering.
    // "body" always exists as a target; swap "none" means htmx never
    // touches it either way, so all this does is fire the request and let
    // htmx's own header handling do the redirect.
    if (!window.htmx) return;
    var promise = window.htmx.ajax("POST", url, {
      target: "body", swap: "none", values: values || {},
    });
    if (afterSwap && promise && promise.then) promise.then(afterSwap);
    return promise;
  }

  function formEncode(values) {
    return Object.keys(values || {}).map(function (k) {
      return encodeURIComponent(k) + "=" + encodeURIComponent(values[k]);
    }).join("&");
  }

  // Adding an item posts through here instead of csrfSafePost's usual
  // "outerHTML the whole #list-board" path: that path destroys and rebuilds
  // the add box's own <input> on every keystroke of a fast add-add-add run,
  // which is harmless with a mouse but fatal on iOS -- a *programmatic*
  // .focus() on the fresh replacement (fired from this same async response,
  // outside any user gesture) never raises the keyboard, so the add box
  // goes dead and the page is left sitting at whatever zoom iOS applied when
  // the ORIGINAL input was focused. Posting by hand and splicing only
  // `[data-list-body]` back in leaves the add row -- and the live, still-
  // focused <input> inside it -- completely untouched, so focus (and the
  // keyboard) simply never leaves it. `#list-board`'s own count badge is
  // outside that fragment, so it's patched from the same response by hand;
  // everything else on the board (checkbox, rename, drag, section add/
  // delete) still posts its own hx-post and still swaps the whole board --
  // unaffected by this, and still the one read path per CLAUDE.md.
  function postAddItem(url, values, onFail) {
    if (!window.fetch) { csrfSafePost(url, values); return; }
    function fail() { if (onFail) onFail(); }
    fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "HX-Request": "true",
      },
      body: formEncode(values),
    }).then(function (r) {
      if (!r.ok) { fail(); return null; }
      return r.text();
    }, function () { fail(); return null; }).then(function (html) {
      if (html == null) return;
      applyBoardBodyUpdate(html);
    }).catch(function () {});
  }

  // Same "plain DOM surgery on one node, then hand it back to htmx" idiom
  // pulse.js's own apply() uses for its cross-device board refresh -- see
  // that function's comments for why each of these steps (htmx.process,
  // the synthetic afterSettle, replaying any OOB tail by hand) is needed
  // when the swap isn't made by htmx itself.
  function applyBoardBodyUpdate(html) {
    var live = document.querySelector("[data-list-body]");
    if (!live) return;
    var tmp = document.createElement("div");
    tmp.innerHTML = html;
    var fresh = tmp.querySelector("[data-list-body]");
    if (!fresh) return;
    // An item being edited in place (or a focused row) is rebuilt with the
    // rest of the body: remember it here, put it back below -- see the
    // "inline item editing" section.
    var editSnap = snapshotEdit();
    var created = newestNewId(itemIds(live), fresh);
    if (created) lastCreatedId = created;
    var newCount = tmp.querySelector("[data-list-board-count]");
    var curCount = document.querySelector("[data-list-board-count]");
    if (newCount && curCount) curCount.textContent = newCount.textContent;
    live.replaceWith(fresh);
    if (window.htmx) window.htmx.process(fresh);
    // Tell everything else that re-wires on swaps (SortableJS, the edit
    // popover's `...` buttons, the "+ section" button) that a swap just
    // happened -- htmx only fires afterSettle for swaps it made itself.
    fresh.dispatchEvent(new CustomEvent("htmx:afterSettle", { bubbles: true }));
    // The response's own OOB tail (the /lists grid's tile for this board --
    // see list_counts_oob.html) has nothing to match on THIS page, but
    // replay it the same way pulse.js's apply() does in case that ever
    // changes, rather than silently dropping it.
    Array.prototype.slice.call(tmp.children).forEach(function (node) {
      if (!node.hasAttribute || !node.hasAttribute("hx-swap-oob") || !node.id) return;
      var target2 = document.getElementById(node.id);
      if (!target2) return;
      target2.replaceWith(node);
      if (window.htmx) window.htmx.process(node);
    });
    restoreEdit(editSnap, created);
  }

  // ------------------------------------------------------------- new list

  function wireNewList() {
    var box = document.querySelector("[data-list-new]");
    if (!box) return;
    var input = box.querySelector("[data-list-new-name]");
    if (!input || input.dataset.listWired) return;
    input.dataset.listWired = "1";
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        box.querySelector("[data-list-new-go]").click();
      }
    });
  }

  // -------------------------------------------------------- settings popover

  function closeAllPopovers() {
    document.querySelectorAll(
      "[data-list-settings-popover], [data-list-edit-popover], " +
      "[data-list-section-delete-popover], [data-list-trash-delete-popover]"
    ).forEach(function (p) { p.hidden = true; });
  }

  function wireSettingsPopover() {
    var btn = document.querySelector("[data-list-settings-btn]");
    var pop = document.querySelector("[data-list-settings-popover]");
    // Every sibling in wireAll() guards against re-wiring after an unrelated
    // htmx swap (#list-board is rebuilt wholesale on every write, so this
    // function reruns constantly); this one didn't, so a rename/settings
    // change/drag left an extra click listener on both the gear button and
    // the popover every time -- N swaps meant a later click on either firing
    // N times (audit finding, this slice). Guard both, same as `del` used to
    // need its own guard implicitly by only existing once per popover.
    if (!btn || !pop || btn.dataset.listWired || pop.dataset.listWired) return;
    btn.dataset.listWired = "1";
    pop.dataset.listWired = "1";
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      var willOpen = pop.hidden;
      closeAllPopovers();
      pop.hidden = !willOpen;
    });
    pop.addEventListener("click", function (e) { e.stopPropagation(); });
    // Delete itself needs no JS any more -- it's a plain hx-post like Archive
    // beside it (see list_settings_popover.html's own comment): "Delete"
    // moves the board to Trash now, not a window.confirm'd hard delete.
  }

  // -------------------------------------------------------------- add box

  var acCache = {};   // "kind:prefix" -> [name, ...]
  var acTimer = null;
  var acActive = -1;

  function addBoxState() {
    var row = document.querySelector("[data-list-add-row]");
    if (!row) return null;
    return {
      row: row,
      input: row.querySelector("[data-list-add]"),
      menu: row.querySelector("[data-list-autocomplete]"),
      sectionSel: row.querySelector("[data-list-add-section]"),
    };
  }

  function acClose(state) {
    state.menu.hidden = true;
    state.menu.innerHTML = "";
    acActive = -1;
    state.input.setAttribute("aria-expanded", "false");
    state.input.removeAttribute("aria-activedescendant");
  }

  function acItems(state) {
    return Array.prototype.slice.call(state.menu.querySelectorAll(".list-autocomplete-item"));
  }

  function acSetActive(state, items, i) {
    items.forEach(function (el, idx) {
      var on = idx === i;
      el.classList.toggle("is-active", on);
      el.setAttribute("aria-selected", on ? "true" : "false");
    });
    if (i >= 0 && items[i]) {
      state.input.setAttribute("aria-activedescendant", items[i].id);
    } else {
      state.input.removeAttribute("aria-activedescendant");
    }
  }

  function acRender(state, names) {
    state.menu.innerHTML = "";
    if (!names.length) { acClose(state); return; }
    names.forEach(function (name, i) {
      var item = document.createElement("div");
      item.className = "list-autocomplete-item";
      item.id = "list-autocomplete-opt-" + i;
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", i === 0 ? "true" : "false");
      item.textContent = name;
      item.addEventListener("mousedown", function (e) {
        e.preventDefault();   // keep focus in the input
        state.input.value = name;
        acClose(state);
        state.input.focus();
      });
      state.menu.appendChild(item);
    });
    state.menu.hidden = false;
    state.input.setAttribute("aria-expanded", "true");
    acActive = 0;
    acSetActive(state, acItems(state), 0);
  }

  function acMove(state, delta) {
    var items = acItems(state);
    if (!items.length) return;
    acActive = (acActive + delta + items.length) % items.length;
    acSetActive(state, items, acActive);
    items[acActive].scrollIntoView({ block: "nearest" });
  }

  function wireAddBox() {
    var state = addBoxState();
    if (!state || !state.input || state.input.dataset.listWired) return;
    state.input.dataset.listWired = "1";
    var kind = boardRoot() ? boardRoot().dataset.listKind : "todo";

    // The + sub-item affordance puts the box into "adding under X" mode --
    // see wireItemButtons' data-list-item-add-sub handler below, which sets
    // these same two data attributes.
    function pendingParent() { return state.row.dataset.listPendingParent || ""; }

    state.input.addEventListener("input", function () {
      var q = state.input.value.trim();
      if (acTimer) clearTimeout(acTimer);
      if (!q) { acClose(state); return; }
      acTimer = setTimeout(function () {
        var cacheKey = kind + ":" + q.toLowerCase();
        if (acCache[cacheKey]) { acRender(state, acCache[cacheKey]); return; }
        fetch("/ui/lists/suggest?kind=" + encodeURIComponent(kind) + "&q=" + encodeURIComponent(q),
          { headers: { "HX-Request": "true" } })
          .then(function (r) { return r.ok ? r.json() : []; })
          .then(function (names) {
            acCache[cacheKey] = names;
            if (state.input.value.trim().toLowerCase() === q.toLowerCase()) acRender(state, names);
          })
          .catch(function () {});
      }, 120);
    });

    function submit() {
      var name = state.input.value.trim();
      if (!name) return;
      var values = { name: name };
      var parent = pendingParent();
      if (parent) {
        values.parent_id = parent;
      } else if (state.sectionSel && state.sectionSel.value) {
        values.section_id = state.sectionSel.value;
      }
      state.input.value = "";
      acClose(state);
      // Sub-item mode stays on so several sub-items can be entered in a row;
      // Escape or the Cancel button ends it.
      postAddItem("/ui/lists/" + boardId() + "/items", values, function () {
        // The box was cleared up front: put the text back so nothing is lost.
        if (!state.input.value) state.input.value = name;
        if (window.lifedash && window.lifedash.toast) {
          window.lifedash.toast("Couldn't add \"" + name + "\". Try again.");
        }
      });
    }

    state.input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" && !state.menu.hidden) { e.preventDefault(); acMove(state, 1); return; }
      if (e.key === "ArrowUp" && !state.menu.hidden) { e.preventDefault(); acMove(state, -1); return; }
      if (e.key === "Escape" && !state.menu.hidden) { e.preventDefault(); acClose(state); return; }
      if (e.key === "Enter") {
        e.preventDefault();
        if (!state.menu.hidden && acActive >= 0) {
          var items = acItems(state);
          if (items[acActive]) state.input.value = items[acActive].textContent;
        }
        acClose(state);
        submit();
      }
    });

    var goBtn = state.row.querySelector("[data-list-add-go]");
    if (goBtn) goBtn.addEventListener("click", submit);
    var cancelBtn = state.row.querySelector("[data-list-add-cancel]");
    if (cancelBtn) cancelBtn.addEventListener("click", function () {
      cancelSubItemMode();
      state.input.focus();
    });
  }

  // Its own function, not part of wireAddBox above: postAddItem's scoped
  // swap (see its own comment) keeps the add box's <input> -- and therefore
  // wireAddBox's own dataset.listWired guard -- alive across an item add, so
  // wireAddBox stops rewiring anything after the first call. This button
  // lives in `[data-list-body]` though, so it's a genuinely NEW element
  // every time that fragment is swapped in and needs its own always-run
  // wiring pass, same as wireItemButtons/wireItemMoreButtons below.
  function wireAddSectionButton() {
    var addSectionBtn = document.querySelector("[data-list-add-section-go]");
    if (!addSectionBtn || addSectionBtn.dataset.listWired) return;
    addSectionBtn.dataset.listWired = "1";
    // An inline field where the button was -- no window.prompt. Enter (or
    // leaving the field with text in it) saves, Escape / leaving it empty
    // cancels. The write swaps the whole board, which rebuilds this button.
    addSectionBtn.addEventListener("click", function () {
      var next = addSectionBtn.nextElementSibling;
      if (next && next.matches("[data-list-section-new]")) return;
      var input = document.createElement("input");
      input.type = "text";
      input.className = "list-section-new";
      input.setAttribute("data-list-section-new", "");
      input.setAttribute("aria-label", "Section name");
      input.placeholder = "Section name";
      input.autocomplete = "off";
      var done = false;
      function close(save) {
        if (done) return;
        done = true;
        var name = input.value.trim();
        input.remove();
        addSectionBtn.hidden = false;
        if (save && name) csrfSafePost("/ui/lists/" + boardId() + "/sections", { name: name });
        else if (save === false) addSectionBtn.focus();
      }
      input.addEventListener("keydown", function (e) {
        if (e.isComposing) return;
        if (e.key === "Enter") { e.preventDefault(); close(true); }
        else if (e.key === "Escape") { e.preventDefault(); close(false); }
      });
      input.addEventListener("blur", function () { close(true); });
      addSectionBtn.hidden = true;
      addSectionBtn.parentNode.insertBefore(input, addSectionBtn.nextSibling);
      input.focus();
    });
  }

  function wireItemButtons() {
    document.querySelectorAll("[data-list-item-add-sub]").forEach(function (btn) {
      if (btn.dataset.listWired) return;
      btn.dataset.listWired = "1";
      btn.addEventListener("click", function () {
        var state = addBoxState();
        if (!state) return;
        state.row.dataset.listPendingParent = btn.dataset.listItemAddSub;
        state.row.classList.add("is-sub-mode");
        var cancelBtn = state.row.querySelector("[data-list-add-cancel]");
        if (cancelBtn) cancelBtn.hidden = false;
        var row = btn.closest(".list-item-row");
        var nameEl = row && row.querySelector(".list-item-name");
        state.input.placeholder = nameEl ? "Sub-item under " + nameEl.textContent.trim() + "…" : "Sub-item…";
        state.input.focus();
      });
    });
  }

  // --------------------------------------------------- right-click / long-press

  function editPopoverState() {
    var pop = document.querySelector("[data-list-edit-popover]");
    if (!pop) return null;
    return {
      pop: pop,
      name: pop.querySelector("[data-list-edit-name]"),
      catSel: pop.querySelector("[data-list-edit-category]"),
      catNew: pop.querySelector("[data-list-edit-category-new]"),
      save: pop.querySelector("[data-list-edit-save]"),
      del: pop.querySelector("[data-list-edit-delete]"),
    };
  }

  function openEditPopover(row, x, y) {
    var state = editPopoverState();
    if (!state) return;
    closeAllPopovers();
    var itemId = row.dataset.listItem;
    state.pop.dataset.listEditItem = itemId;
    disarmEditDelete(state.del);
    var nameEl = row.querySelector(".list-item-name");
    state.name.value = nameEl ? nameEl.textContent : "";
    if (state.catSel) {
      // The row carries its real category (data-category): the enclosing
      // group is "__done__" for checked items, and a custom category isn't
      // one of the select's options.
      var current = row.dataset.category || "";
      Array.prototype.forEach.call(state.catSel.querySelectorAll("option[data-custom]"), function (o) {
        o.remove();
      });
      var found = false;
      Array.prototype.forEach.call(state.catSel.options, function (opt) {
        if (opt.value === current) { opt.selected = true; found = true; }
      });
      if (!found && current) {
        var extra = document.createElement("option");
        extra.value = current;
        extra.textContent = current;
        extra.setAttribute("data-custom", "");
        state.catSel.insertBefore(extra, state.catSel.querySelector('option[value="__new__"]'));
        extra.selected = true;
      } else if (!found) {
        state.catSel.selectedIndex = 0;
      }
      state.pop.dataset.listEditCatOrig = current;
      state.catNew.hidden = true;
      state.catNew.value = "";
    }
    state.pop.hidden = false;
    var maxX = window.innerWidth - state.pop.offsetWidth - 8;
    var maxY = window.innerHeight - state.pop.offsetHeight - 8;
    state.pop.style.left = Math.max(8, Math.min(x, maxX)) + "px";
    state.pop.style.top = Math.max(8, Math.min(y, maxY)) + "px";
    state.name.focus();
    state.name.select();
  }

  function disarmEditDelete(btn) {
    if (!btn.dataset.armed) return;
    clearTimeout(Number(btn.dataset.armed));
    delete btn.dataset.armed;
    btn.textContent = "Delete";
  }

  function wireEditPopover() {
    var state = editPopoverState();
    if (!state || state.pop.dataset.listWired) return;
    state.pop.dataset.listWired = "1";
    state.pop.addEventListener("click", function (e) { e.stopPropagation(); });

    if (state.catSel) {
      state.catSel.addEventListener("change", function () {
        state.catNew.hidden = state.catSel.value !== "__new__";
        if (!state.catNew.hidden) state.catNew.focus();
      });
    }

    // Enter in either text field saves, same as the Save button.
    [state.name, state.catNew].forEach(function (inp) {
      if (!inp) return;
      inp.addEventListener("keydown", function (e) {
        if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        state.save.click();
      });
    });

    state.save.addEventListener("click", function () {
      var itemId = state.pop.dataset.listEditItem;
      var name = state.name.value.trim();
      var category = null;
      if (state.catSel) {
        category = state.catSel.value === "__new__"
          ? state.catNew.value.trim() : state.catSel.value;
        // Saving a category also writes a global "this name is always X"
        // override, so only send one the user actually changed.
        if (category === (state.pop.dataset.listEditCatOrig || "")) category = null;
      }
      // Rename and re-category are two separate routes (see LISTS_INTERFACE.md),
      // and each one's response swaps #list-board wholesale (outerHTML). Firing
      // them both at once races two htmx.ajax() calls against the very same
      // target: whichever swap lands second finds the element the first one
      // already tore out from under it and htmx throws `htmx:swapError`
      // (`null is not an object (evaluating 'o.querySelector')`), which not
      // only drops that write but leaves the add box's own next keystroke
      // going nowhere. Chain them instead -- category only fires once rename's
      // own swap (and the board it rebuilt) has actually settled.
      var chain = name ? csrfSafePost("/ui/lists/items/" + itemId + "/rename", { name: name }) : null;
      function doCategory() {
        if (category) csrfSafePost("/ui/lists/items/" + itemId + "/category", { category: category });
      }
      if (chain && chain.then) chain.then(doCategory);
      else doCategory();
      state.pop.hidden = true;
    });
    state.del.addEventListener("click", function () {
      var itemId = state.pop.dataset.listEditItem;
      var row = document.querySelector('[data-list-item="' + itemId + '"]');
      var kids = row ? row.querySelectorAll(":scope > .list-item-children > .list-item-row").length : 0;
      // A parent needs a second click (same arm-then-confirm as projects.js's
      // bulk delete): its sub-items move up a level, which is worth a pause.
      if (kids && !state.del.dataset.armed) {
        state.del.textContent = "Delete? " + kids + (kids === 1 ? " sub-item moves" : " sub-items move") + " up. Click again";
        state.del.dataset.armed = String(setTimeout(function () { disarmEditDelete(state.del); }, 4000));
        return;
      }
      disarmEditDelete(state.del);
      csrfSafePost("/ui/lists/items/" + itemId + "/delete", {});
      state.pop.hidden = true;
    });
  }

  // ------------------------------------------------- section delete popover

  function sectionDeletePopoverState() {
    var pop = document.querySelector("[data-list-section-delete-popover]");
    if (!pop) return null;
    return {
      pop: pop,
      confirm: pop.querySelector("[data-list-section-delete-confirm]"),
      target: pop.querySelector("[data-list-section-delete-target]"),
      go: pop.querySelector("[data-list-section-delete-confirm-go]"),
      cancel: pop.querySelector("[data-list-section-delete-cancel]"),
    };
  }

  function openSectionDeletePopover(btn) {
    var state = sectionDeletePopoverState();
    if (!state) return;
    closeAllPopovers();
    var sectionId = btn.dataset.listSectionDelete;
    var name = btn.dataset.listSectionDeleteName || "this section";
    state.pop.dataset.listSectionDeleteId = sectionId;
    state.pop.dataset.listSectionDeleteUrl = btn.dataset.listSectionDeleteUrl;
    state.confirm.textContent = 'Delete "' + name + '"? Its items will move to whatever you pick below.';
    // Never offer a section as its own destination.
    Array.prototype.forEach.call(state.target.options, function (opt) {
      opt.hidden = opt.dataset.sectionId === sectionId;
    });
    state.target.value = "";
    state.pop.hidden = false;
    var rect = btn.getBoundingClientRect();
    var maxX = window.innerWidth - state.pop.offsetWidth - 8;
    var maxY = window.innerHeight - state.pop.offsetHeight - 8;
    state.pop.style.left = Math.max(8, Math.min(rect.left, maxX)) + "px";
    state.pop.style.top = Math.max(8, Math.min(rect.bottom + 4, maxY)) + "px";
  }

  function wireSectionDeletePopover() {
    var state = sectionDeletePopoverState();
    if (!state || state.pop.dataset.listWired) return;
    state.pop.dataset.listWired = "1";
    state.pop.addEventListener("click", function (e) { e.stopPropagation(); });

    document.querySelectorAll("[data-list-section-delete]").forEach(function (btn) {
      if (btn.dataset.listWired) return;
      btn.dataset.listWired = "1";
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        openSectionDeletePopover(btn);
      });
    });

    state.cancel.addEventListener("click", function () { state.pop.hidden = true; });
    state.go.addEventListener("click", function () {
      var url = state.pop.dataset.listSectionDeleteUrl;
      var moveTo = state.target.value;
      state.pop.hidden = true;
      csrfSafePost(url, { move_to: moveTo });
    });
  }

  // ------------------------------------------------ trash delete-forever

  function trashDeletePopoverState() {
    var pop = document.querySelector("[data-list-trash-delete-popover]");
    if (!pop) return null;
    return {
      pop: pop,
      confirm: pop.querySelector("[data-list-trash-delete-confirm]"),
      go: pop.querySelector("[data-list-trash-delete-confirm-go]"),
      cancel: pop.querySelector("[data-list-trash-delete-cancel]"),
    };
  }

  function openTrashDeletePopover(btn) {
    var state = trashDeletePopoverState();
    if (!state) return;
    closeAllPopovers();
    var name = btn.dataset.listForgetName || "this list";
    state.pop.dataset.listForgetUrl = btn.dataset.listForgetUrl;
    state.confirm.textContent = 'Delete "' + name + '" forever? This can\'t be undone.';
    state.pop.hidden = false;
    var rect = btn.getBoundingClientRect();
    var maxX = window.innerWidth - state.pop.offsetWidth - 8;
    var maxY = window.innerHeight - state.pop.offsetHeight - 8;
    state.pop.style.left = Math.max(8, Math.min(rect.left, maxX)) + "px";
    state.pop.style.top = Math.max(8, Math.min(rect.bottom + 4, maxY)) + "px";
  }

  function wireTrashDeletePopover() {
    var state = trashDeletePopoverState();
    if (!state) return;

    // Buttons are guarded one by one, not behind the popover's own flag: a
    // tile swapped in after the popover was wired still needs its handler.
    document.querySelectorAll("[data-list-forget-go]").forEach(function (btn) {
      if (btn.dataset.listWired) return;
      btn.dataset.listWired = "1";
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        openTrashDeletePopover(btn);
      });
    });

    if (state.pop.dataset.listWired) return;
    state.pop.dataset.listWired = "1";
    state.pop.addEventListener("click", function (e) { e.stopPropagation(); });
    state.cancel.addEventListener("click", function () { state.pop.hidden = true; });
    state.go.addEventListener("click", function () {
      var url = state.pop.dataset.listForgetUrl;
      state.pop.hidden = true;
      postNoSwap(url, {});
    });
  }

  // -------------------------------------------------------- trash undo toast

  function wireTrashUndo() {
    // Runs once per real page load (not per htmx swap -- wireAll() calling
    // this after every write would re-toast on every unrelated write), so
    // it's gated on the query string rather than a dataset flag the way
    // every other wire* here guards against re-wiring: there's no element to
    // hang that flag on until the toast itself exists, and by then it's too
    // late to matter -- reading the URL is naturally idempotent once
    // history.replaceState below strips the params that trigger it.
    var params = new URLSearchParams(window.location.search);
    var boardId = params.get("undo_trash");
    if (!boardId || !window.lifedash || !window.lifedash.toast) return;
    var name = params.get("undo_trash_name") || "List";
    window.lifedash.toast('"' + name + '" moved to Trash.', 6000, {
      label: "Undo",
      onClick: function () {
        // ui_untrash_list answers with its own HX-Redirect to
        // /lists?board={id} -- htmx navigates there on its own, same as
        // every other write on this page; nothing else to do here.
        postNoSwap("/ui/lists/" + boardId + "/untrash", {});
      },
    });
    params.delete("undo_trash");
    params.delete("undo_trash_name");
    var qs = params.toString();
    var url = window.location.pathname + (qs ? "?" + qs : "");
    window.history.replaceState(null, "", url);
  }

  function wireContextMenu() {
    var root = boardRoot();
    if (!root) return;
    // `root` itself (`[data-list-board]`) is NOT part of the `[data-list-
    // body]` fragment postAddItem's scoped swap replaces, so it survives an
    // item add and this flag stays set -- correctly skipping the ROOT-level
    // listeners below (wiring them twice would double-fire every one of
    // them), but wireItemMoreButtons still has to run unconditionally: the
    // item rows themselves (and their own "..." buttons) ARE inside that
    // fragment and are fresh, unwired DOM every time it's swapped.
    if (root.dataset.listCtxWired) { wireItemMoreButtons(); return; }
    root.dataset.listCtxWired = "1";

    // Both a right-click and a long-press on the checkbox+name <label>
    // (item 5's 44px-target fix) can toggle the checkbox as a side effect
    // and replace #list-board (via the check route's own hx-swap) out from
    // under the popover the SAME gesture was about to open:
    //
    // - Touch: a tap's own touchend is followed by a synthesized click a
    //   beat later (handled below, unchanged from before this comment).
    // - Right-click: WebKit forwards a label's click to its control even
    //   for a non-primary button press -- but that forwarded click always
    //   reports button 0 (a synthetic "activation" click, not the original
    //   press), so a capture listener can't tell it apart from a real one
    //   by inspecting the click event alone. mousedown still carries the
    //   real button, so THAT is where the suppression flag gets set.
    //
    // One shared flag, one shared capture-phase "click" listener swallows
    // whichever one actually happens; contextmenu is a separate event and
    // is not affected either way.
    var suppressNextClick = false;
    root.addEventListener("mousedown", function (e) {
      if (e.button !== 0 && e.target.closest(".list-item-label")) {
        suppressNextClick = true;
      }
    });

    root.addEventListener("contextmenu", function (e) {
      var row = e.target.closest(".list-item-row");
      if (!row) return;
      e.preventDefault();
      openEditPopover(row, e.clientX, e.clientY);
    });

    // Long-press, ported from files.js:558-593 -- 500ms, cancelled by a 10px
    // move so a scroll never gets mistaken for the gesture.
    var touchTimer = null;
    var touchStart = null;
    root.addEventListener("touchstart", function (e) {
      var row = e.target.closest(".list-item-row");
      if (!row) return;
      var touch = e.touches[0];
      touchStart = { x: touch.clientX, y: touch.clientY };
      touchTimer = setTimeout(function () {
        touchTimer = null;
        suppressNextClick = true;
        openEditPopover(row, touchStart.x, touchStart.y);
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
    root.addEventListener("click", function (e) {
      if (!suppressNextClick) return;
      suppressNextClick = false;
      e.preventDefault();
      e.stopPropagation();
    }, true);

    wireItemMoreButtons();
  }

  // Split out of wireContextMenu above so it still runs on every wireAll
  // pass even once the root-level listeners (contextmenu, touch, the
  // suppress-click guard) are wired for good -- `[data-list-item-more]`
  // buttons are new DOM nodes every time `[data-list-body]` is swapped
  // (item add, check, rename, ...), and each one needs its own click
  // handler or its "..." menu silently does nothing.
  function wireItemMoreButtons() {
    var root = boardRoot();
    if (!root) return;
    root.querySelectorAll("[data-list-item-more]").forEach(function (btn) {
      if (btn.dataset.listWired) return;
      btn.dataset.listWired = "1";
      btn.addEventListener("click", function (e) {
        // Bug: this click also bubbles to document's own click listener
        // (below), which calls closeAllPopovers() a beat after
        // openEditPopover just opened this one -- so the popover appeared
        // and was hidden again in the same tick. stopPropagation keeps it
        // open, same fix as wireSettingsPopover's and
        // wireSectionDeletePopover's own button handlers already use.
        e.stopPropagation();
        var row = btn.closest(".list-item-row");
        var rect = btn.getBoundingClientRect();
        openEditPopover(row, rect.left, rect.bottom + 4);
      });
    });
  }

  function cancelSubItemMode() {
    var state = addBoxState();
    if (!state || !state.row.dataset.listPendingParent) return;
    delete state.row.dataset.listPendingParent;
    state.row.classList.remove("is-sub-mode");
    var cancelBtn = state.row.querySelector("[data-list-add-cancel]");
    if (cancelBtn) cancelBtn.hidden = true;
    state.input.placeholder = boardRoot() && boardRoot().dataset.listKind === "shopping"
      ? "Add an item…" : "Add a to-do…";
  }

  document.addEventListener("click", function () { closeAllPopovers(); });

  // Switching kind hides sections / regroups items, so the popover shows an
  // inline Switch / Cancel note first. Capture phase + stopPropagation keeps
  // htmx's own change listener on the radio from posting until "Switch".
  function kindNote(radio) {
    return radio.closest("[data-list-settings-popover]").querySelector("[data-list-kind-note]");
  }
  function restoreKindRadio() {
    var root = boardRoot();
    var cur = root && document.querySelector('[data-list-kind-radio][value="' + root.dataset.listKind + '"]');
    if (cur) cur.checked = true;
  }
  document.addEventListener("change", function (e) {
    var radio = e.target;
    if (!radio.matches || !radio.matches("[data-list-kind-radio]") || !radio.checked) return;
    e.stopPropagation();
    var note = kindNote(radio);
    if (!note) return;
    note.dataset.listKindPending = radio.value;
    note.querySelector("[data-list-kind-text]").textContent = radio.value === "shopping"
      ? "Switch to Shopping? Sections are hidden and items are grouped by category."
      : "Switch to To-do? Items are no longer grouped by category.";
    note.hidden = false;
  }, true);
  // Capture phase: the settings popover stops click propagation (line ~190).
  document.addEventListener("click", function (e) {
    var go = e.target.closest && e.target.closest("[data-list-kind-go]");
    var no = e.target.closest && e.target.closest("[data-list-kind-cancel]");
    if (!go && !no) return;
    var note = (go || no).closest("[data-list-kind-note]");
    var kind = note.dataset.listKindPending;
    note.hidden = true;
    delete note.dataset.listKindPending;
    if (go && kind) csrfSafePost("/ui/lists/" + boardId() + "/settings", { kind: kind });
    else restoreKindRadio();
  }, true);

  // Board / section name inputs post on `change` (see the templates), which a
  // no-change blur never fires. Enter commits by blurring (one post, not
  // Enter + blur); Escape throws the edit away.
  document.addEventListener("keydown", function (e) {
    var t = e.target;
    if (!t.matches || !t.matches("[data-list-rename-input], [data-list-section-rename]")) return;
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter") { e.preventDefault(); t.blur(); }
    else if (e.key === "Escape") { t.value = t.defaultValue; t.blur(); }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { closeAllPopovers(); cancelSubItemMode(); }
  }, true);

  // ------------------------------------------------------ inline item editing
  //
  // Notion-style: click an item's text and it becomes a one-line <input> in
  // place (an input, not contenteditable: single-line by construction, no
  // rich paste, and caret/selection reads are trivial). Everything saves
  // through the same rename/add/delete/move routes the popover and drag use,
  // never a form submit. Every write goes through ONE queue (enqueueWrite) so
  // two board swaps never overlap, and every swap that lands snapshots the
  // input being typed into (snapshotEdit) and puts it back in the fresh DOM
  // (restoreEdit) -- that is what lets "Enter, keep typing" and arrow-key
  // walking survive the board being rebuilt under them.
  //
  // "New empty item below" is a CLIENT-ONLY draft row: the server never holds
  // an empty item (add_item refuses a blank name). A draft is committed with
  // after_id (+ parent_id for a Tab-nested one) and vanishes if it stays empty.

  var writeQueue = Promise.resolve();
  var inflight = 0;            // queued + running inline writes
  var lastCreatedId = "";      // id the most recent inline add produced
  var pendingRowFocus = "";    // row to re-focus after the next settle (Space toggle)
  var PENDING = "__pending__"; // a draft anchored to "whatever the queued add creates"

  function enqueueWrite(task) {
    inflight++;
    var p = writeQueue.then(task).catch(function () {}).then(function () { inflight--; });
    writeQueue = p;
    return p;
  }

  function postBody(url, values) {
    if (!window.fetch) return Promise.resolve(null);
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
      body: formEncode(values),
    }).then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) { if (html != null) applyBoardBodyUpdate(html); })
      .catch(function () {});
  }

  function listKind() { var r = boardRoot(); return r ? r.dataset.listKind : ""; }

  function rowById(id) {
    var root = boardRoot();
    if (!root || !/^\d+$/.test(String(id || ""))) return null;
    return root.querySelector('.list-item-row[data-list-item="' + id + '"]');
  }

  function itemIds(scope) {
    var out = {};
    scope.querySelectorAll(".list-item-row[data-list-item]").forEach(function (r) {
      out[r.dataset.listItem] = true;
    });
    return out;
  }

  function newestNewId(before, scope) {
    var best = "";
    scope.querySelectorAll(".list-item-row[data-list-item]").forEach(function (r) {
      var id = r.dataset.listItem;
      if (!before[id] && (!best || Number(id) > Number(best))) best = id;
    });
    return best;
  }

  function ownMain(row) { return row.querySelector(".list-item-main"); }
  function ownName(row) { return ownMain(row).querySelector(".list-item-name"); }

  function realRows() {
    var root = boardRoot();
    if (!root) return [];
    return Array.prototype.slice.call(root.querySelectorAll(".list-item-row"))
      .filter(function (r) { return !r.classList.contains("is-pending"); });
  }

  function siblingRows(row) {
    return Array.prototype.slice.call(row.parentNode.children).filter(function (r) {
      return r.classList.contains("list-item-row") &&
        !r.classList.contains("is-pending") && !r.classList.contains("is-draft");
    });
  }

  function hasChildRows(row) {
    return !!row.querySelector(".list-item-children .list-item-row");
  }

  // ---- snapshot / restore across a body swap

  function snapshotEdit() {
    var a = document.activeElement;
    if (!a || !a.classList) return null;
    if (a.classList.contains("list-item-edit") && !a.readOnly) {
      var row = a.closest(".list-item-row");
      if (!row) return null;
      a.dataset.done = "1";   // the swap removing it must not read as a blur-save
      var s = { value: a.value, start: a.selectionStart, end: a.selectionEnd };
      if (row.classList.contains("is-draft")) {
        s.draft = {
          after: row.dataset.listDraftAfter, anchor: row.dataset.listDraftAnchor,
          parent: row.dataset.listDraftParent,
        };
      } else {
        s.id = row.dataset.listItem;
        s.orig = a.dataset.orig;
      }
      return s;
    }
    if (a.classList.contains("list-item-row") && a.dataset.listItem) {
      return { rowOnly: true, id: a.dataset.listItem };
    }
    return null;
  }

  function restoreEdit(s, created) {
    if (!s) return;
    if (s.draft) {
      var after = s.draft.after === PENDING ? (created || s.draft.anchor) : s.draft.after;
      var anchor = rowById(after) ? after : s.draft.anchor;
      if (!rowById(anchor)) return;
      openDraft(anchor, s.draft.parent, {
        value: s.value, start: s.start, end: s.end,
        afterTok: (s.draft.after === PENDING && inflight > 1) ? PENDING : anchor,
      });
      return;
    }
    var row = rowById(s.id);
    if (!row) return;
    if (s.rowOnly) { row.focus({ preventScroll: true }); return; }
    startEdit(row, { value: s.value, start: s.start, end: s.end, orig: s.orig });
  }

  // ---- edit in place

  function setCaret(input, o) {
    var len = input.value.length;
    var start = o.start == null ? len : Math.min(o.start, len);
    var end = o.end == null ? start : Math.min(o.end, len);
    try { input.setSelectionRange(start, end); } catch (e) {}
  }

  function startEdit(row, o) {
    o = o || {};
    if (!row || row.classList.contains("is-draft") || row.classList.contains("is-pending")) return null;
    var live = ownMain(row).querySelector(".list-item-edit");
    if (live) { live.focus(); return live; }
    var nameEl = ownName(row);
    var input = document.createElement("input");
    input.type = "text";
    input.className = "list-item-edit";
    input.setAttribute("aria-label", "Item name");
    input.autocomplete = "off";
    input.spellcheck = false;
    input.dataset.orig = o.orig != null ? o.orig : nameEl.textContent;
    input.value = o.value != null ? o.value : nameEl.textContent;
    nameEl.hidden = true;
    nameEl.parentNode.insertBefore(input, nameEl.nextSibling);
    wireEditInput(input);
    input.focus();
    setCaret(input, o);
    return input;
  }

  function wireEditInput(input) {
    input.addEventListener("keydown", onEditKeydown);
    input.addEventListener("blur", function () {
      if (input.dataset.done || input.dataset.moving || !input.isConnected) return;
      var row = input.closest(".list-item-row");
      if (!row) return;
      if (row.classList.contains("is-draft")) commitDraft(row, input, false);
      else finishEdit(row, input, { save: true });
    });
    // Nothing inside a row's edit field may start a drag or toggle the label.
    input.addEventListener("click", function (e) { e.stopPropagation(); });
  }

  function enqueueRename(id, name) {
    return enqueueWrite(function () {
      return postBody("/ui/lists/items/" + id + "/rename", { name: name });
    });
  }

  // Put the plain text back and drop the input; saves when asked and changed.
  function finishEdit(row, input, o) {
    input.dataset.done = "1";
    var orig = input.dataset.orig;
    var v = input.value.trim();
    var save = !!(o && o.save) && v && v !== orig;
    var nameEl = ownName(row);
    nameEl.textContent = save ? v : orig;
    nameEl.hidden = false;
    input.remove();
    if (save) enqueueRename(row.dataset.listItem, v);
  }

  // Save text but KEEP editing (Tab, Alt+Shift+Arrow: the same row stays live).
  function flushRename(row, input) {
    var v = input.value.trim();
    if (v && v !== input.dataset.orig) {
      input.dataset.orig = v;
      enqueueRename(row.dataset.listItem, v);
    }
  }

  // ---- drafts (a new empty item under another)

  function buildDraft(isChild) {
    var li = document.createElement("li");
    li.className = "list-item-row is-draft" + (isChild ? " list-item-child" : "");
    li.innerHTML = '<div class="list-item-main">' +
      '<span class="list-item-drag" aria-hidden="true">&#8942;&#8942;</span>' +
      '<label class="list-item-label"><input type="checkbox" class="list-item-check" ' +
      'disabled tabindex="-1" aria-hidden="true"></label></div>';
    var input = document.createElement("input");
    input.type = "text";
    input.className = "list-item-edit";
    input.setAttribute("aria-label", "New item");
    input.placeholder = listKind() === "shopping" ? "New item" : "New to-do";
    input.autocomplete = "off";
    input.spellcheck = false;
    li.querySelector(".list-item-label").appendChild(input);
    return li;
  }

  function placeDraft(li) {
    var anchorRow = rowById(li.dataset.listDraftAnchor);
    if (!anchorRow) return false;
    var parentId = li.dataset.listDraftParent;
    if (parentId) {
      var prow = rowById(parentId);
      if (!prow) return false;
      var ul = null;
      Array.prototype.forEach.call(prow.children, function (c) {
        if (c.classList && c.classList.contains("list-item-children")) ul = c;
      });
      if (!ul) {
        ul = document.createElement("ul");
        ul.className = "list-item-list list-item-children";
        prow.appendChild(ul);
      }
      if (anchorRow !== prow && anchorRow.parentNode === ul) anchorRow.parentNode.insertBefore(li, anchorRow.nextSibling);
      else ul.appendChild(li);
    } else {
      anchorRow.parentNode.insertBefore(li, anchorRow.nextSibling);
    }
    return true;
  }

  function dropEmptyChildList(ul) {
    if (ul && ul.classList && ul.classList.contains("list-item-children") && !ul.children.length) ul.remove();
  }

  function removeDraft(li) {
    var ul = li.parentNode;
    var input = li.querySelector(".list-item-edit");
    if (input) input.dataset.done = "1";
    li.remove();
    dropEmptyChildList(ul);
  }

  function openDraft(anchorId, parentId, o) {
    o = o || {};
    var li = buildDraft(!!parentId);
    li.dataset.listDraftAnchor = anchorId;
    li.dataset.listDraftAfter = o.afterTok || anchorId;
    li.dataset.listDraftParent = parentId || "";
    if (!placeDraft(li)) return null;
    var input = li.querySelector(".list-item-edit");
    input.value = o.value || "";
    wireEditInput(input);
    input.focus();
    setCaret(input, o);
    return input;
  }

  function resolveTok(tok) { return tok === PENDING ? lastCreatedId : tok; }

  function enqueueAdd(name, afterTok, parentTok) {
    return enqueueWrite(function () {
      var v = { name: name };
      var after = resolveTok(afterTok);
      var parent = resolveTok(parentTok);
      if (after) v.after_id = after;
      if (parent) v.parent_id = parent;
      return postBody("/ui/lists/" + boardId() + "/items", v);
    });
  }

  function showPending(li, text) {
    var p = document.createElement("li");
    p.className = "list-item-row is-pending" + (li.classList.contains("list-item-child") ? " list-item-child" : "");
    p.setAttribute("aria-hidden", "true");
    p.innerHTML = '<div class="list-item-main"><span class="list-item-drag" aria-hidden="true">&#8942;&#8942;</span>' +
      '<label class="list-item-label"><input type="checkbox" class="list-item-check" disabled tabindex="-1">' +
      '<span class="list-item-name"></span></label></div>';
    p.querySelector(".list-item-name").textContent = text;
    li.parentNode.insertBefore(p, li);
  }

  // `chain` = Enter: the SAME live input becomes the next draft (cleared, still
  // focused -- iOS keeps its keyboard, and keystrokes typed before the add
  // lands are not lost); otherwise (blur) the row freezes until the swap.
  function commitDraft(row, input, chain) {
    var v = input.value.trim();
    if (!v) { removeDraft(row); return; }
    var tok = row.dataset.listDraftAfter;
    var parent = row.dataset.listDraftParent;
    enqueueAdd(v, tok, parent);
    if (chain) {
      showPending(row, v);
      input.value = "";
      row.dataset.listDraftAfter = PENDING;
    } else {
      input.dataset.done = "1";
      input.readOnly = true;
      row.classList.remove("is-draft");
      row.classList.add("is-pending");
    }
  }

  // ---- movement helpers

  function enqueueMove(id, values) {
    return enqueueWrite(function () { return postBody("/ui/lists/items/" + id + "/move", values); });
  }

  function moveRow(row, dir) {
    var sibs = siblingRows(row);
    var idx = sibs.indexOf(row);
    if (idx < 0) return;
    var before;
    if (dir < 0) {
      if (idx === 0) return;
      before = sibs[idx - 1];
    } else {
      if (idx === sibs.length - 1) return;
      before = sibs[idx + 2];
    }
    var values = scopeValues(row.parentNode);
    values.before_id = before ? before.dataset.listItem : "";
    enqueueMove(row.dataset.listItem, values);
  }

  function indentRow(row) {
    if (listKind() !== "todo" || row.dataset.listItemParent || hasChildRows(row)) return;
    var sibs = siblingRows(row);
    var prev = sibs[sibs.indexOf(row) - 1];
    if (!prev) return;
    enqueueMove(row.dataset.listItem,
      { has_parent: "1", parent_id: prev.dataset.listItem, before_id: "" });
  }

  function outdentRow(row) {
    var parent = rowById(row.dataset.listItemParent);
    if (!parent) return;
    var psibs = siblingRows(parent);
    var next = psibs[psibs.indexOf(parent) + 1];
    enqueueMove(row.dataset.listItem,
      { has_parent: "1", parent_id: "", before_id: next ? next.dataset.listItem : "" });
  }

  function neighbourRow(row, dir) {
    var rows = realRows();
    return rows[rows.indexOf(row) + dir] || null;
  }

  function focusAddBox() {
    var s = addBoxState();
    if (s && s.input) s.input.focus();
  }

  // ---- the key handler on an edit input (items and drafts alike)

  function onEditKeydown(e) {
    var input = e.target;
    var row = input.closest(".list-item-row");
    if (!row || e.isComposing || e.keyCode === 229) return;
    var draft = row.classList.contains("is-draft");
    var k = e.key;
    var todo = listKind() === "todo";

    if (e.altKey && e.shiftKey && (k === "ArrowUp" || k === "ArrowDown")) {
      e.preventDefault();
      if (!draft) { flushRename(row, input); moveRow(row, k === "ArrowUp" ? -1 : 1); }
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    if (k === "Enter") {
      e.preventDefault();
      if (draft) {
        if (!input.value.trim()) {
          var anchor = rowById(row.dataset.listDraftAnchor);
          removeDraft(row);
          if (anchor) anchor.focus({ preventScroll: true });
          else input.blur();
        } else commitDraft(row, input, true);
        return;
      }
      if (!input.value.trim()) {
        finishEdit(row, input, { save: false });
        row.focus({ preventScroll: true });
        return;
      }
      var id = row.dataset.listItem;
      var parentId = row.dataset.listItemParent || "";
      finishEdit(row, input, { save: true });
      openDraft(id, parentId, {});
      return;
    }

    if (k === "Escape") {
      e.preventDefault();
      if (draft) {
        var a2 = rowById(row.dataset.listDraftAnchor);
        removeDraft(row);
        if (a2) a2.focus({ preventScroll: true });
      } else {
        finishEdit(row, input, { save: false });
        row.focus({ preventScroll: true });
      }
      return;
    }

    if (k === "Backspace" && input.value === "") {
      e.preventDefault();
      var prev = neighbourRow(row, -1);
      if (draft) {
        removeDraft(row);
        if (prev) startEdit(prev, {});
        return;
      }
      if (hasChildRows(row)) return;   // never silently take a parent's sub-items with it
      input.dataset.done = "1";
      var delId = row.dataset.listItem;
      // Remember enough to re-add it: the name it had, its parent or section.
      var undoName = (input.dataset.orig || "").trim();
      var undoVals = { name: undoName };
      if (row.dataset.listItemParent) undoVals.parent_id = row.dataset.listItemParent;
      else {
        var secUl = row.closest("[data-list-section]");
        if (secUl && secUl.dataset.listSection) undoVals.section_id = secUl.dataset.listSection;
      }
      if (prev) startEdit(prev, {}); else focusAddBox();
      enqueueWrite(function () { return postBody("/ui/lists/items/" + delId + "/delete", {}); });
      if (undoName && window.lifedash && window.lifedash.toast) {
        window.lifedash.toast('Deleted "' + undoName + '"', 6000, {
          label: "Undo",
          onClick: function () {
            enqueueWrite(function () {
              return postBody("/ui/lists/" + boardId() + "/items", undoVals);
            });
          },
        });
      }
      return;
    }

    if (k === "Tab" && todo) {
      e.preventDefault();
      if (draft) {
        if (row.dataset.listDraftAfter === PENDING) return;
        var anchorId = row.dataset.listDraftAnchor;
        var anchorRow = rowById(anchorId);
        if (!anchorRow) return;
        var newParent = null;
        if (!e.shiftKey && !row.dataset.listDraftParent && !anchorRow.dataset.listItemParent) {
          newParent = anchorId;                       // under the row it follows
        } else if (e.shiftKey && row.dataset.listDraftParent) {
          newParent = "";                             // back out, after its parent
          anchorId = row.dataset.listDraftParent;
        } else return;
        var ul = row.parentNode;
        input.dataset.moving = "1";
        var start = input.selectionStart, end = input.selectionEnd;
        row.dataset.listDraftParent = newParent;
        row.dataset.listDraftAnchor = anchorId;
        row.dataset.listDraftAfter = anchorId;
        row.classList.toggle("list-item-child", !!newParent);
        placeDraft(row);
        dropEmptyChildList(ul);
        input.focus();
        setCaret(input, { start: start, end: end });
        delete input.dataset.moving;
        return;
      }
      flushRename(row, input);
      if (e.shiftKey) outdentRow(row); else indentRow(row);
      return;
    }

    if ((k === "ArrowUp" || k === "ArrowDown") && !e.shiftKey) {
      var target = neighbourRow(row, k === "ArrowUp" ? -1 : 1);
      if (target && !target.classList.contains("is-draft")) {
        e.preventDefault();
        startEdit(target, { start: input.selectionStart });
      }
      return;
    }
  }

  // ---- row-level keys (a row focused but not editing) + the click that starts it

  function wireInlineEdit() {
    var root = boardRoot();
    if (!root || root.dataset.listEditWired) return;
    root.dataset.listEditWired = "1";

    root.addEventListener("click", function (e) {
      var name = e.target.closest && e.target.closest(".list-item-name");
      if (!name) return;
      var row = name.closest(".list-item-row");
      if (!row || row.classList.contains("is-pending")) return;
      // The name sits inside the checkbox's <label>; without this the click
      // would also toggle the item. The checkbox itself still does.
      e.preventDefault();
      startEdit(row, {});
    });

    root.addEventListener("keydown", function (e) {
      var row = e.target;
      if (!row.classList || !row.classList.contains("list-item-row") || !row.dataset.listItem) return;
      var k = e.key;
      if (e.altKey && e.shiftKey && (k === "ArrowUp" || k === "ArrowDown")) {
        e.preventDefault();
        pendingRowFocus = row.dataset.listItem;
        moveRow(row, k === "ArrowUp" ? -1 : 1);
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (k === " " || k === "Spacebar") {
        var cb = ownMain(row).querySelector(".list-item-check");
        if (!cb) return;
        e.preventDefault();
        pendingRowFocus = row.dataset.listItem;
        cb.click();
      } else if (k === "Enter") {
        e.preventDefault();
        startEdit(row, {});
      } else if (k === "ArrowUp" || k === "ArrowDown") {
        var t = neighbourRow(row, k === "ArrowUp" ? -1 : 1);
        if (t) { e.preventDefault(); t.focus(); }
      } else if (k === "Tab" && listKind() === "todo") {
        // Same nest/un-nest as while editing; plain Tab/Shift+Tab on a row
        // that can't move keeps its normal focus-walking meaning.
        if (e.shiftKey && row.dataset.listItemParent) {
          e.preventDefault(); pendingRowFocus = row.dataset.listItem; outdentRow(row);
        } else if (!e.shiftKey && !row.dataset.listItemParent && !hasChildRows(row) &&
                   siblingRows(row).indexOf(row) > 0) {
          e.preventDefault(); pendingRowFocus = row.dataset.listItem; indentRow(row);
        }
      }
    });
  }

  var autofocusDone = false;
  function afterSettleInline() {
    wireInlineEdit();
    if (pendingRowFocus) {
      var r = rowById(pendingRowFocus);
      pendingRowFocus = "";
      if (r) r.focus({ preventScroll: true });
    }
    // An empty board opens ready to type into -- once per real page load, not
    // on every swap (a swap must never yank focus out of somewhere else).
    if (!autofocusDone && boardRoot()) {
      autofocusDone = true;
      var s = addBoxState();
      var ae = document.activeElement;
      var typing = ae && ae.matches && ae.matches("input, textarea, select");
      if (s && s.input && !boardRoot().querySelector(".list-item-row") && !typing) {
        s.input.focus({ preventScroll: true });
      }
    }
  }

  // ---------------------------------------------------------------- sortable

  var sortInstances = [];

  function destroyStaleSortables() {
    sortInstances = sortInstances.filter(function (inst) {
      if (document.contains(inst.el)) return true;
      inst.sortable.destroy();
      return false;
    });
  }

  function alreadyWired(el) {
    return sortInstances.some(function (inst) { return inst.el === el; });
  }

  function scopeValues(list) {
    // What /move needs to say "leave this field alone" vs "this is now its
    // value" -- has_section/has_parent flags (see ui.py's own move route).
    var v = {};
    if (list.dataset.listScope === "top") {
      v.has_section = "1";
      v.section_id = list.dataset.listSection || "";
    } else if (list.dataset.listScope === "children") {
      v.has_parent = "1";
      v.parent_id = list.dataset.listParent || "";
    }
    return v;
  }

  function wireSortables() {
    if (!window.Sortable) return;
    destroyStaleSortables();
    document.querySelectorAll("[data-list-sortable]").forEach(function (list) {
      if (alreadyWired(list)) return;
      var scope = list.dataset.listScope || "";
      var group = scope === "top" || scope === "children"
        ? "list-" + boardId() + "-" + scope
        : "list-" + boardId() + "-" + scope + "-" + (list.closest("[data-list-group]")
            ? list.closest("[data-list-group]").dataset.listGroup : "solo");
      var sortable = new window.Sortable(list, {
        group: group,
        animation: 150,
        delay: 120,
        delayOnTouchOnly: true,
        handle: ".list-item-drag",
        ghostClass: "list-item-ghost",
        chosenClass: "list-item-chosen",
        onEnd: function (evt) {
          var itemId = evt.item.dataset.listItem;
          if (!itemId) return;
          var values = scopeValues(evt.to);
          // The item that should end up right AFTER the dropped one -- the
          // route resolves this to an absolute position itself (same
          // "which real neighbour, not which index" reasoning projects.js's
          // own moveItem/reorderBucket follow with their own before_id).
          var beforeEl = evt.item.nextElementSibling;
          values.before_id = beforeEl && beforeEl.dataset.listItem ? beforeEl.dataset.listItem : "";
          csrfSafePost("/ui/lists/items/" + itemId + "/move", values);
        },
      });
      sortInstances.push({ el: list, sortable: sortable });
    });
  }

  // -------------------------------------------------------------------- init

  function wireAll() {
    wireNewList();
    wireSettingsPopover();
    wireAddBox();
    wireAddSectionButton();
    wireItemButtons();
    wireEditPopover();
    wireSectionDeletePopover();
    wireTrashDeletePopover();
    wireContextMenu();
    wireSortables();
    afterSettleInline();
  }

  wireAll();
  // Once per real page load, not per swap -- see wireTrashUndo's own comment
  // on why it isn't folded into wireAll().
  wireTrashUndo();
  document.body.addEventListener("htmx:afterSettle", wireAll);
})();
