window.lifedash = window.lifedash || {};

// The offline shell. Registered from here (rather than a <script> tag of its
// own in base.html) because a service worker registration is one line and
// giving it a whole extra network request for a dedicated script would be a
// worse trade than the three lines it costs to fold in here.
//
// The `?v=` on the URL is what makes a new deploy actually take: browsers
// only re-fetch and re-run install/activate on a service worker when the
// SCRIPT URL'S BYTES differ from what's registered, and this script's own
// bytes rarely change -- so without a cache-busting query string, a phone
// that registered this worker once would keep running it forever, never
// picking up a bugfix inside sw.js itself. Reusing the same
// meta[name="app-build"] version-watch.js already reads means one number
// governs both "which build is this tab on" and "which worker should be
// running" rather than inventing a second one.
//
// Feature-detected, not gated on anything else: every browser this app is
// used from (recent Chrome, Safari/WebKit on the iPhone this whole thing is
// built for) supports service workers, but a LAN app with no login has no
// business hard-failing on the one that doesn't.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    var meta = document.querySelector('meta[name="app-build"]');
    var version = meta ? meta.getAttribute("content") : "dev";
    navigator.serviceWorker
      .register("/sw.js?v=" + encodeURIComponent(version || "dev"))
      .catch(function () {
        // Offline support degrading to "no offline support" is not worth a
        // toast -- the app already works fine online, which is the only
        // mode this LAN-only, no-login dashboard is ever really used in.
      });
  });
}

// The #toast-root element and .toast styles were already in the shell but
// nothing ever put anything in them. Used for the failures that happen away
// from a request htmx is managing -- an image upload that didn't take, most of
// all, which otherwise fails completely silently.
// `action` is optional -- `{label, onClick}` -- for the handful of writes
// worth offering an Undo on (lists.js's own delete-to-Trash is the first).
lifedash.toast = function (message, ms, action) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = "toast";
  el.setAttribute("role", "status");
  if (action) {
    el.classList.add("toast-with-action");
    const text = document.createElement("span");
    text.textContent = message;
    el.appendChild(text);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-small";
    btn.textContent = action.label;
    btn.addEventListener("click", function () {
      el.remove();
      action.onClick();
    });
    el.appendChild(btn);
  } else {
    el.textContent = message;
  }
  root.appendChild(el);
  setTimeout(() => el.remove(), ms || 5000);
};


