// The file-viewer overlay: Preview a text file, then Edit it IN PLACE inside
// the same overlay, with the editor showing the same syntax highlighting the
// preview does.
//
// Shared by two pages that otherwise share no code: notes.js's attachment
// chips and files.js's NAS rows. Both open the identical overlay shell
// (window.lifedashFileView.open) and hand it a small set of callbacks that
// carry the ONE thing that actually differs between them -- where the bytes
// come from and how a save is written back. Everything about the DOM, the
// overlay-textarea highlighting trick, and the Escape/Cancel state machine
// lives here exactly once. Loaded by both section_notes.html and
// section_files.html (see tests/test_phase50_speed.py's _NEEDS) with the same
// ?v= cache-busting every other static file gets.
//
// TEXT_ATTACHMENT_EXT lives here rather than in notes.js (where it used to)
// or duplicated a third time in files.js, for exactly the reason its own
// comment below gives: one JS copy, loaded by both pages that need it, kept
// in step BY HAND with notes_svc.TEXT_EDITABLE_EXTENSIONS in
// app/services/notes.py -- that Python set is what actually decides what a
// request can do; this one only decides whether to offer a menu item.
(function () {
  "use strict";

  window.lifedash = window.lifedash || {};
  window.lifedash.TEXT_ATTACHMENT_EXT = {
    json: 1, txt: 1, md: 1, markdown: 1, py: 1, ps1: 1, psm1: 1, sh: 1,
    bash: 1, js: 1, ts: 1, css: 1, csv: 1, log: 1, yaml: 1, yml: 1,
    toml: 1, ini: 1, cfg: 1, conf: 1, sql: 1, bat: 1,
  };

  function toast(message) {
    if (window.lifedash && window.lifedash.toast) window.lifedash.toast(message);
  }

  // Same backdrop-drag-vs-click distinction notes.js's own wireBackdropClose
  // solves for the note modal and the history/templates overlays -- this is
  // a second small copy rather than a shared export because the two runtimes
  // (this file loads on /files too, where notes.js never does) don't share
  // a module system to export it through.
  function wireBackdropClose(backdrop, close) {
    var downOnBackdrop = false;
    backdrop.addEventListener("pointerdown", function (e) {
      downOnBackdrop = e.target === backdrop;
    });
    backdrop.addEventListener("click", function (e) {
      var wasDown = downOnBackdrop;
      downOnBackdrop = false;
      if (wasDown && e.target === backdrop) close();
    });
  }

  // Reuses exactly the API highlight.js exposes for the editor's own code
  // blocks: text and a language name in, coloured DOM nodes or null out.
  function highlightBlocks(root) {
    if (!window.lifedashHighlight) return;
    root.querySelectorAll("pre[class*='lang-'] > code").forEach(function (code) {
      var lang = (String(code.parentNode.className).match(/lang-([\w-]+)/) || [])[1];
      var fragment = lang ? window.lifedashHighlight.fragmentFor(code.textContent, lang) : null;
      if (!fragment) return;
      code.textContent = "";
      code.appendChild(fragment);
    });
  }

  // ------------------------------------------------------------- the overlay
  //
  // One at a time, top-level (document.body, not inside any page-specific
  // container) so it can sit ABOVE a note modal with a higher z-index than
  // .note-modal-backdrop rather than fight that stacking context from inside
  // it -- and so it works identically on /files, which has no modal at all.
  var viewer = null;

  function closeFileViewer() {
    if (!viewer) return;
    document.removeEventListener("keydown", viewer._onKey, true);
    viewer.backdrop.remove();
    viewer = null;
  }

  function buildShell(name) {
    closeFileViewer();
    var backdrop = document.createElement("div");
    backdrop.className = "file-viewer-backdrop";
    // [data-focus-trap] is app.js's generic Tab trap (see app.js ~590, and
    // notes.js's history/templates/lightbox overlays and files.js's rename
    // dialog for the same opt-in) -- focuses the first control on open, traps
    // Tab while this is the most recently opened trap, and hands focus back
    // to whatever opened the viewer once closeFileViewer() removes this node.
    backdrop.setAttribute("data-focus-trap", "");
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "file-viewer-title");
    backdrop.innerHTML =
      '<div class="file-viewer">' +
      '<div class="file-viewer-head">' +
      '<span class="file-viewer-name" id="file-viewer-title"></span>' +
      '<div class="file-viewer-actions">' +
      '<button type="button" class="btn btn-secondary" data-file-edit>Edit</button>' +
      '<button type="button" class="btn btn-secondary" data-file-cancel hidden>Cancel</button>' +
      '<button type="button" class="btn btn-primary" data-file-save hidden>Save</button>' +
      '</div>' +
      '<button type="button" class="file-viewer-close" aria-label="Close preview">&times;</button>' +
      '</div>' +
      '<div class="file-viewer-body">' +
      '<div class="file-viewer-view">Loading…</div>' +
      '<div class="file-viewer-editwrap" hidden>' +
      '<pre class="file-viewer-highlight"><code></code></pre>' +
      '<textarea class="file-viewer-edit-overlay" spellcheck="false" wrap="off"></textarea>' +
      '</div>' +
      '</div>' +
      '</div>';
    backdrop.querySelector(".file-viewer-name").textContent = name;   // never innerHTML
    document.body.appendChild(backdrop);

    var state = {
      backdrop: backdrop,
      view: backdrop.querySelector(".file-viewer-view"),
      editWrap: backdrop.querySelector(".file-viewer-editwrap"),
      pre: backdrop.querySelector(".file-viewer-highlight"),
      code: backdrop.querySelector(".file-viewer-highlight code"),
      textarea: backdrop.querySelector(".file-viewer-edit-overlay"),
      editBtn: backdrop.querySelector("[data-file-edit]"),
      cancelBtn: backdrop.querySelector("[data-file-cancel]"),
      saveBtn: backdrop.querySelector("[data-file-save]"),
      closeBtn: backdrop.querySelector(".file-viewer-close"),
      mode: "view",
    };

    // Capture phase for the same reason every other overlay in notes.js uses
    // it: a note modal's own onEscape (or, on /files, nothing at all) is
    // registered on `document` first, and only capture runs ahead of that
    // regardless of registration order. Escape's MEANING depends on state --
    // in edit it cancels back to view, in view it closes the whole overlay --
    // which is the one behaviour this file adds that no other overlay here
    // needs.
    function onKey(e) {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      if (state.mode === "edit") cancelEdit(state);
      else closeFileViewer();
    }
    backdrop._onKey = onKey;
    document.addEventListener("keydown", onKey, true);
    wireBackdropClose(backdrop, closeFileViewer);
    state.closeBtn.addEventListener("click", closeFileViewer);

    return state;
  }

  function showView(state, opts) {
    state.mode = "view";
    state.editWrap.hidden = true;
    state.view.hidden = false;
    state.editBtn.hidden = !opts.editable;
    state.cancelBtn.hidden = true;
    state.saveBtn.hidden = true;
    state.view.textContent = "Loading…";
    fetch(opts.getPreviewUrl())
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      // A server-rendered fragment -- the same markdown.render()/escaped-<pre>
      // path a note body or a NAS-file preview already goes through -- so
      // this is exactly as trusted as any other htmx-style fragment this app
      // injects. The raw file bytes never take this branch; see startEdit
      // below for the one that actually touches them.
      .then(function (html) {
        if (!viewer || viewer !== state) return;   // closed/replaced meanwhile
        state.view.innerHTML = html;
        highlightBlocks(state.view);
      })
      .catch(function () {
        if (!viewer || viewer !== state) return;
        state.view.textContent = "Couldn't load a preview for this file.";
      });
  }

  // The overlay-textarea trick: a transparent-text <textarea> sits exactly on
  // top of a highlighted <pre><code>, same font/padding/tab-size, wrapping
  // OFF and horizontal scroll on both (see app.css's .file-viewer-editwrap) so
  // long lines behave identically in each. The textarea carries the real
  // caret and the real value; the <pre> underneath exists only to be looked
  // at. Re-highlighted on every keystroke through the same fragmentFor()
  // grammar the rendered preview's own code blocks use -- for an extension
  // with no grammar (most of TEXT_ATTACHMENT_EXT: txt, log, csv, ...) that is
  // plain monospace text, which is the honest answer for "highlighted" when
  // there is no language to colour.
  function paint(state) {
    var fragment = window.lifedashHighlight
      ? window.lifedashHighlight.fragmentFor(state.textarea.value, state.ext)
      : null;
    state.code.textContent = "";
    if (fragment) state.code.appendChild(fragment);
    else state.code.textContent = state.textarea.value;
  }

  function syncScroll(state) {
    state.pre.scrollTop = state.textarea.scrollTop;
    state.pre.scrollLeft = state.textarea.scrollLeft;
  }

  function startEdit(state, opts) {
    state.ext = opts.ext;
    state.pre.className = "file-viewer-highlight lang-" + opts.ext;
    state.textarea.value = "";
    state.textarea.disabled = true;
    state.mode = "edit";
    state.view.hidden = true;
    state.editWrap.hidden = false;
    state.editBtn.hidden = true;
    state.cancelBtn.hidden = false;
    state.saveBtn.hidden = false;
    state.saveBtn.disabled = false;

    // Raw bytes land in the textarea by .value ONLY -- never innerHTML.
    // Unlike the preview fragment above, nothing has rendered or escaped this
    // text; it is exactly the bytes on disk, and those can be anything an
    // agent's upload (or a hand on the NAS) put there.
    fetch(opts.getRawUrl())
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      .then(function (text) {
        if (!viewer || viewer !== state) return;
        state.textarea.value = text;   // .value, never innerHTML -- see above
        state.textarea.disabled = false;
        paint(state);
        state.textarea.focus();
      })
      .catch(function () {
        if (!viewer || viewer !== state) return;
        state.textarea.disabled = false;
        state.textarea.placeholder = "Couldn't load this file.";
      });
  }

  function cancelEdit(state) {
    var opts = state.opts;
    state.editWrap.hidden = true;
    state.view.hidden = false;
    state.mode = "view";
    state.editBtn.hidden = !opts.editable;
    state.cancelBtn.hidden = true;
    state.saveBtn.hidden = true;
    // The view underneath never changed -- no need to re-fetch, just swap
    // back to what is already sitting there.
  }

  function open(opts) {
    var state = buildShell(opts.name);
    state.opts = opts;
    viewer = state;

    state.textarea.addEventListener("input", function () { paint(state); });
    state.textarea.addEventListener("scroll", function () { syncScroll(state); });

    state.editBtn.addEventListener("click", function () { startEdit(state, opts); });
    state.cancelBtn.addEventListener("click", function () { cancelEdit(state); });
    state.saveBtn.addEventListener("click", function () {
      var text = state.textarea.value;
      state.saveBtn.disabled = true;
      Promise.resolve(opts.onSave(text))
        .then(function (result) {
          if (!viewer || viewer !== state) return;
          if (opts.onSaved) opts.onSaved(result, text);
          toast("Saved");
          showView(state, opts);
        })
        .catch(function () {
          if (!viewer || viewer !== state) return;
          state.saveBtn.disabled = false;
          toast("Couldn't save");
        });
    });

    showView(state, opts);
  }

  window.lifedashFileView = {
    open: open,
    close: closeFileViewer,
  };
})();
