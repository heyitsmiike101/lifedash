// Assignee picker: one shared type-to-autocomplete box for every place a
// Projects card's assignee is set (the card editor's strip, the bulk bar's
// Assign, the card menu's Assign). Matches existing people (Actors) by display
// name, case-insensitive substring, from GET /ui/projects/people; when what you
// typed matches nobody exactly it offers "Add <name>", which POSTs
// /ui/projects/people (display name only, no API key) and picks the new person.
//
// Templates render a placeholder: <div data-assignee-picker data-current-name="Hark">.
//   data-assign-item="ID"  -> this file posts the assignment to the item itself
//   otherwise              -> a bubbling "assignee:pick" event ({handle, name};
//                             handle "" = unassigned) for the host (projects.js).
// projects.js's card menu builds its own with window.lifedashAssignee.create.
// Keys: Up/Down move, Enter picks, Escape closes (and, while the list is
// open, stops there so it never also closes the editor or menu around it).
(function () {
  "use strict";

  var SRC = "/ui/projects/people";

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  // opts: { currentName, onPick(handle, name) } -> the picker's root element.
  function create(opts) {
    var root = el("div", "assignee-picker");
    var input = el("input", "assignee-input");
    input.type = "text";
    input.name = "assignee_q";
    input.autocomplete = "off";
    input.placeholder = "Unassigned";
    input.value = opts.currentName || "";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-label", "Assignee");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    var list = el("ul", "assignee-list");
    list.setAttribute("role", "listbox");
    list.hidden = true;
    root.appendChild(input);
    root.appendChild(list);

    var shown = [];     // [{handle, name, add?, clear?}]
    var active = -1;
    var seq = 0;

    function isOpen() { return !list.hidden; }
    function close() {
      list.hidden = true;
      active = -1;
      input.setAttribute("aria-expanded", "false");
    }
    function paintActive() {
      Array.prototype.forEach.call(list.children, function (li, i) {
        li.classList.toggle("is-active", i === active);
        li.setAttribute("aria-selected", i === active ? "true" : "false");
      });
    }
    function render(typed, data) {
      shown = [{ clear: true, handle: "", name: "Unassigned" }];
      data.people.forEach(function (p) { shown.push({ handle: p.handle, name: p.name }); });
      if (typed && !data.exact) shown.push({ add: true, name: typed });
      list.innerHTML = "";
      shown.forEach(function (opt, i) {
        var li = el("li", "assignee-opt" + (opt.add ? " is-add" : "") + (opt.clear ? " is-clear" : ""));
        li.setAttribute("role", "option");
        li.textContent = opt.add ? "Add " + opt.name
          : opt.clear ? opt.name : opt.name + " (@" + opt.handle + ")";
        li.addEventListener("mousedown", function (e) { e.preventDefault(); pick(opt); });
        li.addEventListener("mousemove", function () { active = i; paintActive(); });
        list.appendChild(li);
      });
      // With something typed, Enter should land on the best match.
      active = typed ? (shown.length > 1 ? 1 : 0) : -1;
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      paintActive();
    }
    function refresh() {
      var typed = input.value.trim();
      var mine = ++seq;
      fetch(SRC + "?q=" + encodeURIComponent(typed), { headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : { people: [], exact: false }; })
        .then(function (data) { if (mine === seq) render(typed, data); })
        .catch(function () { /* offline: leave the list as it was */ });
    }
    function done(handle, name) {
      seq++;
      close();
      input.value = name || "";
      opts.onPick(handle, name || "");
    }
    function pick(opt) {
      if (opt.add) {
        fetch(SRC, {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: "name=" + encodeURIComponent(opt.name),
        })
          .then(function (r) { if (!r.ok) throw new Error("add failed"); return r.json(); })
          .then(function (p) { done(p.handle, p.name); })
          .catch(function () {
            if (window.lifedash && window.lifedash.toast) window.lifedash.toast("Couldn't add that person");
          });
        return;
      }
      done(opt.handle, opt.clear ? "" : opt.name);
    }

    input.addEventListener("focus", function () { input.select(); refresh(); });
    input.addEventListener("input", refresh);
    input.addEventListener("blur", function () {
      // Leaving without choosing puts the current assignee's name back.
      setTimeout(function () { if (isOpen()) close(); input.value = opts.currentName || ""; }, 120);
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        if (!isOpen()) { refresh(); return; }
        var n = shown.length;
        active = (active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
        paintActive();
      } else if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        if (isOpen() && active >= 0 && shown[active]) pick(shown[active]);
      } else if (e.key === "Escape" && isOpen()) {
        e.preventDefault();
        e.stopPropagation();
        close();
        input.value = opts.currentName || "";
      }
    }, true);
    return root;
  }

  function mountAll(scope) {
    (scope || document).querySelectorAll("[data-assignee-picker]:not([data-mounted])").forEach(function (host) {
      host.setAttribute("data-mounted", "1");
      var picker = create({
        currentName: host.dataset.currentName || "",
        onPick: function (handle, name) {
          var itemId = host.dataset.assignItem;
          if (itemId && window.htmx) {
            window.htmx.ajax("POST", "/ui/projects/items/" + itemId + "/field", {
              target: "#item-strip", swap: "outerHTML", values: { field: "assignee", value: handle },
            });
          }
          host.dispatchEvent(new CustomEvent("assignee:pick", { bubbles: true, detail: { handle: handle, name: name } }));
        },
      });
      host.appendChild(picker);
    });
  }

  window.lifedashAssignee = { create: create, mountAll: mountAll };
  document.addEventListener("DOMContentLoaded", function () { mountAll(); });
  document.addEventListener("htmx:afterSettle", function () { mountAll(); });
  mountAll();
})();