// Mark the nav entry for the page you're on. Done client-side from the URL
// rather than threaded through every route's template context: the sidebar is
// rendered by one shared partial from a context built in _sidebar_context(),
// which has no idea which page it's being rendered into. It matters most in the
// bottom-bar layout, where a tab bar with no current-tab indicator is just a
// row of buttons.
(function () {
  // Every page is one segment now (/notes, /weather), so the nav-highlight
  // lookup is just the first path segment. The reserved names are excluded
  // because those paths are NOT sections and never have a nav entry -- without
  // the guard, /api-docs would look up a section called "api-docs" and, more
  // to the point, this would silently start matching things that aren't pages.
  const RESERVED = ["api", "ui", "media", "static", "docs", "redoc",
                    "openapi.json", "api-docs", "api-docs.md", "llms.txt",
                    "favicon.ico"];
  const path = window.location.pathname;
  const first = (path.match(/^\/([^/?#]+)/) || [])[1];
  const slug = path === "/" ? "overview" : first;
  if (!slug || RESERVED.indexOf(slug) !== -1) return;
  // querySelectorAll, not querySelector: slice 17C gave an unpinned section a
  // SECOND link -- the same row, once in the main list (hidden on a phone by
  // app.css) and once inside the phone bar's More panel -- so the one visible
  // copy on a phone must not depend on which one happens to come first in the
  // DOM.
  const links = document.querySelectorAll(`.nav-link[data-slug="${CSS.escape(slug)}"]`);
  links.forEach(function (link) {
    link.classList.add("is-current");
    link.setAttribute("aria-current", "page");
  });
})();

// The phone bar's More tab (slice 17C) is a bare <details> -- no JS needed to
// open or close it -- except for the one thing <details> has no notion of on
// its own: closing itself again once something inside it was picked. Same
// two-line idea as files.js's own `.files-more` overflow menu.
document.addEventListener("click", function (e) {
  if (!e.target.closest(".nav-more-menu")) return;
  var open = document.querySelector(".nav-more[open]");
  if (open) open.open = false;
});

// Drag-to-reorder for the Settings menu list. No-op on every page without one.
//
// Posted with fetch rather than a form for the same reason every other write
// control in this app moved to XHR: a real form submission from a page served
// over plain HTTP makes the browser interrupt with a security warning first.
//
// The whole resulting order goes to the server, not "moved X to N" -- a drag
// knows the arrangement it produced and nothing else, and rebuilding from the
// result means a half-applied move can't leave the menu somewhere no drag
// could have put it.
//
// Re-run on every htmx swap, not just once at load: the rename input, the
// Show checkbox and the move arrows all answer with an out-of-band swap of
// this whole #menu-order div (see partials/menu_panel_oob.html), specifically
// so a rename or a toggle no longer reloads the page. htmx's default OOB swap
// replaces the div's outerHTML, which is a brand new DOM node with none of
// the listeners below attached -- so init() has to run again after every
// such swap or a drag right after a rename would silently do nothing.
(function () {
  function init() {
    const list = document.getElementById("menu-order");
    if (!list || list.dataset.dragWired) return;
    list.dataset.dragWired = "1";

    let dragging = null;

    function rowUnderCursor(y) {
      // The row whose midpoint the cursor has passed. Comparing against
      // midpoints (rather than edges) is what makes the placeholder settle
      // instead of flickering between two rows while the pointer sits on a
      // boundary.
      const rows = [...list.querySelectorAll(".menu-order-row:not(.is-dragging)")];
      return rows.find((row) => {
        const box = row.getBoundingClientRect();
        return y < box.top + box.height / 2;
      });
    }

    list.addEventListener("dragstart", (e) => {
      // The rename box and the Show checkbox live inside a draggable row
      // (HTML5 drag has no per-child opt-out), so a click-drag meant to
      // select text or toggle the box would otherwise pick the whole row up
      // instead.
      if (e.target.closest(".menu-order-name, .menu-order-show")) {
        e.preventDefault();
        return;
      }
      const row = e.target.closest(".menu-order-row");
      if (!row) return;
      dragging = row;
      row.classList.add("is-dragging");
      e.dataTransfer.effectAllowed = "move";
      // Firefox refuses to start a drag unless some data is set.
      e.dataTransfer.setData("text/plain", row.dataset.slug || "");
    });

    list.addEventListener("dragover", (e) => {
      if (!dragging) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      const before = rowUnderCursor(e.clientY);
      if (before) list.insertBefore(dragging, before);
      else list.appendChild(dragging);
    });

    list.addEventListener("dragend", () => {
      if (!dragging) return;
      dragging.classList.remove("is-dragging");
      dragging = null;
      save(list);
    });
  }

  function save(list) {
    const slugs = [...list.querySelectorAll(".menu-order-row")]
      .map((row) => row.dataset.slug)
      .filter(Boolean);
    const body = new URLSearchParams({ slugs: slugs.join(",") });
    list.classList.add("is-saving");
    fetch("/ui/settings/menu/order", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
    })
      .then((r) => {
        if (!r.ok) throw new Error(r.status);
        // Reload so the sidebar and the arrows' disabled states match the list
        // you just rearranged -- they are rendered server-side and would
        // otherwise disagree with what's on screen.
        window.location.reload();
      })
      .catch(() => {
        list.classList.remove("is-saving");
        window.location.reload();
      });
  }

  init();
  document.body.addEventListener("htmx:afterSwap", init);
})();

// A long post is capped, and says so, and opens.
//
// The cap is CSS; whether a given post has actually hit it is not something
// CSS can answer, so it is measured after render. Without the measurement the
// choice is an unconditional "Show more" on every post -- including the
// one-liners, where it is a lie -- or none at all, which is what migrated
// research briefings had: several thousand words, cut off at the cap, with
// nothing to click.
//
// The same measurement lights the fade on a clipped note tile. A tile already
// opens when you click it, so it needs the signal but not the button.
(function () {
  "use strict";

  function measure(root) {
    const scope = root && root.querySelectorAll ? root : document;

    scope.querySelectorAll(".post-card").forEach((card) => {
      const body = card.querySelector(".post-body");
      const more = card.querySelector("[data-post-more]");
      if (!body || !more) return;
      const open = card.classList.contains("is-open");
      // Measured against the cap, so it has to be asked while the cap is on.
      const clipped = !open && body.scrollHeight - body.clientHeight > 4;
      body.classList.toggle("is-clipped", clipped);
      more.hidden = !clipped && !open;
    });

    scope.querySelectorAll(".note-tile-body").forEach((body) => {
      if (body.classList.contains("post-body")) return;   // handled above
      body.classList.toggle("is-clipped", body.scrollHeight - body.clientHeight > 4);
    });
  }

  document.addEventListener("click", (e) => {
    const button = e.target.closest("[data-post-more]");
    if (!button) return;
    const card = button.closest(".post-card");
    const open = card.classList.toggle("is-open");
    button.textContent = open ? "Show less" : "Show more";
    if (!open) {
      // Collapsing from half way down a long post would otherwise leave the
      // page somewhere in the middle of a card that is no longer there.
      card.scrollIntoView({ block: "nearest" });
      measure(card);
    } else {
      card.querySelector(".post-body").classList.remove("is-clipped");
    }
  });

  document.addEventListener("DOMContentLoaded", () => measure(document));
  // The feed is replaced wholesale on any write, and a tile's height is only
  // known once its images have arrived.
  document.body.addEventListener("htmx:afterSettle", (e) => measure(e.target));
  window.addEventListener("load", () => measure(document));
  window.addEventListener("resize", () => measure(document));
  measure(document);
})();


// ------------------------------------------------------------ settings tabs
//
// Global / This device, across the top of Settings. Client-side only -- every
// panel is already in the page, this just shows one half and hides the
// other, so there is no round trip and no flash of the wrong tab while htmx
// swaps something on the page underneath. Remembered per device in
// localStorage rather than the URL: a deep link like #location still has to
// keep working (see the anchor-follow block below), and a query string would
// fight it for the same job.
(function () {
  "use strict";
  const tabs = document.getElementById("settings-tabs");
  if (!tabs) return;

  const KEY = "lifedash_settings_tab";
  const buttons = [...tabs.querySelectorAll("[data-tab-btn]")];
  const panels = [...document.querySelectorAll("[data-tab-panel]")];

  function show(name) {
    if (!buttons.some((b) => b.dataset.tabBtn === name)) name = "global";
    buttons.forEach((b) => {
      const active = b.dataset.tabBtn === name;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    panels.forEach((p) => { p.hidden = p.dataset.tabPanel !== name; });
    try { localStorage.setItem(KEY, name); } catch (e) { /* private mode, etc. */ }
  }

  tabs.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-tab-btn]");
    if (btn) show(btn.dataset.tabBtn);
  });

  // A hash landing on a row inside a panel (an old #nas-style bookmark, say)
  // should open that panel rather than leaving it hidden underneath the tab
  // that happened to be remembered -- checked before the remembered tab, so a
  // deep link always wins over whatever was last open on this device.
  let initial = null;
  if (location.hash) {
    const target = document.getElementById(location.hash.slice(1));
    const panel = target && target.closest("[data-tab-panel]");
    if (panel) initial = panel.dataset.tabPanel;
  }
  if (!initial) {
    try { initial = localStorage.getItem(KEY); } catch (e) { initial = null; }
  }
  show(initial || "global");
})();

// ----------------------------------------------------- settings/jump-nav
//
// The Global tab's desktop rail and phone accordion. Both read the SAME
// panel list (every [data-collapsible] under [data-settings-columns]), so
// adding a panel to settings.html is the only step -- neither half of this
// needs to be told about it separately.
//
// Desktop: the rail is a plain hash-link list; a browser's own default hash
// jump already scrolls to the right panel with no JS at all. What JS adds is
// the "you are here" highlight, via IntersectionObserver -- scroll position
// isn't known at load, only once the browser has laid the page out and the
// user has (maybe) moved, so this can't be rendered server-side.
//
// Phone (below 1000px, matching app.css's own breakpoint): the panels
// collapse to accordions. Nothing here changes the server-rendered markup --
// a client with JS off, or a search engine, still gets every panel open,
// which degrades to exactly the desktop layout rather than a broken one.
(function () {
  "use strict";
  const columns = document.querySelector("[data-settings-columns]");
  const rail = document.querySelector("[data-settings-rail]");
  if (!columns) return;
  const panels = [...columns.querySelectorAll(":scope > [data-collapsible]")];
  if (!panels.length) return;

  const MOBILE = () => window.matchMedia("(max-width: 999px)").matches;

  // ---- phone accordion ----
  //
  // Collapsed by default; the one the URL hash names (if any) opens instead.
  // Re-run on resize (not just load) so rotating a tablet across the 1000px
  // line, or a browser window being resized on a desktop, doesn't strand a
  // panel that was opened as a mobile accordion in a state the CSS at the
  // new width just ignores anyway -- the class itself is harmless above
  // 1000px (the CSS only reads it in the max-width query), this just keeps
  // the h2's aria-expanded/tabindex honest either way.
  function openPanel(panel) {
    panel.classList.add("is-open");
    const h2 = panel.querySelector(":scope > h2");
    if (h2) h2.setAttribute("aria-expanded", "true");
  }
  function closePanel(panel) {
    panel.classList.remove("is-open");
    const h2 = panel.querySelector(":scope > h2");
    if (h2) h2.setAttribute("aria-expanded", "false");
  }
  function targetPanelFromHash() {
    if (!location.hash) return null;
    const target = document.getElementById(location.hash.slice(1));
    if (!target) return null;
    return target.closest("[data-collapsible]");
  }
  function setUpAccordion() {
    const targeted = targetPanelFromHash();
    panels.forEach((panel) => {
      const h2 = panel.querySelector(":scope > h2");
      if (h2 && !h2.hasAttribute("tabindex")) {
        h2.setAttribute("tabindex", "0");
        h2.setAttribute("role", "button");
        h2.addEventListener("click", () => {
          if (!MOBILE()) return;
          panel.classList.contains("is-open") ? closePanel(panel) : openPanel(panel);
        });
        h2.addEventListener("keydown", (e) => {
          if (!MOBILE()) return;
          if (e.key !== "Enter" && e.key !== " ") return;
          e.preventDefault();
          h2.click();
        });
      }
      if (panel === targeted) openPanel(panel); else closePanel(panel);
    });
    if (targeted) targeted.scrollIntoView({ block: "start" });
  }
  setUpAccordion();
  window.addEventListener("hashchange", setUpAccordion);

  // ---- desktop rail highlight ----
  if (rail) {
    const links = new Map(
      [...rail.querySelectorAll("[data-rail-for]")].map((a) => [a.dataset.railFor, a])
    );
    const setCurrent = (id) => {
      links.forEach((a, key) => a.classList.toggle("is-current", key === id));
    };
    // rootMargin pulls the trigger line up to just under the header rather
    // than the exact top of the viewport -- a panel that has JUST scrolled
    // under the top edge should still read as current a moment longer,
    // rather than the highlight jumping to the next one the instant the
    // outgoing panel's top pixel leaves.
    // The observer's own trigger band (see rootMargin below) never reaches
    // the LAST panel if the page can't scroll far enough to carry that
    // panel's top into it -- a short final section (Documentation, here)
    // can sit well below the fold with room to spare, so the browser simply
    // stops scrolling once the bottom of the page is reached and that
    // panel's top never crosses the line. Both signals feed one function
    // instead of fighting each other in whichever order they happen to
    // fire: the observer records what it last saw crossing the line, a
    // plain scroll listener checks the unambiguous "page can't scroll any
    // further" case, and atBottom always wins when both are true at once.
    let lastIntersecting = null;
    function updateCurrent() {
      const atBottom =
        window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
      if (atBottom) setCurrent(panels[panels.length - 1].id);
      else if (lastIntersecting) setCurrent(lastIntersecting);
    }
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting);
        if (!visible.length) return;
        // Highest on the page among those currently crossing the line.
        visible.sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        lastIntersecting = visible[0].target.id;
        updateCurrent();
      },
      { rootMargin: "-10% 0px -70% 0px" }
    );
    panels.forEach((p) => observer.observe(p));
    window.addEventListener("scroll", updateCurrent, { passive: true });

    // A rail click's own target is unambiguous -- set it immediately rather
    // than waiting on the scroll settling and the two signals above to
    // agree on where it landed.
    rail.addEventListener("click", (e) => {
      const link = e.target.closest("[data-rail-for]");
      if (link) setCurrent(link.dataset.railFor);
    });
  }
})();

// --------------------------------------------------------- settings/location
//
// The Location panel's derived place name: read-only, never typed, so it has
// to be cleared the instant the ZIP it was derived from changes -- otherwise
// a still-visible name from the OLD zip reads as though it already matches
// the one now sitting in the box above it.
(function () {
  "use strict";
  const zipInput = document.getElementById("location-zip-input");
  const labelValue = document.getElementById("location-label-value");
  if (!zipInput || !labelValue) return;
  const savedZip = zipInput.value;

  zipInput.addEventListener("input", () => {
    if (zipInput.value === savedZip) return;   // typed back to what's saved
    labelValue.textContent = "Save this ZIP to fill this in.";
    labelValue.classList.add("location-label-empty");
  });
})();

// ---------------------------------------------------------------- NAS rows
//
// The Settings NAS panel is a list of saved boxes, each with its own edit form
// folded away underneath it. Only one is ever open: several open at once means
// several sets of identically-named fields on one page, and "Save" then has to
// guess which one you meant. hx-include="closest form" is what keeps each
// form's post to itself.
(function () {
  "use strict";

  function closeAll() {
    document.querySelectorAll("[data-nas-form]").forEach(function (form) {
      form.hidden = true;
    });
    disarm();
  }

  // Put every armed Remove back to being an ordinary button. Anything else you
  // click counts as changing your mind, which is the point of arming it.
  function disarm() {
    document.querySelectorAll("[data-nas-del-go]").forEach(function (go) {
      go.hidden = true;
    });
    document.querySelectorAll("[data-nas-del]").forEach(function (btn) {
      btn.hidden = false;
    });
  }

  function open(id) {
    closeAll();
    var form = document.querySelector('[data-nas-form="' + (id || "") + '"]');
    if (!form) return;
    form.hidden = false;
    var first = form.querySelector("input:not([type=hidden])");
    if (first) first.focus();
  }

  document.addEventListener("click", function (e) {
    var edit = e.target.closest("[data-nas-edit]");
    if (edit) return open(edit.dataset.nasEdit);

    if (e.target.closest("[data-nas-add]")) return open("");

    if (e.target.closest("[data-nas-cancel]")) {
      closeAll();
      return;
    }

    // The armed button posts on its own (hx-post); all this has to do is not
    // disarm it out from under the click that is about to land.
    if (e.target.closest("[data-nas-del-go]")) return;

    var del = e.target.closest("[data-nas-del]");
    if (del) {
      closeAll();
      var go = document.querySelector(
        '[data-nas-del-go="' + del.dataset.nasDel + '"]'
      );
      if (go) {
        del.hidden = true;
        go.hidden = false;
      }
      return;
    }

    disarm();
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") disarm();
  });
})();

// "/" jumps to the page's search box, the reflex every one of these pages
// gets for free rather than each wiring its own.
//
// Every page that has a search box puts it in one of two shapes: the
// homepage's `.home-search input`, or a plain `input[name="q"]` on Notes and
// Posts (see section_notes.html / section_posts.html). One listener that
// tries the first shape, then the second, covers all of them without this
// script needing to know which page it is on.
//
// The guard list is exactly "places where / is a character you're typing,
// not a shortcut": any input/textarea/select, anything contenteditable (a
// note's WYSIWYG body has its own "/" -- the slash-command menu -- and this
// must never steal that keystroke from it), and any held modifier, which
// means a real slash shortcut (ctrl+/, cmd+/) elsewhere is left alone. It
// also backs off while a note is open: #note-modal is filled with the editor
// markup only while a note is up (notes_sync.js's `busy()` reads the same
// firstElementChild to know a note is open), and the modal has no search box
// of its own for this to find.
(function () {
  "use strict";

  document.addEventListener("keydown", function (e) {
    if (e.key !== "/") return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    var target = e.target;
    var tag = target && target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (target && target.isContentEditable) return;

    var modal = document.getElementById("note-modal");
    if (modal && modal.firstElementChild) return;

    var input = document.querySelector(".home-search input")
      || document.querySelector('input[name="q"]');
    if (!input) return;

    e.preventDefault();
    input.focus();
  });
})();

// Generic keyboard activation for a div/span standing in as a button,
// opted into via [data-kbd-activate] rather than bare role="button" -- the
// Settings accordion heading (wired in the settings/jump-nav IIFE above)
// already has its own dedicated keydown handler for its own role="button"
// h2, and a second, generic listener on the same key would have fired
// right alongside it and toggled the panel straight back to where it
// started. The opt-in attribute is what keeps this from doubling up with
// that (or any future) feature-specific handler while still needing no new
// per-feature listener of its own -- board cards (projects_board.html) are
// the case that actually needed this: a `hx-trigger="click"` div reachable
// by Tab but where Enter/Space did nothing.
document.addEventListener("keydown", function (e) {
  if (e.key !== "Enter" && e.key !== " ") return;
  var el = e.target.closest && e.target.closest("[data-kbd-activate]");
  if (!el) return;
  if (el.getAttribute("aria-disabled") === "true" || el.disabled) return;
  e.preventDefault();
  el.click();
});

// Focus trap for any [data-focus-trap] container -- the open note modal
// (note_editor_modal.html) today, generic so a future dialog can opt in by
// adding the attribute instead of duplicating this.
//
// A MutationObserver on the whole body, not htmx:afterSettle, because the
// note modal's own open/close paths are not all htmx swaps: opening one IS
// (hx-swap="innerHTML" into #note-modal), but notes.js closes it with a
// plain `modal.parentNode.innerHTML = ""` (see closeModal), which fires no
// htmx event at all. Watching the DOM directly is what catches both without
// this file needing to know which path notes.js took -- which is also what
// keeps this out of notes.js entirely, per this slice's own instructions to
// leave the editor's internals alone.
(function () {
  "use strict";
  if (!("MutationObserver" in window)) return;

  var FOCUSABLE_SEL =
    'a[href], button:not([disabled]), textarea:not([disabled]), ' +
    'input:not([disabled]):not([type="hidden"]), select:not([disabled]), ' +
    '[tabindex]:not([tabindex="-1"]), [contenteditable="true"]';

  // container -> the element to return focus to when it closes. A Map, not a
  // single slot, because split view can open a second trapped panel while
  // the first is still up.
  var trapped = new Map();

  // The element to hand focus back to when a trap closes. document.activeElement
  // alone is not enough for two reasons seen in the real-browser check:
  // WebKit does not focus a <button> when you click it (Safari behaviour, on
  // purpose), so at open time activeElement is <body>; and "Start a note"
  // re-renders the whole wall, so the button that was clicked is a detached
  // node by the time the modal closes. So: remember the last pointer target
  // as a fallback, and remember a selector that can find its replacement.
  var lastPointerTarget = null;
  var pendingReturn = null;
  document.addEventListener("pointerdown", function (e) {
    var t = e.target && e.target.closest ? e.target.closest(FOCUSABLE_SEL) : null;
    lastPointerTarget = t || e.target;
  }, true);

  function rememberOpener() {
    var el = document.activeElement;
    if (!el || el === document.body) el = lastPointerTarget;
    if (!el || el === document.body || !el.getAttribute) return null;
    var selector = null;
    if (el.id) selector = "#" + el.id;
    else {
      for (var i = 0; i < el.attributes.length; i++) {
        var name = el.attributes[i].name;
        if (name.indexOf("data-") === 0) { selector = "[" + name + "]"; break; }
      }
    }
    return { el: el, selector: selector };
  }

  function resolveOpener(opener) {
    var el = null;
    if (opener) {
      if (opener.el && document.body.contains(opener.el)) el = opener.el;
      else if (opener.selector) el = document.querySelector(opener.selector);
    }
    // No opener at all is the normal case for a modal that arrived with the
    // page ("Start a note" is a full navigation to /notes?note=, and so is a
    // deep link) -- a page can nominate where focus should land instead.
    return el || document.querySelector("[data-focus-return]");
  }

  function focusablesIn(container) {
    return [].slice.call(container.querySelectorAll(FOCUSABLE_SEL)).filter(function (el) {
      // getClientRects, not :visible (jQuery-only) or offsetParent (blind to
      // position:fixed ancestors, which the modal backdrop itself is) -- an
      // empty rect list is what a display:none or detached element gives.
      return el.getClientRects().length > 0;
    });
  }

  document.addEventListener(
    "keydown",
    function (e) {
      if (e.key !== "Tab" || !trapped.size) return;
      // The most recently opened trap wins -- same "topmost wins" rule
      // Escape already follows across this app's other overlays.
      // Array.from, not [].slice.call: a Map iterator has no length, so slice
      // returned [] and the handler threw on an undefined container -- which is
      // how the trap shipped in 1.30 without ever trapping a single Tab.
      var containers = Array.from(trapped.keys());
      var container = containers[containers.length - 1];
      var items = focusablesIn(container);
      if (!items.length) return;
      var first = items[0];
      var last = items[items.length - 1];
      var inside = container.contains(document.activeElement);
      var wrap = e.shiftKey
        ? !inside || document.activeElement === first
        : !inside || document.activeElement === last;
      if (wrap) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
      }
    },
    true
  );

  function sync() {
    if (pendingReturn) {
      if (Date.now() > pendingReturn.until || trapped.size) {
        pendingReturn = null;
      } else if (!document.activeElement || document.activeElement === document.body) {
        var again = resolveOpener(pendingReturn.opener);
        if (again && typeof again.focus === "function") again.focus();
      }
    }
    var present = document.querySelectorAll("[data-focus-trap]");
    var stillHere = new Set();
    present.forEach(function (container) {
      stillHere.add(container);
      if (trapped.has(container)) return;
      trapped.set(container, rememberOpener());
      var items = focusablesIn(container);
      if (items.length) items[0].focus();
    });
    trapped.forEach(function (opener, container) {
      if (stillHere.has(container)) return;
      trapped.delete(container);
      // Closing the note modal also swaps the wall behind it (notes.js applies
      // the held wall HTML on close), which replaces the very button focus was
      // just handed to. So keep trying on the mutations that follow, briefly.
      pendingReturn = { opener: opener, until: Date.now() + 1500 };
      opener = resolveOpener(opener);
      if (opener && typeof opener.focus === "function") {
        opener.focus();
      }
    });
  }

  new MutationObserver(sync).observe(document.body, { childList: true, subtree: true });
  sync();
})();

// Device rename in the sidebar footer. Clicking the button swaps it with an
// input that saves on Enter or blur (same as bookmarks' inline edits). Escape
// cancels. A rename applies to notes opened after it; collab.js reads the meta
// tag at join time only.
(function () {
  "use strict";

  function wire() {
    // Per-ELEMENT, not per-page: this used to latch a module-wide `wired`
    // flag on the first run, so any htmx swap that rebuilt the sidebar left
    // a fresh button with no click handler and rename went dead until a full
    // page load. Marking the element itself re-wires each new button exactly
    // once, the same shape the linked-panel IIFE below uses.
    var button = document.querySelector("[data-device-rename]");
    if (!button || button.dataset.deviceRenameWired) return;
    button.dataset.deviceRenameWired = "1";

    function startEdit() {
      var currentName = button.textContent;
      button.replaceWith(
        Object.assign(document.createElement("input"), {
          type: "text",
          maxLength: "40",
          value: currentName,
          autocomplete: "off",
          className: "app-device-rename-input",
        })
      );

      var input = document.querySelector(".app-device-rename-input");
      if (!input) return;

      input.focus();
      input.select();

      function save() {
        var newName = input.value;
        fetch("/ui/settings/device/name", {
          method: "POST",
          headers: { "HX-Request": "true" },
          body: new URLSearchParams({ name: newName }),
        })
          .then(function (r) {
            if (!r.ok) throw new Error("HTTP " + r.status);
            return r.text();
          })
          .then(function (cleanedName) {
            // Swap input back to button with cleaned name.
            var newButton = Object.assign(document.createElement("button"), {
              type: "button",
              className: "app-device-name",
              title: "Click to rename this device",
              textContent: cleanedName,
            });
            newButton.setAttribute("data-device-rename", "");
            input.replaceWith(newButton);
            newButton.addEventListener("click", startEdit);

            // Update the meta tag so collab and presence agree on the device
            // name for notes opened after this.
            var meta = document.querySelector('meta[name="device-name"]');
            if (meta) meta.setAttribute("content", cleanedName);
          })
          .catch(function (err) {
            console.warn("Device rename failed:", err);
            // Restore the previous button text and re-attach click handler.
            var newButton = Object.assign(document.createElement("button"), {
              type: "button",
              className: "app-device-name",
              title: "Click to rename this device",
              textContent: currentName,
            });
            newButton.setAttribute("data-device-rename", "");
            input.replaceWith(newButton);
            newButton.addEventListener("click", startEdit);
            if (window.lifedash && window.lifedash.toast) {
              window.lifedash.toast("Failed to rename device");
            }
          });
      }

      input.addEventListener("blur", save);
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter") {
          e.preventDefault();
          save();
        } else if (e.key === "Escape") {
          e.preventDefault();
          // Restore the original button.
          var newButton = Object.assign(document.createElement("button"), {
            type: "button",
            className: "app-device-name",
            title: "Click to rename this device",
            textContent: currentName,
          });
          newButton.setAttribute("data-device-rename", "");
          input.replaceWith(newButton);
          newButton.addEventListener("click", startEdit);
        }
      });
    }

    button.addEventListener("click", startEdit);
  }

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// Settings page's own device-name field. The bug this fixes had two halves:
// the save was invisible (nothing on screen said whether it had happened),
// and it only fired on blur, so typing a name and simply stopping -- never
// clicking away, never pressing Enter -- left it unsaved with no sign
// either way. The fix is an explicit Save button that only appears once the
// field is actually dirty (compared against `data-device-name-original`,
// stamped in by the server at render time), plus a toast once the request
// actually lands -- the same route the sidebar's own rename widget above
// already posts to (/ui/settings/device/name), so the two stay in sync
// without either one needing to know the other exists.
(function () {
  "use strict";

  function wire() {
    var input = document.getElementById("device-name-input");
    var save = document.getElementById("device-name-save");
    if (!input || !save) return;
    if (input.dataset.deviceNameWired) return;
    input.dataset.deviceNameWired = "1";

    function refresh() {
      save.hidden = input.value === input.dataset.deviceNameOriginal;
    }
    input.addEventListener("input", refresh);
    refresh();

    function doSave() {
      var newName = input.value;
      save.disabled = true;
      fetch("/ui/settings/device/name", {
        method: "POST",
        headers: { "HX-Request": "true" },
        body: new URLSearchParams({ name: newName }),
      })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.text();
        })
        .then(function (cleaned) {
          input.value = cleaned;
          input.dataset.deviceNameOriginal = cleaned;
          save.hidden = true;
          save.disabled = false;
          if (window.lifedash && window.lifedash.toast) {
            window.lifedash.toast("Device name saved");
          }
          // Same meta tag the sidebar's own rename widget updates, so collab
          // and presence agree on the name for notes opened after this.
          var meta = document.querySelector('meta[name="device-name"]');
          if (meta) meta.setAttribute("content", cleaned);
        })
        .catch(function (err) {
          save.disabled = false;
          console.warn("Device name save failed:", err);
          if (window.lifedash && window.lifedash.toast) {
            window.lifedash.toast("Couldn't save the device name");
          }
        });
    }

    save.addEventListener("click", doSave);
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        doSave();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// ------------------------------------------------------------ identities
//
// The People & agents panel (slice 15B): one list, one form. The form is
// fetched into the slot under a row by htmx (hx-get on Edit / Add someone --
// see partials/identity_panel.html); everything here is what the server
// can't do for it: keep only one form open, Cancel, arm-then-confirm on the
// buttons that stop a key or delete a row, the permissions chart's own
// "write implies read", the handle's edit affordance, the live avatar
// preview, and showing a 4xx reply inline (htmx never swaps an error).
(function () {
  "use strict";

  function slots() {
    return document.querySelectorAll(".identity-form-slot");
  }

  function closeAll() {
    slots().forEach(function (slot) { slot.innerHTML = ""; });
    disarm();
  }

  // Two clicks on ONE control, in line with the NAS rows above: the first
  // arms a hidden twin that actually posts, anything else you click puts it
  // back. Generic over a `data-arm` / `data-arm-go` pair keyed by name, so
  // Delete on a row, Regenerate and Revoke in the form are one rule, not
  // three copies of it.
  function disarm() {
    document.querySelectorAll("[data-arm-go]:not([hidden])").forEach(function (go) {
      go.hidden = true;
      var back = document.querySelector('[data-arm="' + go.dataset.armGo + '"]');
      if (back) back.hidden = false;
    });
  }

  document.addEventListener("click", function (e) {
    // Edit / Add someone: htmx fetches the form; this just makes sure the
    // one that was open elsewhere is gone, so there is never more than one
    // set of identically-named fields on the page.
    var opener = e.target.closest("[data-identity-edit], [data-identity-add]");
    if (opener) {
      slots().forEach(function (slot) {
        if (!slot.contains(opener)) slot.innerHTML = "";
      });
      disarm();
      return;
    }

    if (e.target.closest("[data-identity-cancel]")) {
      closeAll();
      return;
    }

    // The handle under the name: shown, not a field, until "edit" is
    // clicked -- an existing handle is what every @mention is keyed by and
    // should not look like something to tidy up. The field starts from
    // whatever the line was showing (the saved handle, or the live
    // suggestion on a new identity).
    var handleEdit = e.target.closest("[data-handle-edit]");
    if (handleEdit) {
      var form = handleEdit.closest("form");
      var shown = form.querySelector("[data-handle-shown]");
      var field = form.querySelector("[data-handle-field]");
      var input = form.querySelector("[data-handle-input]");
      var preview = form.querySelector("#identity-handle-preview");
      if (input && preview && !input.value) input.value = preview.textContent.trim();
      if (shown) shown.hidden = true;
      handleEdit.hidden = true;
      if (field) field.hidden = false;
      if (input) input.focus();
      return;
    }

    // The armed twin posts on its own (hx-post); don't disarm it out from
    // under the click that's about to land.
    if (e.target.closest("[data-arm-go]")) return;

    var arm = e.target.closest("[data-arm]");
    if (arm && !arm.disabled) {
      disarm();
      var go = document.querySelector('[data-arm-go="' + arm.dataset.arm + '"]');
      if (go) {
        arm.hidden = true;
        go.hidden = false;
      }
      return;
    }

    disarm();
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") disarm();
  });

  // The permissions chart: Write implies Read (services/api_keys.py::allows
  // already reads it that way), so ticking Write ticks Read and unticking
  // Read unticks Write -- the chart never shows a state the server would
  // treat as something else.
  document.addEventListener("change", function (e) {
    var box = e.target;
    if (!box.matches || !box.closest(".identity-perms")) return;
    var row = box.closest("tr");
    if (!row) return;
    var read = row.querySelector("[data-perm-read]");
    var write = row.querySelector("[data-perm-write]");
    if (!read || !write) return;
    if (box === write && write.checked) read.checked = true;
    if (box === read && !read.checked) write.checked = false;
  });

  // The identity form's colour swatch (16D): THE SAME buttons-in-a-hidden-
  // input pattern as the projects composer (projects.js's own click
  // handler on [data-project-color-pick]) and the note editor
  // (notes.js::wireColorPicker) -- not a third implementation. This form is
  // a real htmx Save submit like the projects composer, so a click here
  // only updates the pressed state, the hidden `color` input, and the
  // avatar preview (14D's fix for "I don't understand what the color is
  // for"); the write itself rides Save.
  document.addEventListener("click", function (e) {
    var pick = e.target.closest && e.target.closest("[data-identity-color-pick]");
    if (!pick) return;
    var swatch = e.target.closest("[data-identity-color]");
    if (!swatch) return;

    var colour = swatch.dataset.identityColor;
    pick.querySelectorAll("[data-identity-color]").forEach(function (other) {
      var on = other === swatch;
      other.classList.toggle("is-on", on);
      other.setAttribute("aria-pressed", on ? "true" : "false");
    });

    var field = pick.closest(".agent-color-field");
    var input = field && field.querySelector("[data-identity-color-input]");
    if (input) input.value = colour;
    var preview = field && field.querySelector("[data-color-preview]");
    if (preview) preview.className = "post-avatar agent-color-preview" + (colour ? " note-color-" + colour : "");
  });
  document.addEventListener("input", function (e) {
    if (!e.target.matches || !e.target.matches(".identity-form [name=display_name]")) return;
    var preview = e.target.closest("form").querySelector("[data-color-preview]");
    if (preview) preview.textContent = (e.target.value.trim().charAt(0) || "?").toUpperCase();
  });

  // A 4xx from any identity route (a taken handle, a blank name) is one
  // <p class="settings-error"> -- put it in the open form's own error slot
  // rather than letting it vanish, which is what htmx does with an error
  // status on its own.
  document.body.addEventListener("htmx:responseError", function (e) {
    var form = e.target.closest && e.target.closest(".identity-form");
    if (!form) return;
    var slot = form.querySelector("[data-identity-error]");
    if (!slot) return;
    var text = e.detail.xhr.responseText || "";
    if (/^\s*<p class="settings-error">/.test(text)) {
      slot.innerHTML = text;
    } else {
      var p = document.createElement("p");
      p.className = "settings-error";
      p.textContent = "That didn't work.";
      slot.replaceChildren(p);
    }
    disarm();
  });

  // The plaintext key box: one click copies it, since it is shown exactly
  // once and retyping a random 32-character token by hand is not a real
  // option. navigator.clipboard needs a secure context, which this
  // plain-HTTP LAN app is not -- falls back to a select-and-copy via
  // execCommand, which works from an insecure origin.
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-copy-target]");
    if (!btn) return;
    var field = document.getElementById(btn.dataset.copyTarget);
    if (!field) return;

    var done = function () {
      var was = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(function () { btn.textContent = was; }, 1500);
    };

    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(field.value).then(done, function () {});
      return;
    }
    field.removeAttribute("readonly");
    field.focus();
    field.select();
    try { document.execCommand("copy"); done(); } finally {
      field.setAttribute("readonly", "readonly");
    }
  });
})();


// ---------------------------------------------------------------- @mentions
//
// "@handle" chips (markdown.py::_MENTION) jump to that actor's posts on
// click. Delegated here, on the one script every page loads, because a
// mention renders identically on a note and on a post -- and because the
// span itself stays un-linked on purpose: it is one atomic unit to the
// notes editor (contenteditable="false", see markdown.py's own comment),
// and a real <a> inside it is exactly the kind of markup that has no
// markdown source to serialize back to.
(function () {
  "use strict";

  document.addEventListener("click", function (e) {
    var mention = e.target.closest(".ai-mention[data-handle]");
    if (!mention) return;
    window.location.href = "/posts?author=" + encodeURIComponent(mention.dataset.handle);
  });
})();


// ------------------------------------------------------- post: Share pill
//
// Copies this thread's own deep link (/posts?post=<id>) -- the same
// clipboard-then-execCommand-then-toast ladder notes.js's own note-id chip
// (data-note-link) uses, generalised into app.js rather than copied into
// notes.js a second time: the Posts page never loads notes.js (see
// tests/test_phase50_speed.py's own _NEEDS map), so a page-local copy would
// have been the only way to reuse that ladder there.
(function () {
  "use strict";

  document.addEventListener("click", function (e) {
    var pill = e.target.closest("[data-post-share]");
    if (!pill) return;
    var url = location.origin + "/posts?post=" + encodeURIComponent(pill.dataset.postShare);

    function flash() {
      pill.classList.add("is-copied");
      setTimeout(function () { pill.classList.remove("is-copied"); }, 1500);
      if (window.lifedash && window.lifedash.toast) {
        window.lifedash.toast("Link copied");
      }
    }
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
      if (ok) flash();
      else if (window.lifedash && window.lifedash.toast) {
        window.lifedash.toast("Couldn't copy — the link is " + url);
      }
    }

    var done = null;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        done = navigator.clipboard.writeText(url);
      }
    } catch (err) { done = null; }

    if (done && done.then) {
      done.then(flash, manual);
      return;
    }
    manual();
  });
})();


// -------------------------------------------------------- post: composer
//
// A collapsed "Create post" bar (post_composer.html) that expands into the
// full title/tabs/tags form on focus, and folds back up again once it loses
// focus with nothing typed into it -- so a visit that never means to post
// isn't permanently spending three lines of the feed's own top on a form.
// CSS does the actual hiding (.post-composer:not(.is-expanded) in app.css);
// this only ever flips the one class.
(function () {
  "use strict";

  var composer = document.getElementById("post-composer");
  if (!composer) return;

  // Slice 6D: the body is a WYSIWYG surface now (rich_body's
  // [data-post-rich-input]) with makeEditor keeping [data-post-rich-hidden]
  // -- the field htmx actually reads -- current on every edit (see notes.js's
  // wirePostRich). Neither is a plain <input>/<textarea>, so this reads the
  // hidden field's value rather than the contenteditable's own.
  function hasContent() {
    var title = composer.querySelector(".post-composer-title");
    var body = composer.querySelector("[data-post-rich-hidden]");
    var hidden = composer.querySelector('[data-tag-input] input[type=hidden]');
    return !!((title && title.value.trim()) || (body && body.value.trim())
      || (hidden && hidden.value.trim()));
  }

  composer.addEventListener("focusin", function () {
    composer.classList.add("is-expanded");
  });
  // The collapsed bar itself is a <button>, not an input -- clicking it
  // never fires focusin on anything the listener above is watching, so it
  // gets its own handler: expand, then hand focus straight to the rich body
  // the bar is standing in for.
  composer.addEventListener("click", function (e) {
    var bar = e.target.closest("[data-composer-bar]");
    if (!bar) return;
    composer.classList.add("is-expanded");
    var body = composer.querySelector("[data-post-rich-input]");
    if (body) body.focus();
  });
  // A click anywhere else on the page collapses it back down, same as a
  // dropdown menu closing on an outside click -- but only when there is
  // nothing worth keeping the form open FOR.
  document.addEventListener("click", function (e) {
    if (composer.contains(e.target)) return;
    if (hasContent()) return;
    composer.classList.remove("is-expanded");
  });
  // A successful post already resets the form (section_posts.html's own
  // htmx:afterRequest handler) -- collapse right back along with it.
  document.body.addEventListener("htmx:afterRequest", function (e) {
    if (!(e.target && e.target.closest && e.target.closest("[data-post-composer-form]"))) return;
    if (!e.detail.successful) return;
    composer.classList.remove("is-expanded");
  });
})();


// -------------------------------------------------- post: reply collapse
//
// The thread page's own collapse line (post_card.html's `reply_node` macro):
// clicking the line, or the "-" glyph on it, folds that reply's whole
// subtree away. State is client-side only and lives in sessionStorage keyed
// by the ROOT post's id, so a pulse refresh (pulse.js dispatches its own
// htmx:afterSettle on the fresh markup it swaps in, same as an ordinary htmx
// request) re-applies exactly what was folded rather than silently
// re-expanding it.
(function () {
  "use strict";

  function storageKey(rootId) { return "lifedash_post_collapse_" + rootId; }

  function rootIdFor(el) {
    var card = el.closest(".post-card");
    return card ? card.id.replace(/^post-/, "") : null;
  }

  function readCollapsed(rootId) {
    try {
      var raw = sessionStorage.getItem(storageKey(rootId));
      return raw ? JSON.parse(raw) : [];
    } catch (err) { return []; }
  }
  function writeCollapsed(rootId, ids) {
    try { sessionStorage.setItem(storageKey(rootId), JSON.stringify(ids)); } catch (err) {}
  }

  function setCollapsed(node, collapsed) {
    node.classList.toggle("is-collapsed", collapsed);
    var line = node.querySelector(":scope > .post-collapse-line");
    if (!line) return;
    line.setAttribute("aria-expanded", collapsed ? "false" : "true");
    var glyph = line.querySelector(".post-collapse-glyph");
    if (glyph) glyph.textContent = collapsed ? "+" : "−";
  }

  function apply(scope) {
    (scope || document).querySelectorAll(".post-reply-node[data-reply-node]").forEach(function (node) {
      var rootId = rootIdFor(node);
      if (!rootId) return;
      var collapsed = readCollapsed(rootId).indexOf(node.dataset.replyNode) !== -1;
      setCollapsed(node, collapsed);
    });
  }

  document.addEventListener("click", function (e) {
    var toggle = e.target.closest("[data-collapse-toggle]");
    if (!toggle) return;
    var node = toggle.closest(".post-reply-node[data-reply-node]");
    var rootId = rootIdFor(toggle);
    if (!node || !rootId) return;
    var id = node.dataset.replyNode;
    var ids = readCollapsed(rootId);
    var idx = ids.indexOf(id);
    var collapsed;
    if (idx === -1) { ids.push(id); collapsed = true; }
    else { ids.splice(idx, 1); collapsed = false; }
    writeCollapsed(rootId, ids);
    setCollapsed(node, collapsed);
  });

  document.addEventListener("DOMContentLoaded", function () { apply(document); });
  document.body.addEventListener("htmx:afterSettle", function (e) { apply(e.target); });
  apply(document);
})();

// ------------------------------------------------------------- tooltips
//
// Slice 16B gave the app a 250ms CSS tooltip (the owner: "hovering over buttons
// should say what they are a bit faster"). It is driven off `data-tip`, and
// THIS is where data-tip comes from: while an element with a `title` is
// hovered or focused, its title is moved into data-tip; on the way out it
// is moved back. Moving rather than copying is the whole point -- an
// element with no `title` attribute has no native tooltip, so the browser's
// own ~1s bubble never stacks under ours. At rest every title is exactly
// where it was, which is what the a11y audit reads. Delegated on document
// so htmx-swapped fragments need no re-wiring.
(function () {
  "use strict";

  function lift(el) {
    if (el.dataset.tip !== undefined) return;
    var t = el.getAttribute("title");
    if (!t) return;
    el.dataset.tip = t;
    el.removeAttribute("title");
  }
  function drop(el) {
    if (el.dataset.tip === undefined) return;
    // Still hovered or still keyboard-focused: the other reason to show it
    // is still true, so leave it up.
    if (el.matches(":hover") || el.matches(":focus-visible")) return;
    el.setAttribute("title", el.dataset.tip);
    delete el.dataset.tip;
  }
  function titled(target) {
    return target && target.closest ? target.closest("[title], [data-tip]") : null;
  }

  document.addEventListener("mouseover", function (e) { var el = titled(e.target); if (el) lift(el); });
  document.addEventListener("mouseout", function (e) {
    var el = titled(e.target);
    if (!el) return;
    // mouseout fires when moving between the element's own children too;
    // only act when the pointer has really left it.
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    drop(el);
  });
  document.addEventListener("focusin", function (e) { var el = titled(e.target); if (el) lift(el); });
  document.addEventListener("focusout", function (e) { var el = titled(e.target); if (el) setTimeout(function () { drop(el); }, 0); });
})();

// ------------------------------------------------------------ linked panel
//
// Every .linked-panel's own <details> (partials/linked_panel.html) renders
// CLOSED by default -- see BRIEF_6A_projects_polish.md -- and remembers
// whether you last left it open, PER KIND (project/item/note/post), in
// localStorage: opening it once on an item's editor opens the next item's
// editor's panel too, but never a note's or a post's, and never just this
// one instance's again after the next write re-renders it. Applied on
// every load and every htmx swap, same "no live reference to track across
// a wholesale re-render" reasoning notes.js's own wireAll follows.
(function () {
  "use strict";

  var KEY_PREFIX = "lifedash_linked_open:";

  function apply(root) {
    (root.querySelectorAll ? root.querySelectorAll("[data-linked-panel-kind]") : [])
      .forEach(function (details) {
        var kind = details.dataset.linkedPanelKind;
        var stored;
        try { stored = localStorage.getItem(KEY_PREFIX + kind); } catch (e) { stored = null; }
        details.open = stored === "1";
        if (details.dataset.linkedPanelWired) return;
        details.dataset.linkedPanelWired = "1";
        details.addEventListener("toggle", function () {
          try { localStorage.setItem(KEY_PREFIX + kind, details.open ? "1" : "0"); } catch (e) { /* private mode, etc. */ }
        });
      });
  }

  document.addEventListener("DOMContentLoaded", function () { apply(document); });
  document.body.addEventListener("htmx:afterSettle", function () { apply(document); });
  apply(document);

  // ---------------------------------------------- quick-add + typeahead (12E)
  //
  // Two complaints this closes: "it's not apparent how to link things" (the
  // always-visible +Link button below opens the panel and focuses the
  // search box in one click, never requiring the disclosure above to be
  // found and opened first) and "it didn't auto-finish" (the results list
  // is now a real combobox: arrow keys move a highlight, Enter picks it,
  // Escape clears the box). The picker's own results (link_picker_results.html)
  // are plain hx-post buttons -- clicking one already worked -- this only
  // adds a keyboard path to the same click.

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-linked-panel-quick-add]");
    if (!btn) return;
    var panel = btn.closest(".linked-panel");
    var details = panel && panel.querySelector("details[data-linked-panel-kind]");
    // Setting .open (rather than clicking the summary) fires this same
    // IIFE's own "toggle" listener above, which persists it to localStorage
    // exactly as if the disclosure had been opened by hand -- one code path,
    // not two ideas of what "open" means.
    if (details) details.open = true;
    var input = panel && panel.querySelector(".linked-panel-add-input");
    if (input) input.focus();
  });

  // The active/highlighted result, kept honest across every results swap:
  // the first row is highlighted the instant results exist (so Enter always
  // does something without an extra arrow press first), and the input's own
  // aria-expanded/aria-activedescendant track whichever row that is -- the
  // same "the accessible state IS the visual state" contract notes.js's
  // slash menu and @-mention popover already keep for their own listboxes.
  function linkedPanelResultsFor(input) {
    var wrap = input.closest(".linked-panel-add");
    return wrap ? wrap.querySelector(".linked-panel-results") : null;
  }

  function linkedPanelSetActive(input, results, next) {
    var current = results.querySelector(".linked-panel-pick.is-active");
    if (current) current.classList.remove("is-active");
    if (next) {
      next.classList.add("is-active");
      next.scrollIntoView({ block: "nearest" });
      input.setAttribute("aria-activedescendant", next.id);
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  document.body.addEventListener("htmx:afterSettle", function (e) {
    var results = e.target;
    if (!results.classList || !results.classList.contains("linked-panel-results")) return;
    var wrap = results.closest(".linked-panel-add");
    var input = wrap ? wrap.querySelector(".linked-panel-add-input") : null;
    if (!input) return;
    var first = results.querySelector(".linked-panel-pick");
    input.setAttribute("aria-expanded", first ? "true" : "false");
    linkedPanelSetActive(input, results, first);
  });

  // CAPTURE phase, and stopPropagation on every key this handler actually
  // consumes. Bubble phase was not enough: notes.js's own Escape listener
  // closes the whole note editor, and preventDefault does nothing to stop a
  // second listener from running -- so pressing Esc to dismiss these
  // suggestions threw away the entire note panel the box was sitting in.
  // Measured in WebKit before this line: modal present before Escape, gone
  // after. Same reasoning (and same capture-phase fix) as palette.js's own
  // Escape handler further down this file.
  document.addEventListener("keydown", function (e) {
    var input = e.target;
    if (!input.classList || !input.classList.contains("linked-panel-add-input")) return;
    var results = linkedPanelResultsFor(input);
    if (!results) return;

    if (e.key === "Escape") {
      // Clears the box rather than closing the whole panel -- Esc on a
      // combobox with results open is "dismiss the suggestions", not "leave
      // the page section", the same distinction the note editor's own
      // popovers draw between an inner Escape and the modal's outer one.
      e.preventDefault();
      e.stopPropagation();
      input.value = "";
      results.innerHTML = "";
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
      return;
    }

    var items = Array.prototype.slice.call(results.querySelectorAll(".linked-panel-pick"));
    if (!items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      e.stopPropagation();
      var active = results.querySelector(".linked-panel-pick.is-active");
      var index = items.indexOf(active);
      var delta = e.key === "ArrowDown" ? 1 : -1;
      var next = items[(index + delta + items.length) % items.length];
      linkedPanelSetActive(input, results, next);
      return;
    }
    if (e.key === "Enter") {
      // Not a real <form>, so no submission to prevent -- but an anchor's
      // click() elsewhere in this file has taught this codebase that a
      // stray Enter can still do something surprising if left unguarded.
      e.preventDefault();
      e.stopPropagation();
      var pick = results.querySelector(".linked-panel-pick.is-active") || items[0];
      pick.click();
    }
  }, true);
})();

// -------------------------------------------------------------- help drawer
//
// The per-page "?" button (every page-header, and the homepage) loads
// app/templates/help/{kind}.html into #help-drawer-root (base.html) via its
// own hx-get -- this IIFE only ever owns what happens once that markup is
// in the DOM: the four tabs, the close button and backdrop, and Shift+/ as
// a keyboard shortcut for the same button. [data-focus-trap] on the <aside>
// itself is app.js's EXISTING generic Tab trap (the same MutationObserver
// above that already serves the note modal) -- this file adds nothing for
// Tab, only for Escape, which that generic trap deliberately leaves alone.
(function () {
  "use strict";

  function root() { return document.getElementById("help-drawer-root"); }

  function close() {
    var r = root();
    if (!r) return;
    r.innerHTML = "";
    detach();
  }

  // Capture phase, like palette.js's own Escape handler and for the same
  // reason: registered only while the drawer is open, so a page with
  // neither open pays nothing, and it wins the race against the note
  // modal's own bubble-phase Escape (notes.js) whenever both happen to be
  // open at once -- the drawer was opened on top and should be what closes
  // first.
  var onKeyCapture = null;
  function attach() {
    if (onKeyCapture) return;
    onKeyCapture = function (e) {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      close();
    };
    document.addEventListener("keydown", onKeyCapture, true);
  }
  function detach() {
    if (!onKeyCapture) return;
    document.removeEventListener("keydown", onKeyCapture, true);
    onKeyCapture = null;
  }

  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.target && e.target.id === "help-drawer-root") attach();
  });

  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-help-close]")) {
      close();
      return;
    }
    // Only the backdrop itself, not a click bubbling up from the panel --
    // same rule as .palette-backdrop and .file-viewer-backdrop.
    if (e.target.classList && e.target.classList.contains("help-drawer-backdrop")) {
      close();
      return;
    }
    var tabBtn = e.target.closest("[data-help-tab-btn]");
    if (!tabBtn) return;
    var drawer = tabBtn.closest("[data-help-drawer]");
    if (!drawer) return;
    var name = tabBtn.dataset.helpTabBtn;
    drawer.querySelectorAll("[data-help-tab-btn]").forEach(function (b) {
      var active = b === tabBtn;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    drawer.querySelectorAll("[data-help-tab-panel]").forEach(function (p) {
      p.hidden = p.dataset.helpTabPanel !== name;
    });
  });

  // Shift+/ opens the drawer for whatever page you're on. e.key is "?" on a
  // US layout when Shift is held (the browser reports the shifted
  // character, not the physical key), so that's the primary check; the
  // shiftKey+"/" pair is kept alongside it for a layout that reports
  // differently. Same guard list "/" (above) already uses: not while
  // typing, not while a note is open -- plus "there has to be a button to
  // click", since a page with no help partial (a stub section) has none.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "?" && !(e.shiftKey && e.key === "/")) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    var target = e.target;
    var tag = target && target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (target && target.isContentEditable) return;

    var modal = document.getElementById("note-modal");
    if (modal && modal.firstElementChild) return;

    var btn = document.querySelector("[data-help-open]");
    if (!btn) return;
    e.preventDefault();
    // Focus it BEFORE clicking: a programmatic .click() fires no pointerdown
    // at all, so without this the generic focus trap's own rememberOpener()
    // (app.js, above) would see activeElement still sitting on whatever had
    // focus before Shift+/ was pressed -- often nothing -- and could return
    // focus to the wrong place, or nowhere, when the drawer closes. This
    // button carries no [data-focus-return] of its own on purpose: that
    // attribute is Notes' own single, page-specific fallback
    // (notes_body.html's "Start a note" line) for a modal that can open with
    // no click at all (a deep link); a real opener is always known here.
    btn.focus();
    btn.click();
  });
})();

// Slice 12G added a second, screen-fixed Close on the note modal's backdrop
// ([data-note-modal-backdrop-close]) for when the header scrolled off the
// top of a long note; slice 16A removed the button itself (BRIEF item 3,
// the owner's own ask -- the toolbar Close and a backdrop click are enough ways
// out), so the delegated click handler that used to live here is gone too.

// Hurricane storm map (v1.49): the layer checkboxes flip a class on THEIR OWN
// card's .wx-map container. data-wx-toggle boxes are OFF by default (GEFS
// ensemble, statistical aids): ticking adds wx-show-<name>. data-wx-layer
// boxes are ON by default (cone, watches/warnings, wind field, past track,
// models): unticking adds wx-hide-<name>. One delegated listener on document,
// so it keeps working after htmx swaps the storm cards (refresh button, OOB
// reply) -- a swap also resets the checkbox and the container together, so
// they never disagree.
document.addEventListener("change", function (e) {
  var t = e.target;
  var box = t && t.closest && t.closest("[data-wx-toggle], [data-wx-layer]");
  if (!box) return;
  var map = box.closest("[data-wx-map]");
  if (!map) return;
  if (box.hasAttribute("data-wx-layer")) {
    map.classList.toggle("wx-hide-" + box.getAttribute("data-wx-layer"), !box.checked);
  } else {
    map.classList.toggle("wx-show-" + box.getAttribute("data-wx-toggle"), box.checked);
  }
});

// ------------------------------------------------------ project card "done"
//
// The editor title row's done box (note_editor_modal.html) for a project
// card. "Done" is the board's Done column, so the box drives the item
// strip's own Bucket select -- one write path, the same htmx POST a manual
// column change makes. Unticking returns the card to the column it was in
// before (remembered for this editor session), else the first open column.
// After the strip re-renders, the box is re-synced from the select so the
// two can never disagree.
(function () {
  "use strict";
  function bucketSelect(box) {
    var panel = box.closest("[data-note-panel]");
    return panel && panel.querySelector("#item-strip select[data-item-bucket]");
  }
  document.addEventListener("change", function (e) {
    var box = e.target.closest && e.target.closest("[data-item-done]");
    if (!box) return;
    var sel = bucketSelect(box);
    if (!sel) return;
    if (box.checked) {
      if (sel.value !== box.dataset.doneBucket) box.dataset.prevBucket = sel.value;
      sel.value = box.dataset.doneBucket;
    } else {
      sel.value = box.dataset.prevBucket || box.dataset.openBucket;
    }
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  });
  document.body.addEventListener("htmx:afterSettle", function () {
    document.querySelectorAll("[data-item-done]").forEach(function (box) {
      var sel = bucketSelect(box);
      if (sel) box.checked = sel.value === box.dataset.doneBucket;
    });
  });
})();
