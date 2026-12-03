// Notes editing: one WYSIWYG surface. (Shared by the composer and the note
// modal until phase 85 removed the composer -- the modal is the only editor
// left, but the surface itself, makeEditor(), still takes a `root` so a
// future second caller costs nothing to add back.)
//
// You never see markdown. Markdown is what gets STORED -- note.body is still
// markdown source, still rendered by services/markdown.py, still writable by an
// agent over the API -- but the box you type in shows the formatted result as
// you go, and a saved note opens into that same formatted view. What keeps the
// round trip honest is a closed vocabulary: the editable DOM only ever holds the
// tags render() itself emits, and serialize() walks exactly those tags back into
// markdown.
//
// execCommand does the heavy lifting for the standard commands. It is formally
// deprecated and still the only thing in the platform that correctly splits a
// list, toggles emphasis across a partial selection, or unwraps a blockquote --
// hand-rolling that against Range would be a lot of fragile code for a worse
// result. styleWithCSS is turned OFF so it emits <b>/<i> elements rather than
// styled spans, which is what the serializer understands; the two things it has
// no command for (task items, inline code) are written by hand against the same
// vocabulary.
(function () {
  "use strict";

  var AUTOSAVE_DELAY = 800;
  var BLOCKISH = "p,div,li,h1,h2,h3,h4,h5,h6,blockquote,pre";

  // The DOM -> markdown half lives in notes_serialize.js, loaded just before
  // this file. It is separate because it is the one piece of the editor that
  // can be tested without a browser: tests/test_phase35_roundtrip.py runs it
  // under node against real render() output. Nothing else in here may reach
  // into it, and it may not reach back out to document/selection/execCommand.
  var serialize = window.lifedashSerialize.serialize;

  // Enter makes a <p>, not a <div>, and emphasis makes tags, not inline styles.
  // Both are document-wide and both are load-bearing for the serializer.
  try {
    document.execCommand("defaultParagraphSeparator", false, "p");
    document.execCommand("styleWithCSS", false, false);
  } catch (e) { /* older engine: the serializer tolerates div/b/i anyway */ }

  // How many exec() calls are currently on the stack -- execCommand can fire
  // a synchronous "input" event mid-command (observed live: insertUnorderedList
  // does, on a plain <p>), which re-enters el's own "input" listener and
  // ed.changed() WHILE the command that triggered it is still running.
  // normalizeStructure reads this to stay out of the way until the
  // outermost exec() has actually finished -- see its own comment.
  var execDepth = 0;

  function exec(name, value) {
    execDepth++;
    try {
      // Passing an explicit `null` (rather than omitting the argument) is
      // not the same thing to every command: insertHorizontalRule reads a
      // present-but-empty value as a literal id to stamp on the <hr> it
      // creates, and String(null) is "null" -- every divider inserted this
      // way carried a stray id="null" until this stopped passing one when
      // there is nothing to say.
      if (value === undefined) document.execCommand(name, false);
      else document.execCommand(name, false, value);
    } catch (e) { /* nothing to do about a refused command but carry on */ }
    execDepth--;
  }

  // Every full-screen overlay in this file (the note modal, the file viewer,
  // the history viewer, the lightbox) closes on a click that lands on its own
  // backdrop -- everywhere else in the overlay stays open. A plain "click"
  // listener cannot tell that apart from the mouseUP half of a text-selection
  // drag: select a run of text that starts inside the panel and let go past
  // its edge, and the click event that fires has `target === backdrop`
  // exactly as much as a real click there does, which is what closed the note
  // out from under a selection the owner was still making.
  //
  // The fix is rekeyed on where the gesture STARTED, not just where it ended:
  // only a pointerdown AND the click that follows it both landing on the
  // backdrop itself count as "a click on the backdrop". A drag that starts on
  // the panel and ends on the backdrop leaves downOnBackdrop false and closes
  // nothing; a drag that starts on the backdrop and ends on the panel already
  // fails the click's own target check, same as before.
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

  // An attachment in the editor does two different things depending on where
  // it is clicked: the body downloads it, the x removes it. Making the whole
  // chip a remove target meant you could not open your own attachment without
  // deleting it, and a control that destroys on a misclick has no business
  // being the biggest hit area on the row.
  //
  // The x is drawn by CSS (::after) rather than being a real element, because
  // a <button> inside a contenteditable is its own class of problem -- the
  // caret can land in it and execCommand will happily style it. So the hit
  // test is geometric: the last ~22px of the chip.
  var REMOVE_ZONE_PX = 22;

  function wireAttachmentRemoval(ed) {
    ed.el.addEventListener("click", function (e) {
      var chip = e.target.closest("a.note-attachment");
      if (!chip || !ed.el.contains(chip)) return;

      var box = chip.getBoundingClientRect();
      if (e.clientX < box.right - REMOVE_ZONE_PX) return;   // body: let it download

      e.preventDefault();
      confirmRemoval(ed, chip);
    });
  }

  // On the page, not a browser alert: an alert cannot show which file it means
  // in context, and it blocks the whole tab to ask.
  //
  // A small popover anchored at the CHIP, not a bar stretched across the
  // bottom of the panel -- the removal decision belongs where the click
  // happened. Appended to ed.root (the modal panel), a
  // sibling of the editable element, same as the bar this replaced: anything
  // inside a contenteditable is something the caret can wander into and the
  // serializer has to know about.
  function placeAttachPopover(root, anchorRect, box, above) {
    root.appendChild(box);
    box.style.visibility = "hidden";
    var rootBox = root.getBoundingClientRect();
    var w = box.offsetWidth, h = box.offsetHeight;
    // Clamped against the actual window, not root's own box: root can be
    // taller than the viewport (the panel scrolls inside an ancestor, not
    // itself), so a bound taken from root alone would let the popover land
    // off the bottom of the screen on a long note.
    var left = Math.max(8, Math.min(anchorRect.left, window.innerWidth - w - 8));
    // `above`: anchored at the TOP of the anchor rather than the bottom, for
    // a button sitting at the very foot of a panel (the note modal's own
    // Delete) where "below" would push the popover half off the screen. Same
    // 6px gap and the same window-relative clamp either way.
    var top = above
      ? Math.max(8, Math.min(anchorRect.top - h - 6, window.innerHeight - h - 8))
      : Math.max(8, Math.min(anchorRect.bottom + 6, window.innerHeight - h - 8));
    box.style.left = (left - rootBox.left) + "px";
    box.style.top = (top - rootBox.top) + "px";
    box.style.visibility = "";
  }

  function confirmRemoval(ed, chip) {
    var existing = ed.root.querySelector(".attach-pop");
    if (existing) existing.remove();   // its own listeners self-detect below

    var name = chip.textContent.trim();
    var box = document.createElement("div");
    box.className = "attach-pop";
    box.setAttribute("role", "dialog");
    box.innerHTML =
      '<div class="attach-pop-name"></div>' +
      '<div class="attach-pop-note">It stays in the archive, then goes for good.</div>' +
      '<div class="attach-pop-actions">' +
      '<button type="button" class="btn btn-secondary" data-attach-cancel>Cancel</button>' +
      '<button type="button" class="btn btn-danger" data-attach-remove>Remove file</button>' +
      '</div>';
    // textContent, not innerHTML: the filename came from outside.
    box.querySelector(".attach-pop-name").textContent = name;

    // Each listener checks box.isConnected before doing anything, and removes
    // itself the moment that is false -- so a stray one left behind by a
    // *later* popover replacing this one (which just calls existing.remove(),
    // above, rather than chasing this box down to close it properly) goes
    // quiet on its own next fire instead of accumulating forever.
    function cleanup() {
      document.removeEventListener("keydown", onKey, true);
      document.removeEventListener("click", onOutside);
      window.removeEventListener("scroll", onScroll, true);
    }
    function close() { cleanup(); box.remove(); }
    // Capture phase, deliberately: the note modal's own Escape-closes-the-note
    // listener (onEscape, in wireModal below) is already registered on
    // `document` by the time this popover opens, and same-target listeners
    // for the same event run in REGISTRATION order -- a plain bubble-phase
    // listener added here would always lose that race and let Escape close
    // the whole note instead of just this popover. A capture-phase listener
    // runs before any bubble-phase one regardless of when either was added,
    // which is what makes "the topmost thing open eats Escape" true here
    // without also editing onEscape's guard (which still lists ".attach-pop"
    // anyway, as a second line of defense -- see its comment).
    function onKey(e) {
      if (!box.isConnected) { cleanup(); return; }
      if (e.key !== "Escape") return;
      e.preventDefault(); e.stopPropagation();
      close();
    }
    function onOutside(e) {
      if (!box.isConnected) { cleanup(); return; }
      if (box.contains(e.target)) return;
      close();
    }
    function onScroll() {
      if (!box.isConnected) { cleanup(); return; }
      close();
    }

    box.querySelector("[data-attach-cancel]").addEventListener("click", close);
    box.querySelector("[data-attach-remove]").addEventListener("click", function () {
      chip.remove();
      close();
      ed.changed();
    });
    document.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", onScroll, true);
    // Next tick, not now: this popover is itself opening FROM a click on the
    // chip that is still bubbling up through ed.el toward document. Wiring
    // onOutside immediately would put it in that same click's path -- the
    // event reaches document a moment later and onOutside, having just been
    // added, fires for it and closes the popover the instant it opens. Same
    // trick openLangMenu and openAttachMenu below use for their own
    // outside-click closers.
    setTimeout(function () { document.addEventListener("click", onOutside); }, 0);

    placeAttachPopover(ed.root, chip.getBoundingClientRect(), box);
  }

  // ------------------------------------------------ preview / edit a chip
  //
  // Right-click an attachment chip for a small menu -- Preview, Download --
  // offered only for extensions plain enough to read as text. Editing is not
  // a menu item any more (phase 92): it lives INSIDE the preview overlay
  // itself, as an Edit affordance in the overlay's own header -- see
  // fileview.js, which owns the overlay, the allowlist
  // (window.lifedash.TEXT_ATTACHMENT_EXT) and the highlighted editing surface
  // both this page and /files open into. Kept in step BY HAND with
  // notes_svc.TEXT_EDITABLE_EXTENSIONS in app/services/notes.py: that list is
  // what actually decides what a request can do; this one only decides
  // whether to show the menu item, so drifting out of sync here costs a
  // wrong menu, not a hole.
  function attachmentFilename(chip) {
    return (chip.getAttribute("href") || "").replace(/^\/media\//, "");
  }
  function attachmentExt(chip) {
    var m = attachmentFilename(chip).match(/\.([a-zA-Z0-9]+)$/);
    return m ? m[1].toLowerCase() : "";
  }

  // Built once and moved, same shape as files.js's own ctx-menu and this
  // file's own openLangMenu below -- one element reused rather than a new one
  // per right-click, so there is exactly one thing the outside-click listener
  // ever has to check for.
  var attachMenu = null;
  function closeAttachMenu() {
    if (attachMenu) { attachMenu.remove(); attachMenu = null; }
  }

  function openAttachMenu(ed, chip, x, y) {
    closeAttachMenu();
    var menu = document.createElement("div");
    menu.className = "ctx-menu";
    menu.setAttribute("role", "menu");

    function item(label, fn) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "ctx-item";
      b.setAttribute("role", "menuitem");
      b.textContent = label;
      b.addEventListener("click", function () { closeAttachMenu(); fn(); });
      menu.appendChild(b);
    }
    item("Preview", function () { openAttachmentViewer(ed, chip); });
    // Same URL a plain click on the chip's body already opens (see
    // wireAttachmentRemoval's REMOVE_ZONE_PX hit test above) -- this is a
    // second way to reach the same action, not a new one.
    item("Download", function () { window.location.href = chip.href; });

    document.body.appendChild(menu);
    attachMenu = menu;
    var size = menu.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - size.width - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - size.height - 8)) + "px";

    // One-shot closers, added on the next tick so the right-click that opened
    // this does not immediately close it (the same contextmenu event would
    // otherwise bubble to a "click"-alike handler before this function even
    // returns on some engines) -- same trick openLangMenu uses below.
    setTimeout(function () {
      document.addEventListener("click", function onAway(e) {
        document.removeEventListener("click", onAway);
        if (!e.target.closest(".ctx-menu")) closeAttachMenu();
      });
      document.addEventListener("keydown", function onKey(e) {
        document.removeEventListener("keydown", onKey);
        if (e.key === "Escape") closeAttachMenu();
      });
    }, 0);
  }

  function wireAttachmentMenu(ed) {
    ed.el.addEventListener("contextmenu", function (e) {
      var chip = e.target.closest("a.note-attachment");
      if (!chip || !ed.el.contains(chip)) return;
      if (!window.lifedash.TEXT_ATTACHMENT_EXT[attachmentExt(chip)]) return;   // native menu for the rest
      e.preventDefault();
      openAttachMenu(ed, chip, e.clientX, e.clientY);
    });
  }

  // The overlay itself lives in fileview.js, shared with /files -- see that
  // file's own header for why. This is the thin wiring that hands it the two
  // things that differ for a note attachment: where the bytes come from
  // (/ui/media/*/preview and, for editing, the raw /media/{filename}) and
  // what a save does (store a NEW asset -- /media is cached `immutable` for a
  // year, so rewriting the old file in place would be invisible to any tab
  // that already has it cached -- and repoint this one chip at it; any OTHER
  // note still linking the old filename keeps seeing the old contents, which
  // falls straight out of that caching rule rather than being a bug here).
  function openAttachmentViewer(ed, chip) {
    var filename = attachmentFilename(chip);
    var ext = attachmentExt(chip);
    var name = chip.textContent.trim();

    window.lifedashFileView.open({
      name: name,
      ext: ext,
      editable: true,   // the menu already gated this chip on the allowlist
      getPreviewUrl: function () {
        return "/ui/media/" + encodeURIComponent(filename) + "/preview";
      },
      getRawUrl: function () {
        return "/media/" + encodeURIComponent(filename);
      },
      onSave: function (text) {
        return fetch("/ui/media/" + encodeURIComponent(filename) + "/edit", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ content: text }).toString(),
        }).then(function (r) {
          return r.ok ? r.json() : Promise.reject(new Error(r.status));
        });
      },
      onSaved: function (data) {
        // Only THIS chip moves -- see the comment above this function.
        chip.href = data.url;
        filename = _filenameFromUrl(data.url);
        ed.changed();
      },
    });
  }

  function _filenameFromUrl(url) {
    return (url || "").replace(/^\/media\//, "");
  }

  // -------------------------------------------------------- note history
  //
  // The History control in the modal header (data-note-modal-history) opens
  // this. Same overlay shape as the file-viewer (fileview.js): its own
  // backdrop on document.body, the same z-index tier (150, see app.css), a
  // capture-phase Escape that closes only itself, and a mention in the
  // modal's own onEscape guard below as the second line of defense. The list
  // and detail
  // views are both server-rendered fragments (GET /ui/notes/{id}/history
  // and /ui/notes/{id}/history/{rev}) swapped into the SAME body element by
  // innerHTML -- exactly as trusted as the file-viewer's own preview
  // partial: rendered and escaped server-side before this ever sees it.
  var historyViewer = null;

  function closeHistoryViewer() {
    if (!historyViewer) return;
    document.removeEventListener("keydown", historyViewer._onKey, true);
    historyViewer.remove();
    historyViewer = null;
  }

  function buildHistoryOverlay() {
    closeHistoryViewer();
    var backdrop = document.createElement("div");
    backdrop.className = "note-history-backdrop";
    // [data-focus-trap] is app.js's existing generic Tab trap (the note
    // modal and the help drawer already opt into it the same way -- see
    // app.js ~590). This overlay is appended to document.body AFTER the note
    // modal's own trapped backdrop, which is what makes it the "most
    // recently opened trap" that wins Tab while it's open; closing it
    // removes the attribute's element from the DOM, so app.js hands focus
    // back to the modal automatically and the modal's own trap resumes.
    backdrop.setAttribute("data-focus-trap", "");
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "note-history-title");
    backdrop.innerHTML =
      '<div class="note-history-card">' +
      '<div class="note-history-head">' +
      '<span id="note-history-title">History</span>' +
      '<button type="button" class="note-history-close" aria-label="Close history">&times;</button>' +
      '</div>' +
      '<div class="note-history-body"></div>' +
      '</div>';
    document.body.appendChild(backdrop);
    historyViewer = backdrop;

    // Capture phase for the same reason fileview.js's own listener uses
    // it: the note modal's onEscape is registered on `document` long before
    // this overlay opens, same-target listeners fire in registration order,
    // and only capture runs ahead of that regardless.
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeHistoryViewer(); }
    }
    backdrop._onKey = onKey;
    document.addEventListener("keydown", onKey, true);
    wireBackdropClose(backdrop, closeHistoryViewer);
    backdrop.querySelector(".note-history-close").addEventListener("click", closeHistoryViewer);
    return backdrop;
  }

  function openHistoryViewer(noteId) {
    var backdrop = buildHistoryOverlay();
    var body = backdrop.querySelector(".note-history-body");

    function showList() {
      body.textContent = "Loading…";
      fetch("/ui/notes/" + noteId + "/history")
        .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
        .then(function (html) {
          if (!historyViewer || historyViewer !== backdrop) return;   // closed meanwhile
          body.innerHTML = html;
          body.querySelectorAll("[data-history-rev]").forEach(function (row) {
            row.addEventListener("click", function () {
              showRevision(row.getAttribute("data-history-rev"));
            });
          });
        })
        .catch(function () {
          if (!historyViewer || historyViewer !== backdrop) return;
          body.textContent = "Couldn't load history.";
        });
    }

    function showRevision(revId) {
      body.textContent = "Loading…";
      fetch("/ui/notes/" + noteId + "/history/" + revId)
        .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
        .then(function (html) {
          if (!historyViewer || historyViewer !== backdrop) return;
          body.innerHTML = html;
          var back = body.querySelector("[data-history-back]");
          if (back) back.addEventListener("click", showList);
          var restore = body.querySelector("[data-history-restore]");
          if (restore) {
            // Captured now, while the overlay's own DOM is still intact --
            // this is the SAME markup (note_markdown_cards) note_editor_modal.html
            // renders for a note's body, so it can be dropped straight into
            // the editor's own body below with no server round trip. Kept as
            // a plain variable (not re-queried later) because Escape can
            // detach the overlay from the document before the restore fetch
            // resolves (see check_restore.mjs), and a detached node's
            // innerHTML is still readable, just not re-queryable by a fresh
            // selector once it's gone.
            var renderedHtml = (function () {
              var el = body.querySelector(".note-history-rendered");
              return el ? el.innerHTML : null;
            })();
            restore.addEventListener("click", function () {
              restore.disabled = true;
              // Freeze the still-open editor's OWN body the instant Restore
              // is clicked, not after the redirect resolves. The server has
              // already committed the restored body by the time this fetch
              // even returns, but the OLD document underneath this overlay
              // stays fully live and interactive until the HX-Redirect's
              // window.location.href navigation actually finishes loading --
              // a gap that is a handful of milliseconds on a fast LAN and can
              // stretch well past a second under real load (see
              // check_restore.mjs's own comment for how this was measured).
              // Without this, that gap is a normal-looking, still-editable
              // note showing the PRE-restore body (the very content Restore
              // was just told to remove): a person who starts typing into it
              // would have those keystrokes merged onto the discarded
              // revision instead of the one they just restored. Making the
              // surface non-editable and blurred for the rest of this click
              // handler's lifetime closes that window; the reopened editor
              // the redirect lands on is a brand-new DOM from a fresh
              // request and was never touched by this.
              var editorBody = historyViewer && document.querySelector(
                '[data-note-panel][data-note-id="' + noteId + '"] [data-note-modal-body]'
              );
              if (editorBody) {
                editorBody.setAttribute("contenteditable", "false");
                editorBody.blur();
              }
              fetch("/ui/notes/" + noteId + "/history/" + revId + "/restore", {
                method: "POST",
                headers: { "HX-Request": "true" },
              })
                .then(function (r) {
                  if (!r.ok) return Promise.reject(new Error(r.status));
                  // Close the visual gap: the frozen editor body swaps to the
                  // restored content THE MOMENT the server confirms the write,
                  // rather than waiting on the pending navigation (which can
                  // stretch well past a second -- see the freeze comment
                  // above). The navigation still happens right after, landing
                  // on a fresh document showing the exact same content this
                  // already put on screen.
                  if (editorBody && renderedHtml != null) {
                    editorBody.innerHTML = renderedHtml;
                  }
                  var redirect = r.headers.get("HX-Redirect");
                  if (redirect) window.location.href = redirect;
                })
                .catch(function () {
                  restore.disabled = false;
                  if (editorBody) editorBody.setAttribute("contenteditable", "true");
                  window.lifedash.toast("Couldn't restore");
                });
            });
          }
        })
        .catch(function () {
          if (!historyViewer || historyViewer !== backdrop) return;
          body.textContent = "Couldn't load that version.";
        });
    }

    showList();
  }

  // -------------------------------------------------------- templates library
  //
  // "Templates" in section_notes.html's own header, next to search, opens
  // this. Same overlay shape as the history viewer just above -- its own
  // backdrop on document.body, the same z-index tier (150, see app.css), a
  // capture-phase Escape that closes only itself, and a mention in the note
  // modal's own onEscape guard below as the second line of defense (the
  // library and an open note can only ever both exist if a note was open
  // when the header button was clicked, which the header sits behind the
  // modal's own backdrop and can't be -- kept anyway for the same reason
  // every other overlay here keeps one). List and preview are both
  // server-rendered fragments swapped into the SAME body element by
  // innerHTML, exactly as trusted as the history panel's own two views.
  var templatesLibrary = null;

  function closeTemplatesLibrary() {
    if (!templatesLibrary) return;
    document.removeEventListener("keydown", templatesLibrary._onKey, true);
    templatesLibrary.remove();
    templatesLibrary = null;
  }

  function buildTemplatesLibrary() {
    closeTemplatesLibrary();
    var backdrop = document.createElement("div");
    backdrop.className = "note-library-backdrop";
    // [data-focus-trap] -- see buildHistoryOverlay's own comment just above
    // for what this opts into and why appending after the note modal's
    // trapped backdrop is what makes it win while open.
    backdrop.setAttribute("data-focus-trap", "");
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", "note-library-title");
    backdrop.innerHTML =
      '<div class="note-library-shell">' +
      '<div class="note-library-head">' +
      '<span id="note-library-title">Templates</span>' +
      '<button type="button" class="note-library-close" aria-label="Close templates">&times;</button>' +
      '</div>' +
      '<div class="note-library-body"></div>' +
      '</div>';
    document.body.appendChild(backdrop);
    templatesLibrary = backdrop;

    // Capture phase for the same reason buildHistoryOverlay's own listener
    // uses it -- see its comment just above.
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeTemplatesLibrary(); }
    }
    backdrop._onKey = onKey;
    document.addEventListener("keydown", onKey, true);
    wireBackdropClose(backdrop, closeTemplatesLibrary);
    backdrop.querySelector(".note-library-close").addEventListener("click", closeTemplatesLibrary);
    return backdrop;
  }

  function openTemplatesLibrary() {
    var backdrop = buildTemplatesLibrary();
    var body = backdrop.querySelector(".note-library-body");

    function showList() {
      body.textContent = "Loading…";
      fetch("/ui/notes/templates")
        .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
        .then(function (html) {
          if (!templatesLibrary || templatesLibrary !== backdrop) return;   // closed meanwhile
          body.innerHTML = html;
          body.querySelectorAll("[data-library-open]").forEach(function (card) {
            card.addEventListener("click", function () {
              showPreview(card.getAttribute("data-library-open"));
            });
          });
        })
        .catch(function () {
          if (!templatesLibrary || templatesLibrary !== backdrop) return;
          body.textContent = "Couldn't load the library.";
        });
    }

    function showPreview(id) {
      body.textContent = "Loading…";
      fetch("/ui/notes/templates/" + id)
        .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
        .then(function (html) {
          if (!templatesLibrary || templatesLibrary !== backdrop) return;
          body.innerHTML = html;

          var back = body.querySelector("[data-library-back]");
          if (back) back.addEventListener("click", showList);

          // Use: same HX-Redirect-and-follow pattern the Duplicate button in
          // wireModal below already uses -- POST answers with nothing to
          // render, only a place to go.
          var use = body.querySelector("[data-library-use]");
          if (use) {
            use.addEventListener("click", function () {
              use.disabled = true;
              fetch("/ui/notes/templates/" + id + "/use", {
                method: "POST", headers: { "HX-Request": "true" },
              })
                .then(function (r) {
                  if (!r.ok) return Promise.reject(new Error(r.status));
                  var redirect = r.headers.get("HX-Redirect");
                  closeTemplatesLibrary();
                  if (redirect) window.location.href = redirect;
                })
                .catch(function () {
                  use.disabled = false;
                  window.lifedash.toast("Couldn't use this template");
                });
            });
          }

          // Edit: the same fragment the wall's own Edit button fetches
          // (POST /ui/notes/{id}/editing), landed into #note-modal by hand
          // since this button lives in an overlay htmx never processed --
          // wireModal (defined below) is called directly on just the new
          // modal rather than through wireAll(), which would walk the whole
          // document looking for [data-note-modal] again for no reason --
          // there is exactly one to wire, and this already has it in hand.
          var editButton = body.querySelector("[data-library-edit]");
          if (editButton) {
            editButton.addEventListener("click", function () {
              closeTemplatesLibrary();
              fetch("/ui/notes/" + id + "/editing", {
                method: "POST", headers: { "HX-Request": "true" },
              })
                .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
                .then(function (modalHtml) {
                  var slot = document.getElementById("note-modal");
                  if (!slot) return;
                  slot.innerHTML = modalHtml;
                  var modal = slot.querySelector("[data-note-modal]");
                  if (modal) wireModal(modal);
                })
                .catch(function () {
                  window.lifedash.toast("Couldn't open this template");
                });
            });
          }

          // Move back to notes: the same toggle route the modal's own
          // "Remove from templates" button hits, with on=0. The response is
          // the wall, applied immediately (there is no open note behind this
          // overlay to hold it for) -- swapWall's own htmx:afterSettle
          // dispatch rewires whatever it just replaced (the tag widgets on
          // the fresh tiles, notably -- see that IIFE's own wireAll).
          var moveBack = body.querySelector("[data-library-move-back]");
          if (moveBack) {
            moveBack.addEventListener("click", function () {
              moveBack.disabled = true;
              var payload = addWallFilters(new URLSearchParams());
              payload.set("on", "0");
              fetch("/ui/notes/" + id + "/template", {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
                body: payload,
              })
                .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
                .then(function (html) {
                  swapWall(html);
                  closeTemplatesLibrary();
                  window.lifedash.toast("Moved back to notes.");
                })
                .catch(function () {
                  moveBack.disabled = false;
                  window.lifedash.toast("Couldn't move this note back");
                });
            });
          }

          // Delete: the same archive-grace delete the wall's own tile button
          // fires, and just as unconfirmed -- see ui_delete_note's own
          // docstring on why a dialog stopped being needed once there was a
          // real undo. Stays on the library, back at the list, since a
          // deleted template just left it the same way a deleted note
          // leaves the wall.
          var del = body.querySelector("[data-library-delete]");
          if (del) {
            del.addEventListener("click", function () {
              del.disabled = true;
              fetch("/ui/notes/" + id + "/delete", {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
                body: addWallFilters(new URLSearchParams()),
              })
                .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
                .then(function (html) {
                  swapWall(html);
                  window.lifedash.toast("Deleted.");
                  showList();
                })
                .catch(function () {
                  del.disabled = false;
                  window.lifedash.toast("Couldn't delete this template");
                });
            });
          }
        })
        .catch(function () {
          if (!templatesLibrary || templatesLibrary !== backdrop) return;
          body.textContent = "Couldn't load this template.";
        });
    }

    showList();
  }

  // Delegated rather than bound per-button: the header lives outside
  // #notes-wall (see section_notes.html) and is never rebuilt by a wall
  // swap, so a single document-level listener wired once at load never goes
  // stale the way re-querying it after every htmx settle would need to.
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-notes-templates-open]")) openTemplatesLibrary();
  });

  // ------------------------------------------------------- image lightbox
  //
  // Clicking an inline image in the open editor used to do nothing at all --
  // the image just sat there at whatever size the note gave it. This reuses
  // the same shape the file-viewer overlay (fileview.js) already proved out: its own overlay
  // on document.body (never inside ed.el -- an <img> is part of the editable
  // surface, and appending the viewer INTO it would make it something the
  // caret can wander into and the serializer has to understand), sitting
  // above the note modal, and winning the same "topmost wins" Escape race
  // the same way -- a capture-phase listener registered the moment it opens,
  // plus a mention added to the modal's own onEscape guard below as the
  // second line of defense. See fileview.js's own comment for why both are
  // needed together.
  var lightbox = null;

  function closeLightbox() {
    if (!lightbox) return;
    document.removeEventListener("keydown", lightbox._onKey, true);
    lightbox.remove();
    lightbox = null;
  }

  function paintLightbox(images, index) {
    var img = images[index];
    lightbox.querySelector(".lightbox-img").src = img.src;   // the .src PROPERTY
    var caption = lightbox.querySelector(".lightbox-caption");
    // alt is user content (typed markdown, or an agent's ![alt](url)) --
    // textContent only, same rule as the file-viewer's name span above.
    caption.textContent = img.alt || "";
    caption.hidden = !caption.textContent;
    var multi = images.length > 1;
    lightbox.querySelector(".lightbox-prev").hidden = !multi;
    lightbox.querySelector(".lightbox-next").hidden = !multi;
  }

  function openLightbox(images, index) {
    closeLightbox();
    var backdrop = document.createElement("div");
    backdrop.className = "lightbox-backdrop";
    // [data-focus-trap] -- see buildHistoryOverlay's own comment for what
    // this opts into. No heading to point aria-labelledby at here (the
    // caption is per-image and often empty), so a plain aria-label instead.
    backdrop.setAttribute("data-focus-trap", "");
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-label", "Image preview");
    backdrop.innerHTML =
      '<button type="button" class="lightbox-close" aria-label="Close image">&times;</button>' +
      '<button type="button" class="lightbox-prev" aria-label="Previous image">&#8249;</button>' +
      '<button type="button" class="lightbox-next" aria-label="Next image">&#8250;</button>' +
      '<div class="lightbox-frame">' +
      '<img class="lightbox-img" alt="">' +
      '<div class="lightbox-caption"></div>' +
      '</div>';
    document.body.appendChild(backdrop);
    lightbox = backdrop;
    paintLightbox(images, index);

    function step(delta) {
      index = (index + delta + images.length) % images.length;
      paintLightbox(images, index);
    }

    // Capture phase for the same reason fileview.js's onKey is: the note
    // modal's own Escape listener is registered on `document` long before
    // this overlay opens, same-target listeners fire in registration order,
    // and only capture runs ahead of that regardless.
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeLightbox(); return; }
      if (images.length < 2) return;
      if (e.key === "ArrowLeft") step(-1);
      else if (e.key === "ArrowRight") step(1);
    }
    backdrop._onKey = onKey;
    document.addEventListener("keydown", onKey, true);
    wireBackdropClose(backdrop, closeLightbox);
    backdrop.querySelector(".lightbox-close").addEventListener("click", closeLightbox);
    backdrop.querySelector(".lightbox-prev").addEventListener("click", function () { step(-1); });
    backdrop.querySelector(".lightbox-next").addEventListener("click", function () { step(1); });
  }

  function wireImageLightbox(ed) {
    ed.el.addEventListener("click", function (e) {
      var img = e.target.closest("img");
      if (!img || !ed.el.contains(img)) return;
      e.preventDefault();   // otherwise the caret lands in (or selects) the image
      var images = Array.prototype.slice.call(ed.el.querySelectorAll("img"));
      openLightbox(images, images.indexOf(img));
    });
  }

  // ---------------------------------------------------------- link clicks
  //
  // Round 12 : "I'm having a lot of trouble clicking around links
  // in notes... it's almost as if the text box isn't selectable when a
  // single link is added. Current issue is on 'Real Estate Dated TODO'."
  // That note's whole body is one bare autolinked URL -- nothing else, no
  // prose beside it, in a note pinned to the top of the wall.
  //
  // Phase 82 had made a plain click inside the editable body OPEN the link
  // in a new tab (Notion's rule), because before that a link in a note was
  // unreachable without devtools. Slice 12A then carved out a drag, a live
  // selection and a modifier click as "I am editing, not going there". Both
  // were right about the case in front of them and both left the same hole:
  // a plain click is the ONLY gesture a phone or a trackpad reliably
  // produces, and while it navigated there was no way at all to put the
  // caret INSIDE a link's own text. On a note that is nothing but a link,
  // that is not "one gesture is taken" -- it is a note you cannot type in,
  // on every device, which is exactly what was reported.
  //
  // So the rule flips, and it flips on the side that is actually scarce.
  // The editor is a place for editing:
  //   - a PLAIN click (or tap) places the caret, like every other click in
  //     this body, and pops the small link bar below (linkBar) offering
  //     "Open" -- so following a link is still one visible, mouse-only,
  //     touch-reachable step, and does not need a keyboard or devtools.
  //   - Ctrl/Cmd-click (and a middle click) opens in a new tab immediately,
  //     which is what those chords already mean in every browser.
  //   - a DRAG or a click arriving with a live selection is a selection
  //     being made across the link: nothing else happens, no bar, no tab.
  //     Selecting across a link is how you retype one.
  // Plain-click-to-open survives where it belongs and costs nothing: the
  // read-only rendered surfaces -- a wall tile, the feed, the Linked panel
  // -- which are not editors and never run this code.
  //
  // preventDefault runs on EVERY path, opening or not: an <a> inside the
  // editing host must never take the note's own tab somewhere (the modal,
  // the unsaved keystroke and the collab session all go with it), and Alt
  // must not start a download either.
  //
  // Deliberately NOT a double-click: opening has to happen synchronously
  // inside the click that asked for it or a popup blocker eats it, so "wait
  // and see if a second click arrives" is not on the table.
  //
  // Two shapes already living in this DOM are deliberately left alone:
  //   - a.note-attachment has its own click handler (wireAttachmentRemoval,
  //     above) -- the body downloads the file, the tail removes the chip.
  //     Reaching it here first and returning keeps the two from fighting
  //     over the same click.
  //   - a.note-ref (markdown.py's #47 chip) is contenteditable="false",
  //     which is what makes the browser treat a click on it as landing
  //     OUTSIDE the editing host in the first place -- it already
  //     navigates, in the SAME tab, which is right for an internal deep
  //     link. Nothing here would even need to fire for it to keep working,
  //     but it is still excluded explicitly so a future change to how it is
  //     rendered can't silently hand it the new-tab treatment instead.
  // A plain #tag anchor (a.note-inline-tag WITHOUT .note-ref) gets no such
  // exemption -- markdown.py never gives it contenteditable="false" (see
  // its own comment on why: the tag pass reuses note-inline-tag but not the
  // attribute), so it is caret-placeable text like any other link and gets
  // the same bar.
  //
  // Gated to http(s), checked from the LIVE anchor (.protocol, which the
  // browser resolves the same way navigation itself would) rather than
  // trusting the href string: render() only ever emits http(s) here, but
  // this DOM can hold anything a user typed or pasted directly into it.
  // ------------------------------------------------------ end-of-line clicks
  //
  // A click below the last line, or in the empty space to the right of a
  // short line, used to do nothing useful: the browser's own contenteditable
  // hit-testing only places the caret when the click lands ON an inline node
  // (text, or an <a>), and it never falls through to "the nearest block". A
  // line that is entirely a link made this worst of all -- back when the <a>
  // opened the link instead of placing a caret (see wireLinkClicks below,
  // which no longer does), there was no text beside it left to click. That
  // is fixed at the source now, but this still earns its keep for every
  // other short line: a click in the margin past one has nowhere native to
  // land either.
  //
  // Conservative on purpose, and gated twice: first on the click TARGET --
  // the editor root itself (padding above/below all content) or a block
  // element itself (BLOCKISH -- p/li/h1.../blockquote/pre), never an inline
  // element -- and then on the click's actual position against the block's
  // rendered content (see clickPastBlockContent below for why the target
  // alone cannot tell "on the text" from "past it"). A normal click on text
  // is untouched either way.
  function placeCaretAtEndOfBlock(block) {
    var range = document.createRange();
    range.selectNodeContents(block);
    range.collapse(false);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // Which block a click on the editor root itself (not on any block) meant --
  // the one whose vertical span contains the click, or the nearest one above
  // it (click below all content) or below it (click above all content).
  function blockNearestY(el, y) {
    var blocks = el.querySelectorAll(BLOCKISH);
    var best = null;
    var bestDist = Infinity;
    for (var i = 0; i < blocks.length; i++) {
      var rect = blocks[i].getBoundingClientRect();
      if (y >= rect.top && y <= rect.bottom) return blocks[i];
      var dist = y < rect.top ? rect.top - y : y - rect.bottom;
      if (dist < bestDist) { bestDist = dist; best = blocks[i]; }
    }
    return best;
  }

  // True when the caret sits collapsed at the very end of the current block
  // AND that block's last real content is a plain <a> -- an ordinary link,
  // not the attachment chip or the #note-ref deep link, both of which are
  // contenteditable="false" (markdown.py) and so can never actually hold the
  // caret at all; this only has to cover the link that CAN.
  function blockEndingInLinkAtCaret(el) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return null;
    var block = currentBlock(el);
    if (!block) return null;
    // Empty text nodes and the zero-width space caretAfterAnchor parks the
    // caret on after a link it just built (slice 15D) are not content: a
    // block whose last real thing is the anchor still ends in that link.
    var last = block.lastChild;
    while (last && last.nodeType === 3 && !last.textContent.replace(/\u200b/g, "")) {
      last = last.previousSibling;
    }
    if (!last || last.nodeType !== 1 || last.tagName !== "A") return null;
    if (last.classList.contains("note-attachment") || last.classList.contains("note-ref")) {
      return null;
    }
    // At the anchor's end, or on the scaffolding just past it -- either
    // way nothing visible sits between the caret and the end of the block.
    var probe = document.createRange();
    probe.selectNodeContents(last);
    probe.collapse(false);
    var range = sel.getRangeAt(0);
    var tail = range.cloneRange();
    tail.setEnd(block, block.childNodes.length);
    if (range.compareBoundaryPoints(Range.END_TO_END, probe) < 0) return null;
    if (tail.toString().replace(/\u200b/g, "").length) return null;
    return block;
  }

  // A fresh, empty paragraph after `block` -- never inside the link, and
  // never relying on the browser's own split. notes_serialize.js already
  // treats an empty <p> as a blank line and drops it if it is the very last
  // thing in the note (see its own comment on trailing blanks), so this is
  // safe to leave behind even if nothing is ever typed into it.
  function insertParagraphAfterBlock(ed, block) {
    // Inside a list the new line has to be an <li> -- a <p> dropped between
    // two <li>s is a shape none of the three vocabulary files recognise, and
    // an unrecognised shape is content the next autosave silently drops.
    var p = document.createElement(block.tagName === "LI" ? "li" : "p");
    p.appendChild(document.createElement("br"));
    block.parentNode.insertBefore(p, block.nextSibling);
    placeCaretAtEndOfBlock(p);
    ed.changed();
  }

  // Round 10 follow-up: the target check above is necessary but not
  // sufficient. A click on ordinary text (no inline element wrapping it)
  // ALSO reports its target as the block -- a text node is never an event
  // target, so "click on the third word" and "click in the blank margin
  // past the last word" are indistinguishable by target alone. Left as
  // target-only, this stole every plain click on a line's own text and
  // relocated the caret to the line's end instead -- the webkit check for
  // the Link card's insertion marker (clicking deliberately mid-paragraph,
  // NOT at the end, to prove the marker isn't just glued to (0,0)) is what
  // caught it: the caret landed at the END of the paragraph regardless of
  // where in it the click actually was.
  //
  // So the target check only gates WHICH clicks are even candidates; this
  // gates WHERE, against the block's own rendered content -- the line at
  // the click's Y, and whether X falls to the right of what that line
  // actually holds. A click that lands ON a rendered line is left alone
  // (native placement already gets it right); only a click that misses
  // every line -- past the right edge of one, or below/above all of
  // them -- is treated as "past the end".
  //
  // Slice 17B follow-up: "past the end" is not all one answer. The owner: "I am
  // having issues clicking at the end of some lines to type at the end of a
  // line... plain text lines too." A block with more than one rendered
  // line -- a wrapped paragraph, a wrapped list item -- has one rect per
  // LINE here, and a click past the right edge of an early one used to be
  // answered with placeCaretAtEndOfBlock: correct for the block's last
  // line, several lines too far for any other. So this now names WHICH
  // line a "past" click landed on, and the caller places the caret at the
  // end of THAT line; "block" (no line matched at all -- above the first
  // line or below the last one) is the only case that still means the old
  // answer.
  // getClientRects() on a Range hands back one rect per rendered BOX, not
  // per visual line -- an inline element on the same line as plain text
  // (a link, a chip, a mention pill) gets its own box, so "line ending
  // https://…" is TWO rects at the same y even though it is one line to
  // look at. Answering off the first of those (the leading text run) would
  // call a click on the link's own tail "past" it a whole line early, the
  // exact wrong-by-a-line-and-a-half mistake this slice exists to fix, one
  // level down. So boxes that overlap vertically are merged into one line
  // first, and only the MERGED right edge decides "past".
  function mergedLineRects(block) {
    var r = document.createRange();
    r.selectNodeContents(block);
    var raw = r.getClientRects();
    var lines = [];
    for (var i = 0; i < raw.length; i++) {
      var box = raw[i];
      var line = null;
      for (var j = 0; j < lines.length; j++) {
        if (box.top < lines[j].bottom && box.bottom > lines[j].top) { line = lines[j]; break; }
      }
      if (line) {
        line.top = Math.min(line.top, box.top);
        line.bottom = Math.max(line.bottom, box.bottom);
        line.right = Math.max(line.right, box.right);
      } else {
        lines.push({ top: box.top, bottom: box.bottom, right: box.right });
      }
    }
    return lines;
  }

  function clickPastTarget(block, x, y) {
    var lines = mergedLineRects(block);
    if (!lines.length) return "block";   // an empty block: nothing to click ON
    for (var i = 0; i < lines.length; i++) {
      if (y >= lines[i].top && y <= lines[i].bottom) {
        return x >= lines[i].right ? lines[i] : null;
      }
    }
    return (y < lines[0].top || y > lines[lines.length - 1].bottom) ? "block" : null;
  }

  // Whichever CHILD of `block` -- element or text -- is the last one whose
  // own rendered rect sits on `lineRect`'s line, in DOM order (reading order
  // and visual order agree here: nothing in this editor's vocabulary is
  // bidi or otherwise reordered). Returns null for an empty block.
  function lastChildOnLine(block, lineRect) {
    var kids = block.childNodes;
    var last = null;
    for (var k = 0; k < kids.length; k++) {
      var child = kids[k];
      var rect;
      if (child.nodeType === 1) {
        rect = child.getBoundingClientRect();
      } else if (child.nodeType === 3 && child.textContent.length) {
        var r = document.createRange();
        r.selectNodeContents(child);
        var list = r.getClientRects();
        rect = list.length ? list[list.length - 1] : null;
      }
      if (rect && rect.bottom > lineRect.top && rect.top < lineRect.bottom) last = child;
    }
    return last;
  }

  // The caret at the end of ONE rendered line (`lineRect`, from
  // clickPastTarget above), not the whole block.
  //
  // A terminal atom (contenteditable="false" -- an attachment chip, a
  // #note-ref, an @mention pill) ending the line is answered FIRST and on
  // its own, ahead of the general text-geometry path below: caretRangeFromPoint
  // does its own hit-testing on rendered glyphs with no notion of
  // editability, and happily hands back a position INSIDE the atom's own
  // label -- which the browser then silently refuses to type into, since
  // the DOM around it really is uneditable. caretAfterAnchor (built for
  // exactly this, after a freshly-typed link -- see its own comment) is the
  // one answer that is both a real caret position and outside the atom.
  function placeCaretAtLineEnd(block, lineRect) {
    var last = lastChildOnLine(block, lineRect);
    if (last && last.nodeType === 1 && last.getAttribute
        && last.getAttribute("contenteditable") === "false") {
      caretAfterAnchor(last);
      return;
    }

    // Ordinary text (or nothing at all on this line, e.g. an empty
    // trailing paragraph): caretRangeFromPoint is the platform's own answer
    // to "what would the caret be here", and gets this right on the first
    // try. Both engines this app ships against (Chromium, WebKit) implement
    // it, so there is no caretPositionFromPoint branch to keep in step with
    // it.
    var x = lineRect.right - 1;
    var y = (lineRect.top + lineRect.bottom) / 2;
    if (document.caretRangeFromPoint) {
      var found = document.caretRangeFromPoint(x, y);
      if (found && block.contains(found.startContainer)) {
        var sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(found);
        return;
      }
    }
    // Fallback: caretRangeFromPoint resolved to nothing inside this block
    // at all (a line whose own trailing space was trimmed from what
    // actually rendered is the known case) -- the last text node whose own
    // rendered rect sits on this line, caret after its last character.
    if (last && last.nodeType === 3) {
      setCaret(last, last.textContent.length);
      return;
    }
    placeCaretAtEndOfBlock(block);
  }

  function wireBlockEndClicks(ed) {
    ed.el.addEventListener("click", function (e) {
      // The later clicks of a double/triple-click are selecting a word or a
      // line, and the click that ends a drag-select arrives with a live
      // selection -- collapsing either to the end of a block would throw
      // away the selection the person just made.
      if (e.detail > 1) return;
      var sel = window.getSelection();
      if (sel && sel.rangeCount && !sel.isCollapsed) return;
      var onRoot = e.target === ed.el;
      var onBlock = !onRoot && e.target.nodeType === 1
        && e.target.matches && e.target.matches(BLOCKISH);
      if (!onRoot && !onBlock) return;
      var block = onRoot ? blockNearestY(ed.el, e.clientY) : e.target;
      if (!block) return;
      // A click on the editor root's own padding (above/below all content)
      // names a NEAREST block, not a line inside one -- there is no
      // specific line such a click could have meant, so it keeps the
      // original, simple answer.
      var target = onRoot ? "block" : clickPastTarget(block, e.clientX, e.clientY);
      if (!target) return;
      e.preventDefault();
      if (target === "block") placeCaretAtEndOfBlock(block);
      else placeCaretAtLineEnd(block, target);
      ed.el.focus();
    });
  }

  // The one visible way out of "the caret wins every click": a small bar
  // under the link the caret just landed in, showing where it goes and
  // offering to go there. Anchored with placeAttachPopover, appended to
  // ed.root (the PANEL) and never to ed.el -- an element inside the editing
  // host is a shape notes_serialize.js doesn't recognise, which is content
  // that disappears on the next autosave.
  //
  // One per editor at a time, and it never outlives the click that opened
  // it: any other click, a scroll, Escape, or the caret leaving the link
  // takes it away again.
  function closeLinkBar(ed) {
    var open = ed.root.querySelector(".note-linkbar");
    if (open) open.remove();
  }

  function openLinkBar(ed, link) {
    closeLinkBar(ed);
    var bar = document.createElement("div");
    bar.className = "note-linkbar";
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", "Link");
    bar.innerHTML =
      '<span class="note-linkbar-url"></span>' +
      '<button type="button" class="note-linkbar-open" data-linkbar-open>Open</button>';
    // textContent, never innerHTML: this string came out of the note, and a
    // href is exactly the place somebody pastes something shaped like markup.
    bar.querySelector(".note-linkbar-url").textContent = link.href;

    bar.querySelector("[data-linkbar-open]").addEventListener("mousedown", function (e) {
      // Keep the caret where the click that opened this bar put it -- a
      // button taking focus collapses the selection, and the whole point of
      // this gesture was to get the caret INTO the link.
      e.preventDefault();
    });
    bar.querySelector("[data-linkbar-open]").addEventListener("click", function () {
      // Synchronously inside the click, same popup-blocker rule the
      // modifier path obeys.
      window.open(link.href, "_blank", "noopener,noreferrer");
      closeLinkBar(ed);
    });

    // Each listener checks isConnected and removes itself once the bar is
    // gone -- the same self-detecting shape confirmRemoval's popover uses,
    // for the same reason: this element is rebuilt on every link click and
    // leaving the listeners behind means every future click runs through
    // every bar this panel has ever shown.
    function away(e) {
      if (!bar.isConnected) {
        document.removeEventListener("click", away, true);
        return;
      }
      if (bar.contains(e.target)) return;
      closeLinkBar(ed);
    }
    document.addEventListener("click", away, true);

    function onScroll() {
      if (!bar.isConnected) {
        window.removeEventListener("scroll", onScroll, true);
        return;
      }
      closeLinkBar(ed);   // a bar whose link has scrolled out from under it means nothing
    }
    window.addEventListener("scroll", onScroll, true);

    // Capture phase, and it stops there: Escape with this bar open closes
    // the bar, not the note behind it -- the same escape-hatch convention
    // the slash menu, the link picker and the four body-level overlays each
    // already establish for themselves.
    function onEscape(e) {
      if (!bar.isConnected) {
        document.removeEventListener("keydown", onEscape, true);
        return;
      }
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      closeLinkBar(ed);
      ed.el.focus();
    }
    document.addEventListener("keydown", onEscape, true);

    placeAttachPopover(ed.root, link.getBoundingClientRect(), bar);
  }

  // ------------------------------------------------------------ link cards
  //
  // The OTHER half of round 12, and the half that made the owner's own
  // example -- note 89, "Real Estate Dated TODO", whose entire body is one
  // bare URL -- a note they could not type in at all.
  //
  // markdown.py turns a paragraph that is nothing but a URL into a link card
  // (see flush_para's own comment there): `contenteditable="false"`, on
  // purpose, so the card is ONE atomic object the caret cannot get inside
  // and backspace takes whole. That is right, and this does not change it.
  // What it missed is the case where the card is the only block in the note:
  // then there is no editable position ANYWHERE in the body. Clicking put no
  // caret down at all, and the first key pressed afterwards landed a bare
  // text node on the editor root -- a shape none of the three vocabulary
  // files recognise, which is content the next autosave drops.
  //
  // So the editor keeps a promise instead: there is always somewhere to
  // type. An empty <p> after a trailing card costs nothing in the stored
  // markdown -- notes_serialize.js already drops a trailing blank line (see
  // its own comment) -- so this can be re-asserted freely, and is: at wire
  // time, and again when the card swaps itself for its fetched preview.
  var UNEDITABLE = '[contenteditable="false"]';

  function uneditableBlock(ed, node) {
    var el = node && node.nodeType === 3 ? node.parentElement : node;
    while (el && el !== ed.el) {
      if (el.getAttribute && el.getAttribute("contenteditable") === "false") return el;
      el = el.parentElement;
    }
    return null;
  }

  function blankParagraph() {
    var p = document.createElement("p");
    p.appendChild(document.createElement("br"));
    return p;
  }

  // ---------------------------------------------- structural normalization
  //
  // render() never nests a block tag inside a <p>, and never leaves bare
  // inline content (a text node, a link, ...) as a direct child of the
  // editor root -- every top-level thing is one of BLOCKISH's own tags,
  // holding only inline content itself. Two browser paths break that
  // invariant, and both were shipping content notes_serialize.js could not
  // read back sanely:
  //
  //  - A command that MEANS to replace the current (often empty) <p> with a
  //    new block instead nests the new thing INSIDE it. Both
  //    execCommand("insertUnorderedList"/"insertOrderedList") on some
  //    engines and Range.insertNode (insertTable, insertUpload) do this --
  //    "- " on an empty line produced <p><ul><li></li></ul></p>, and every
  //    edit made afterwards (typing more list items, exiting the list,
  //    quoting it) happened INSIDE that same stray <p>, compounding into
  //    "Quote" wrapping an entire section instead of one line, once a
  //    <p>-nested list confused ownTopLevel (see wrapInQuote) about what
  //    the top level even was.
  //  - The FIRST line of a fresh note, and the line right after a command
  //    that leaves the browser's own selection past the end of everything
  //    (insertHorizontalRule is one), can end up as a bare text node
  //    sitting directly in the editor root with no <p> at all -- nowhere
  //    currentBlock()'s BLOCKISH lookup can find it, which is how a
  //    "Link to..." picked from that line landed its link in the PREVIOUS
  //    paragraph instead.
  //
  // Both are repaired here, after every change (ed.changed(), below), so
  // the very next command always sees a tree in the shape render() would
  // have produced -- structural moves only (insertBefore/appendChild),
  // never a clone, so a live Selection/Range sitting inside any moved node
  // survives untouched.
  var HOISTABLE = /^(P|DIV|UL|OL|TABLE|HR|PRE|BLOCKQUOTE|H1|H2|H3|H4|H5|H6)$/;
  var HOISTABLE_SELECTOR = "p,div,ul,ol,table,hr,pre,blockquote,h1,h2,h3,h4,h5,h6";
  var HEADING_TAG = /^H[1-6]$/;
  // "p > p, p > div, ..., h3 > ul, ..." -- one selector that answers "is any
  // block nested directly inside a paragraph or a heading", for the cheap
  // needsStructureRepair test (a querySelector is native; a JS loop over
  // every paragraph on every keystroke is not).
  var MISNEST_SELECTOR = (function () {
    var parents = ["p", "h1", "h2", "h3", "h4", "h5", "h6"];
    var kids = HOISTABLE_SELECTOR.split(",");
    var parts = [];
    parents.forEach(function (parent) {
      kids.forEach(function (kid) { parts.push(parent + " > " + kid); });
    });
    return parts.join(",");
  })();

  function isHoistable(node) {
    return node.nodeType === 1 && HOISTABLE.test(node.tagName);
  }

  // Nodes the normalizer must never rewrite: an uneditable card (link preview,
  // attachment chip) and the editor's own chrome (the code block's language
  // picker). They are built by other code and have their own invariants.
  function isProtectedNode(node) {
    var host = node.nodeType === 1 ? node : node.parentNode;
    return !!(host && host.closest
      && host.closest('[contenteditable="false"], [data-editor-chrome], pre'));
  }

  // The Selection is read BEFORE a repair and put back AFTER, as a caret
  // ADDRESS rather than as a Range: moving a node with insertBefore removes it
  // first, and a live Range whose boundary sat inside the moved node collapses
  // out to the parent when that happens -- so a saved Range does not follow
  // the node it was in, it only looks like it does when nothing moved. The
  // address is (the leaf block the caret is in, character offset from that
  // block's start), plus the block's index path as a fallback for a block
  // that was itself replaced. Characters are text length with <br> as one and
  // [data-editor-chrome] / contenteditable=false subtrees skipped.
  var repairAddr = null;   // retag() keeps this pointing at a swapped element

  var LEAF_BLOCK = /^(P|LI|H[1-6]|PRE|TD|TH)$/;

  function leafBlockOf(el, node) {
    if (node && node.nodeType === 3) node = node.parentNode;
    while (node && node !== el) {
      if (node.nodeType === 1 && LEAF_BLOCK.test(node.tagName)) return node;
      node = node.parentNode;
    }
    return el;
  }

  function skipsInCount(node) {
    return isChromeEl(node) || node.getAttribute("contenteditable") === "false";
  }

  function countOf(node) {
    if (node.nodeType === 3) return node.textContent.length;
    if (node.nodeType !== 1 || skipsInCount(node)) return 0;
    if (node.tagName === "BR") return 1;
    var total = 0;
    for (var c = node.firstChild; c; c = c.nextSibling) total += countOf(c);
    return total;
  }

  // Characters from the start of `block` to the boundary point (node, offset).
  function charsBefore(block, node, offset) {
    var count = 0;
    var done = false;
    (function walk(parent) {
      if (parent === node && parent.nodeType === 1) {
        var i = 0;
        for (var k = parent.firstChild; k && i < offset; k = k.nextSibling, i++) count += countOf(k);
        done = true;
        return;
      }
      for (var c = parent.firstChild; c && !done; c = c.nextSibling) {
        if (c.nodeType === 3) {
          if (c === node) { count += offset; done = true; return; }
          count += c.textContent.length;
        } else if (c.nodeType === 1) {
          if (skipsInCount(c)) continue;
          if (c.tagName === "BR") { count += 1; continue; }
          walk(c);
        }
      }
    })(block);
    return count;
  }

  // The DOM position `k` characters into `block` -- inside a text node where
  // there is one, so typing there joins the surrounding text.
  function positionAtOffset(block, k) {
    var left = k;
    var found = null;
    (function walk(parent) {
      var i = 0;
      for (var c = parent.firstChild; c && !found; c = c.nextSibling, i++) {
        if (c.nodeType === 3) {
          var len = c.textContent.length;
          if (left <= len) { found = { node: c, offset: left }; return; }
          left -= len;
        } else if (c.nodeType === 1) {
          if (skipsInCount(c)) continue;
          if (c.tagName === "BR") {
            if (left === 0) { found = { node: parent, offset: i }; return; }
            left -= 1;
          } else {
            walk(c);
          }
        }
      }
    })(block);
    return found || { node: block, offset: block.childNodes.length };
  }

  function caretAddress(el) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    var range = sel.getRangeAt(0);
    if (!el.contains(range.startContainer)) return null;
    var block = leafBlockOf(el, range.startContainer);
    var path = [];
    for (var n = block; n !== el; n = n.parentNode) {
      path.unshift(Array.prototype.indexOf.call(n.parentNode.children, n));
    }
    return { block: block, path: path, offset: charsBefore(block, range.startContainer, range.startOffset) };
  }

  function placeCaretAt(el, addr) {
    if (!addr) return false;
    var block = addr.block;
    if (!block || !(block === el || el.contains(block))) {
      // The block it named is gone (replaced, not moved): walk the index
      // path as far as it still leads.
      block = el;
      for (var i = 0; i < addr.path.length; i++) {
        var kid = block.children[addr.path[i]];
        if (!kid) break;
        block = kid;
      }
    }
    var pos = positionAtOffset(block, addr.offset);
    setCaret(pos.node, pos.offset);
    return true;
  }

  // Swap an element's tag, moving (not cloning) its children.
  function retag(node, tag) {
    var fresh = document.createElement(tag);
    for (var i = 0; i < node.attributes.length; i++) {
      fresh.setAttribute(node.attributes[i].name, node.attributes[i].value);
    }
    while (node.firstChild) fresh.appendChild(node.firstChild);
    node.parentNode.replaceChild(fresh, node);
    if (repairAddr && repairAddr.block === node) repairAddr.block = fresh;
    return fresh;
  }

  // `node` (a <p>, a <div> or a heading) directly contains at least one block
  // child. Rebuild it as a sequence of top-level siblings: a run of inline
  // children collapses into a <p> of its own and each block child is promoted
  // to sit beside `node`, unwrapped. A heading keeps its own LEADING inline
  // content (the text before the first block) and is dropped if that leaves
  // it empty -- it was only ever scaffolding for the stray block.
  function flattenMisnestedParagraph(node) {
    var parent = node.parentNode;
    if (!parent) return;
    var heading = HEADING_TAG.test(node.tagName);
    var anchor = heading ? node.nextSibling : node;   // new siblings go before this
    var run = null;
    function flushRun() {
      if (run && (run.textContent.replace(/​/g, "").trim() || run.querySelector("img,hr,input,a"))) {
        parent.insertBefore(run, anchor);
      }
      run = null;
    }
    if (heading) {
      // Leave everything before the first block where it is.
      var lead = node.firstChild;
      while (lead && !isHoistable(lead)) lead = lead.nextSibling;
      // `lead` is now the first block child (or null)
      var moved = [];
      for (var n = lead; n; n = n.nextSibling) moved.push(n);
      moved.forEach(function (child) {
        if (isHoistable(child)) {
          flushRun();
          parent.insertBefore(child, anchor);
        } else {
          if (!run) run = document.createElement("p");
          run.appendChild(child);
        }
      });
      flushRun();
      var kept = node.textContent.replace(/​/g, "").trim() || node.querySelector("img,input,a");
      if (!kept) parent.removeChild(node);
      return;
    }
    while (node.firstChild) {
      var child = node.firstChild;
      if (isHoistable(child)) {
        flushRun();
        parent.insertBefore(child, node);
      } else {
        if (!run) run = document.createElement("p");
        run.appendChild(child);
      }
    }
    flushRun();
    parent.removeChild(node);
  }

  // Any direct child of `root` that is bare inline content (a text node, or
  // an inline element like a link left there by a command that split the
  // wrong node) gets folded into a <p> of its own, the same way a run of
  // inline content does above.
  function wrapBareInlineAtRoot(root) {
    var run = null;
    var kids = Array.prototype.slice.call(root.childNodes);
    for (var i = 0; i < kids.length; i++) {
      var node = kids[i];
      if (isHoistable(node)) { run = null; continue; }
      // Insignificant whitespace sitting between two real top-level blocks
      // -- render()'s own pretty-printed HTML leaves a text node here, and
      // it renders as nothing. Wrapping it would manufacture a blank <p>
      // (and a blank line) that was never in the note; leaving it alone,
      // unwrapped, is exactly as harmless as it already was before this
      // function existed.
      if (node.nodeType === 3 && !node.textContent.trim()) { run = null; continue; }
      if (node.nodeType === 8) continue;   // a comment
      if (!run) {
        run = document.createElement("p");
        root.insertBefore(run, node);
      }
      run.appendChild(node);
    }
  }

  var INLINE_RUN_BLOCK = /^(UL|OL|LI|P|DIV|TABLE|HR|PRE|BLOCKQUOTE|H[1-6])$/;

  // First thing wrong directly inside a <ul>/<ol>, or null.
  function listOffender(list) {
    for (var k = list.firstChild; k; k = k.nextSibling) {
      if (k.nodeType === 3) { if (k.textContent.trim()) return k; continue; }
      if (k.nodeType !== 1) continue;
      if (k.tagName !== "LI") return k;
    }
    return null;
  }

  // Repair ONE offender in `list`; true if it changed something.
  function repairOneListChild(list) {
    var bad = listOffender(list);
    if (!bad) return false;
    var host = list.parentNode;
    var tag = bad.nodeType === 1 ? bad.tagName : "";
    if (tag === "UL" || tag === "OL") {
      // A list directly inside a list (what execCommand("indent") leaves):
      // it belongs in the item it follows, or in one made for it.
      var prev = bad.previousElementSibling;
      while (prev && prev.tagName !== "LI") prev = prev.previousElementSibling;
      if (!prev) {
        prev = document.createElement("li");
        prev.appendChild(document.createElement("br"));
        list.insertBefore(prev, bad);
      }
      prev.appendChild(bad);
      return true;
    }
    if (tag && INLINE_RUN_BLOCK.test(tag)) {
      var nested = host && host.tagName === "LI";
      if (nested && (tag === "P" || tag === "DIV" || HEADING_TAG.test(tag))) {
        retag(bad, "li");       // a line of text in a sublist: it is an item
        return true;
      }
      if (nested) {
        // pre/table/hr/quote in a sublist: park it after the whole top list
        var top = list;
        while (top.parentNode && top.parentNode.tagName === "LI") top = top.parentNode.parentNode;
        top.parentNode.insertBefore(bad, top.nextSibling);
        return true;
      }
      var after = [];
      for (var n = bad.nextSibling; n; n = n.nextSibling) after.push(n);
      host.insertBefore(bad, list.nextSibling);
      if (tag === "DIV") bad = retag(bad, "p");
      if (after.length) {
        var rest = document.createElement(list.tagName.toLowerCase());
        after.forEach(function (n2) { rest.appendChild(n2); });
        host.insertBefore(rest, bad.nextSibling);
      }
      if (!list.firstElementChild) host.removeChild(list);
      return true;
    }
    // Text or an inline element: gather the run and make it an item.
    var li = document.createElement("li");
    list.insertBefore(li, bad);
    var cur = bad;
    while (cur) {
      var nxt = cur.nextSibling;
      var stop = cur.nodeType === 1 && (cur.tagName === "LI" || INLINE_RUN_BLOCK.test(cur.tagName));
      if (stop) break;
      li.appendChild(cur);
      cur = nxt;
    }
    return true;
  }

  // Which checkboxes break the "box is the first child of its <li>, and the
  // <li> says note-task" shape -- folded in from the old normalizeTasks.
  function taskOffender(root) {
    var tasks = root.querySelectorAll("li.note-task");
    for (var i = 0; i < tasks.length; i++) {
      var box = tasks[i].firstChild;
      if (!(box && box.nodeType === 1 && box.tagName === "INPUT")) return true;
    }
    var boxes = root.querySelectorAll('input[type="checkbox"]');
    for (var j = 0; j < boxes.length; j++) {
      var p = boxes[j].parentNode;
      if (!p || p.tagName !== "LI" || p.firstChild !== boxes[j] || !p.classList.contains("note-task")) {
        return true;
      }
    }
    return false;
  }

  function dropTaskClass(li) {
    li.classList.remove("note-task");
    if (!li.getAttribute("class")) li.removeAttribute("class");
  }

  function repairTasks(root) {
    root.querySelectorAll("li.note-task").forEach(function (li) {
      var box = li.querySelector(':scope > input[type="checkbox"]');
      if (!box) { dropTaskClass(li); return; }
      if (li.firstChild !== box) li.insertBefore(box, li.firstChild);
    });
    root.querySelectorAll('input[type="checkbox"]').forEach(function (box) {
      var li = box.closest("li");
      if (!li) return;
      if (box.parentNode !== li) {
        // buried in a span (or the like): the item's own first child is the
        // only place markdown can read a box from
        if (li.querySelector(':scope > input[type="checkbox"]')) { box.remove(); return; }
        li.insertBefore(box, li.firstChild);
      }
      li.classList.add("note-task");
      if (li.firstChild !== box) li.insertBefore(box, li.firstChild);
    });
  }

  // A <br> that ends a block right after real content is the browser's
  // end-of-line placeholder, not a line break: it renders as nothing and
  // serializes as nothing, so it is just noise (and is what a typed
  // Shift+Enter leaves behind once the second line gets text). After another
  // <br> it is the placeholder that gives a blank last line its height --
  // that one stays.
  function redundantTrailingBr(br) {
    var after = br.nextSibling;
    while (after && after.nodeType === 3 && !after.textContent) after = after.nextSibling;
    if (after) return false;
    var parent = br.parentNode;
    if (!parent || !/^(P|LI|H[1-6]|BLOCKQUOTE)$/.test(parent.tagName)) return false;
    if (isProtectedNode(br)) return false;
    var prev = br.previousSibling;
    while (prev && prev.nodeType === 3 && !prev.textContent) prev = prev.previousSibling;
    if (!prev) return false;
    if (prev.nodeType === 3) return !!prev.textContent.replace(/[​]/g, "");
    if (prev.nodeType !== 1) return false;
    if (prev.tagName === "BR" || prev.tagName === "INPUT" || prev.tagName === "UL" || prev.tagName === "OL") return false;
    return !!prev.textContent.replace(/[​]/g, "");
  }

  function editorIsEmpty(root) {
    if (root.firstElementChild) return false;
    return !root.textContent.trim();
  }

  // Whether there is anything at all for normalizeStructure to repair --
  // checked separately so the overwhelmingly common case (an ordinary
  // keystroke, nothing misnested) never touches the Selection below at all.
  // Every shape repairMisnestedBlocks fixes has a cheap detector here.
  function needsStructureRepair(root) {
    if (editorIsEmpty(root)) return true;
    for (var k = root.firstChild; k; k = k.nextSibling) {
      if (k.nodeType === 8) continue;
      if (k.nodeType === 1 && k.tagName === "DIV" && !k.hasAttribute("contenteditable")
          && !k.hasAttribute("data-editor-chrome")) return true;
      if (isHoistable(k)) continue;
      if (k.nodeType === 3 && !k.textContent.trim()) continue;   // insignificant whitespace
      return true;
    }
    if (root.querySelector(MISNEST_SELECTOR)) return true;
    if (root.querySelector(":not(ul):not(ol) > li")) return true;
    var lists = root.querySelectorAll("ul,ol");
    for (var i = 0; i < lists.length; i++) {
      if (listOffender(lists[i])) return true;
    }
    var divs = root.querySelectorAll("div");
    for (var d = 0; d < divs.length; d++) {
      if (!isProtectedNode(divs[d]) && !divs[d].hasAttribute("contenteditable")) return true;
    }
    if (taskOffender(root)) return true;
    var brs = root.querySelectorAll("br");
    for (var b = 0; b < brs.length; b++) {
      if (redundantTrailingBr(brs[b])) return true;
    }
    return false;
  }

  // The pure DOM half of structure repair -- no Selection read anywhere
  // near it. Safe to call directly, mid-command, from a caller that is about
  // to place its OWN caret with a direct element/node reference afterward
  // (insertTable's <th>, toggleTask's <li>) rather than trust a Range to
  // survive the move -- see normalizeStructure's own comment on why THAT
  // path is the one that turned out not to be trustworthy.
  function repairMisnestedBlocks(root) {
    var guard = 0;
    var changed = true;
    while (changed && guard++ < 200) {
      changed = false;

      // <div> at the root (or in a quote): a paragraph. Inside an item or a
      // cell it is only a wrapper -- unwrap it.
      var divs = root.querySelectorAll("div");
      for (var d = 0; d < divs.length && !changed; d++) {
        var div = divs[d];
        if (!div.isConnected || isProtectedNode(div) || div.hasAttribute("contenteditable")) continue;
        var dp = div.parentNode;
        if (div.querySelector(":scope > " + HOISTABLE_SELECTOR.replace(/,/g, ", :scope > "))) {
          flattenMisnestedParagraph(div);
        } else if (dp && /^(LI|TD|TH)$/.test(dp.tagName)) {
          while (div.firstChild) dp.insertBefore(div.firstChild, div);
          dp.removeChild(div);
        } else {
          retag(div, "p");
        }
        changed = true;
      }
      if (changed) continue;

      // an <li> whose parent is not a list
      var stray = root.querySelector(":not(ul):not(ol) > li");
      if (stray) {
        var sp = stray.parentNode;
        var wrap = document.createElement("ul");
        sp.insertBefore(wrap, stray);
        var cur = stray;
        while (cur && ((cur.nodeType === 1 && cur.tagName === "LI")
               || (cur.nodeType === 3 && !cur.textContent.trim()))) {
          var nxt = cur.nextSibling;
          wrap.appendChild(cur);
          cur = nxt;
        }
        changed = true;
        continue;
      }

      // a block inside a <p> or a heading
      var offender = root.querySelector(MISNEST_SELECTOR);
      if (offender) {
        flattenMisnestedParagraph(offender.parentNode);
        changed = true;
        continue;
      }

      // text / blocks / lists sitting directly inside a <ul>/<ol>
      var lists = root.querySelectorAll("ul,ol");
      for (var i = 0; i < lists.length && !changed; i++) {
        if (lists[i].isConnected && listOffender(lists[i]) && repairOneListChild(lists[i])) changed = true;
      }
    }

    wrapBareInlineAtRoot(root);
    repairTasks(root);

    root.querySelectorAll("br").forEach(function (br) {
      if (br.isConnected && redundantTrailingBr(br)) br.remove();
    });

    if (editorIsEmpty(root)) {
      root.textContent = "";
      root.appendChild(blankParagraph());
    }
  }

  function normalizeStructure(root) {
    // execCommand can fire a synchronous "input" event mid-command (Chromium
    // and WebKit's own insertUnorderedList do, converting a plain <p>), which
    // re-enters this same ed.changed() -> normalizeStructure call WHILE that
    // outer exec() is still on the stack and the DOM is only in an
    // intermediate shape. Doing nothing here and waiting for the OUTER,
    // top-level ed.changed() call (once every exec() on the stack has
    // actually returned) to do the repair instead fixes the same shape just
    // as completely, on a DOM nothing is still mid-edit on top of.
    if (execDepth > 0) return;
    if (!needsStructureRepair(root)) return;

    // A repair moves nodes, and moving a node drops any Range boundary that
    // sat inside it (see the comment above repairAddr) -- so the caret is
    // saved as an address first and put back by it afterwards. This also
    // re-applies it explicitly, which WebKit needs: its own typing position
    // does not follow a node it just watched get moved, so every keystroke
    // after a repair on bare root text used to land as a paragraph of its own.
    var sel = window.getSelection();
    var addr = null;
    if (sel && sel.rangeCount && sel.isCollapsed && root.contains(sel.getRangeAt(0).startContainer)) {
      addr = caretAddress(root);
    }
    var hadFocus = document.activeElement === root;
    repairAddr = addr;
    try {
      repairMisnestedBlocks(root);
    } finally {
      repairAddr = null;
    }
    if (addr) {
      placeCaretAt(root, addr);
    } else if (hadFocus && sel && !sel.rangeCount && root.firstElementChild) {
      placeCaretAt(root, { block: root.firstElementChild, path: [0], offset: 0 });
    }
  }

  // ------------------------------------------------- Notion-style block keys
  //
  // Enter, Shift+Enter, Backspace, Delete and Tab are OWNED here, in plain DOM
  // operations (createElement / insertBefore / Range), not left to
  // execCommand: the browser's own versions of these are where nearly every
  // stray wrapper in this editor came from (a <ul> inside a <ul>, a <p> split
  // into a <p> holding a list, headings that stay headings on Enter, a heading
  // that swallows the line above it on Backspace). The handlers that call
  // these live in makeEditor's "beforeinput" listener, not on keydown, so a
  // phone's keyboard (which reports key:"Unidentified") takes the very same
  // path as a desktop one -- the inputType names the intent.
  //
  // Each operation returns true when it handled the key, false to let the
  // browser's default run (a table cell, a selection spanning blocks, ...).

  function caretRange() {
    var sel = window.getSelection();
    return sel && sel.rangeCount && sel.isCollapsed ? sel.getRangeAt(0) : null;
  }

  // The node an <li>'s OWN content stops before: its nested sublist, if any.
  function ownEndRef(block) {
    return block.tagName === "LI" ? block.querySelector(":scope > ul, :scope > ol") : null;
  }

  // Nothing visible in the block's own content (an item's nested sublist is
  // not its own content). A <br> is a placeholder, a checkbox is chrome.
  function ownContentBlank(block) {
    for (var c = block.firstChild; c; c = c.nextSibling) {
      if (c.nodeType === 3) {
        if (c.textContent.replace(/[​\s]/g, "")) return false;
        continue;
      }
      if (c.nodeType !== 1) continue;
      var t = c.tagName;
      if (t === "UL" || t === "OL") break;
      if (t === "BR" || t === "INPUT" || isChromeEl(c)) continue;
      if (t === "IMG" || c.getAttribute("contenteditable") === "false") return false;
      if (c.textContent.replace(/[​\s]/g, "") || c.querySelector("img")) return false;
    }
    return true;
  }

  // Leave a blank block holding exactly one <br> so it has a line to stand on.
  function fillIfBlank(block) {
    if (!ownContentBlank(block)) return;
    var sub = ownEndRef(block);
    Array.prototype.slice.call(block.childNodes).forEach(function (c) {
      if (c === sub || isChromeEl(c)) return;
      if (c.nodeType === 1 && c.tagName === "INPUT") return;
      block.removeChild(c);
    });
    block.insertBefore(document.createElement("br"), sub);
  }

  // After a split an inline tag can be left behind empty on either side.
  function pruneEmptyInline(block) {
    var sub = ownEndRef(block);
    var els = block.querySelectorAll("strong,em,b,i,s,del,strike,code,a,span,u");
    for (var i = els.length - 1; i >= 0; i--) {
      var e = els[i];
      if (sub && sub.contains(e)) continue;
      if (e.hasAttribute("contenteditable") || isChromeEl(e)) continue;
      if (!e.textContent.replace(/​/g, "") && !e.querySelector("img,br,input")) e.remove();
    }
  }

  function setCaretIn(block, k) {
    var pos = positionAtOffset(block, k);
    setCaret(pos.node, pos.offset);
  }

  function caretOffsetInBlock(block) {
    var range = caretRange();
    if (!range || !block.contains(range.startContainer)) return 0;
    return charsBefore(block, range.startContainer, range.startOffset);
  }

  // Run `fn` (which moves `block` around) and put the caret back at the same
  // character of the same block afterwards.
  function keepCaretIn(block, fn) {
    var k = caretOffsetInBlock(block);
    fn();
    setCaretIn(block, k);
  }

  function atStartOfOwn(block, range) {
    if (block.tagName === "PRE") return caretOffsetIn(block) === 0;
    if (ownContentBlank(block)) return true;
    var probe = document.createRange();
    var box = block.tagName === "LI" ? block.querySelector(':scope > input[type="checkbox"]') : null;
    try {
      if (box) probe.setStartAfter(box); else probe.setStart(block, 0);
      probe.setEnd(range.startContainer, range.startOffset);
    } catch (e) {
      return false;
    }
    if (probe.collapsed) return true;
    var frag = probe.cloneContents();
    if (frag.querySelector('img,br,hr,[contenteditable="false"]')) return false;
    return !frag.textContent.replace(/​/g, "").length;
  }

  function atEndOfOwn(block, range) {
    if (ownContentBlank(block)) return true;
    var tail = document.createRange();
    try {
      tail.setStart(range.startContainer, range.startOffset);
      var sub = ownEndRef(block);
      if (sub) tail.setEndBefore(sub); else tail.setEnd(block, block.childNodes.length);
    } catch (e) {
      return false;
    }
    var frag = tail.cloneContents();
    if (frag.querySelector('img,hr,[contenteditable="false"],input:not([type="checkbox"])')) return false;
    if (frag.textContent.replace(/​/g, "").length) return false;
    return frag.querySelectorAll("br").length <= 1;
  }

  function isNestedItem(li) {
    var list = li.parentNode;
    var host = list && list.parentNode;
    return !!(host && (host.tagName === "LI" || host.tagName === "UL" || host.tagName === "OL"));
  }

  // Everything from the caret to the end of the block's own content becomes a
  // new sibling element `tag` (a nested sublist travels with it).
  function splitOwnContent(block, range, tag) {
    var r = range.cloneRange();
    var sub = ownEndRef(block);
    var box = block.tagName === "LI" ? block.querySelector(':scope > input[type="checkbox"]') : null;
    if (box && r.startContainer === block
        && r.startOffset <= Array.prototype.indexOf.call(block.childNodes, box)) {
      r.setStartAfter(box);
    }
    if (sub) r.setEndBefore(sub); else r.setEnd(block, block.childNodes.length);
    var tail = document.createElement(tag);
    tail.appendChild(r.extractContents());
    if (sub) tail.appendChild(sub);
    return tail;
  }

  function splitBlock(block, range, tag, asTask) {
    var tail = splitOwnContent(block, range, tag);
    block.parentNode.insertBefore(tail, block.nextSibling);
    if (asTask) {
      var box = document.createElement("input");
      box.type = "checkbox";
      tail.classList.add("note-task");
      tail.insertBefore(box, tail.firstChild);
    }
    pruneEmptyInline(block);
    pruneEmptyInline(tail);
    fillIfBlank(block);
    fillIfBlank(tail);
    return tail;
  }

  // One level OUT: `li` becomes a sibling of the item it was nested under, and
  // the siblings that came after it become ITS children (so nothing visually
  // jumps out from under it). False for an item that is already top level.
  function outdentLi(li) {
    var list = li.parentNode;
    if (!list || !isNestedItem(li)) return false;
    var host = list.parentNode;
    var after = host.tagName === "LI" ? host : list;   // shape A, or a list-in-list
    var outer = after.parentNode;
    var follow = [];
    for (var n = li.nextElementSibling; n; n = n.nextElementSibling) follow.push(n);
    keepCaretIn(li, function () {
      if (follow.length) {
        var sub = li.querySelector(":scope > ul, :scope > ol");
        if (!sub) {
          sub = document.createElement(list.tagName.toLowerCase());
          li.appendChild(sub);
        }
        follow.forEach(function (f) { sub.appendChild(f); });
      }
      outer.insertBefore(li, after.nextSibling);
      if (!list.firstElementChild) list.remove();
    });
    return true;
  }

  // One level IN: under the previous sibling item. False for a first item.
  function indentLi(li) {
    var prev = li.previousElementSibling;
    while (prev && prev.tagName !== "LI") prev = prev.previousElementSibling;
    if (!prev) return false;
    var list = li.parentNode;
    var sub = null;
    for (var c = prev.lastElementChild; c; c = c.previousElementSibling) {
      if (c.tagName === "UL" || c.tagName === "OL") { sub = c; break; }
    }
    keepCaretIn(li, function () {
      if (!sub) {
        sub = document.createElement(list.tagName.toLowerCase());
        prev.appendChild(sub);
      }
      sub.appendChild(li);
    });
    return true;
  }

  // A TOP-LEVEL item becomes a plain paragraph at its own position: the items
  // before it stay a list, and the items after it (its own sublist first) form
  // a list of their own after the paragraph.
  function liToParagraph(li) {
    var list = li.parentNode;
    var sub = ownEndRef(li);
    var p = document.createElement("p");
    while (li.firstChild && li.firstChild !== sub) {
      var c = li.firstChild;
      if (c.nodeType === 1 && c.tagName === "INPUT") { li.removeChild(c); continue; }
      p.appendChild(c);
    }
    fillIfBlank(p);
    var rest = [];
    if (sub) while (sub.firstChild) rest.push(sub.removeChild(sub.firstChild));
    for (var n = li.nextSibling; n; n = n.nextSibling) rest.push(n);
    var host = list.parentNode;
    host.insertBefore(p, list.nextSibling);
    var items = rest.filter(function (n2) { return n2.nodeType === 1 || n2.textContent.trim(); });
    if (items.length) {
      var tail = document.createElement(list.tagName.toLowerCase());
      items.forEach(function (n2) { tail.appendChild(n2); });
      host.insertBefore(tail, p.nextSibling);
    }
    li.remove();
    if (!list.firstElementChild) list.remove();
    return p;
  }

  function enterInItem(ed, li, range) {
    var sub = ownEndRef(li);
    if (!sub && ownContentBlank(li)) {
      // An empty item means "I'm done": one level out when nested, otherwise
      // out of the list altogether -- bullets, numbers and to-dos alike.
      if (isNestedItem(li)) {
        outdentLi(li);
        setCaretIn(li, 0);
      } else {
        setCaretIn(liToParagraph(li), 0);
      }
      return true;
    }
    var tail = splitBlock(li, range, "li", li.classList.contains("note-task"));
    setCaretIn(tail, 0);
    return true;
  }

  // Enter: a heading's tail is a paragraph (never another heading), a
  // paragraph's tail is a paragraph, an item's tail is an item (a to-do's is
  // an unchecked to-do).
  function splitAtCaret(ed) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !ed.el.contains(sel.anchorNode)) return false;
    if (!sel.isCollapsed) {
      exec("delete");
      normalizeStructure(ed.el);
    }
    var range = caretRange();
    if (!range) return false;
    var block = currentBlock(ed.el);
    if (!block) return false;
    var tag = block.tagName;
    if (tag === "LI") return enterInItem(ed, block, range);
    if (HEADING_TAG.test(tag)) {
      if (atStartOfOwn(block, range) && !ownContentBlank(block)) {
        // Enter at the very start pushes the heading down, intact.
        block.parentNode.insertBefore(blankParagraph(), block);
        setCaretIn(block, 0);
        return true;
      }
      setCaretIn(splitBlock(block, range, "p", false), 0);
      return true;
    }
    if (tag === "P") {
      setCaretIn(splitBlock(block, range, "p", false), 0);
      return true;
    }
    return false;
  }

  // Shift+Enter: a soft break (<br>) inside the block. Code blocks and table
  // cells keep the browser's own behaviour.
  function softBreak(ed) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !ed.el.contains(sel.anchorNode)) return false;
    if (closestIn(ed.el, "pre") || caretCell()) return false;
    if (!sel.isCollapsed) {
      exec("delete");
      normalizeStructure(ed.el);
    }
    var range = caretRange();
    if (!range) return false;
    var br = document.createElement("br");
    range.insertNode(br);
    var parent = br.parentNode;
    // A <br> that ends a block renders as nothing; a second one gives the new
    // (still empty) line its height. The normalizer drops it again as soon as
    // text lands on that line.
    var next = br.nextSibling;
    while (next && next.nodeType === 3 && !next.textContent) next = next.nextSibling;
    var endsBlock = !next || (next.nodeType === 1 && (next.tagName === "UL" || next.tagName === "OL"));
    if (endsBlock) parent.insertBefore(document.createElement("br"), br.nextSibling);
    setCaret(parent, Array.prototype.indexOf.call(parent.childNodes, br) + 1);
    return true;
  }

  // The block that "the end of the previous thing" means, descending through
  // lists and quotes to the deepest last paragraph/heading/item.
  function mergeTarget(prev) {
    var t = prev;
    for (var guard = 0; t && guard < 50; guard++) {
      if (t.tagName === "UL" || t.tagName === "OL") { t = t.lastElementChild; continue; }
      if (t.tagName === "LI") {
        var sub = ownEndRef(t);
        if (sub) { t = sub; continue; }
        return t;
      }
      if (t.tagName === "BLOCKQUOTE") { t = t.lastElementChild; continue; }
      if (t.matches(UNEDITABLE)) return null;
      return t;
    }
    return null;
  }

  // Move src's own inline content onto the end of target's own content.
  // Returns the DOM position of the join (where the caret belongs).
  function mergeBlockInto(target, src) {
    var sub = ownEndRef(target);
    if (ownContentBlank(target)) {
      Array.prototype.slice.call(target.childNodes).forEach(function (c) {
        if (c === sub || isChromeEl(c)) return;
        if (c.nodeType === 1 && c.tagName === "INPUT") return;
        target.removeChild(c);
      });
    } else {
      var last = sub ? sub.previousSibling : target.lastChild;
      if (last && last.nodeType === 1 && last.tagName === "BR"
          && !(last.previousSibling && last.previousSibling.nodeType === 1
               && last.previousSibling.tagName === "BR")) {
        target.removeChild(last);
      }
    }
    var before = sub ? sub.previousSibling : target.lastChild;
    var pos;
    if (before && before.nodeType === 3) pos = { node: before, offset: before.textContent.length };
    else pos = { node: target, offset: sub ? Array.prototype.indexOf.call(target.childNodes, sub) : target.childNodes.length };

    var srcSub = ownEndRef(src);
    var moving = [];
    for (var c = src.firstChild; c && c !== srcSub; c = c.nextSibling) {
      if (isChromeEl(c)) continue;
      if (c.nodeType === 1 && c.tagName === "INPUT") continue;
      moving.push(c);
    }
    if (!ownContentBlank(src)) {
      moving.forEach(function (c) { target.insertBefore(c, sub); });
    }
    fillIfBlank(target);
    return pos;
  }

  // Backspace with the caret collapsed at the start of a block. One rung of
  // the ladder per press: to-do -> bullet -> paragraph (nested: out a level
  // first), heading -> paragraph, quote's first block -> unquoted, code ->
  // paragraph, paragraph -> joined onto the end of the block above.
  function backspaceKey(ed) {
    var range = caretRange();
    if (!range || !ed.el.contains(range.startContainer)) return false;
    if (caretCell()) return false;
    var block = currentBlock(ed.el);
    if (!block || !atStartOfOwn(block, range)) return false;
    var tag = block.tagName;

    if (tag === "LI") {
      var box = block.querySelector(':scope > input[type="checkbox"]');
      if (box || block.classList.contains("note-task")) {
        if (box) box.remove();
        dropTaskClass(block);
        fillIfBlank(block);
        setCaretIn(block, 0);
        return true;
      }
      if (!ownEndRef(block) && ownContentBlank(block)) {
        // An EMPTY item just goes away (deleting a sub-bullet has to delete
        // it, not shuffle it a level out), and the caret lands at the end of
        // the item above it -- or of the item it was nested under.
        var list = block.parentNode;
        var prevLi = block.previousElementSibling;
        while (prevLi && prevLi.tagName !== "LI") prevLi = prevLi.previousElementSibling;
        var host = list.parentNode;
        if (prevLi || isNestedItem(block)) {
          block.remove();
          if (!list.firstElementChild) list.remove();
          var landing = prevLi || (host && host.tagName === "LI" ? host : null);
          if (landing) placeCaretInOwnContent(landing, true);
          return true;
        }
      }
      if (isNestedItem(block)) { outdentLi(block); return true; }
      setCaretIn(liToParagraph(block), 0);
      return true;
    }

    if (HEADING_TAG.test(tag)) {
      setCaretIn(retag(block, "p"), 0);
      return true;
    }

    if (tag === "PRE") {
      var p = document.createElement("p");
      var lines = blockTextOf(block).split("\n");
      lines.forEach(function (line, i) {
        if (i) p.appendChild(document.createElement("br"));
        if (line) p.appendChild(document.createTextNode(line));
      });
      fillIfBlank(p);
      block.parentNode.replaceChild(p, block);
      setCaretIn(p, 0);
      return true;
    }

    if (tag !== "P") return false;
    var parent = block.parentNode;
    if (parent.tagName === "BLOCKQUOTE" && block === parent.firstElementChild) {
      unwrapQuote(parent);
      return true;
    }
    if (parent !== ed.el && parent.tagName !== "BLOCKQUOTE") return false;
    var prev = block.previousElementSibling;
    if (!prev) return true;   // the very first block: nothing above to join
    // A card (link preview, attachment) is one atomic object: the browser's own
    // Backspace takes the whole thing, which is what this should do too.
    if (prev.matches(UNEDITABLE)) return false;
    if (prev.tagName === "HR") {
      prev.remove();
      setCaretIn(block, 0);
      return true;
    }
    var target = mergeTarget(prev);
    if (!target || !/^(P|LI|H[1-6])$/.test(target.tagName)) return false;
    var pos = mergeBlockInto(target, block);
    block.remove();
    setCaret(pos.node, pos.offset);
    return true;
  }

  // The block the Delete key pulls up into `block`, or null.
  function nextToMerge(block) {
    if (block.tagName === "LI") {
      var sub = ownEndRef(block);
      if (sub) return sub.firstElementChild && sub.firstElementChild.tagName === "LI" ? sub.firstElementChild : null;
      var sib = block.nextElementSibling;
      if (sib && sib.tagName === "LI") return sib;
      var list = block.parentNode;
      if (!isNestedItem(block)) {
        var after = list.nextElementSibling;
        if (after && /^(P|H[1-6])$/.test(after.tagName) && !after.matches(UNEDITABLE)) return after;
      }
      return null;
    }
    var nxt = block.nextElementSibling;
    if (!nxt) return null;
    if (nxt.matches(UNEDITABLE)) return null;
    if (/^(P|H[1-6])$/.test(nxt.tagName)) return nxt;
    if ((nxt.tagName === "UL" || nxt.tagName === "OL") && nxt.firstElementChild
        && nxt.firstElementChild.tagName === "LI") return nxt.firstElementChild;
    return null;
  }

  // Delete with the caret at the END of a paragraph/heading/item: the next
  // block's text joins this one.
  function deleteKey(ed) {
    var range = caretRange();
    if (!range || !ed.el.contains(range.startContainer)) return false;
    if (caretCell()) return false;
    var block = currentBlock(ed.el);
    if (!block || !/^(P|LI|H[1-6])$/.test(block.tagName)) return false;
    if (!atEndOfOwn(block, range)) return false;

    var nxt = block.tagName !== "LI" ? block.nextElementSibling : null;
    if (nxt && nxt.tagName === "HR") {   // nothing to join onto: the divider goes
      nxt.remove();
      return true;
    }
    var src = nextToMerge(block);
    if (!src) return false;

    var srcSub = src.tagName === "LI" ? ownEndRef(src) : null;
    var srcList = src.tagName === "LI" ? src.parentNode : null;
    var pos = mergeBlockInto(block, src);
    if (srcSub) {
      var blockSub = block.tagName === "LI" ? ownEndRef(block) : null;
      if (block.tagName === "LI" && !blockSub) {
        block.appendChild(srcSub);
      } else {
        // promote the absorbed item's children into the list it sat in
        while (srcSub.firstChild) srcList.insertBefore(srcSub.firstChild, src);
      }
    }
    src.remove();
    if (srcList && !srcList.firstElementChild) srcList.remove();
    setCaret(pos.node, pos.offset);
    return true;
  }

  // Tab / Shift+Tab inside an item. Anything else is not indentable.
  function indentBlock(el) {
    var block = currentBlock(el);
    return !!(block && block.tagName === "LI" && indentLi(block));
  }

  function outdentBlock(el) {
    var block = currentBlock(el);
    return !!(block && block.tagName === "LI" && outdentLi(block));
  }

  // The whole note is selected (Ctrl/Cmd+A, or a drag across everything).
  // Judged by what is OUTSIDE the selection: nothing but, at most, the
  // partial shells of the first and last block.
  function coversWholeEditor(ed) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var el = ed.el;
    if (!el.contains(range.startContainer) || !el.contains(range.endContainer)) return false;
    function blank(r) {
      var frag = r.cloneContents();
      if (frag.querySelector('img,hr,input,table,[contenteditable="false"]')) return false;
      if (frag.textContent.replace(/[​\s]/g, "")) return false;
      var blocks = 0;
      for (var c = frag.firstChild; c; c = c.nextSibling) if (c.nodeType === 1) blocks++;
      return blocks <= 1;
    }
    var before = document.createRange();
    before.setStart(el, 0);
    before.setEnd(range.startContainer, range.startOffset);
    var after = document.createRange();
    after.setStart(range.endContainer, range.endOffset);
    after.setEnd(el, el.childNodes.length);
    return blank(before) && blank(after);
  }

  // Replace everything with one clean paragraph (holding `text`, if given).
  // Select-all + delete/typing used to leave stale wrappers behind -- a <ul>
  // the next "## " then landed inside.
  function resetEditor(ed, text, twoBlocks) {
    ed.command(function () {
      var p = document.createElement("p");
      var node = null;
      if (text) { node = document.createTextNode(text); p.appendChild(node); }
      else p.appendChild(document.createElement("br"));
      ed.el.textContent = "";
      ed.el.appendChild(p);
      var caretBlock = p;
      if (twoBlocks) {
        caretBlock = blankParagraph();
        ed.el.appendChild(caretBlock);
      }
      if (node) setCaret(node, text.length);
      else setCaretIn(caretBlock, 0);
    });
  }

  function ensureEditableTail(ed) {
    var last = ed.el.lastElementChild;
    if (!last || !last.matches || !last.matches(UNEDITABLE)) return;
    ed.el.appendChild(blankParagraph());
  }

  // The first editable block after `block`, made if there isn't one. Where a
  // click on a card puts the caret: beside the card, never inside it.
  function editableAfter(ed, block) {
    var next = block.nextElementSibling;
    if (!next || (next.matches && next.matches(UNEDITABLE))) {
      next = blankParagraph();
      block.parentNode.insertBefore(next, block.nextSibling);
    }
    return next;
  }

  function wireLinkClicks(ed) {
    // Where the gesture STARTED, so a drag can be told from a click on the
    // way back up -- the same reasoning wireBackdropClose uses to tell a
    // text-selection drag that ended outside the panel from a click on the
    // backdrop. `click` alone cannot: it fires for both.
    var downAt = null;
    ed.el.addEventListener("pointerdown", function (e) {
      downAt = { x: e.clientX, y: e.clientY };
    });

    // A middle click is "open in a new tab" everywhere else; auxclick is the
    // only event that reports one. Same http(s) gate, same preventDefault.
    ed.el.addEventListener("auxclick", function (e) {
      if (e.button !== 1) return;
      var link = linkUnder(ed, e.target);
      if (!link) return;
      e.preventDefault();
      window.open(link.href, "_blank", "noopener,noreferrer");
    });

    ed.el.addEventListener("click", function (e) {
      var link = linkUnder(ed, e.target);
      if (!link) { closeLinkBar(ed); return; }
      // 3px, not 0: a mouse moves a little under any real finger, and a
      // trackpad tap moves more than that. Anything past it was aimed at the
      // text, not at the link. It no longer decides whether a tab opens --
      // only whether the bar appears -- so a touch device that overshoots it
      // now loses an affordance for one tap rather than losing the caret.
      var dragged = downAt
        && (Math.abs(e.clientX - downAt.x) > 3 || Math.abs(e.clientY - downAt.y) > 3);
      var sel = window.getSelection();
      var selecting = sel && sel.rangeCount && !sel.isCollapsed;
      // preventDefault on every path: never let the editing host navigate.
      // It runs too late to undo the caret placement mousedown already did,
      // which is the point -- the caret is what we are keeping.
      e.preventDefault();
      if (e.ctrlKey || e.metaKey) {
        closeLinkBar(ed);
        window.open(link.href, "_blank", "noopener,noreferrer");
        return;
      }
      if (dragged || selecting) { closeLinkBar(ed); return; }
      // A link inside a card: the caret cannot go in it (the card is
      // contenteditable="false" and stays that way), so put it in the
      // editable block beside the card instead. On a note that IS one card,
      // that block is made here and is the only place typing can land.
      var card = uneditableBlock(ed, e.target);
      if (card) {
        placeCaretAtEndOfBlock(editableAfter(ed, card));
        ed.el.focus();
      }
      openLinkBar(ed, link);
    });

    // The bar belongs to the link the caret is in; arrowing or typing out of
    // that link should take it away, the same as clicking elsewhere does.
    ed.el.addEventListener("keydown", function () {
      if (ed.root.querySelector(".note-linkbar")) closeLinkBar(ed);
    });
  }

  // Every ordinary <a> the live selection touches, split into the ones it
  // covers WHOLE and the ones it only cuts into. "Whole" is judged on the
  // anchor's contents, so a selection that starts at the first letter and
  // ends at the last counts, however the browser chose to express its
  // boundary points. The atomic chips (attachment, #note-ref) are not
  // anchors a keystroke can partially edit and are left out.
  function anchorsInSelection(ed) {
    var out = { whole: [], partial: [] };
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) return out;
    var range = sel.getRangeAt(0);
    var links = ed.el.querySelectorAll("a");
    for (var i = 0; i < links.length; i++) {
      var a = links[i];
      if (a.classList.contains("note-attachment") || a.classList.contains("note-ref")) continue;
      if (!range.intersectsNode(a)) continue;
      var inner = document.createRange();
      inner.selectNodeContents(a);
      var covered = reachesStart(range, inner) && reachesEnd(range, inner);
      (covered ? out.whole : out.partial).push(a);
    }
    return out;
  }

  // Boundary points are ORDERED, not merely compared for position: the end
  // of an anchor's text node and the slot just after that text node inside
  // the anchor are the same place on screen, and compareBoundaryPoints
  // still ranks one before the other -- which is how a selection WebKit's
  // own createLink left over a label read as "partial". So a selection
  // that stops short of the anchor's edge only counts as short if there is
  // actual text in the gap.
  function reachesStart(range, inner) {
    if (range.compareBoundaryPoints(Range.START_TO_START, inner) <= 0) return true;
    var gap = document.createRange();
    gap.setStart(inner.startContainer, inner.startOffset);
    gap.setEnd(range.startContainer, range.startOffset);
    return !gap.toString().length;
  }
  function reachesEnd(range, inner) {
    if (range.compareBoundaryPoints(Range.END_TO_END, inner) >= 0) return true;
    var gap = document.createRange();
    gap.setStart(range.endContainer, range.endOffset);
    gap.setEnd(inner.endContainer, inner.endOffset);
    return !gap.toString().length;
  }

  // See the beforeinput handler's own comment (case 11). Only when EVERY
  // link the selection touches is covered whole: execCommand("unlink")
  // acts on the whole selection, and a partially-selected link left to it
  // would be split and half-unlinked -- the browser's own default for that
  // case is already right, so it is left alone. Returns whether it acted.
  function unlinkFullySelected(ed) {
    var found = anchorsInSelection(ed);
    if (!found.whole.length || found.partial.length) return false;
    exec("unlink");
    return true;
  }

  // The ordinary content link under `target`, or null for everything this
  // handler deliberately keeps its hands off -- see the block comment above
  // wireLinkClicks for why each exclusion is there. Shared by the click and
  // auxclick paths so the two can never disagree about what a link is.
  function linkUnder(ed, target) {
    if (!target || !target.closest) return null;
    if (target.closest("a.note-attachment")) return null;
    var link = target.closest("a");
    if (!link || !ed.el.contains(link)) return null;
    if (link.classList.contains("note-ref")) return null;   // already same-tab
    if (!/^https?:$/.test(link.protocol)) return null;
    return link;
  }

  // ------------------------------------------------------------ inline tags
  //
  // markdown.py extracts #tags from the body on save. Doing it here as well,
  // live, is what makes a tag appear the moment it is typed and disappear the
  // moment it is deleted, instead of both happening invisibly on save.
  //
  // Kept deliberately in step with markdown.py::extract_tags: a tag starts
  // with a LETTER (so an escaped &#128077; entity is not a tag called 128077),
  // and code spans and URLs are blanked first (so a "#section" fragment in a
  // link is not a tag either).
  var TAG_RE = /(^|[^\w&#])#([a-z][a-z0-9_-]{0,31})\b/gi;

  function extractTags(markdown) {
    var text = String(markdown || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/`[^`]*`/g, " ")
      .replace(/\bhttps?:\/\/\S+/g, " ")
      .replace(/\]\([^)]*\)/g, " ");
    var found = [];
    var match;
    TAG_RE.lastIndex = 0;
    while ((match = TAG_RE.exec(text)) !== null) {
      var tag = match[2].toLowerCase();
      if (found.indexOf(tag) === -1) found.push(tag);
    }
    return found;
  }

  // ---------------------------------------------------------- @mentions live
  //
  // Round 9: "mentioning Claude doesn't format it until it closes, and [only
  // shows up] some point later." markdown.py turns "@claude" into the
  // contenteditable=false .ai-mention pill (see its own comment there) on
  // every ROUND TRIP through render() -- but nothing did that live, so the
  // plain text sat there until the note was saved and reopened.
  //
  // There is no existing live-styling machinery to reuse here: #tags get NO
  // live DOM treatment either. extractTags() just above reads the SERIALIZED
  // MARKDOWN to feed the tag-field widget -- it never touches this editor's
  // DOM, and the note-inline-tag anchor render() builds is only ever seen
  // after the same kind of round trip a mention used to need. So this is new
  // machinery, not a case of copying an existing pattern.
  //
  // The constraint that shapes it: a contenteditable=false island
  // materializing around the word just typed sits exactly where the caret
  // is, and WebKit does not promise where a Selection lands once the text
  // node backing it is spliced out from under it mid-keystroke. So this
  // never wraps a match the caret is still touching (inside it, or sitting
  // at its trailing edge) -- only once the caret has demonstrably left: the
  // space that closes the word, an Enter, a click or arrow key elsewhere.
  // That reads as "live" in ordinary typing (the pill appears the instant
  // you type the space after "claude") without ever fighting a caret that is
  // still mid-token.
  //
  // Deliberately the SAME shape render() produces
  // (span.ai-mention[.is-answered], contenteditable=false) and nothing
  // softer for "still typing" -- CLAUDE.md's closed editor vocabulary is
  // three files agreeing on one set of shapes, and a second, weaker island
  // for "not committed yet" would be a fourth thing for the serializer to
  // have an opinion about. There isn't one: the serializer's generic
  // "unknown wrapper" fallback (notes_serialize.js's inlineNode) already
  // hands back a plain span's textContent for free, island or not, which is
  // what makes this safe to insert without touching the serializer at all.
  // Slice 6D: was /(^|[^\w@])(@claude(?: ✓)?)(?!\w)/gi -- @claude only. A post
  // can @mention any actor (the owner, an agent, a scout), so this now matches the
  // exact same shape services/markdown.py's own _MENTION does (a lookbehind
  // instead of a captured leading-character group, since there is no longer
  // a "the one word this can be" to anchor the alternative on): any
  // 2-32 char lowercase/digit/underscore/hyphen handle.
  var MENTION_RE = /(?<![\w@])(@[a-z0-9_-]{2,32}(?: ✓)?)(?!\w)/gi;

  function mentionAncestor(node) {
    var n = node.nodeType === 3 ? node.parentNode : node;
    while (n) {
      if (n.nodeType === 1 && n.classList && n.classList.contains("ai-mention")) return n;
      n = n.parentNode;
    }
    return null;
  }

  function ancestorMatches(node, selector) {
    var n = node.nodeType === 3 ? node.parentNode : node;
    return n && n.closest ? n.closest(selector) : null;
  }

  // The block a given NODE sits in -- currentBlock's own logic, but from an
  // arbitrary remembered node rather than the live selection. Needed because
  // by the time the caret has moved OUT of the block holding an untouched
  // "@claude", currentBlock(ed.el) already answers with the block the caret
  // moved INTO, not the one that needs decorating.
  function blockOfNode(el, node) {
    var block = ancestorMatches(node, BLOCKISH);
    return block && el.contains(block) ? block : null;
  }

  // Wrap every "@claude" inside `scope` that the caret is not currently
  // touching. Safe to call often -- an already-decorated mention's own
  // textContent is skipped via mentionAncestor, so re-running this over text
  // that has nothing new to do costs a regex scan and nothing else.
  function decorateMentions(ed, scope) {
    if (!scope || !scope.isConnected) return;
    var sel = window.getSelection();
    var haveCaret = !!(sel && sel.rangeCount && sel.isCollapsed
      && ed.el.contains(sel.getRangeAt(0).startContainer));
    var caretNode = haveCaret ? sel.getRangeAt(0).startContainer : null;
    var caretOffset = haveCaret ? sel.getRangeAt(0).startOffset : -1;

    var walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT, null);
    var nodes = [];
    var n;
    while ((n = walker.nextNode())) nodes.push(n);

    nodes.forEach(function (node) {
      if (!node.isConnected) return;    // an earlier wrap in this same pass moved it
      if (ancestorMatches(node, "pre, code, a")) return;
      if (mentionAncestor(node)) return;

      var text = node.textContent;
      MENTION_RE.lastIndex = 0;
      var match;
      var matches = [];
      while ((match = MENTION_RE.exec(text))) {
        matches.push({
          start: match.index,
          end: match.index + match[1].length,
          text: match[1],
        });
      }
      // Rightmost first: wrapping a match splits the text node, and a match
      // found further left is still valid by its ORIGINAL offsets only if
      // nothing after it has been touched yet.
      matches.reverse().forEach(function (m) {
        if (node === caretNode && caretOffset >= m.start && caretOffset <= m.end) return;
        var span = document.createElement("span");
        span.className = "ai-mention" + (/✓$/.test(m.text) ? " is-answered" : "");
        span.setAttribute("contenteditable", "false");
        // Same attribute render() stamps on the server-built pill (see
        // markdown.py's _MENTION substitution) -- data ABOUT this mention,
        // not a shared shape a stylesheet selects on, so it's an attribute
        // rather than a second class.
        span.setAttribute("data-handle", m.text.replace(/^@/, "").replace(/ ✓$/, "").toLowerCase());
        var range = document.createRange();
        range.setStart(node, m.start);
        range.setEnd(node, m.end);
        // Same reasoning as linkifyTyped's own caret handling just below --
        // a live Selection is specified to re-point itself across a
        // splitText the way surroundContents performs internally, but this
        // codebase does not lean on that alone anywhere else, so this
        // doesn't either. If the caret sat past this match (the gap being
        // exactly the delimiter that "closed" it, e.g. the space just
        // typed), remember the gap and land it back there explicitly.
        var caretGap = (node === caretNode && caretOffset > m.end) ? caretOffset - m.end : null;
        try { range.surroundContents(span); } catch (e) { return; }   // straddled a node; leave as text
        if (caretGap !== null) {
          var after = span.nextSibling;
          if (!after || after.nodeType !== 3) {
            after = document.createTextNode("");
            span.parentNode.insertBefore(after, span.nextSibling);
          }
          setCaret(after, Math.min(caretGap, after.textContent.length));
        }
      });
    });
  }

  // -------------------------------------------------------------- selection

  function inEditor(el) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return false;
    return el.contains(sel.getRangeAt(0).commonAncestorContainer);
  }

  // Which of the three inline formats are on at the caret. The toolbar shows
  // it, so that a lit button means "this text IS struck through" rather than
  // "this is the button you touched last" -- on a phone there is no hover to
  // leave, so the old highlight stayed on the last button pressed and read as
  // formatting that was no longer there.
  var STATE_COMMANDS = { bold: "bold", italic: "italic", strike: "strikeThrough" };
  // The elements each of those commands builds, for stepOutOfInline below.
  var STATE_TAGS = {
    bold: ["B", "STRONG"], italic: ["I", "EM"], strike: ["S", "STRIKE", "DEL"],
  };

  // The BLOCK half of the toolbar's state, alongside STATE_COMMANDS' inline
  // half. A caret parked in an existing H2 left the H1 button (which, per
  // CMD.h1 below, actually builds an H2 -- see toggleBlock's one-tag-lower
  // offset) looking unpressed, because syncToolbar only ever asked
  // queryCommandState about bold/italic/strike. These are the tags each
  // block-shaped button owns; bullet/number/task are handled separately
  // below since "on" for them depends on the containing LIST, not the
  // block's own tag. `text` (paragraph) is deliberately left off: it is
  // nothing but the absence of every other block format, and lighting it
  // for a bare <p> read as one more thing to check on every keystroke for a
  // lamp that would then ALSO have to go dark the instant any other block
  // button lit -- the unlit toolbar already says "paragraph".
  var BLOCK_MD_TAGS = { h1: "H2", h2: "H3", h3: "H4", quote: "BLOCKQUOTE", codeblock: "PRE" };

  // The nearest enclosing list -- nested lists want the INNERMOST one, and
  // an <li>'s own parent already is that (render() and execCommand both nest
  // a sub-list inside the <li> it hangs under, never as a cousin further up).
  function nearestList(li) {
    return li.closest("ul, ol");
  }

  // Whether `block` (one leaf of BLOCKISH -- see selectedBlocks) is what
  // the toolbar button `key` claims to build. Kept separate from
  // BLOCK_MD_TAGS's plain tag check because bullet/number/task all live on
  // <li> and are told apart by the list around them, not the tag itself.
  function blockMatchesKey(block, key) {
    // A quote is a block CONTAINER now (slice 16E): the leaf `selectedBlocks`
    // finds inside one is the <p> (or list, or heading, ...) it holds, never
    // the <blockquote> itself, so this can no longer be the plain tag
    // equality every other entry in BLOCK_MD_TAGS still is -- it has to walk
    // up, the same way "bullet"/"number" already do to find the list a
    // plain <li> sits in.
    if (key === "quote") return !!(block.closest && block.closest("blockquote"));
    var tag = BLOCK_MD_TAGS[key];
    if (tag) return block.tagName === tag;
    if (key === "task") return block.tagName === "LI" && block.classList.contains("note-task");
    if (key === "bullet" || key === "number") {
      if (block.tagName !== "LI" || block.classList.contains("note-task")) return false;
      // A task item's <li> also sits in a <ul> (toggleTask starts from
      // insertUnorderedList), so task is excluded above rather than left to
      // double-light the bullet button for a format it has its own button
      // for.
      var list = nearestList(block);
      return !!list && list.tagName === (key === "bullet" ? "UL" : "OL");
    }
    return false;
  }

  // Every leaf block the current selection touches -- one entry for a
  // collapsed caret, several for a selection spanning lines. "Leaf" matters
  // because BLOCKISH's own selector can match an ancestor and a descendant
  // of the same line (a table cell holding a <p>, say); only the innermost
  // one is the actual line, so a wrapper that merely CONTAINS another match
  // is dropped rather than counted as a block of its own.
  function selectedBlocks(el) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return [];
    var range = sel.getRangeAt(0);
    var all = el.querySelectorAll(BLOCKISH);
    var touched = [];
    for (var i = 0; i < all.length; i++) {
      if (range.intersectsNode(all[i])) touched.push(all[i]);
    }
    return touched.filter(function (b) {
      return !touched.some(function (o) { return o !== b && b.contains(o); });
    });
  }

  // Turning a format OFF with nothing selected means "stop, from here" -- and
  // with the caret still sitting INSIDE the <s>, that is a promise the browser
  // keeps only until something disturbs its typing style. WebKit does not even
  // report the state as off until the first character arrives. So the caret is
  // moved out of the element for real: the tail after it is lifted out, and
  // the caret lands between the two halves where nothing is in force.
  function stepOutOfInline(ed, tags) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return;
    var start = sel.getRangeAt(0).startContainer;
    var found = null;
    for (var n = (start.nodeType === 3 ? start.parentNode : start);
         n && n !== ed.el; n = n.parentNode) {
      if (tags.indexOf(n.tagName) !== -1) found = n;   // outermost wins
    }
    if (!found || !found.parentNode) return;

    var tail = sel.getRangeAt(0).cloneRange();
    tail.setEndAfter(found);
    var rest = tail.extractContents();      // a clone of `found` holding the tail
    if (rest.firstChild && !rest.firstChild.textContent) rest.removeChild(rest.firstChild);

    // A zero-width space, not an empty text node. An empty one is not a
    // position the engine respects: the caret sits at the boundary of the
    // element it just left, and the next character is absorbed straight back
    // into it. One real character is a real place to stand. It never reaches
    // storage -- the serializer strips it (see escapeText).
    var caret = document.createTextNode("​");
    found.parentNode.insertBefore(caret, found.nextSibling);
    if (rest.firstChild) found.parentNode.insertBefore(rest, caret.nextSibling);
    // The caret was at the very start, so the half before it is empty.
    if (!found.textContent) found.remove();
    setCaret(caret, 1);
  }

  function syncToolbar(ed) {
    if (!ed.root || !ed.root.isConnected) return;
    var live = inEditor(ed.el);
    // Resolved once per sync, not once per button: every block-shaped
    // button (h1/h2/h3/quote/codeblock/bullet/number/task) is asking the
    // same question of the same selection, just with a different tag/list
    // check per key (see blockMatchesKey).
    var blocks = live ? selectedBlocks(ed.el) : [];
    ed.root.querySelectorAll("[data-md]").forEach(function (button) {
      var key = button.dataset.md;
      var command = STATE_COMMANDS[key];
      var on = false;
      if (command) {
        if (live) {
          // Deprecated, still the only thing that answers this, and supported
          // everywhere this app runs. It throws on nothing in practice, but a
          // toolbar highlight is not worth an exception in an input handler.
          try { on = document.queryCommandState(command); } catch (err) { on = false; }
        }
      } else if (BLOCK_MD_TAGS[key] || key === "bullet" || key === "number" || key === "task") {
        // A selection spanning several lines lights the button only when
        // EVERY line matches -- a heading dragged together with a plain
        // paragraph is not honestly "on" for either.
        on = blocks.length > 0 && blocks.every(function (b) { return blockMatchesKey(b, key); });
      }
      button.classList.toggle("is-on", on);
      button.setAttribute("aria-pressed", on ? "true" : "false");
    });
    if (ed.syncFloat) ed.syncFloat();   // the floating selection bar mirrors these
  }

  // Park the caret at the end if the selection isn't already inside. Toolbar
  // buttons run against a selection, and a click that arrived with focus
  // elsewhere has to land somewhere sensible rather than silently no-op.
  function ensureCaret(el) {
    if (inEditor(el)) return;
    el.focus();
    var range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // Where the caret was, for the commands that cannot keep it.
  //
  // Opening the file picker moves focus out of the page entirely, so by the
  // time an upload finishes there IS no selection in the editor -- and
  // ensureCaret's fallback is the END of the note. That is why a photo landed
  // at the bottom however far up you were working, with nothing after it to
  // type into. The last position inside the editor is remembered as it moves
  // and put back before the picture goes in.
  function rememberCaret(ed) {
    if (!inEditor(ed.el)) return;
    var sel = window.getSelection();
    ed.caret = sel.getRangeAt(0).cloneRange();
  }

  function restoreCaret(ed) {
    var saved = ed.caret;
    // A remembered position is only good while the nodes it names are still
    // in the note -- an edit since then can have removed them.
    if (saved && ed.el.contains(saved.startContainer)
        && saved.startContainer.isConnected) {
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(saved);
      ed.el.focus();
      return;
    }
    ensureCaret(ed.el);
  }

  function setCaret(node, offset) {
    var range = document.createRange();
    range.setStart(node, offset);
    range.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // Clears a block's text the way a real backspace would -- select it all,
  // then execCommand('delete') -- rather than block.textContent = "". That
  // looked equivalent but wasn't: a directly-emptied block has no <br>, and
  // Chrome's execCommand('formatBlock') on a genuinely brless-empty block
  // immediately after ANOTHER block can merge or duplicate instead of
  // retagging in place -- typing "## " right after an H1 line turned into
  // the H1 swallowing the new line's text, or spawning two blank headings,
  // instead of a clean, separate H3 line. Going through execCommand for the
  // clear too leaves the block in the same "just backspaced" shape Chrome's
  // own commands already know how to build on.
  function clearBlockText(el, block) {
    var range = document.createRange();
    range.selectNodeContents(block);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    exec("delete");
    var landed = currentBlock(el) || block;
    setCaret(landed, 0);
  }

  function closestIn(el, selector) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    var node = sel.getRangeAt(0).startContainer;
    if (node.nodeType === 3) node = node.parentNode;
    if (!node || !node.closest) return null;
    var found = node.closest(selector);
    return found && el.contains(found) ? found : null;
  }

  function currentBlock(el) {
    return closestIn(el, BLOCKISH);
  }

  function insertNode(el, node) {
    ensureCaret(el);
    var sel = window.getSelection();
    var range = sel.getRangeAt(0);
    range.deleteContents();
    range.insertNode(node);
    range.setStartAfter(node);
    range.collapse(true);
    sel.removeAllRanges();
    sel.addRange(range);
  }

  function toggleBlock(el, tag) {
    var block = currentBlock(el);
    var already = block && block.tagName === tag;
    exec("formatBlock", already ? "<p>" : "<" + tag.toLowerCase() + ">");
  }

  // --------------------------------------------------------------- quotes
  //
  // A quote is a block CONTAINER (slice 16E; see markdown.py and
  // notes_serialize.js): whatever is selected becomes the CONTENTS of one
  // shared <blockquote>, never one <blockquote> per block. The Quote command
  // used to go through toggleBlock -- execCommand("formatBlock", "<blockquote>")
  // -- and a browser's own formatBlock, given a selection spanning more than
  // one paragraph, wraps EACH top-level block in the selection in its own
  // blockquote rather than building one shared wrapper. That is exactly the
  // shape markdown.py could not read back as a list: The owner built a quote with
  // a nested bullet list under it by hand in the editor (post #100 on the
  // live feed), and it is what a person selecting several lines and clicking
  // "Quote" would still produce if this used the browser's own command.

  // The editor's own top-level children that lie between the block the
  // selection starts in and the one it ends in -- the level a blockquote
  // wraps at. A collapsed caret (no selection) touches only its own block.
  function blocksInSelection(el) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return [];
    var startBlock = currentBlock(el);
    if (!startBlock) return [];
    if (sel.isCollapsed) return [ownTopLevel(el, startBlock)];
    var range = sel.getRangeAt(0);
    var endNode = range.endContainer.nodeType === 3 ? range.endContainer.parentNode : range.endContainer;
    var endBlock = (endNode && endNode.closest) ? endNode.closest(BLOCKISH) : null;
    if (!endBlock || !el.contains(endBlock)) endBlock = startBlock;
    var topStart = ownTopLevel(el, startBlock);
    var topEnd = ownTopLevel(el, endBlock);
    var blocks = [];
    var node = topStart;
    // Bounded rather than an unconditional walk to `nextSibling` -- a
    // selection whose end landed outside any top-level child (shouldn't
    // happen, but nothing here trusts the browser's own Range arithmetic
    // further than it has to) must not walk off the end of the editor.
    for (var i = 0; node && i < 5000; i++) {
      blocks.push(node);
      if (node === topEnd) break;
      node = node.nextSibling;
    }
    return blocks;
  }

  // `block`'s own ancestor that is a direct child of `el` -- the level a
  // blockquote hangs at. `block` itself, if it is already that direct child.
  function ownTopLevel(el, block) {
    var node = block;
    while (node.parentNode && node.parentNode !== el) node = node.parentNode;
    return node;
  }

  function wrapInQuote(el) {
    var blocks = blocksInSelection(el);
    if (!blocks.length) return;
    var quote = document.createElement("blockquote");
    blocks[0].parentNode.insertBefore(quote, blocks[0]);
    blocks.forEach(function (b) { quote.appendChild(b); });
    var range = document.createRange();
    range.selectNodeContents(quote);
    range.collapse(false);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // The reverse of wrapInQuote: every child of `quote` steps back up to
  // `quote`'s own position, in order, and `quote` itself goes away. The caret
  // lands at the start of whatever was `quote`'s first child, mirroring where
  // the Backspace ladder (backspaceKey) leaves it for a list.
  function unwrapQuote(quote) {
    var parent = quote.parentNode;
    var range = document.createRange();
    var placed = false;
    while (quote.firstChild) {
      var child = quote.firstChild;
      parent.insertBefore(child, quote);
      if (!placed) {
        range.selectNodeContents(child);
        range.collapse(true);
        placed = true;
      }
    }
    quote.remove();
    if (placed) {
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    }
  }

  function toggleQuote(el) {
    var block = currentBlock(el);
    var quote = (block && block.closest) ? block.closest("blockquote") : null;
    if (quote) unwrapQuote(quote);
    else wrapInQuote(el);
  }

  // Enter on the last, empty block inside a quote means "I'm done quoting" --
  // the same shape enterInItem gives a spent list. Left alone,
  // pressing Enter there just leaves another empty paragraph inside the
  // blockquote every time, because nothing about an empty <p> looks different
  // to the browser's own split.
  function exitEmptyQuote(ed) {
    var block = currentBlock(ed.el);
    var quote = (block && block.closest) ? block.closest("blockquote") : null;
    if (!quote || block === quote) return false;
    if ((block.textContent || "").trim()) return false;
    if (block !== quote.lastElementChild) return false;

    var para = document.createElement("p");
    para.appendChild(document.createElement("br"));
    quote.parentNode.insertBefore(para, quote.nextSibling);
    block.remove();
    if (!quote.firstElementChild) quote.remove();

    var range = document.createRange();
    range.setStart(para, 0);
    range.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    ed.changed();
    return true;
  }

  // --------------------------------------------------------------- commands

  function toggleTask(ed) {
    var li = closestIn(ed.el, "li");
    if (!li) {
      exec("insertUnorderedList");
      // Read the Selection to find "the <li>" the INSTANT after building it,
      // before anything else touches the DOM -- not reliable a second time
      // after that (closestIn's own read used to come back empty here,
      // skipping the checkbox below entirely). insertUnorderedList can leave
      // the new <ul> nested inside the <p> it was meant to replace (the same
      // defect repairMisnestedBlocks exists to fix), but that repair moves
      // `li` rather than replacing it, so the reference stays good -- run it
      // AFTER capturing `li`, not before, and nothing past this point ever
      // needs to ask the Selection where the item went.
      li = closestIn(ed.el, "li");
      if (li) repairMisnestedBlocks(ed.el);
    }
    if (!li) return;
    var box = li.querySelector(":scope > input[type=checkbox]");
    if (box) {
      box.remove();
      li.classList.remove("note-task");
      return;
    }
    var input = document.createElement("input");
    input.type = "checkbox";
    li.classList.add("note-task");
    li.insertBefore(input, li.firstChild);
    // The checkbox goes in at position 0, which is exactly where the caret was
    // sitting, so without this the caret ends up BEFORE the box and the first
    // thing typed lands outside the item. Put it back after the checkbox.
    caretAfterCheckbox(li);
  }

  // The caret at the start of an <li>'s text, past any checkbox.
  function caretAfterCheckbox(li) {
    var range = document.createRange();
    var box = li.querySelector(":scope > input[type=checkbox]");
    var target = box ? box.nextSibling : li.firstChild;
    if (!target) {
      // An empty item has nothing to put the caret INTO, so give it something.
      target = li.ownerDocument.createTextNode("");
      li.appendChild(target);
    }
    if (target.nodeType === 3) range.setStart(target, 0);
    else range.setStartBefore(target);
    range.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // Nudge the caret past the checkbox before anything is typed, but only when
  // it is genuinely in front of it -- moving it any other time would drag the
  // caret to the start of the line mid-sentence.
  function keepCaretPastCheckbox(ed) {
    var li = closestIn(ed.el, "li");
    if (!li || !li.classList.contains("note-task")) return;
    var box = li.querySelector(":scope > input[type=checkbox]");
    if (!box) return;

    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return;
    var range = sel.getRangeAt(0);

    // "Before the checkbox" means the caret is a child position of the <li> at
    // or below the box's index. A caret inside the text after it is always in a
    // descendant node instead, so it never matches.
    if (range.startContainer !== li) return;
    var boxIndex = Array.prototype.indexOf.call(li.childNodes, box);
    if (range.startOffset > boxIndex) return;
    caretAfterCheckbox(li);
  }

  // The Range covering an item's OWN inline content, stopping before any
  // sublist nested inside it (shape A). Shape B's sublist is never a child of
  // the <li> at all, so there is nothing to stop before in that shape --
  // the whole of the <li> already is just its own content.
  function ownContentRange(li) {
    var sub = li.querySelector(":scope > ul, :scope > ol");
    var r = document.createRange();
    r.setStart(li, 0);
    if (sub) r.setEndBefore(sub);
    else r.setEnd(li, li.childNodes.length);
    return r;
  }

  function placeCaretInOwnContent(li, atEnd) {
    var r = ownContentRange(li);
    r.collapse(!atEnd);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
  }

  // Round 9: "delete a primary bullet below a subbullet [and] the cursor
  // moves to the closest upward primary bullet[; then] Enter [and] Tab
  // makes all the subbullets a primary bullet." Root cause, confirmed live
  // in both engines: backspaceKey correctly lands the caret
  // at the END of the PREVIOUS item's OWN content -- exactly the boundary
  // ownContentRange draws between an item's own text and a sublist NESTED
  // inside it (shape A), which is precisely where a caret belongs when
  // that item HAS such a sublist. But Enter pressed at that exact boundary
  // is not something this editor already owns (unlike the checklist/table/
  // code-block/slash-menu cases right below), so it fell through to
  // WebKit's OWN paragraph-split -- and that split treats "everything from
  // this boundary on", the nested sublist included, as the rest of the
  // line being pushed into the brand-new item. The new item comes out
  // holding a1/a2 as ITS OWN nested sublist instead of getting the plain
  // empty item Enter is supposed to produce, and looks unremarkable until
  // Tab (indentBlock -> exec("indent")) is asked to nest THAT item one
  // level deeper: WebKit's indent, given an item that already contains a
  // whole sublist of its own, folds the two together rather than adding a
  // level, and a1/a2 come out flattened to primaries.
  //
  // Confirmed identical in Chromium too (check_subbullet_race.mjs already
  // runs both engines for exactly this kind of default-command bug), so
  // this is owned outright rather than patched per-engine: the caret sitting
  // at an item's own-content boundary means the item HAS a nested sublist,
  // and Enter there always means "a new, empty, unnested sibling item",
  // never "hand the sublist to a new item".
  function atOwnContentEnd(li) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var end = ownContentRange(li);
    end.collapse(false);
    return range.startContainer === end.startContainer && range.startOffset === end.startOffset;
  }

  // A genuinely empty new item, a sibling of `li` in the SAME list, never
  // touching the sublist nested inside `li` -- the shape Enter is supposed
  // to produce here and the one WebKit's own split does not.
  function splitAtOwnContentEnd(ed, li) {
    var fresh = document.createElement("li");
    fresh.appendChild(document.createElement("br"));
    li.parentNode.insertBefore(fresh, li.nextSibling);
    var r = document.createRange();
    r.setStart(fresh, 0);
    r.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    ed.changed();
  }

  // The Link button's little card, in the page instead of window.prompt().
  // A browser prompt blocks the whole tab, looks like nothing else in the app,
  // and on a phone shoves the page around -- and it also cannot be styled,
  // labelled or dismissed by tapping elsewhere. This is a row under the
  // toolbar: paste, Enter or Add, done.
  //
  // The selection is CAPTURED before focus moves into the input, because
  // focusing the input collapses it -- and the selection is the whole point:
  // it is the text the link is for.
  function openLinkCard(ed) {
    var existing = ed.root.querySelector(".link-entry");
    if (existing) {
      // The button toggles it. Route through the SAME close() the card's own
      // buttons use, not a bare existing.remove() -- that used to be safe
      // when the card was the only thing to clean up, but it would now leave
      // the insertion marker and its scroll listeners behind every time
      // someone dismissed the card by clicking Link a second time.
      if (typeof ed._closeLinkCard === "function") ed._closeLinkCard();
      else existing.remove();
      return;
    }

    var sel = window.getSelection();
    var saved = sel && sel.rangeCount ? sel.getRangeAt(0).cloneRange() : null;

    // A stand-in for the caret, which the browser hides the moment focus
    // moves into the URL input below -- without this there is nothing on
    // screen saying where "Add" is about to land. Appended to ed.root, a
    // sibling of the editable element and always position:relative (see
    // collab.js's remote-cursor overlay for the same reason and the same
    // anchor): a node inside bodyEl is one the serializer has to recognise,
    // and a caret marker is not a block type.
    var marker = document.createElement("div");
    marker.className = "link-insert-marker";
    marker.style.cssText =
      "position:absolute; width:2px; background:var(--accent); " +
      "pointer-events:none; z-index:5; border-radius:1px;";
    ed.root.appendChild(marker);
    var blink = marker.animate(
      [{ opacity: 1 }, { opacity: 0.25 }, { opacity: 1 }],
      { duration: 1000, iterations: Infinity }
    );

    function placeMarker() {
      var range;
      if (saved) {
        // Collapse to the START even when saved has a real selection: the
        // browser keeps drawing that selection's own highlight on its own
        // (createLink wraps it), so the extra signal this bar gives is where
        // the link's text BEGINS, not a second copy of the highlight.
        range = saved.cloneRange();
        range.collapse(true);
      } else {
        // No saved range means insertNode's fallback wins at insert time:
        // ensureCaret puts the caret at the very end of ed.el. Build that
        // same range here instead of guessing at "the last block", so the
        // marker never shows a place the insert doesn't actually use.
        range = document.createRange();
        range.selectNodeContents(ed.el);
        range.collapse(false);
      }
      var rects = range.getClientRects();
      var rect = (rects && rects.length) ? rects[0] : range.getBoundingClientRect();
      var panelBox = ed.root.getBoundingClientRect();
      marker.style.left = (rect.left - panelBox.left) + "px";
      marker.style.top = (rect.top - panelBox.top) + "px";
      marker.style.height = (rect.height || 18) + "px";
    }
    placeMarker();

    // The note body can scroll independently of ed.root (the panel the
    // marker is anchored to does not scroll itself -- .note-modal-scroll
    // does, on a phone; on a desktop since slice 12A neither does and the
    // whole panel moves inside the backdrop instead, which keeps the marker
    // aligned for free). Reposition from a fresh rect on scroll rather than
    // track a delta, since a fresh rect is cheap and never drifts, and stay
    // wired to both hosts: which one scrolls is a question of width.
    var scrollHosts = [];
    ["note-modal-body", "note-modal-scroll"].forEach(function (cls) {
      var host = ed.root.querySelector("." + cls);
      if (host) scrollHosts.push(host);
    });
    scrollHosts.forEach(function (host) { host.addEventListener("scroll", placeMarker); });

    var card = document.createElement("div");
    card.className = "link-entry";
    card.innerHTML =
      '<input type="url" class="link-entry-url" placeholder="Paste a link… (https://)"' +
      ' autocomplete="off" spellcheck="false">' +
      '<button type="button" class="btn btn-primary" data-link-add>Add</button>' +
      '<button type="button" class="btn btn-secondary" data-link-cancel>Cancel</button>';

    var toolbar = ed.root.querySelector(".note-toolbar");
    toolbar.insertAdjacentElement("afterend", card);
    var input = card.querySelector("input");
    input.focus();

    // The one place the marker and its scroll listeners go away -- every
    // other exit (Add, Cancel, Escape, re-toggling the button) calls this
    // instead of removing the card on its own, so there is exactly one path
    // that can leak a listener or leave the bar on screen.
    function close() {
      card.remove();
      blink.cancel();
      marker.remove();
      scrollHosts.forEach(function (host) { host.removeEventListener("scroll", placeMarker); });
      ed._closeLinkCard = null;
    }
    // Reachable from the very top of this function, next time it runs, so a
    // second click of the toolbar's Link button (the toggle-closed case)
    // cleans up exactly like Cancel or Escape do instead of skipping straight
    // to existing.remove().
    ed._closeLinkCard = close;

    function insert() {
      var url = input.value.trim();
      if (!url) { close(); return; }
      if (!/^https?:\/\//i.test(url)) url = "https://" + url;
      close();
      ed.el.focus();
      if (saved) {
        var restore = window.getSelection();
        restore.removeAllRanges();
        restore.addRange(saved);
      }
      if (saved && String(saved).length) {
        exec("createLink", url);
      } else {
        // execCommand, not insertNode: insertNode splices the anchor into the
        // DOM directly with Range.insertNode, which the browser's undo stack
        // never sees -- that is why Ctrl+Z did nothing after adding a link
        // with no text selected. insertHTML goes through the same undoable
        // path createLink already used above. The anchor is still built with
        // createElement/href/textContent exactly as before -- outerHTML is
        // only how it is HANDED to execCommand -- so href is escaped by the
        // DOM's own serializer, never string-concatenated from the URL.
        ensureCaret(ed.el);   // insertNode's own first line, kept for parity
        var a = document.createElement("a");
        a.href = url;
        a.textContent = url;
        exec("insertHTML", a.outerHTML);
      }
      ed.changed();
    }

    card.querySelector("[data-link-add]").addEventListener("click", insert);
    card.querySelector("[data-link-cancel]").addEventListener("click", function () {
      close();
      ed.el.focus();
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); insert(); }
      if (e.key === "Escape") { e.preventDefault(); close(); ed.el.focus(); }
    });
  }

  // ------------------------------------------------------- link to a page

  // The slash menu's own "Link to…" -- same in-page-card idea as the Link
  // button above (a row under the toolbar, never window.prompt), but this one
  // searches rather than takes a pasted URL: an id nobody remembers is not
  // something you paste, and the app's own pages don't have URLs worth typing
  // by hand either.
  //
  // Fixed, because these are the pages the app HAS, not a menu that needs to
  // stay in sync with the sidebar's own configurable order (see Section rows
  // in bootstrap.py) -- Home included, which the sidebar deliberately omits
  // (the brand title links to it instead) but which is still a page worth
  // linking to from a note.
  var LINK_PAGES = [
    { label: "Weather", url: "/weather" },
    { label: "Posts", url: "/posts" },
    { label: "Notes", url: "/notes" },
    { label: "Projects", url: "/projects" },
    { label: "Bookmarks", url: "/bookmarks" },
    { label: "Files", url: "/files" },
    { label: "Settings", url: "/settings" },
    { label: "Home", url: "/" },
  ];

  function closeLinkToPanel(ed) {
    var panel = ed.root.querySelector(".note-link-picker");
    if (panel) panel.remove();
  }

  // Built with createElement to EXACTLY the shape markdown.py::_a() emits for
  // an ordinary internal link (target=_blank, rel=noopener noreferrer, no
  // title) -- never through /ui/notes/render, on purpose. That route wraps a
  // single line in a <p>, and unwrapping it client-side to insert mid-line is
  // more moving parts than just building the one element the renderer would
  // have built anyway. notes_serialize.js reads it back as
  // "[label](href)" (see inlineNode's A branch), which is what makes this
  // stable under serialize(render(x)) -- see tests/test_phase59_links.py.
  function insertPickedLink(ed, url, label) {
    // restoreCaret, not a bare insertNode -- the same reason the file picker
    // uses it (see the comment on ed.fileInput's "change" handler): focus has
    // been sitting in this panel's search input, outside the editor, and
    // ensureCaret's own fallback for "no selection in the editor" is the END
    // of the note, which is not necessarily where "/link" was typed. ed.caret
    // was kept current the whole time by the ordinary selectionchange
    // listener, right up until focus left the editor for this panel.
    restoreCaret(ed);
    var a = document.createElement("a");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = label;
    insertNode(ed.el, a);
    ed.changed();
  }

  // A note with no title still needs a label -- "note 47" is what the tile
  // itself falls back to showing, so a link built from one reads the same way.
  function noteLinkLabel(note) {
    return note.title || "note " + note.id;
  }

  // Slice 4: siblings of noteLinkLabel above, same fallback shape, one per
  // kind /ui/search?kind=all&format=json can now return -- see
  // renderLinkToResults below, which groups by `row.kind` rather than
  // assuming every result is a note the way this picker used to.
  function itemLinkLabel(item) {
    return item.title || "item " + item.id;
  }
  function postLinkLabel(post) {
    return post.title || "post " + post.id;
  }
  function projectLinkLabel(project) {
    return project.title || "project " + project.id;
  }

  function renderLinkToResults(panel, ed, rows, query) {
    var results = panel.querySelector(".note-link-picker-results");
    results.innerHTML = "";

    function addGroup(label) {
      var head = document.createElement("div");
      head.className = "note-link-picker-group";
      head.textContent = label;
      results.appendChild(head);
    }

    // textContent only, never innerHTML -- a note titled "<script>" is data,
    // not markup, and building the button this way is what keeps it that way
    // regardless of what somebody typed as a title.
    function addResult(label, onPick) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "note-link-picker-item";
      item.textContent = label;
      item.addEventListener("click", function () {
        closeLinkToPanel(ed);
        ed.el.focus();
        onPick();
      });
      results.appendChild(item);
    }

    // One group per kind, in the order Notes/Items/Posts/Projects -- `rows`
    // is now the SAME {kind, id, title, url} shape /ui/search?kind=all
    // already hands the command palette (palette.js), extended (3B/3C) to
    // cover items and projects too. Bookmarks ride along in that response
    // for the palette's own use but are left out of this group list on
    // purpose: "Link to..." offers this app's own things and its fixed
    // page list, never an external bookmark.
    function addKindGroup(groupLabel, kind, labelFn) {
      var matches = (rows || []).filter(function (row) { return row.kind === kind; });
      if (!matches.length) return;
      addGroup(groupLabel);
      matches.forEach(function (row) {
        var label = labelFn(row);
        addResult(label, function () { insertPickedLink(ed, row.url, label); });
      });
    }

    addKindGroup("Notes", "note", noteLinkLabel);
    addKindGroup("Items", "item", itemLinkLabel);
    addKindGroup("Posts", "post", postLinkLabel);
    addKindGroup("Projects", "project", projectLinkLabel);

    var lower = query.toLowerCase();
    var pages = LINK_PAGES.filter(function (page) {
      return !lower || page.label.toLowerCase().indexOf(lower) !== -1;
    });
    if (pages.length) {
      addGroup("Pages");
      pages.forEach(function (page) {
        addResult(page.label, function () { insertPickedLink(ed, page.url, page.label); });
      });
    }

    var first = results.querySelector(".note-link-picker-item");
    if (first) first.classList.add("is-active");
  }

  // Reached from chooseBlock (the "/linkto" slash command), which forces
  // ed.caret current with an explicit rememberCaret() right before calling
  // here -- selectionchange, the event rememberCaret normally rides, is
  // dispatched asynchronously and coalesced, so it never got its own turn
  // between clearSlashText's own caret fix-up and input.focus() below
  // moving focus (and the live Selection) out of the editor entirely. Skip
  // that explicit call and ed.caret still holds whatever EARLIER position a
  // real selectionchange had last remembered -- insertPickedLink's own
  // restoreCaret() then puts the link there instead of where "/link" was.
  function openLinkToPanel(ed) {
    var existing = ed.root.querySelector(".note-link-picker");
    if (existing) { existing.remove(); return; }   // mirrors the Link button's own toggle

    // Anchor at the caret, not the toolbar: the owner asked for this picker
    // to open "where it's being added" rather than at the top of the note.
    // The rect comes from the live selection the same way placeMarker above
    // reads one for the "Link" button's insertion marker -- getClientRects()
    // first (a collapsed range's own rect is sometimes empty), falling back
    // to getBoundingClientRect(). By the time chooseBlock() reaches here the
    // "/linkto" text has already been cleared and the caret sits exactly
    // where it was typed, so this is read BEFORE input.focus() below moves
    // selection out of the editor.
    var sel = window.getSelection();
    var range = (sel && sel.rangeCount) ? sel.getRangeAt(0).cloneRange() : null;
    var anchorRect = null;
    if (range) {
      var rects = range.getClientRects();
      anchorRect = (rects && rects.length) ? rects[0] : range.getBoundingClientRect();
    }
    // A collapsed range sitting in the empty block clearSlashText() just left
    // behind (no text run left to measure) reports an all-zero rect in
    // WebKit rather than throwing -- placeMarker above never hits this
    // because ITS range still has real text either side of it. Fall back to
    // the caret's own BLOCK element in that case: a coarser rect, but still
    // the right line, and never (0,0) mistaken for a real position.
    if (!anchorRect || (!anchorRect.top && !anchorRect.left
        && !anchorRect.width && !anchorRect.height)) {
      anchorRect = (currentBlock(ed.el) || ed.el).getBoundingClientRect();
    }

    var panel = document.createElement("div");
    panel.className = "note-link-picker";
    panel.innerHTML =
      '<input type="text" class="note-link-picker-input"' +
      ' placeholder="A note or a page…" autocomplete="off" spellcheck="false">' +
      '<div class="note-link-picker-results" role="listbox"></div>';

    // Same anchored-popover helper as the attachment/reminder popovers
    // (placeAttachPopover): it appends `panel` to ed.root and clamps it
    // against the actual window, which a caret near the bottom or right
    // edge of a long note needs just as much as those do.
    placeAttachPopover(ed.root, anchorRect, panel);
    var input = panel.querySelector("input");
    input.focus();
    renderLinkToResults(panel, ed, [], "");

    // Closes rather than repositions on scroll -- same discipline as the
    // slash menu it opens from (closeMenu is wired to window scroll too) and
    // the other anchored popovers in this file: a caret-anchored panel whose
    // caret has scrolled out from under it no longer means anything to keep
    // open.
    function onScroll() {
      if (!panel.isConnected) { window.removeEventListener("scroll", onScroll, true); return; }
      closeLinkToPanel(ed);
      window.removeEventListener("scroll", onScroll, true);
    }
    window.addEventListener("scroll", onScroll, true);

    // Debounced, and the LATEST query wins over a slower reply to an older
    // one -- fetches to a LAN server usually land in order, but "usually" is
    // exactly the crack a flaky phone connection finds, and a stale reply
    // stomping a fresher keystroke's results is worse than the 200ms delay.
    var debounceTimer = null;
    var latestQuery = "";
    function search() {
      var query = input.value.trim();
      if (debounceTimer) clearTimeout(debounceTimer);
      debounceTimer = setTimeout(function () {
        latestQuery = query;
        if (!query) { renderLinkToResults(panel, ed, [], ""); return; }
        // kind=link, not kind=notes -- Slice 4 extended this picker beyond
        // notes to items, posts and projects, from the same JSON route the
        // command palette uses (see /ui/search's own docstring in ui.py).
        // Slice 13A moved it off that route's kind=all onto its own
        // kind=link: same rows, but this picker never had a "file" (or
        // bookmark) group to put a hit in, so kind=all's NAS walk was pure
        // dead weight here -- four seconds of it, on the owner's live host.
        fetch("/ui/search?kind=link&format=json&q=" + encodeURIComponent(query))
          .then(function (r) { return r.ok ? r.json() : []; })
          .then(function (rows) {
            if (query !== latestQuery) return;   // a newer keystroke already asked
            renderLinkToResults(panel, ed, rows, query);
          })
          .catch(function () {
            if (query !== latestQuery) return;
            renderLinkToResults(panel, ed, [], query);
          });
      }, 200);
    }
    input.addEventListener("input", search);

    // Same keyboard shape as the slash menu itself (see the keydown handler
    // below that walks .note-slash's .is-active) -- arrows move the highlight,
    // Enter picks it, Escape closes. A second listener rather than folding
    // this into that one: the slash menu is already gone by the time this
    // panel exists (chooseBlock closes it before calling into CMD), so there
    // is never a moment where both would need to agree on one keystroke.
    //
    // Escape calls stopPropagation, which nothing else in this file does --
    // on purpose, here, because the modal's own Escape-closes-the-note
    // handler lives on `document` and only backs off by RE-QUERYING the
    // modal for a still-open .note-slash/.note-link-picker (see onEscape
    // below). closeLinkToPanel already removed this panel from the DOM by
    // the time that query would run, so without stopPropagation the query
    // finds nothing, concludes no panel was open, and closes the note out
    // from under this Escape press too. (The slash menu's own Escape handler
    // has this exact gap already -- closeMenu(ed) removes .note-slash before
    // onEscape's guard gets to check for it, so Escape on the slash menu
    // closes the note as a side effect today. Left alone: fixing it belongs
    // to that feature, not this one, and stopping propagation HERE does not
    // depend on that ever being fixed.)
    input.addEventListener("keydown", function (e) {
      var items = Array.prototype.slice.call(
        panel.querySelectorAll(".note-link-picker-item")
      );
      if (!items.length) {
        if (e.key === "Escape") {
          e.preventDefault(); e.stopPropagation();
          closeLinkToPanel(ed); ed.el.focus();
        }
        return;
      }
      var active = panel.querySelector(".note-link-picker-item.is-active");
      var index = items.indexOf(active);
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        var next = items[(index + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length];
        if (active) active.classList.remove("is-active");
        next.classList.add("is-active");
        next.scrollIntoView({ block: "nearest" });
        return;
      }
      if (e.key === "Enter") { e.preventDefault(); if (active) active.click(); return; }
      if (e.key === "Escape") {
        e.preventDefault(); e.stopPropagation();
        closeLinkToPanel(ed); ed.el.focus();
      }
    });
  }

  // ---------------------------------------------------------------- tables
  //
  // Built with createElement to exactly the shape markdown._table_html emits,
  // because notes_serialize.js walks that shape back into markdown on every
  // pause in typing. The three sides are one contract: renderer, serializer,
  // editor. A table built here that the serializer does not recognise is a
  // table that vanishes on the next autosave.

  function cellOf(node) {
    var el = node && node.nodeType === 3 ? node.parentNode : node;
    while (el && el !== document.body) {
      if (el.tagName === "TD" || el.tagName === "TH") return el;
      el = el.parentNode;
    }
    return null;
  }

  function caretCell() {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    return cellOf(sel.getRangeAt(0).startContainer);
  }

  function makeRow(width, tag) {
    var tr = document.createElement("tr");
    for (var i = 0; i < width; i++) {
      var cell = document.createElement(tag);
      // A <br> so the cell has height and somewhere to put the caret. An
      // empty <td> collapses and cannot be clicked into.
      cell.appendChild(document.createElement("br"));
      tr.appendChild(cell);
    }
    return tr;
  }

  function insertTable(ed) {
    var table = document.createElement("table");
    table.className = "note-table";
    var thead = document.createElement("thead");
    thead.appendChild(makeRow(3, "th"));
    var tbody = document.createElement("tbody");
    tbody.appendChild(makeRow(3, "td"));
    tbody.appendChild(makeRow(3, "td"));
    table.appendChild(thead);
    table.appendChild(tbody);

    insertNode(ed.el, table);
    // Somewhere to carry on writing. A table as the last thing in a note
    // leaves no way to get the caret out from under it -- the same problem a
    // divider had, and fixed the same way.
    var after = document.createElement("p");
    after.appendChild(document.createElement("br"));
    if (table.parentNode) table.parentNode.insertBefore(after, table.nextSibling);
    // insertNode's Range.insertNode leaves this table nested in a <p> on some
    // engines (the same defect normalizeStructure exists to repair), and
    // repairing it HERE -- before placing the caret, not after -- sidesteps
    // a Selection/Range instability observed live on both engines: reading
    // the live Selection back a second time (which normalizeStructure's own
    // caret save/restore would have to do, this soon after inserting a
    // table) can report a completely different, wrong position from the
    // first read. Fixing the tree first and then placing the caret with a
    // direct, still-valid element reference (thead's own <th>, unaffected by
    // wherever the table ended up being moved to) never has to trust a
    // second Selection read at all.
    repairMisnestedBlocks(ed.el);
    setCaret(thead.querySelector("th"), 0);
  }

  // Cell to cell, in reading order. Tab at the end of the last row adds one,
  // which is how every table anybody has used behaves.
  function moveCell(ed, back) {
    var cell = caretCell();
    if (!cell) return false;
    var table = closestIn(ed.el, "table");
    if (!table) return false;

    var cells = [].slice.call(table.querySelectorAll("th, td"));
    var at = cells.indexOf(cell);
    if (at === -1) return false;

    if (back) {
      if (at === 0) return true;          // stay put rather than escaping
      setCaret(cells[at - 1], 0);
      return true;
    }
    if (at === cells.length - 1) {
      var body = table.querySelector("tbody") || table;
      var width = table.querySelectorAll("thead th").length
        || (table.querySelector("tr") || { children: [] }).children.length;
      var row = makeRow(width, "td");
      body.appendChild(row);
      setCaret(row.firstChild, 0);
      ed.changed();
      return true;
    }
    setCaret(cells[at + 1], 0);
    return true;
  }

  // Enter in a cell: the cell below, or a new row if this is the last one.
  function moveDownARow(ed, cell) {
    var table = cell.closest("table");
    if (!table) return;
    var row = cell.parentNode;
    var column = columnIndex(cell);
    var rows = [].slice.call(table.querySelectorAll("tr"));
    var at = rows.indexOf(row);
    var next = rows[at + 1];
    if (!next) {
      var body = table.querySelector("tbody") || table;
      next = makeRow(row.children.length, "td");
      body.appendChild(next);
      ed.changed();
    }
    setCaret(next.children[column] || next.firstChild, 0);
  }

  function rowsOf(table) {
    return [].slice.call(table.querySelectorAll("tr"));
  }

  function columnIndex(cell) {
    return [].slice.call(cell.parentNode.children).indexOf(cell);
  }

  function tableEdit(ed, what) {
    var cell = caretCell();
    if (!cell) return;
    var table = cell.closest("table");
    if (!table) return;
    var row = cell.parentNode;
    var column = columnIndex(cell);
    var body = table.querySelector("tbody") || table;

    if (what === "row-above" || what === "row-below") {
      // Never above the header: a row inserted there would be read back as the
      // header itself, and the table would silently change shape on save.
      var isHeader = row.parentNode.tagName === "THEAD";
      var fresh = makeRow(row.children.length, "td");
      if (isHeader) body.insertBefore(fresh, body.firstChild);
      else row.parentNode.insertBefore(fresh, what === "row-above" ? row : row.nextSibling);
      setCaret(fresh.firstChild, 0);
    } else if (what === "row-delete") {
      if (row.parentNode.tagName === "THEAD") return;   // a table needs its header
      row.parentNode.removeChild(row);
    } else if (what === "col-left" || what === "col-right") {
      var offset = what === "col-left" ? 0 : 1;
      rowsOf(table).forEach(function (each) {
        var tag = each.parentNode.tagName === "THEAD" ? "th" : "td";
        var fresh = document.createElement(tag);
        fresh.appendChild(document.createElement("br"));
        var target = each.children[column + offset];
        if (target) each.insertBefore(fresh, target);
        else each.appendChild(fresh);
      });
    } else if (what === "col-delete") {
      if (row.children.length <= 1) { table.remove(); ed.changed(); return; }
      rowsOf(table).forEach(function (each) {
        if (each.children[column]) each.removeChild(each.children[column]);
      });
    } else if (what === "delete") {
      table.remove();
    }
    ed.changed();
  }

  var CMD = {
    bold: function () { exec("bold"); },
    italic: function () { exec("italic"); },
    strike: function () { exec("strikeThrough"); },
    h1: function (ed) { toggleBlock(ed.el, "H2"); },
    h2: function (ed) { toggleBlock(ed.el, "H3"); },
    h3: function (ed) { toggleBlock(ed.el, "H4"); },
    bullet: function () { exec("insertUnorderedList"); },
    number: function () { exec("insertOrderedList"); },
    task: toggleTask,
    quote: function (ed) { toggleQuote(ed.el); },
    text: function () { exec("formatBlock", "<p>"); },
    codeblock: function (ed) { codeBlock(ed, ""); },
    divider: insertDivider,
    table: insertTable,
    code: function (ed) {
      var sel = window.getSelection();
      if (!sel || !sel.rangeCount) return;
      var code = document.createElement("code");
      if (String(sel).length) {
        var range = sel.getRangeAt(0);
        code.appendChild(range.extractContents());
        range.insertNode(code);
      } else {
        code.textContent = "code";
        insertNode(ed.el, code);
      }
    },
    link: openLinkCard,
    linkto: openLinkToPanel,
    image: function (ed) {
      // accept is set per-click rather than in the markup, because one hidden
      // input serves both commands and the picker should offer the photo roll
      // for "photo" and everything for "attach".
      if (!ed.fileInput) return;
      ed.fileInput.setAttribute("accept", "image/*");
      ed.fileInput.click();
    },
    attach: function (ed) {
      if (!ed.fileInput) return;
      ed.fileInput.removeAttribute("accept");
      ed.fileInput.click();
    },
    // The same two operations Tab and Shift+Tab perform, as buttons. A phone
    // keyboard has no Tab key at all, so on mobile these are the only way to
    // make a sub-bullet.
    indent: function (ed) { indentBlock(ed.el); },
    outdent: function (ed) { outdentBlock(ed.el); },
  };

  // The exact thing a toolbar click already does for a given [data-md] key:
  // look the key up in CMD, run it, and if a state-tracked inline format
  // (bold/italic/strike) just turned OFF, step the caret out of the tag it
  // built (see stepOutOfInline's own comment). Pulled out of the toolbar's
  // click handler so the right-click formatting menu below can run the exact
  // same dispatch rather than a second copy of it that could drift.
  function runFormatCommand(ed, kind) {
    ensureCaret(ed.el);
    var wasOn = false;
    if (STATE_COMMANDS[kind]) {
      try { wasOn = document.queryCommandState(STATE_COMMANDS[kind]); } catch (err) { wasOn = false; }
    }
    var fn = CMD[kind];
    if (fn) {
      ed.command(function () {
        ensureBlock(ed);
        fn(ed);
        if (wasOn && STATE_TAGS[kind]) stepOutOfInline(ed, STATE_TAGS[kind]);
      });
    }
    syncToolbar(ed);
  }

  // --------------------------------------------------- right-click format menu
  //
  // The owner's ask: right-click in the editor should offer the same
  // formatting the toolbar does. Same .ctx-menu discipline as the attachment
  // chip's own menu above (openAttachMenu) -- one element built on
  // document.body, position clamped to the viewport, and outside-click/Escape
  // wired on the NEXT tick so the right-click that opened the menu is not also
  // the click that closes it.
  //
  // Desktop only, the same gate the wall's tile menu and the split-view panel
  // menu use (onPhone, below): a phone's contextmenu is already the OS's own
  // long-press, and there is no toolbar command a phone keyboard needs a
  // second way to reach.
  var FORMAT_MENU_ITEMS = [
    { key: "bold", label: "Bold" },
    { key: "italic", label: "Italic" },
    { key: "strike", label: "Strikethrough" },
    { key: "code", label: "Inline code" },
    null,
    { key: "h1", label: "Heading 1" },
    { key: "h2", label: "Heading 2" },
    { key: "h3", label: "Heading 3" },
    { key: "text", label: "Paragraph" },
    null,
    { key: "bullet", label: "Bullet list" },
    { key: "number", label: "Numbered list" },
    { key: "task", label: "To-do" },
    { key: "quote", label: "Quote" },
    { key: "codeblock", label: "Code block" },
  ];

  var formatMenu = null;
  function closeFormatMenu() {
    if (formatMenu) { formatMenu.remove(); formatMenu = null; }
  }

  function openFormatMenu(ed, saved, x, y) {
    closeFormatMenu();
    var menu = document.createElement("div");
    menu.className = "ctx-menu";
    menu.setAttribute("role", "menu");

    FORMAT_MENU_ITEMS.forEach(function (entry) {
      if (!entry) {
        var sep = document.createElement("div");
        sep.className = "ctx-sep";
        sep.setAttribute("role", "separator");
        menu.appendChild(sep);
        return;
      }
      var b = document.createElement("button");
      b.type = "button";
      b.className = "ctx-item";
      b.setAttribute("role", "menuitem");
      b.textContent = entry.label;
      b.addEventListener("click", function () {
        closeFormatMenu();
        // The click just moved focus to this button, off the editor, which is
        // exactly what openLinkCard's own Add button has to undo before
        // createLink runs (see its comment) -- the selection the right-click
        // captured, restored before the command that acts on it.
        if (saved) {
          var sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(saved);
        }
        runFormatCommand(ed, entry.key);
      });
      menu.appendChild(b);
    });

    document.body.appendChild(menu);
    formatMenu = menu;
    var size = menu.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - size.width - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - size.height - 8)) + "px";

    // One-shot closers, deferred to the next tick for the same reason
    // openAttachMenu's own do: the contextmenu event that opened this would
    // otherwise bubble into a same-tick "click" listener before this function
    // even returns on some engines.
    setTimeout(function () {
      document.addEventListener("click", function onAway(e) {
        document.removeEventListener("click", onAway);
        if (!e.target.closest(".ctx-menu")) closeFormatMenu();
      });
      document.addEventListener("keydown", function onKey(e) {
        document.removeEventListener("keydown", onKey);
        if (e.key === "Escape") closeFormatMenu();
      });
    }, 0);
  }

  // Bound on the editable body itself so it runs (in the bubble phase) BEFORE
  // any of this file's document-level contextmenu listeners -- the table-cell
  // and link-preview menus, both wired on `document` further down this file.
  // Those two are left to fire on their own targets by simply not calling
  // preventDefault/stopping here; everything else in the body -- including
  // the note-ref/#tag/@mention contenteditable=false islands, which claim no
  // contextmenu handler of their own -- falls through to this menu.
  function wireFormatContextMenu(ed) {
    ed.el.addEventListener("contextmenu", function (e) {
      if (onPhone()) return;                              // long-press owns it there
      if (e.target.closest("a.note-attachment")) return;   // its own Preview/Edit/Download menu
      if (e.target.closest("td, th")) return;              // table menu, wired on document below
      if (e.target.closest("[data-link-url]")) return;     // link-preview menu, wired on document below

      e.preventDefault();
      var sel = window.getSelection();
      var saved = (sel && sel.rangeCount && ed.el.contains(sel.getRangeAt(0).startContainer))
        ? sel.getRangeAt(0).cloneRange()
        : null;
      openFormatMenu(ed, saved, e.clientX, e.clientY);
    });
  }

  // ------------------------------------------------------------ slash menu

  var BLOCKS = [
    { key: "text", label: "Text", hint: "Plain paragraph" },
    { key: "h1", label: "Heading 1", hint: "Big" },
    { key: "h2", label: "Heading 2", hint: "Smaller" },
    { key: "h3", label: "Heading 3", hint: "Smaller still" },
    { key: "bullet", label: "Bulleted list", hint: "• item" },
    { key: "number", label: "Numbered list", hint: "1. item" },
    { key: "task", label: "To-do list", hint: "☐ task" },
    { key: "quote", label: "Quote", hint: "Indented" },
    // One entry, not one per language: the block itself carries a language
    // picker in its corner, which is where you are looking when you want it.
    { key: "codeblock", label: "Code block", hint: "Pick a language on the block" },
    { key: "table", label: "Table", hint: "3 x 3 -- Tab moves, right-click edits" },
    { key: "divider", label: "Divider", hint: "Horizontal rule" },
    { key: "image", label: "Photo", hint: "Upload or paste" },
    { key: "attach", label: "Attachment", hint: "Any file" },
    { key: "linkto", label: "Link to…", hint: "A note or a page" },
  ];

  function closeMenu(ed) {
    var menu = ed.root.querySelector(".note-slash");
    if (menu) menu.remove();
  }

  // Round 9: "/" mid-line has to open the menu where you typed it, not at
  // the top of the note. Same rect the Link-to picker anchors on
  // (openLinkToPanel's own comment explains the two-step fallback): the live
  // selection's own client rect first (getClientRects()[0], since a
  // collapsed range's getBoundingClientRect() is sometimes empty), then the
  // caret's block element when even that comes back all-zero.
  function caretAnchorRect(ed) {
    var sel = window.getSelection();
    var range = (sel && sel.rangeCount) ? sel.getRangeAt(0).cloneRange() : null;
    var rect = null;
    if (range) {
      var rects = range.getClientRects();
      rect = (rects && rects.length) ? rects[0] : range.getBoundingClientRect();
    }
    if (!rect || (!rect.top && !rect.left && !rect.width && !rect.height)) {
      rect = (currentBlock(ed.el) || ed.el).getBoundingClientRect();
    }
    return rect;
  }

  function openMenu(ed) {
    closeMenu(ed);
    closeAutocomplete(ed);   // never alongside the @/# popover -- see its own comment
    // Read BEFORE the menu is built and placed -- building it moves nothing,
    // but reading it late would risk a stale caret in whatever the next
    // keystroke's caller does. slashUpdate calls this synchronously from
    // input, so the caret is exactly where "/" was just typed.
    var anchorRect = caretAnchorRect(ed);
    var menu = document.createElement("div");
    menu.className = "note-slash";
    menu.setAttribute("role", "listbox");
    BLOCKS.forEach(function (block, i) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "note-slash-item" + (i === 0 ? " is-active" : "");
      item.dataset.block = block.key;
      item.innerHTML =
        '<span class="note-slash-label"></span><span class="note-slash-hint"></span>';
      item.querySelector(".note-slash-label").textContent = block.label;
      item.querySelector(".note-slash-hint").textContent = block.hint;
      menu.appendChild(item);
    });
    // Anchored at the caret now, not "under the box" -- placeAttachPopover is
    // the same clamped-to-viewport placement the attachment/reminder
    // popovers and the Link-to picker use, appended to ed.root (which is
    // what those measure their offsets against).
    placeAttachPopover(ed.root, anchorRect, menu);
    // A caret-anchored popover whose caret has scrolled out from under it no
    // longer means anything to keep open -- same discipline as the Link-to
    // picker's own onScroll (openLinkToPanel).
    function onScroll() {
      if (!menu.isConnected) { window.removeEventListener("scroll", onScroll, true); return; }
      closeMenu(ed);
      window.removeEventListener("scroll", onScroll, true);
    }
    window.addEventListener("scroll", onScroll, true);
    return menu;
  }

  function menuItems(menu) {
    return Array.prototype.filter.call(menu.children, function (item) {
      return item.style.display !== "none";
    });
  }

  function filterMenu(menu, query) {
    var lower = query.toLowerCase();
    var shown = 0;
    Array.prototype.forEach.call(menu.children, function (item) {
      var block = BLOCKS.filter(function (b) { return b.key === item.dataset.block; })[0];
      var hit = !lower || block.label.toLowerCase().indexOf(lower) !== -1 ||
                block.key.indexOf(lower) !== -1;
      item.style.display = hit ? "" : "none";
      item.classList.remove("is-active");
      if (hit && shown === 0) item.classList.add("is-active");
      if (hit) shown += 1;
    });
    return shown;
  }

  // Nothing may come before the node on its own line: the "/" has to be the
  // first thing typed on that line for the menu to mean a command.
  function startsLine(node) {
    var prev = node.previousSibling;
    if (!prev) return true;                         // first thing in its parent
    if (prev.nodeName === "BR") return true;        // straight after a break
    return /^(P|DIV|H[1-6]|UL|OL|BLOCKQUOTE|PRE|HR)$/.test(prev.nodeName);
  }

  // What the caret is typing after a "/": the text node, where the "/"
  // starts and where the query ends within it, and the query text itself.
  // Null when there isn't one.
  //
  // Read from the caret's own text rather than the whole block, which is what
  // it used to do, for two reasons. A line you have already written should
  // still offer the menu when you go back to its start and type "/" -- giving
  // an existing line a heading is the ordinary case, and the old test ("the
  // block is nothing but the query") refused it, which is most of "slash
  // commands sometimes don't pick up". And choosing an item has to delete the
  // "/query" ONLY: clearing the whole block took the rest of the line with
  // it, and in the composer -- where a caret at the top level makes the
  // EDITOR the nearest block -- that was the entire note.
  //
  // Round 9: "slash commands don't work in the middle of a line of text."
  // They used to trigger only when the WHOLE text node up to the caret was
  // "/query" -- true only at the very start of a line. The rule now: "/"
  // triggers when the character right before it is a space, OR there is no
  // character before it at all (true start of the line, walked the same way
  // as before). Anything else immediately before -- a digit, a letter -- and
  // it stays literal text, which is what keeps "3/4" and a pasted URL's own
  // slashes from opening a menu no one asked for.
  function slashInfo(ed) {
    var block = currentBlock(ed.el);
    if (!block || block.tagName === "PRE") return null;   // literal in code
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return null;
    var range = sel.getRangeAt(0);
    var node = range.startContainer;
    if (node.nodeType !== 3) return null;                 // not typing text
    var text = node.textContent.slice(0, range.startOffset);
    // The LAST "/" in the text run up to the caret, not a regex anchored on
    // "no spaces after it": a query like "heading 1" or "code block" has to
    // keep matching "Heading 1" / "Code block" past its own space, and the
    // old `/\/(\S*)$/` could never match once one was typed -- slashInfo
    // returned null the instant a space followed the slash, which read as
    // the menu closing on its own for any multi-word label. Nothing here
    // bounds how much text can follow -- filterMenu (slashUpdate's own
    // caller) already closes the menu the moment the query stops matching
    // any BLOCKS label, which is what keeps an unrelated "/" typed mid-line
    // (once its own word runs out) from pinning the menu open forever.
    var slashAt = text.lastIndexOf("/");
    if (slashAt === -1) return null;
    var query = text.slice(slashAt + 1);
    if (slashAt > 0) {
      if (!/\s/.test(text.charAt(slashAt - 1))) return null;
    } else {
      // "/" is the first character of this text node -- only counts as the
      // true start of the LINE (walking through inline ancestors), not
      // merely the start of some text node that happens to follow other
      // inline content (a link, a formatted run) on the same line.
      for (var n = node; n && n !== block; n = n.parentNode) {
        if (!startsLine(n)) return null;
      }
    }
    return { node: node, start: slashAt, end: range.startOffset, query: query };
  }

  function slashUpdate(ed) {
    var info = slashInfo(ed);
    if (!info) { closeMenu(ed); return; }
    var menu = ed.root.querySelector(".note-slash") || openMenu(ed);
    if (filterMenu(menu, info.query) === 0) closeMenu(ed);
  }

  // Drop the "/query" that opened the menu -- exactly that and nothing else,
  // and through execCommand, which leaves the line in the same "just
  // backspaced" shape the block commands know how to build on. info.start is
  // wherever the "/" actually sits, which mid-line is no longer 0.
  function clearSlashText(info) {
    var range = document.createRange();
    range.setStart(info.node, info.start);
    range.setEnd(info.node, info.end);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    exec("delete");
    // execCommand("delete") on a range ending at the very end of a text
    // node whose remaining last character is a trailing space can leave the
    // caret ONE POSITION SHORT of where the deletion actually left it --
    // confirmed live: the range covered [info.start, info.end), and the
    // resulting caret lands at info.node's own new length MINUS ONE,
    // immediately before that trailing space, not after it. Every caller of
    // clearSlashText immediately inserts something AT the caret (a link, an
    // image, a block), and landing one short glued the insertion onto the
    // word in front of it -- "see " + "/link" picking a note came out
    // "seenote 12", the space pushed to AFTER the link instead of staying
    // before it. Rather than read the Selection back a second time to
    // detect this (a hazard of its own around a just-run command -- see
    // normalizeStructure's own comment on why a second read can disagree
    // with the first), place the caret explicitly at the one position this
    // delete is SUPPOSED to leave it: info.node's own text, now trimmed
    // back by the delete to exactly info.start characters.
    if (info.node.isConnected) {
      setCaret(info.node, Math.min(info.start, info.node.textContent.length));
    }
  }

  // Mid-line, a BLOCK command (heading, list, quote, ...) still applies to
  // the whole current block -- exactly what clicking that same command on
  // the toolbar mid-line already does (CMD's block commands read the caret's
  // block, not "the text before the caret"). Reusing runFormatCommand rather
  // than calling CMD[key] directly is what makes chooseBlock and a toolbar
  // click the SAME dispatch -- stepOutOfInline and syncToolbar included --
  // instead of a second copy that could drift from it.
  function chooseBlock(ed, key) {
    closeMenu(ed);
    var info = slashInfo(ed);
    if (info) clearSlashText(info);
    // Forces ed.caret current before a command below can move focus out of
    // the editor -- see openLinkToPanel's own comment.
    rememberCaret(ed);
    runFormatCommand(ed, key);
  }

  // A fenced block, optionally in a language. The language lives in a lang-*
  // class, which is what the serializer writes back after the ``` and what the
  // stylesheet prints in the block's corner -- so choosing "Python" here is the
  // same thing as having typed ```python, and survives every save either way.
  function codeBlock(ed, lang) {
    exec("formatBlock", "<pre>");
    var pre = closestIn(ed.el, "pre");
    if (!pre) return;
    pre.className = lang ? "lang-" + lang : "";
    if (lang) pre.dataset.lang = lang; else delete pre.dataset.lang;
    decorateCodeBlocks(ed);
  }

  // The colourable languages, one entry per grammar in highlight.js plus
  // "plain". The picker below and the slash menu both read from here, so a new
  // language is one line.
  var CODE_LANGS = [
    ["", "plain"], ["python", "Python"], ["yara", "YARA"], ["c", "C"], ["json", "JSON"],
  ];

  // Every code block in the editor gets a language picker pinned to its
  // corner. In the box itself, because that is where you are looking when you
  // want it -- not in a menu three interactions away.
  //
  // The picker is a BUTTON that opens a menu of our own, not a native
  // <select>. It was a <select> first, and it worked when a test dispatched a
  // change event at it and did nothing under a real finger: Chrome does not
  // reliably open a select that sits inside a contenteditable host, even one
  // marked contenteditable=false. A dispatched event cannot tell you whether a
  // control OPENS -- only a click can, which is how this shipped broken once.
  //
  // The button is real UI sitting inside editable content, which is exactly
  // the kind of thing the closed vocabulary exists to keep out -- so it is
  // marked data-editor-chrome and contenteditable=false, the serializer skips
  // anything so marked, and the round-trip test proves a block with a picker
  // in it still saves as ```lang and nothing else. The menu itself lives on
  // document.body, safely outside the editable DOM.
  function langLabel(lang) {
    for (var i = 0; i < CODE_LANGS.length; i++) {
      if (CODE_LANGS[i][0] === lang) return CODE_LANGS[i][1];
    }
    return CODE_LANGS[0][1];
  }

  function setBlockLang(ed, pre, lang) {
    pre.className = lang ? "lang-" + lang : "";
    if (lang) pre.dataset.lang = lang; else delete pre.dataset.lang;
    ed.changed();
    // Now, not on the debounce: the whole point of picking a language is
    // watching the block take it.
    paintCodeBlocks(ed);
  }

  var langMenu = null;

  function closeLangMenu() {
    if (langMenu) { langMenu.remove(); langMenu = null; }
  }

  function openLangMenu(ed, pre, anchor) {
    closeLangMenu();
    var menu = document.createElement("div");
    menu.className = "ctx-menu";
    menu.setAttribute("role", "menu");
    CODE_LANGS.forEach(function (pair) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "ctx-item";
      item.setAttribute("role", "menuitem");
      item.textContent = pair[1];
      item.addEventListener("click", function () {
        closeLangMenu();
        setBlockLang(ed, pre, pair[0]);
      });
      menu.appendChild(item);
    });
    document.body.appendChild(menu);
    langMenu = menu;

    var box = anchor.getBoundingClientRect();
    var size = menu.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(box.right - size.width, window.innerWidth - size.width - 8)) + "px";
    menu.style.top = Math.min(box.bottom + 4, window.innerHeight - size.height - 8) + "px";

    // One-shot closers, added on the next tick so the opening click itself
    // does not immediately close what it opened.
    setTimeout(function () {
      document.addEventListener("click", function onAway(e) {
        document.removeEventListener("click", onAway);
        if (!e.target.closest(".ctx-menu")) closeLangMenu();
      });
      document.addEventListener("keydown", function onKey(e) {
        document.removeEventListener("keydown", onKey);
        if (e.key === "Escape") closeLangMenu();
      });
    }, 0);
  }

  // --------------------------------------------------- @mention / #tag autocomplete
  //
  // Slice 9E: typing "@" or "#" followed by at least one character opens a
  // popover under the caret listing matching actors or tags -- the exact
  // popover pattern the "/" block menu above already establishes (anchored
  // at the caret via caretAnchorRect/placeAttachPopover, ↑↓ moves,
  // Enter/Tab picks, Esc closes, owned in `beforeinput` rather than
  // `keydown` so Enter behaves the same on a phone's software keyboard --
  // see that menu's own comment on why). Kept as its own popover class
  // (`.note-autocomplete`, not `.note-slash`) rather than folded into the
  // same one: the two can be open at different times over the same word
  // (typing "/" then backspacing into an "@mention" earlier on the line)
  // and each closes the OTHER on open, which only works if they are
  // distinguishable elements.
  //
  // One dataset fetched once per page and shared by every editor on it
  // (composer, every reply box, every edit-in-place, and the note panel) --
  // the actor list changes about as often as the Agents panel does, and a
  // tag list is cheap enough that a fresh fetch per popover would be
  // wasted work for something that is, within one page view, effectively
  // static.
  var acActorsPromise = null;
  function acFetchActors() {
    if (!acActorsPromise) {
      acActorsPromise = fetch("/ui/actors.json", { headers: { "HX-Request": "true" } })
        .then(function (r) { return r.ok ? r.json() : []; })
        .catch(function () { return []; });
    }
    return acActorsPromise;
  }

  // Posts and notes each have their OWN tag vocabulary and their own JSON
  // route (see ui.py's ui_posts_tags_json/ui_notes_tags_json) -- which one a
  // given editor wants is read off whether it sits inside a
  // [data-post-rich] box (wirePostRich's own wrapper) or not. Cached per
  // URL rather than per editor: every post-shaped box on a Posts page
  // (composer, replies, edits) shares the same tag list, same reasoning as
  // acFetchActors above.
  var acTagsPromise = null;
  var acTagsUrl = null;
  function acTagsEndpoint(ed) {
    return ed.root.closest("[data-post-rich]") ? "/ui/posts/tags.json" : "/ui/notes/tags.json";
  }
  function acFetchTags(ed) {
    var url = acTagsEndpoint(ed);
    if (!acTagsPromise || acTagsUrl !== url) {
      acTagsUrl = url;
      acTagsPromise = fetch(url, { headers: { "HX-Request": "true" } })
        .then(function (r) { return r.ok ? r.json() : []; })
        .catch(function () { return []; });
    }
    return acTagsPromise;
  }

  var AC_MAX = 6;

  function closeAutocomplete(ed) {
    var menu = ed.root.querySelector(".note-autocomplete");
    if (menu) menu.remove();
  }

  function acMenuItems(menu) {
    return Array.prototype.slice.call(menu.querySelectorAll(".note-autocomplete-item"));
  }

  // What the caret is mid-typing after an "@" or "#" -- the same boundary
  // MENTION_RE itself enforces (nothing word-shaped, and no second "@" or
  // "#", immediately before the trigger), so "a@b" and a tag glued onto the
  // end of another word never open a popover no one asked for. `query` is
  // deliberately lowercased once here: an actor's handle and a post's tag
  // are both already-lowercase vocabularies (see actors.py::clean_handle,
  // notes.py::clean_tag), so filtering case-sensitively would only ever
  // hide a match that's actually there.
  function acTriggerInfo(ed) {
    if (ed.composing) return null;   // mid-IME-composition text isn't in the DOM yet
    var block = currentBlock(ed.el);
    if (!block || block.tagName === "PRE") return null;   // never inside a code block
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return null;
    var range = sel.getRangeAt(0);
    var node = range.startContainer;
    if (node.nodeType !== 3) return null;
    if (ancestorMatches(node, "pre, code, a")) return null;
    if (mentionAncestor(node)) return null;   // already inside a committed @mention pill
    var text = node.textContent.slice(0, range.startOffset);
    var match = text.match(/(?:^|[^\w@#])([@#])([a-zA-Z0-9_-]{1,32})$/);
    if (!match) return null;
    return {
      kind: match[1] === "@" ? "mention" : "tag",
      node: node,
      start: range.startOffset - match[1].length - match[2].length,
      end: range.startOffset,
      query: match[2].toLowerCase(),
    };
  }

  function acRenderMentions(menu, actors) {
    menu.textContent = "";
    actors.forEach(function (a, i) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "note-autocomplete-item" + (i === 0 ? " is-active" : "");
      item.dataset.value = a.handle;
      item.innerHTML =
        '<span class="note-slash-label"></span><span class="note-slash-hint"></span>';
      item.querySelector(".note-slash-label").textContent = "@" + a.handle;
      var hint = a.display_name || "";
      if (a.kind === "agent") hint += hint ? " · agent" : "agent";
      item.querySelector(".note-slash-hint").textContent = hint;
      menu.appendChild(item);
    });
  }

  function acRenderTags(menu, tags) {
    menu.textContent = "";
    tags.forEach(function (t, i) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "note-autocomplete-item" + (i === 0 ? " is-active" : "");
      item.dataset.value = t;
      item.innerHTML = '<span class="note-slash-label"></span>';
      item.querySelector(".note-slash-label").textContent = "#" + t;
      menu.appendChild(item);
    });
  }

  // Reuses caretAnchorRect/placeAttachPopover from the "/" menu above --
  // same caret-relative placement, same viewport clamp. Lives on
  // ed.root (a sibling of the editable element), never inside it, for the
  // exact reason openLangMenu's own comment gives for the code-language
  // picker: a real button sitting inside contenteditable content is exactly
  // what the closed editor vocabulary exists to keep out.
  function acOpenMenu(ed) {
    closeMenu(ed);   // never open alongside the "/" block menu
    var existing = ed.root.querySelector(".note-autocomplete");
    if (existing) return existing;
    var anchorRect = caretAnchorRect(ed);
    var menu = document.createElement("div");
    menu.className = "note-autocomplete";
    menu.setAttribute("role", "listbox");
    placeAttachPopover(ed.root, anchorRect, menu);
    function onScroll() {
      if (!menu.isConnected) { window.removeEventListener("scroll", onScroll, true); return; }
      closeAutocomplete(ed);
      window.removeEventListener("scroll", onScroll, true);
    }
    window.addEventListener("scroll", onScroll, true);
    return menu;
  }

  // Inserts "@handle " or "#tag " as PLAIN TEXT over the "@query"/"#query"
  // that opened the popover -- never markup of its own. A mention typed this
  // way is indistinguishable, the instant the trailing space lands, from one
  // typed by hand: decorateMentions (below) wraps it into the same
  // `span.ai-mention` pill either way, and the serializer round-trips both
  // as plain "@handle" text (see notes_serialize.js's generic inline
  // fallback). A tag needs nothing further -- render()/the tag-sync widget
  // both already treat "#tag" in the body as the same thing whether typed a
  // letter at a time or dropped in whole by a pick.
  function acPick(ed, item) {
    var info = acTriggerInfo(ed);
    if (!info) { closeAutocomplete(ed); return; }
    var value = item.dataset.value;
    var range = document.createRange();
    range.setStart(info.node, info.start);
    range.setEnd(info.node, info.end);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    exec("insertText", (info.kind === "mention" ? "@" : "#") + value + " ");
    closeAutocomplete(ed);
    if (info.kind === "mention") decorateMentions(ed, currentBlock(ed.el) || ed.el);
    ed.changed();
  }

  // Re-run on every keystroke the slash menu's own slashUpdate is also
  // re-run on (see the shared `input` listener in makeEditor below) --
  // fetches its dataset once (acFetchActors/acFetchTags each memoize), then
  // filters client-side and re-renders. The stale-response guard
  // (`stillInfo`) matters because the fetch can resolve after the caret has
  // moved on to something else entirely, or after this editor itself was
  // torn down by a wall swap -- rendering an answer to a question nobody is
  // still asking would open a popover in the wrong place, or on a detached
  // element.
  function acUpdate(ed) {
    var info = acTriggerInfo(ed);
    if (!info) { closeAutocomplete(ed); return; }
    var loader = info.kind === "mention" ? acFetchActors() : acFetchTags(ed);
    loader.then(function (list) {
      if (!ed.el.isConnected) return;
      var stillInfo = acTriggerInfo(ed);
      if (!stillInfo || stillInfo.kind !== info.kind || stillInfo.node !== info.node) return;
      var query = stillInfo.query;
      var filtered;
      if (stillInfo.kind === "mention") {
        filtered = (list || []).filter(function (a) {
          return a.handle.indexOf(query) !== -1
            || (a.display_name || "").toLowerCase().indexOf(query) !== -1;
        });
        // Starts-with first, everything else after -- a stable sort, so two
        // starts-with matches (or two non-matches) keep the server's own
        // most-recently-active ordering (see ui_actors_json's own docstring).
        filtered.sort(function (a, b) {
          return (a.handle.indexOf(query) === 0 ? 0 : 1) - (b.handle.indexOf(query) === 0 ? 0 : 1);
        });
      } else {
        filtered = (list || []).filter(function (t) { return t.indexOf(query) !== -1; });
        filtered.sort(function (a, b) {
          return (a.indexOf(query) === 0 ? 0 : 1) - (b.indexOf(query) === 0 ? 0 : 1);
        });
      }
      filtered = filtered.slice(0, AC_MAX);
      if (!filtered.length) { closeAutocomplete(ed); return; }
      var menu = acOpenMenu(ed);
      if (stillInfo.kind === "mention") acRenderMentions(menu, filtered);
      else acRenderTags(menu, filtered);
    });
  }

  // Ctrl+A with the caret in a code block: select the block's code. Returns
  // false -- letting the browser select the whole note -- when the caret is
  // not in a block, or when the block is already fully selected, so a second
  // press widens the selection instead of being swallowed.
  function selectCodeBlock(ed) {
    var pre = closestIn(ed.el, "pre");
    if (!pre) return false;

    var range = document.createRange();
    range.selectNodeContents(pre);
    // The language picker sits first in the block; "the code" starts after it.
    var chrome = pre.querySelector(":scope > [data-editor-chrome]");
    if (chrome) range.setStartAfter(chrome);

    var sel = window.getSelection();
    if (sel && sel.rangeCount && sel.toString() === range.toString()
        && String(range).length) {
      // Already selected: this press means the whole note. Widened HERE rather
      // than by falling through to the browser, because the native select-all
      // accelerator is Cmd+A on a Mac and Ctrl+A elsewhere -- falling through
      // made the second press a no-op for whichever half was pressed.
      range.selectNodeContents(ed.el);
    }
    sel.removeAllRanges();
    sel.addRange(range);
    return true;
  }

  // ------------------------------------------- colouring code IN the editor
  //
  // The tiles get their syntax colours from highlight.js directly; the editor
  // could not, because repainting a block rebuilds its nodes and a rebuild
  // under a live caret throws the caret away. So the editor does the painting
  // itself, on a debounce, with the caret's position measured as a character
  // offset first and put back by the same measure after. The measure counts a
  // <br> as one newline and skips the language picker, mirroring exactly what
  // the serializer's preText sees -- the painted text IS the stored text.

  function isChromeEl(node) {
    return node.nodeType === 1 && node.getAttribute
      && node.getAttribute("data-editor-chrome") !== null;
  }

  function blockTextOf(pre) {
    var out = "";
    (function walk(parent) {
      for (var n = parent.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3) { out += n.textContent; continue; }
        if (n.nodeType !== 1 || isChromeEl(n)) continue;
        if (n.tagName === "BR") { out += "\n"; continue; }
        walk(n);
      }
    })(pre);
    return out;
  }

  function textLengthOf(node) {
    if (node.nodeType === 3) return node.textContent.length;
    if (node.nodeType !== 1 || isChromeEl(node)) return 0;
    if (node.tagName === "BR") return 1;
    var total = 0;
    for (var c = node.firstChild; c; c = c.nextSibling) total += textLengthOf(c);
    return total;
  }

  function caretOffsetIn(pre) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    var range = sel.getRangeAt(0);
    if (!pre.contains(range.startContainer)) return null;

    var count = 0;
    var result = null;
    (function walk(parent) {
      if (result !== null) return;
      if (parent === range.startContainer && parent.nodeType === 1) {
        var index = 0;
        for (var c = parent.firstChild; c && index < range.startOffset; c = c.nextSibling, index++) {
          count += textLengthOf(c);
        }
        result = count;
        return;
      }
      for (var n = parent.firstChild; n && result === null; n = n.nextSibling) {
        if (n.nodeType === 3) {
          if (n === range.startContainer) { result = count + range.startOffset; return; }
          count += n.textContent.length;
        } else if (n.nodeType === 1) {
          if (isChromeEl(n)) continue;
          if (n.tagName === "BR") { count += 1; continue; }
          walk(n);
        }
      }
    })(pre);
    return result;
  }

  function placeCaretIn(pre, offset) {
    var remaining = offset;
    var landed = false;
    (function walk(parent) {
      for (var n = parent.firstChild; n && !landed; n = n.nextSibling) {
        if (n.nodeType === 3) {
          if (remaining <= n.textContent.length) { setCaret(n, remaining); landed = true; return; }
          remaining -= n.textContent.length;
        } else if (n.nodeType === 1) {
          if (isChromeEl(n)) continue;
          if (n.tagName === "BR") {
            if (remaining <= 0) {
              var range = document.createRange();
              range.setStartBefore(n); range.collapse(true);
              var sel = window.getSelection();
              sel.removeAllRanges(); sel.addRange(range);
              landed = true; return;
            }
            remaining -= 1;
          } else {
            walk(n);
          }
        }
      }
    })(pre);
    if (!landed) {
      var end = document.createRange();
      end.selectNodeContents(pre);
      end.collapse(false);
      var sel2 = window.getSelection();
      sel2.removeAllRanges(); sel2.addRange(end);
    }
  }

  // Enter on an empty last line inside a code block, when the line above it
  // is ALSO empty, means "I'm done with the block" -- the same double-blank
  // -line convention exitEmptyQuote uses elsewhere in this
  // file. Left alone, Enter inside a <pre> is always just another line
  // break (see its own handler), so a code block at the very end of a note
  // had no way out at all: every Enter just grew it by one more blank line.
  function exitEmptyCode(ed) {
    var pre = closestIn(ed.el, "pre");
    if (!pre) return false;
    var offset = caretOffsetIn(pre);
    var text = blockTextOf(pre);
    // Caret must trail everything real -- but "everything real" is not
    // text.length: the LAST trailing <br> in a block is a rendering-only
    // phantom (see the trailing-line comment below), and Chrome parks the
    // caret BEFORE it, at text.length - 1, not after it. Requiring an exact
    // match against text.length meant this never fired past the very first
    // Enter -- every later press measured one short and fell through to
    // plain insertLineBreak regardless of how many blank lines had piled up.
    if (offset === null || offset < text.length - 1) return false;

    // Blank trailing LINES, not a raw count of trailing "\n"s: a single
    // blank line at the very end of a block needs TWO <br>s to actually
    // render as one at all (a lone trailing <br> produces no extra line box
    // -- verified against Chrome's own actual output, not assumed), and
    // every blank line after the first costs exactly one more. So N
    // trailing "\n"s in the flattened text is N-1 real blank lines once N
    // is at least 1 -- "two trailing blank lines" is N >= 3.
    var trailing = (text.match(/\n*$/) || [""])[0].length;
    if (trailing < 3) return false;

    // Drop every trailing blank line -- notes_serialize.js would otherwise
    // round-trip them right back as empty lines inside the fence. Chromium's
    // insertLineBreak builds these as a run of trailing <br> elements;
    // WebKit's own version instead appends literal "\n" characters onto the
    // trailing text node, so both shapes have to be unwound here.
    var picker = pre.querySelector(":scope > [data-editor-chrome]");
    while (pre.lastChild && pre.lastChild !== picker) {
      var last = pre.lastChild;
      if (last.nodeType === 1 && last.tagName === "BR") {
        pre.removeChild(last);
        continue;
      }
      if (last.nodeType === 3) {
        var stripped = last.textContent.replace(/\n+$/, "");
        if (stripped === last.textContent) break;   // no trailing "\n" left to strip
        if (stripped) { last.textContent = stripped; break; }
        pre.removeChild(last);
        continue;
      }
      break;
    }
    insertParagraphAfterBlock(ed, pre);
    return true;
  }

  function paintCodeBlocks(ed) {
    if (!window.lifedashHighlight || ed.composing) return;
    ed.el.querySelectorAll("pre").forEach(function (pre) {
      var lang = (String(pre.className).match(/lang-([\w-]+)/) || [])[1] || "";
      var text = blockTextOf(pre);
      // Skip the rebuild when nothing changed -- this runs on a debounce
      // behind every pause in typing, and most pauses change no code.
      var stamp = lang + " " + text;
      if (pre.dataset.hlStamp === stamp) return;

      var fragment = lang ? window.lifedashHighlight.fragmentFor(text, lang) : null;
      var hasSpans = !!pre.querySelector("span[class^='hl-']");
      // A plain block that is already plain text needs no touch at all --
      // rebuilding it would cost the caret for nothing.
      if (!fragment && !hasSpans) { pre.dataset.hlStamp = stamp; return; }

      var caret = caretOffsetIn(pre);
      var chrome = pre.querySelector(":scope > [data-editor-chrome]");
      while (pre.lastChild && pre.lastChild !== chrome) pre.removeChild(pre.lastChild);
      pre.appendChild(fragment || document.createTextNode(text));
      pre.dataset.hlStamp = stamp;
      if (caret !== null) placeCaretIn(pre, caret);
    });
  }

  function decorateCodeBlocks(ed) {
    ed.el.querySelectorAll("pre").forEach(function (pre) {
      var pick = pre.querySelector(":scope > button[data-editor-chrome]");
      if (!pick) {
        pick = document.createElement("button");
        pick.type = "button";
        pick.className = "code-lang-pick";
        pick.setAttribute("data-editor-chrome", "1");
        pick.setAttribute("contenteditable", "false");
        pick.tabIndex = -1;
        pick.title = "Code language";
        // mousedown would collapse the selection into the button; the global
        // toolbar rule can't cover this, the button doesn't exist at wire time.
        pick.addEventListener("mousedown", function (e) { e.preventDefault(); });
        pick.addEventListener("click", function (e) {
          e.preventDefault();
          openLangMenu(ed, pre, pick);
        });
        pre.insertBefore(pick, pre.firstChild);
      }
      var current = (String(pre.className).match(/lang-([\w-]+)/) || [])[1] || "";
      var label = langLabel(current) + " ▾";
      if (pick.textContent !== label) pick.textContent = label;
    });
  }

  // A divider is a block. execCommand happily parks the <hr> INSIDE whatever
  // paragraph or list item the caret was in, where markdown has no way to write
  // it -- the serializer used to walk straight past it and the divider vanished
  // on the next save. So put it back at the top level after the block it was
  // asked for, which is where it was meant to go.
  function insertDivider(ed) {
    exec("insertHorizontalRule");
    var root = ed.el;
    root.querySelectorAll("hr").forEach(function (rule) {
      if (rule.parentNode === root) return;
      var block = rule.parentNode;
      while (block.parentNode && block.parentNode !== root) block = block.parentNode;
      rule.remove();
      root.insertBefore(rule, block.nextSibling);
      // Somewhere to put the caret: an <hr> can't hold one, and landing on the
      // block above would put the next thing typed before the divider.
      var after = document.createElement("p");
      after.appendChild(document.createElement("br"));
      root.insertBefore(after, rule.nextSibling);
      setCaret(after, 0);
    });
  }

  // Pasted text keeps its lines. insertText hands the whole string to the
  // browser, which turns the newlines into whatever it likes -- <br>s, <div>s,
  // sometimes nothing -- and the serializer reads every one of those as a soft
  // break inside one paragraph. A pasted list or a pasted page of notes arrived
  // as a single run-on line. Splitting it here means each line is a real block
  // before it is ever serialized.
  //
  // Still plain text: no markdown in the pasted string is interpreted, matching
  // what typing it would do, and still going through execCommand so one Ctrl+Z
  // takes the whole paste back.
  function pasteText(ed, value) {
    var lines = value.replace(/\r\n?/g, "\n").split("\n");
    // A code block holds its own newlines, so the split would be wrong there.
    if (closestIn(ed.el, "pre")) { exec("insertText", value); ed.changed(); return; }
    // Neither is a table cell, for a different reason: insertParagraph inside
    // a <td> makes a <p> in a cell, which is markup no markdown describes and
    // the serializer cannot read back. A cell holds one line, so a paste into
    // one becomes one line.
    if (caretCell()) {
      exec("insertText", lines.join(" "));
      ed.changed();
      return;
    }
    lines.forEach(function (line, i) {
      if (i) exec("insertParagraph");
      if (line) exec("insertText", line);
      // Slice 15D, case 16: a pasted URL is finished the moment it lands --
      // nobody types a space after a paste to tell the editor so -- so a
      // line that ENDS in one is linked here, the same road Enter takes.
      // Anywhere else in the line, render() links it on the next open, as
      // it always has; where the link ends is the same on both roads.
      linkifyTyped(ed, true);
    });
    ed.changed();
  }

  // Slice 15D, case 17: a URL pasted OVER a selection of plain text makes
  // that text the link's label -- "[selected text](url)" -- the way every
  // editor with a link concept does it (Notion, Docs, Slack, GitHub), and
  // the fastest way there is to link a word. Through createLink so one
  // Ctrl+Z undoes it. Only when the paste is nothing but one URL, the
  // selection is real, and it touches no link already there -- replacing
  // half of an existing link with a new one is a shape nobody meant.
  function linkSelectionWith(ed, plain) {
    var url = plain.trim();
    if (!/^https?:\/\/\S+$/i.test(url) || !URL_HAS_HOST.test(url)) return false;
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) return false;
    if (closestIn(ed.el, "a") || closestIn(ed.el, "pre") || caretCell()) return false;
    var found = anchorsInSelection(ed);
    if (found.whole.length || found.partial.length) return false;
    // One block only: a label spanning a paragraph break is not a link
    // markdown can write.
    var range = sel.getRangeAt(0);
    if (blockOfNode(ed.el, range.startContainer) !== blockOfNode(ed.el, range.endContainer)) return false;
    exec("createLink", url);
    // createLink leaves the new anchor selected -- so the next thing typed
    // would replace the label it just made. The anchor is the one the
    // selection now covers whole; collapse to just after it.
    var made = anchorsInSelection(ed).whole[0];
    if (made) caretAfterAnchor(made);
    return true;
  }

  // A paste that kept its shape.
  //
  // The markdown goes to the server and comes back as HTML built by render(),
  // which is the only thing in this app allowed to decide what markup exists.
  // That is what lets pasted content into the editable DOM at all: it is not
  // trusted markup that has been cleaned, it is OUR markup, built from a
  // markdown string, exactly as if the same text had arrived over the API.
  //
  // insertHTML rather than building nodes, so one Ctrl+Z takes the whole paste
  // back like every other insertion here.
  //
  // If anything at all goes wrong -- the server is down, the fetch times out,
  // the response is not what we expect -- it falls back to pasting the plain
  // text. A paste must never do nothing.
  function pasteRendered(ed, markdown, fallback) {
    var settled = false;
    function plainInstead() {
      if (settled) return;
      settled = true;
      if (fallback) pasteText(ed, fallback);
      ed.changed();
    }
    // Four seconds. Long enough for a LAN round trip on a slow phone, short
    // enough that a paste never feels like it was ignored.
    var timer = setTimeout(plainInstead, 4000);

    fetch("/ui/notes/render", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ markdown: markdown }),
    })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      .then(function (html) {
        clearTimeout(timer);
        if (settled) return;      // the timeout already pasted the plain text
        settled = true;
        if (!html.trim()) { plainInstead(); return; }
        exec("insertHTML", html);
        // The same tidying every other render-shaped insertion gets: code
        // blocks want their language picker, and #tags in what was pasted have
        // to register with the tag widget.
        decorateCodeBlocks(ed);
        ed.changed();
      })
      .catch(function () {
        clearTimeout(timer);
        plainInstead();
      });
  }

  // -------------------------------------------------------- markdown typing
  //
  // Muscle memory still works: type "## " and you get a heading, not the
  // characters. This is what keeps the "never show raw markdown" promise for
  // people who type markdown by reflex -- the trigger is consumed, and what
  // stays on screen is the formatted block.

  var AUTOFORMAT = [
    { re: /^#\s$/, run: function (ed) { toggleBlock(ed.el, "H2"); } },
    { re: /^##\s$/, run: function (ed) { toggleBlock(ed.el, "H3"); } },
    { re: /^###\s$/, run: function (ed) { toggleBlock(ed.el, "H4"); } },
    { re: /^[-*+]\s$/, run: function () { exec("insertUnorderedList"); } },
    { re: /^1[.)]\s$/, run: function () { exec("insertOrderedList"); } },
    { re: /^>\s$/, run: function (ed) { toggleQuote(ed.el); } },
    { re: /^\[\s?\]\s$/, run: toggleTask, task: true },
    // A trailing space is required, like every rule above it. Without one this
    // fired on the third keystroke of "---", so typing a dash rule mid-sentence
    // -- or any three dashes at all -- detonated into a divider under you.
    { re: /^---\s$/, run: insertDivider },
    // Same trailing-space convention as every rule above: "```" alone, still
    // mid-fence, must not detonate into a code block on its third keystroke.
    { re: /^```\s$/, run: function (ed) { codeBlock(ed, ""); } },
  ];

  // A URL becomes a link the moment you finish typing it, not when the note is
  // saved. It always DID become one -- the renderer autolinks a bare URL -- but
  // only on the way back from the server, so what you saw while writing was
  // plain text and the link appeared later, somewhere you were no longer
  // looking. Formatting that arrives after you have moved on reads as the
  // editor ignoring you.
  //
  // The trigger is the character AFTER the URL: a space, or the end of the
  // line. Linkifying mid-typing would fight every URL that is still being
  // typed, and would make the caret jump out of a word you are still in.
  //
  // Slice 15D: the URL may be preceded by "(" as well as a space -- a
  // parenthesised citation is how people write one -- and it runs to the
  // next whitespace; where it actually ENDS is splitUrlTail's decision, the
  // same rule markdown.py's _split_url_tail applies on render. Both used to
  // keep a trailing "." or "," inside the link, and a "(https://…)" made no
  // link at all, on either side. No minimum length past the scheme any
  // more, for the same reason: markdown.py never had one.
  var TYPED_URL = /(^|[\s(])(https?:\/\/[^\s]+)(\s)$/;
  // The same thing with nothing after it, for the moment Enter is pressed on a
  // line that ends in a URL -- the other common way of finishing one.
  var ENDED_URL = /(^|[\s(])(https?:\/\/[^\s]+)$/;

  // Where a typed URL stops and the sentence's own punctuation resumes.
  // MUST match markdown.py::_split_url_tail exactly -- the renderer builds
  // the same anchor from the same text on the next open, and if the two
  // disagreed about the last character the note would change shape on its
  // first autosave. Trailing sentence punctuation is shed; a closing ")" is
  // shed only when the address has no "(" of its own to pair it with, so
  // "(https://example.com)" ends at the "m" and a Wikipedia title keeps its
  // parentheses. The quote entities markdown.py also lists are what
  // html.escape makes of the raw quotes handled here.
  // Mirrors markdown.py _URL_TAIL_PUNCT, plus the quotes the browser hands
  // us raw. The emphasis delimiters are here for the same reason they are
  // there: `~~https://x/y~~` is a struck address, not an address ending in ~~.
  var URL_TAIL_PUNCT = ".,:;!?~*_\"'";
  function splitUrlTail(url) {
    var tail = "";
    while (url) {
      var last = url.charAt(url.length - 1);
      if (URL_TAIL_PUNCT.indexOf(last) !== -1) {
        tail = last + tail;
        url = url.slice(0, -1);
        continue;
      }
      if (last === ")" && url.split("(").length < url.split(")").length) {
        tail = ")" + tail;
        url = url.slice(0, -1);
        continue;
      }
      break;
    }
    return { url: url, tail: tail };
  }
  // "https://." is a scheme and a full stop, not an address -- same guard as
  // markdown.py's _URL_HAS_HOST.
  var URL_HAS_HOST = /^https?:\/\/[^\s/]/i;

  // Wrap [start, end) of a text node in a fresh anchor -- the exact element
  // markdown.py's bare-URL pass builds. Shared by the bare-URL and the
  // [label](url) roads so the two can never build different shapes.
  function wrapInAnchor(node, start, end, href) {
    var wrap = document.createRange();
    wrap.setStart(node, start);
    wrap.setEnd(node, end);
    var anchor = document.createElement("a");
    anchor.href = href;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    try {
      wrap.surroundContents(anchor);
    } catch (e) {
      return null;   // the range straddled an element; leave it as text
    }
    return anchor;
  }

  // The caret lands just after `anchor`, OUTSIDE it -- otherwise the next
  // word typed would be swallowed by the link. A zero-width space rather
  // than an empty text node, for the reason stepOutOfInline gives: an empty
  // node is not a position the engine respects, and the next character
  // typed goes straight back into the anchor. The serializer strips it
  // (notes_serialize.js escapeText).
  function caretAfterAnchor(anchor) {
    var after = anchor.nextSibling;
    if (after && after.nodeType === 3 && after.textContent.length) {
      // The start of the text that follows, not one character into it: a
      // link finished mid-sentence must not push the next letter typed
      // past the space that was already there. WebKit types OUTSIDE an
      // anchor from this position (the same rule case 8 of the matrix
      // shows for a click at a link's end), so no scaffolding is needed.
      setCaret(after, 0);
      return;
    }
    var tail = document.createTextNode("\u200b");
    anchor.parentNode.insertBefore(tail, anchor.nextSibling);
    setCaret(tail, 1);
  }

  function linkifyTyped(ed, atEnd) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var node = range.startContainer;
    if (node.nodeType !== 3) return false;
    // Not inside something that is already a link, and not inside code, where
    // a URL is text about a URL.
    if (closestIn(ed.el, "a") || closestIn(ed.el, "pre")) return false;

    var before = node.textContent.slice(0, range.startOffset);
    var match = (atEnd ? ENDED_URL : TYPED_URL).exec(before);
    if (!match) return false;
    // "](https://…" is link syntax being typed (or an escaped "\[…](…)" a
    // reader can see the brackets of), and markdown.py's bare-URL pass
    // refuses to start inside it -- so this must too, or the URL would be
    // blue here and plain on the next open. A plain char test rather than
    // a regex lookbehind: JavaScriptCore only grew those recently, and a
    // syntax error in a regex literal would take this whole file with it.
    if (match[1] === "(" && before.charAt(match.index - 1) === "]") return false;

    var split = splitUrlTail(match[2]);
    if (!URL_HAS_HOST.test(split.url)) return false;
    var start = range.startOffset - (match[3] || "").length - match[2].length;
    ed.beforeStructuralChange();
    var anchor = wrapInAnchor(node, start, start + split.url.length, split.url);
    if (!anchor) return false;

    // The caret goes back to exactly where it was -- after the punctuation
    // the address shed and the space that triggered this, which are still
    // there in the text node the wrap split off after the anchor.
    var after = anchor.nextSibling;
    var resume = split.tail.length + (match[3] || "").length;
    if (resume > 0 && after && after.nodeType === 3 && after.textContent.length >= resume) {
      setCaret(after, resume);
    } else {
      caretAfterAnchor(anchor);
    }
    return true;
  }

  // Slice 15D, case 4 of the URL matrix: "[label](https://…)" typed by hand,
  // the way anyone who writes markdown by reflex types a link. It used to
  // stay as literal text -- the serializer escapes the "[" so the renderer
  // never saw a link either -- which broke the "muscle memory still works"
  // promise the AUTOFORMAT table makes for every OTHER markdown trigger.
  // Fires on the closing ")", builds exactly the anchor render() would build
  // from the same source, and lands the caret after it. Only http(s) and the
  // app's own /-relative deep links (what "Link to…" inserts) -- anything
  // else is not a link markdown.py would keep, and text that becomes a link
  // here and plain text on the next render is the drift this file exists to
  // avoid. An escaped "\[" is a literal bracket and is left alone.
  var TYPED_MD_LINK = /(^|[^\\])\[([^\[\]]+)\]\((https?:\/\/[^\s()]+|\/[^\s()]*)\)$/;

  function linkifyTypedMarkdown(ed) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var node = range.startContainer;
    if (node.nodeType !== 3) return false;
    if (closestIn(ed.el, "a") || closestIn(ed.el, "pre")) return false;

    var before = node.textContent.slice(0, range.startOffset);
    var match = TYPED_MD_LINK.exec(before);
    if (!match) return false;
    var label = match[2];
    var href = match[3];
    if (/^https?:/i.test(href) && !URL_HAS_HOST.test(href)) return false;

    var whole = match[0].length - match[1].length;   // "[label](url)" itself
    var start = range.startOffset - whole;
    ed.beforeStructuralChange();
    node.deleteData(start, whole);
    // The label goes back as text in the SAME node and is wrapped there,
    // so the result is one anchor holding one text node -- the shape a
    // bare-URL wrap leaves, and the shape render() builds.
    node.insertData(start, label);
    var anchor = wrapInAnchor(node, start, start + label.length, href);
    if (!anchor) return false;
    caretAfterAnchor(anchor);
    return true;
  }

  function autoformat(ed) {
    var block = currentBlock(ed.el);
    if (!block || block.tagName === "PRE") return false;   // literal in code
    var text = block.textContent;
    for (var i = 0; i < AUTOFORMAT.length; i++) {
      var rule = AUTOFORMAT[i];
      if (!rule.re.test(text)) continue;
      // Inside a list item only the task rule makes sense -- "- " there would
      // toggle the list you're already in back off.
      if (block.tagName === "LI" && !rule.task) return false;
      // One undo step: the snapshot is taken with the typed trigger ("- ")
      // still on the page, so Ctrl+Z puts the raw characters back.
      ed.command(function () {
        clearBlockText(ed.el, block);
        rule.run(ed);
      });
      return true;
    }
    return false;
  }

  // --------------------------------------------- inline autoformat, shortcuts
  //
  // Everything below is plain DOM run through ed.command (so each is one undo
  // step), except inline emphasis, which may keep execCommand.

  // Mirror every checkbox's live `checked` PROPERTY into its attribute: that is
  // the only part innerHTML (history snapshots) and cloneNode (duplicate) see.
  function syncChecks(root) {
    var boxes = root.querySelectorAll('input[type="checkbox"]');
    for (var i = 0; i < boxes.length; i++) {
      var on = boxes[i].hasAttribute("checked");
      if (boxes[i].checked && !on) boxes[i].setAttribute("checked", "");
      else if (!boxes[i].checked && on) boxes[i].removeAttribute("checked");
    }
  }

  // `**bold**`, `~~strike~~`, `code` in backticks and `*italic*` / `_italic_`,
  // fired by the CLOSING marker. Content may not start or end with a space; an
  // opening `_` or `*` may not touch a word character (snake_case_name stays
  // text).
  var INLINE_RULES = [
    { tag: "strong", open: 2, re: /(^|[^*])\*\*([^\s*](?:[^*]*[^\s*])?)\*\*$/ },
    { tag: "s", open: 2, re: /(^|[^~])~~([^\s~](?:[^~]*[^\s~])?)~~$/ },
    { tag: "code", open: 1, re: /(^|[^`])`([^`\s](?:[^`]*[^`\s])?)`$/ },
    { tag: "em", open: 1, re: /(^|[^*\w])\*([^\s*](?:[^*]*[^\s*])?)\*$/ },
    { tag: "em", open: 1, re: /(^|[^A-Za-z0-9_])_([^\s_](?:[^_]*[^\s_])?)_$/ },
  ];

  function inlineAutoformat(ed) {
    if (ed.composing) return false;
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var node = range.startContainer;
    if (node.nodeType !== 3 || !ed.el.contains(node)) return false;
    var before = node.data.slice(0, range.startOffset);
    if ("*_`~".indexOf(before.charAt(before.length - 1)) === -1) return false;
    if (closestIn(ed.el, 'pre,code,a,[contenteditable="false"]')) return false;
    for (var i = 0; i < INLINE_RULES.length; i++) {
      var rule = INLINE_RULES[i];
      var m = rule.re.exec(before);
      if (!m) continue;
      if (closestIn(ed.el, rule.tag)) continue;   // already inside one
      var content = m[2];
      var start = before.length - content.length - rule.open * 2;
      ed.command(function () {
        node.deleteData(before.length - rule.open, rule.open);
        node.deleteData(start, rule.open);
        var r = document.createRange();
        r.setStart(node, start);
        r.setEnd(node, start + content.length);
        var wrap = document.createElement(rule.tag);
        r.surroundContents(wrap);
        // surroundContents leaves an empty text node on either side
        if (wrap.nextSibling && wrap.nextSibling.nodeType === 3 && !wrap.nextSibling.data) wrap.nextSibling.remove();
        if (wrap.previousSibling && wrap.previousSibling.nodeType === 3 && !wrap.previousSibling.data) wrap.previousSibling.remove();
        // A zero-width space of our own, even when text already follows: the
        // caret at the start of that text is read by Chromium as the END of the
        // run, so the next letter would be typed inside it.
        var tail = document.createTextNode("​");
        wrap.parentNode.insertBefore(tail, wrap.nextSibling);
        setCaret(tail, 1);
      });
      return true;
    }
    return false;
  }

  // An editor with no block at all (a fresh composer) gets its one empty
  // paragraph BEFORE a formatting command runs. Left for ed.changed's
  // empty-editor repair, that paragraph would arrive afterwards and re-place the
  // caret -- which throws away the pending "bold" a lone Ctrl+B just set up.
  function ensureBlock(ed) {
    if (ed.el.firstElementChild) return;
    ed.el.textContent = "";
    var p = blankParagraph();
    ed.el.appendChild(p);
    setCaretIn(p, 0);
  }

  // The caret as an index path from `container` down to its leaf block, plus a
  // character offset -- survives the container being moved or cloned.
  function caretRel(ed, container) {
    var a = caretAddress(ed.el);
    if (!a || a.block === ed.el || !container.contains(a.block)) return null;
    var path = [];
    for (var n = a.block; n !== container; n = n.parentNode) {
      path.unshift(Array.prototype.indexOf.call(n.parentNode.children, n));
    }
    return { path: path, offset: a.offset };
  }

  function placeRel(container, rel) {
    if (!rel) return;
    var block = container;
    for (var i = 0; i < rel.path.length; i++) {
      var kid = block.children[rel.path[i]];
      if (!kid) break;
      block = kid;
    }
    var pos = positionAtOffset(block, rel.offset);
    setCaret(pos.node, pos.offset);
  }

  // The block a block-level shortcut acts on: the leaf block holding the caret.
  function shortcutLeaf(ed) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !ed.el.contains(sel.getRangeAt(0).startContainer)) return null;
    var leaf = leafBlockOf(ed.el, sel.getRangeAt(0).startContainer);
    return leaf === ed.el ? null : leaf;
  }

  function preToParagraph(pre) {
    var p = document.createElement("p");
    var lines = blockTextOf(pre).replace(/\n$/, "").split("\n");
    lines.forEach(function (line, i) {
      if (i) p.appendChild(document.createElement("br"));
      if (line) p.appendChild(document.createTextNode(line));
    });
    fillIfBlank(p);
    pre.parentNode.replaceChild(p, pre);
    return p;
  }

  // Whatever the block is, make it a plain <p>/<h*> (its own inline content
  // kept) and hand that back. Items leave their list, code becomes text.
  function toPlainBlock(block) {
    if (block.tagName === "LI") {
      while (isNestedItem(block) && outdentLi(block)) { /* up to the top level */ }
      return liToParagraph(block);
    }
    if (block.tagName === "PRE") return preToParagraph(block);
    return block;
  }

  function putCaretIn(block, off) {
    var pos = positionAtOffset(block, off);
    setCaret(pos.node, pos.offset);
    if (block.tagName === "LI") {
      // never in front of the checkbox
      var box = block.querySelector(":scope > input[type=checkbox]");
      var sel = window.getSelection();
      if (box && sel.rangeCount && sel.getRangeAt(0).startContainer === block
          && sel.getRangeAt(0).startOffset <= Array.prototype.indexOf.call(block.childNodes, box)) {
        caretAfterCheckbox(block);
      }
    }
  }

  function addCheckbox(li) {
    var input = document.createElement("input");
    input.type = "checkbox";
    li.classList.add("note-task");
    li.insertBefore(input, li.firstChild);
  }

  function removeCheckbox(li) {
    var box = li.querySelector(":scope > input[type=checkbox]");
    if (box) box.remove();
    li.classList.remove("note-task");
    if (!li.getAttribute("class")) li.removeAttribute("class");
  }

  // Turn the caret's block into `kind`: p, h2, h3, h4, todo, bullet, number,
  // code. The same kind again toggles back (heading -> paragraph, list item ->
  // paragraph, code -> paragraph).
  function turnInto(ed, kind) {
    var block = shortcutLeaf(ed);
    if (!block || /^(TD|TH)$/.test(block.tagName)) return false;
    var off = caretOffsetInBlock(block);
    var tag = block.tagName;

    if (kind === "p" || /^h[234]$/.test(kind)) {
      var want = kind === "p" ? "P" : kind.toUpperCase();
      if (kind !== "p" && tag === want) want = "P";   // same heading again: toggle off
      var p = toPlainBlock(block);
      if (p.tagName !== want) p = retag(p, want.toLowerCase());
      putCaretIn(p, off);
      return true;
    }

    if (kind === "code") {
      if (tag === "PRE") { putCaretIn(preToParagraph(block), off); return true; }
      var plain = toPlainBlock(block);
      var text = blockTextOf(plain);
      var pre = document.createElement("pre");
      if (text) pre.textContent = text; else pre.appendChild(document.createElement("br"));
      plain.parentNode.replaceChild(pre, plain);
      putCaretIn(pre, off);
      return true;
    }

    // lists
    var listTag = kind === "number" ? "OL" : "UL";
    if (tag === "LI") {
      var list = block.parentNode;
      if (kind === "todo") {
        if (block.classList.contains("note-task")) removeCheckbox(block); else addCheckbox(block);
      } else if (list.tagName === listTag) {
        if (kind === "bullet" && block.classList.contains("note-task")) {
          removeCheckbox(block);   // to-do -> plain bullet
        } else {
          putCaretIn(toPlainBlock(block), off);   // same list kind again: leave the list
          return true;
        }
      } else {
        retag(list, listTag.toLowerCase());
      }
      putCaretIn(block, off);
      return true;
    }
    var source = toPlainBlock(block);
    var fresh = document.createElement(listTag.toLowerCase());
    var item = document.createElement("li");
    while (source.firstChild) item.appendChild(source.firstChild);
    fillIfBlank(item);
    fresh.appendChild(item);
    source.parentNode.replaceChild(fresh, source);
    if (kind === "todo") addCheckbox(item);
    // Adjacent lists of one kind are one list in markdown; keep them one here.
    var prev = fresh.previousElementSibling;
    if (prev && prev.tagName === fresh.tagName) {
      while (fresh.firstChild) prev.appendChild(fresh.firstChild);
      fresh.remove();
      fresh = prev;
    }
    var next = fresh.nextElementSibling;
    if (next && next.tagName === fresh.tagName) {
      while (next.firstChild) fresh.appendChild(next.firstChild);
      next.remove();
    }
    putCaretIn(item, off);
    return true;
  }

  // Ctrl+E: wrap the selection in <code>, or take it back out. Collapsed and
  // outside code: drop a selected "code" placeholder to type over (the same
  // thing the toolbar button does).
  function toggleInlineCode(ed) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !ed.el.contains(sel.getRangeAt(0).startContainer)) return false;
    var range = sel.getRangeAt(0);
    if (closestIn(ed.el, "pre")) return false;
    var host = closestIn(ed.el, "code");
    if (host) {
      if (sel.isCollapsed) { stepOutOfInline(ed, ["CODE"]); return true; }
      var kids = Array.prototype.slice.call(host.childNodes);
      var first = kids[0];
      var last = kids[kids.length - 1];
      while (host.firstChild) host.parentNode.insertBefore(host.firstChild, host);
      host.remove();
      if (first && last) {
        var r = document.createRange();
        r.setStartBefore(first);
        r.setEndAfter(last);
        sel.removeAllRanges();
        sel.addRange(r);
      }
      return true;
    }
    var leaf = leafBlockOf(ed.el, range.startContainer);
    if (leaf === ed.el || !leaf.contains(range.endContainer)) return false;
    var code = document.createElement("code");
    if (range.collapsed) code.textContent = "code";
    else code.appendChild(range.extractContents());
    range.insertNode(code);
    var inner = document.createRange();
    inner.selectNodeContents(code);
    sel.removeAllRanges();
    sel.addRange(inner);
    return true;
  }

  // The unit Ctrl+D / Alt+Shift+Arrow act on: the item for a list item,
  // otherwise the top-level block it sits in.
  function shortcutUnit(ed) {
    var leaf = shortcutLeaf(ed);
    if (!leaf) return null;
    return leaf.tagName === "LI" ? leaf : ownTopLevel(ed.el, leaf);
  }

  // `forced`: the unit to act on when it is not the caret's (the block handle
  // menu works on the block it was opened for, whatever the caret is doing).
  function duplicateBlock(ed, forced) {
    var unit = forced || shortcutUnit(ed);
    if (!unit) return false;
    // A link card / attachment is an object, not text: never copy it.
    if (unit.matches(UNEDITABLE) || unit.querySelector(UNEDITABLE)) return false;
    syncChecks(unit);
    var rel = caretRel(ed, unit);
    var clone = unit.cloneNode(true);
    var chrome = clone.querySelectorAll("[data-editor-chrome]");
    for (var i = 0; i < chrome.length; i++) chrome[i].remove();
    unit.parentNode.insertBefore(clone, unit.nextSibling);
    if (rel) placeRel(clone, rel); else caretIntoBlock(ed, clone);
    return true;
  }

  function moveBlock(ed, dir, forced) {
    var unit = forced || shortcutUnit(ed);
    if (!unit) return false;
    var sib = dir < 0 ? unit.previousElementSibling : unit.nextElementSibling;
    if (!sib) return false;
    var rel = caretRel(ed, unit);
    unit.parentNode.insertBefore(unit, dir < 0 ? sib : sib.nextSibling);
    ensureEditableTail(ed);
    if (rel) placeRel(unit, rel); else caretIntoBlock(ed, unit);
    return true;
  }

  var TURN_INTO_CODES = {
    Digit0: "p", Digit1: "h2", Digit2: "h3", Digit3: "h4",
    Digit4: "todo", Digit5: "bullet", Digit6: "number", Digit8: "code",
  };

  // Returns true when the key combination is one of ours (the caller then
  // preventDefault + stopPropagation, so the browser and palette.js never see
  // it). Undo/redo are answered by the history wiring in makeEditor.
  function editorShortcut(ed, e) {
    var mod = e.ctrlKey || e.metaKey;
    var k = (e.key || "").toLowerCase();
    if (e.altKey && e.shiftKey && !mod && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      var dir = e.key === "ArrowUp" ? -1 : 1;
      ed.command(function () { return moveBlock(ed, dir); });
      return true;
    }
    if (!mod || e.altKey) return false;
    if (!e.shiftKey) {
      if (k === "e") { ed.command(function () { return toggleInlineCode(ed); }); return true; }
      if (k === "k") { openLinkCard(ed); return true; }
      if (k === "d") { ed.command(function () { return duplicateBlock(ed); }); return true; }
      return false;
    }
    if (k === "x") { ed.command(function () { runFormatCommand(ed, "strike"); }); return true; }
    var kind = TURN_INTO_CODES[e.code];
    if (kind) { ed.command(function () { return turnInto(ed, kind); }); return true; }
    return false;
  }

  // ----------------------------------------------------------------- uploads
  //
  // Anything can be dropped on a note, not just an image. An image goes in as
  // an <img> and renders inline; everything else goes in as a link to /media,
  // which the renderer turns into a download chip. One upload endpoint decides
  // which it was -- the client asking would mean two places that have to agree
  // on what counts as an image.

  function toast(message) {
    if (window.lifedash && window.lifedash.toast) window.lifedash.toast(message);
  }

  // POST one file. `relativePath` is set only for a file that came out of a
  // dropped FOLDER, and carries its path inside that folder so a tree still
  // reads like one after it lands.
  function postUpload(file, relativePath, handle) {
    var body = new FormData();
    body.append("file", file, file.name);
    if (relativePath) body.append("relative_path", relativePath);
    // Through the shared uploader so a note attachment gets the same per-file
    // bar the Files page does. It was a plain fetch before, which cannot
    // report upload progress at all -- so dropping a 200MB video on a note
    // showed a status line saying "Uploading…" and nothing else for a minute.
    return window.lifedashUploads
      .send("/ui/notes/upload", body, handle || relativePath || file.name)
      .then(function (result) {
        if (!result.ok) {
          // Carries `cancelled` through the rejection so every .catch below
          // can tell "the × was clicked" apart from an actual failure --
          // one is silent, the other gets a toast.
          var err = new Error(result.error || "upload failed");
          err.cancelled = !!result.cancelled;
          throw err;
        }
        return result.data;
      });
  }

  function nodeForUpload(data) {
    if (data.is_image) {
      var img = document.createElement("img");
      img.src = data.url;
      img.alt = "";
      return img;
    }
    // contenteditable=false so the chip behaves like one object: the caret
    // steps over it and a backspace removes the whole attachment rather than
    // eating the filename one letter at a time.
    var link = document.createElement("a");
    link.className = "note-attachment";
    link.href = data.url;
    link.setAttribute("download", "");
    link.setAttribute("contenteditable", "false");
    link.textContent = data.label || "file";
    return link;
  }

  // A picture goes in where you were -- and a picture is a BLOCK, the same way
  // a divider is, so it goes on a line of its own after whatever you had the
  // caret in rather than being spliced into the middle of that sentence. Then
  // an empty paragraph under it, because the thing you do after adding a photo
  // is keep writing, and "there is nowhere to type below it" was the report.
  //
  // A file chip is genuinely inline -- it reads as a word in the sentence --
  // so it is left where the caret was.
  function insertUpload(ed, node) {
    insertNode(ed.el, node);
    if (node.tagName !== "IMG") return;

    var root = ed.el;
    if (node.parentNode !== root) {
      var block = node.parentNode;
      while (block.parentNode && block.parentNode !== root) block = block.parentNode;
      node.remove();
      root.insertBefore(node, block.nextSibling);
    }
    // What actually follows the picture, ignoring the whitespace between tags
    // that the renderer's own line breaks leave behind as text nodes. Reading
    // one of those as "nothing follows" is how a photo added in the MIDDLE of
    // a note pushed a blank line into it.
    var after = node.nextSibling;
    while (after && after.nodeType === 3 && !after.textContent.trim()) {
      after = after.nextSibling;
    }
    if (!after) {
      var para = document.createElement("p");
      para.appendChild(document.createElement("br"));
      root.appendChild(para);
      after = para;
    }
    setCaret(after, 0);
  }

  function uploadOne(ed, file, relativePath, handle) {
    return postUpload(file, relativePath, handle)
      .then(function (data) {
        insertUpload(ed, nodeForUpload(data));
        ed.changed();
      })
      .catch(function (err) {
        // A cancel is not a failure -- nothing was ever inserted (the chip
        // only goes in above, after a successful upload), so there is
        // nothing to clean up and nothing worth telling the user about.
        if (err.cancelled) return;
        toast("Couldn't attach " + (relativePath || file.name) + ": " + err.message);
      });
  }

  // Kept as its own name because paste means "an image, specifically" -- the
  // clipboard path only ever produces one.
  function uploadImage(ed, file) {
    ed.status("Uploading…");
    uploadOne(ed, file, "").then(function () { ed.status(""); });
  }

  // A dropped DIRECTORY is not in dataTransfer.files -- that list holds one
  // useless zero-byte entry for it. The tree is only reachable through
  // webkitGetAsEntry(), which is non-standard, prefixed, and the only thing
  // that works in every browser this dashboard gets opened in.
  //
  // readEntries() returns a BATCH, not the whole directory (Chrome hands back
  // 100 at a time), so it has to be pumped until it returns empty. Calling it
  // once is how a 300-file folder uploads 100 files and reports success.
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

  var MAX_DROP_FILES = 200;

  function walkEntry(entry, prefix, out) {
    if (out.length >= MAX_DROP_FILES) return Promise.resolve();
    if (entry.isFile) {
      return new Promise(function (resolve) {
        entry.file(function (file) {
          out.push({ file: file, path: prefix + entry.name });
          resolve();
        }, function () { resolve(); });   // an unreadable file skips, it doesn't abort the drop
      });
    }
    if (!entry.isDirectory) return Promise.resolve();
    return readAllEntries(entry.createReader()).then(function (children) {
      // Sequential, not Promise.all: opening a few thousand file handles at
      // once is how the tab stops responding halfway through a big folder.
      return children.reduce(function (chain, child) {
        return chain.then(function () {
          return walkEntry(child, prefix + entry.name + "/", out);
        });
      }, Promise.resolve());
    });
  }

  function uploadDropped(ed, items) {
    var collected = [];
    var walks = items.map(function (it) {
      return it.entry ? walkEntry(it.entry, "", collected)
                      : Promise.resolve(collected.push({ file: it.file, path: "" }));
    });

    Promise.all(walks).then(function () {
      if (!collected.length) return;
      if (collected.length > MAX_DROP_FILES) {
        collected = collected.slice(0, MAX_DROP_FILES);
        toast("Only the first " + MAX_DROP_FILES + " files were attached.");
      }
      // Every file gets its row NOW, before any transfer starts, so a
      // ten-file drop looks like ten files. They upload one at a time, in
      // order, so a dropped folder lands in the note in the order it appears
      // on disk -- a folder is a sequence and scrambling it loses information.
      collected.forEach(function (item) {
        item.handle = window.lifedashUploads.start(item.path || item.file.name, true);
      });

      collected.reduce(function (chain, item) {
        return chain.then(function () {
          return uploadOne(ed, item.file, item.path, item.handle);
        });
      }, Promise.resolve()).then(function () { ed.status(""); });
    });
  }

  function imageFromClipboard(ed, e) {
    var items = (e.clipboardData || {}).items || [];
    for (var i = 0; i < items.length; i++) {
      if (items[i].type && items[i].type.indexOf("image/") === 0) {
        var file = items[i].getAsFile();
        if (file) {
          e.preventDefault();
          uploadImage(ed, file);
          return true;
        }
      }
    }
    return false;
  }

  // ------------------------------------------- block handle, selection bar
  //
  // Notion's three desktop affordances, for the note modal only (Posts keep
  // their plain editor): a ⋮⋮ handle + "+" in the left gutter of the block
  // under the pointer (or holding the caret), a floating bar over a text
  // selection, and a "Type / for commands" hint on the empty block you are
  // standing in. Fine pointers only -- a phone keeps the long-press menu and
  // the toolbar, and none of this is shown there (desktopPointer()).
  //
  // Everything that touches the document goes through ed.command, so one
  // action is one undo step. The handle and the bar live OUTSIDE the
  // contenteditable (in ed.root / on <body>): anything inside it is something
  // the serializer would have to know about.

  function desktopPointer() {
    return !onPhone() && !!window.matchMedia
      && window.matchMedia("(hover: hover) and (pointer: fine)").matches;
  }

  var TURN_KINDS = [
    { key: "p", label: "Text" },
    { key: "h2", label: "Heading 1" },
    { key: "h3", label: "Heading 2" },
    { key: "h4", label: "Heading 3" },
    { key: "bullet", label: "Bulleted list" },
    { key: "number", label: "Numbered list" },
    { key: "todo", label: "To-do list" },
    { key: "quote", label: "Quote" },
    { key: "code", label: "Code block" },
  ];

  // Which TURN_KINDS entry a top-level block currently is (null: not
  // turnable -- a divider, table, picture or card).
  function topKind(block) {
    var t = block.tagName;
    if (t === "P") return block.querySelector("img") ? null : "p";
    if (/^H[234]$/.test(t)) return t.toLowerCase();
    if (t === "PRE") return "code";
    if (t === "BLOCKQUOTE") return "quote";
    if (t === "OL") return "number";
    if (t === "UL") return block.querySelector(":scope > li.note-task") ? "todo" : "bullet";
    return null;
  }

  function canTurnBlock(block) {
    return !!block && !block.matches(UNEDITABLE) && topKind(block) !== null;
  }

  // Put the caret in the first editable thing inside a top-level block.
  function caretIntoBlock(ed, block) {
    var leaf = block;
    while (leaf && /^(UL|OL|BLOCKQUOTE)$/.test(leaf.tagName)) leaf = leaf.firstElementChild;
    if (leaf && leaf.tagName === "TABLE") leaf = leaf.querySelector("td, th");
    if (!leaf || leaf.tagName === "HR" || leaf.matches(UNEDITABLE)) return false;
    ed.el.focus({ preventScroll: true });
    putCaretIn(leaf, 0);
    return true;
  }

  // Adjacent lists of one kind are one list in markdown; keep them one here.
  function mergeAdjacentLists(list) {
    var prev = list.previousElementSibling;
    if (prev && prev.tagName === list.tagName) {
      while (list.firstChild) prev.appendChild(list.firstChild);
      list.remove();
      list = prev;
    }
    var next = list.nextElementSibling;
    if (next && next.tagName === list.tagName) {
      while (next.firstChild) list.appendChild(next.firstChild);
      next.remove();
    }
    return list;
  }

  // A whole list becomes `kind`. List kinds retag/tick in place; anything else
  // converts item by item (turnInto's own Backspace-ladder logic), and a quote
  // wraps what those items became.
  function turnList(ed, list, kind) {
    if (kind === "bullet" || kind === "number" || kind === "todo") {
      var want = kind === "number" ? "ol" : "ul";
      var lis = Array.prototype.slice.call(list.querySelectorAll("li"));
      if (list.tagName.toLowerCase() !== want) list = retag(list, want);
      lis.forEach(function (li) {
        if (kind === "todo") { if (!li.classList.contains("note-task")) addCheckbox(li); }
        else removeCheckbox(li);
      });
      list = mergeAdjacentLists(list);
      putCaretIn(list.querySelector("li"), 0);
      return true;
    }
    var tops = Array.prototype.filter.call(list.children, function (n) { return n.tagName === "LI"; });
    var made = [];
    tops.forEach(function (li) {
      putCaretIn(li, 0);
      turnInto(ed, kind === "quote" ? "p" : kind);
      var leaf = shortcutLeaf(ed);
      if (leaf) made.push(leaf);
    });
    if (kind === "quote" && made.length) {
      var range = document.createRange();
      range.setStart(made[0], 0);
      range.setEnd(made[made.length - 1], made[made.length - 1].childNodes.length);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      wrapInQuote(ed.el);
    }
    return true;
  }

  // Turn one TOP-LEVEL block into `kind` (a SET, not turnInto's toggle: the
  // kind it already is does nothing). Returns false when nothing changed.
  function turnTopBlock(ed, block, kind) {
    if (!canTurnBlock(block) || topKind(block) === kind) return false;
    var tag = block.tagName;
    if (tag === "UL" || tag === "OL") return turnList(ed, block, kind);
    if (tag === "BLOCKQUOTE") {
      var kids = Array.prototype.slice.call(block.children);
      unwrapQuote(block);
      kids.forEach(function (k) { turnTopBlock(ed, k, kind); });
      return true;
    }
    ed.el.focus({ preventScroll: true });
    putCaretIn(block, 0);
    if (kind === "quote") { wrapInQuote(ed.el); return true; }
    return turnInto(ed, kind) !== false;
  }

  // Remove a top-level block; the editor is never left empty or ending in a
  // card, and the caret lands on the neighbour.
  function deleteTopBlock(ed, block) {
    var next = block.nextElementSibling || block.previousElementSibling;
    block.remove();
    if (!ed.el.firstElementChild) ed.el.appendChild(blankParagraph());
    ensureEditableTail(ed);
    var land = (next && next.parentNode === ed.el) ? next : ed.el.firstElementChild;
    ed.el.focus({ preventScroll: true });
    if (!caretIntoBlock(ed, land)) {
      var p = blankParagraph();
      land.parentNode.insertBefore(p, land.nextSibling);
      caretIntoBlock(ed, p);
    }
    return true;
  }

  // ---- the small popup menu (block handle, selection bar's Turn into) ----
  //
  // Same .ctx-menu look as the right-click menu, built on <body>, but with
  // keyboard navigation: ArrowUp/Down move, ArrowRight opens a submenu,
  // ArrowLeft/Escape close it, Enter/Space choose, Tab/click-away dismiss.
  // `entries`: {label, run, sub, danger, disabled, checked} or null (a rule).

  var popMenu = null;

  function closePopMenu(returnFocus) {
    var m = popMenu;
    if (!m) return;
    popMenu = null;
    m.root.remove();
    if (m.sub) m.sub.remove();
    document.removeEventListener("keydown", m.onKey, true);
    document.removeEventListener("mousedown", m.onAway, true);
    window.removeEventListener("scroll", m.onScroll, true);
    if (m.onClose) m.onClose(!!returnFocus);
  }

  function popButtons(menu) {
    return Array.prototype.filter.call(menu.children, function (c) {
      return c.tagName === "BUTTON" && !c.disabled;
    });
  }

  function closePopSub(m) {
    if (!m.sub) return;
    var owner = m.subOwner;
    m.sub.remove();
    m.sub = null;
    m.subOwner = null;
    if (owner) owner.setAttribute("aria-expanded", "false");
  }

  function placeFixed(menu, left, top) {
    var size = menu.getBoundingClientRect();
    menu.style.left = Math.max(8, Math.min(left, window.innerWidth - size.width - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(top, window.innerHeight - size.height - 8)) + "px";
  }

  function buildPopEl(m, entries) {
    var menu = document.createElement("div");
    menu.className = "ctx-menu note-pop-menu";
    menu.setAttribute("role", "menu");
    entries.forEach(function (entry) {
      if (!entry) {
        var sep = document.createElement("div");
        sep.className = "ctx-sep";
        sep.setAttribute("role", "separator");
        menu.appendChild(sep);
        return;
      }
      var b = document.createElement("button");
      b.type = "button";
      b.className = "ctx-item note-pop-item" + (entry.danger ? " is-danger" : "");
      b.setAttribute("role", "menuitem");
      b.tabIndex = -1;
      b.disabled = !!entry.disabled;
      b._entry = entry;
      var label = document.createElement("span");
      label.textContent = entry.label;
      b.appendChild(label);
      if (entry.checked) {
        b.classList.add("is-current");
        b.setAttribute("aria-current", "true");
      }
      if (entry.sub) {
        b.setAttribute("aria-haspopup", "menu");
        b.setAttribute("aria-expanded", "false");
        var arrow = document.createElement("span");
        arrow.className = "note-pop-arrow";
        arrow.setAttribute("aria-hidden", "true");
        arrow.textContent = "▸";
        b.appendChild(arrow);
      }
      b.addEventListener("click", function (e) {
        e.preventDefault();
        if (entry.sub) { openPopSub(m, b, entry, false); return; }
        closePopMenu(false);
        if (entry.run) entry.run();
      });
      b.addEventListener("mouseenter", function () {
        if (b.disabled) return;
        if (entry.sub) openPopSub(m, b, entry, false);
        else if (menu === m.root) closePopSub(m);
      });
      menu.appendChild(b);
    });
    return menu;
  }

  function openPopSub(m, item, entry, focusFirst) {
    if (m.subOwner === item && m.sub) {
      if (focusFirst) { var f0 = popButtons(m.sub)[0]; if (f0) f0.focus({ preventScroll: true }); }
      return;
    }
    closePopSub(m);
    var sub = buildPopEl(m, entry.sub);
    sub.classList.add("is-sub");
    document.body.appendChild(sub);
    var r = item.getBoundingClientRect();
    var w = sub.getBoundingClientRect().width;
    var left = r.right + 2;
    if (left + w > window.innerWidth - 8) left = r.left - w - 2;
    placeFixed(sub, left, r.top - 4);
    m.sub = sub;
    m.subOwner = item;
    item.setAttribute("aria-expanded", "true");
    if (focusFirst) { var first = popButtons(sub)[0]; if (first) first.focus({ preventScroll: true }); }
  }

  // opts: owner (a tag the opener can ask about), onClose(returnFocus),
  // keepOpenFor (a selector whose mousedown does NOT dismiss the menu).
  function openPopMenu(ed, entries, x, y, opts) {
    closePopMenu(false);
    opts = opts || {};
    var m = { ed: ed, owner: opts.owner || "", onClose: opts.onClose, sub: null, subOwner: null };
    m.root = buildPopEl(m, entries);
    document.body.appendChild(m.root);
    placeFixed(m.root, x, y);
    m.onAway = function (e) {
      if (m.root.contains(e.target) || (m.sub && m.sub.contains(e.target))) return;
      if (opts.keepOpenFor && e.target.closest && e.target.closest(opts.keepOpenFor)) return;
      closePopMenu(false);
    };
    m.onScroll = function (e) {
      if (m.root.contains(e.target) || (m.sub && m.sub.contains(e.target))) return;
      closePopMenu(false);
    };
    m.onKey = function (e) {
      var active = document.activeElement;
      var menu = (m.sub && m.sub.contains(active)) ? m.sub : m.root;
      var btns = popButtons(menu);
      var i = btns.indexOf(active);
      var n = btns.length;
      if (e.key === "Tab") { closePopMenu(false); return; }
      if (e.key === "ArrowDown") { if (n) btns[(i + 1) % n].focus({ preventScroll: true }); }
      else if (e.key === "ArrowUp") { if (n) btns[(i - 1 + n) % n].focus({ preventScroll: true }); }
      else if (e.key === "Home") { if (n) btns[0].focus({ preventScroll: true }); }
      else if (e.key === "End") { if (n) btns[n - 1].focus({ preventScroll: true }); }
      else if (e.key === "ArrowRight") {
        if (active && active._entry && active._entry.sub && !active.disabled) {
          openPopSub(m, active, active._entry, true);
        }
      } else if (e.key === "ArrowLeft") {
        if (menu === m.sub) {
          var back = m.subOwner;
          closePopSub(m);
          if (back) back.focus({ preventScroll: true });
        }
      } else if (e.key === "Escape") {
        if (menu === m.sub) {
          var back2 = m.subOwner;
          closePopSub(m);
          if (back2) back2.focus({ preventScroll: true });
        } else {
          closePopMenu(true);
        }
      } else {
        return;
      }
      e.preventDefault();
      e.stopPropagation();
    };
    document.addEventListener("keydown", m.onKey, true);
    document.addEventListener("mousedown", m.onAway, true);
    window.addEventListener("scroll", m.onScroll, true);
    popMenu = m;
    if (opts.focus !== false) {
      var first = popButtons(m.root)[0];
      if (first) first.focus({ preventScroll: true });
    }
    return m;
  }

  function turnEntries(current, run) {
    return TURN_KINDS.map(function (k) {
      return { label: k.label, checked: k.key === current, run: function () { run(k.key); } };
    });
  }

  function wireBlockTools(ed) {
    var el = ed.el;
    var root = ed.root;
    if (!root || !el.matches(".note-modal-body")) return;

    // ------------------------------------------------------------- gutter
    var gutter = document.createElement("div");
    gutter.className = "note-block-gutter";
    gutter.hidden = true;
    gutter.setAttribute("data-editor-chrome", "");
    gutter.innerHTML =
      '<button type="button" class="note-block-plus" tabindex="-1" aria-label="Add a block below">+</button>' +
      '<button type="button" class="note-block-handle" tabindex="-1" aria-haspopup="menu" aria-expanded="false" aria-label="Drag to move, click for options">⋮⋮</button>';
    root.appendChild(gutter);
    var plusBtn = gutter.querySelector(".note-block-plus");
    var handleBtn = gutter.querySelector(".note-block-handle");

    var target = null;        // the block the gutter currently belongs to
    var pointerBlock = null;  // top-level block under the pointer
    var menuBlock = null;     // block whose handle menu is open
    var drag = null;          // { block, line, before } while a handle drag runs
    var disposed = false;

    // ------------------------------------------------- selection toolbar
    var bar = document.createElement("div");
    bar.className = "note-float-bar";
    bar.hidden = true;
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", "Format the selection");
    bar.innerHTML =
      '<button type="button" tabindex="-1" data-fmt="bold" aria-label="Bold" title="Bold (Ctrl+B)"><strong>B</strong></button>' +
      '<button type="button" tabindex="-1" data-fmt="italic" aria-label="Italic" title="Italic (Ctrl+I)"><em>I</em></button>' +
      '<button type="button" tabindex="-1" data-fmt="strike" aria-label="Strikethrough" title="Strikethrough (Ctrl+Shift+X)"><s>S</s></button>' +
      '<button type="button" tabindex="-1" data-fmt="code" aria-label="Inline code" title="Inline code (Ctrl+E)">&lt;&gt;</button>' +
      '<button type="button" tabindex="-1" data-fmt="link" aria-label="Link" title="Link (Ctrl+K)">Link</button>' +
      '<span class="note-float-sep" data-turn-sep></span>' +
      '<button type="button" tabindex="-1" data-fmt="turn" aria-haspopup="menu" aria-expanded="false" aria-label="Turn into" title="Turn into">Turn into ▾</button>';
    document.body.appendChild(bar);

    var showTimer = null;
    var mouseDown = false;

    function dispose() {
      if (disposed) return;
      disposed = true;
      gutter.remove();
      bar.remove();
      document.removeEventListener("selectionchange", onSelection);
      document.removeEventListener("mouseup", onDocMouseUp);
      window.removeEventListener("scroll", onWinScroll, true);
    }

    function topAt(n) {
      if (!n || n === el || !el.contains(n)) return null;
      while (n.parentNode !== el) n = n.parentNode;
      return n.nodeType === 1 ? n : null;
    }

    function caretTop() {
      var sel = window.getSelection();
      if (!sel || !sel.rangeCount) return null;
      return topAt(sel.getRangeAt(0).startContainer);
    }

    // The top-level block nearest the pointer's height, within the gap
    // between blocks (margins belong to neither), or null.
    function blockAtY(y) {
      var best = null;
      var bestDist = Infinity;
      for (var c = el.firstElementChild; c; c = c.nextElementSibling) {
        var r = c.getBoundingClientRect();
        if (y >= r.top && y <= r.bottom) return c;
        var d = y < r.top ? r.top - y : y - r.bottom;
        if (d < bestDist) { bestDist = d; best = c; }
      }
      return bestDist <= 14 ? best : null;
    }

    function refreshGutter() {
      if (disposed) return;
      if (!el.isConnected) { dispose(); return; }
      var b = null;
      if (desktopPointer()) {
        b = drag ? drag.block
          : (menuBlock || pointerBlock || (document.activeElement === el ? caretTop() : null));
      }
      if (!b || b.parentNode !== el) { gutter.hidden = true; target = null; return; }
      target = b;
      gutter.hidden = false;
      var br = b.getBoundingClientRect();
      var rr = root.getBoundingClientRect();
      var er = el.getBoundingClientRect();
      var cs = window.getComputedStyle(b);
      var lh = parseFloat(cs.lineHeight);
      if (!(lh > 0)) lh = 22;
      var pad = /^(PRE|BLOCKQUOTE)$/.test(b.tagName) ? parseFloat(cs.paddingTop) || 0 : 0;
      gutter.style.top = (br.top - rr.top + pad + Math.max(0, (lh - 22) / 2)) + "px";
      // 38px wide (two 18px buttons): ends 15px into the body, left of where
      // a text-selection drag normally starts, so that drag is never a handle press.
      gutter.style.left = (er.left - rr.left - 23) + "px";
    }

    root.addEventListener("mousemove", function (e) {
      if (drag || !desktopPointer()) return;
      if (e.target.closest && e.target.closest(".note-block-gutter")) return;
      var er = el.getBoundingClientRect();
      if (e.clientX < er.left - 56 || e.clientX > er.right
          || e.clientY < er.top - 6 || e.clientY > er.bottom + 6) {
        pointerBlock = null;
      } else {
        pointerBlock = blockAtY(e.clientY);
      }
      refreshGutter();
    });
    root.addEventListener("mouseleave", function () {
      if (drag) return;
      pointerBlock = null;
      refreshGutter();
    });
    el.addEventListener("focus", refreshGutter);
    el.addEventListener("blur", function () { setTimeout(refreshGutter, 0); });
    el.addEventListener("input", refreshGutter);

    function runOn(fn) {
      el.focus({ preventScroll: true });
      ed.command(fn);
      pointerBlock = null;
      refreshGutter();
    }

    // ---- "+" : an empty paragraph below, the slash menu in it.
    // The "/" is real text, so typing after it filters the menu exactly as if
    // it had been typed (slashInfo reads it).
    plusBtn.addEventListener("mousedown", function (e) { e.preventDefault(); });
    plusBtn.addEventListener("click", function (e) {
      e.preventDefault();
      var b = target;
      if (!b) return;
      closePopMenu(false);
      pointerBlock = null;
      el.focus({ preventScroll: true });
      ed.command(function () {
        var p;
        if (b.tagName === "P" && ownContentBlank(b) && !b.querySelector("img")) p = b;
        else {
          p = blankParagraph();
          b.parentNode.insertBefore(p, b.nextSibling);
        }
        var slash = document.createTextNode("/");
        p.textContent = "";
        p.appendChild(slash);
        setCaret(slash, 1);
      });
      rememberCaret(ed);
      openMenu(ed);
      refreshGutter();
    });

    // ---- the handle: drag to reorder, click for the menu
    function blockMenuEntries(b) {
      return [
        { label: "Turn into", disabled: !canTurnBlock(b),
          sub: turnEntries(topKind(b), function (kind) {
            runOn(function () { return turnTopBlock(ed, b, kind); });
          }) },
        null,
        { label: "Duplicate",
          run: function () { runOn(function () { return duplicateBlock(ed, b); }); } },
        { label: "Move up", disabled: !b.previousElementSibling,
          run: function () { runOn(function () { return moveBlock(ed, -1, b); }); } },
        { label: "Move down", disabled: !b.nextElementSibling,
          run: function () { runOn(function () { return moveBlock(ed, 1, b); }); } },
        null,
        { label: "Delete", danger: true,
          run: function () { runOn(function () { return deleteTopBlock(ed, b); }); } },
      ];
    }

    function openBlockMenu(b) {
      var r = handleBtn.getBoundingClientRect();
      menuBlock = b;
      handleBtn.setAttribute("aria-expanded", "true");
      openPopMenu(ed, blockMenuEntries(b), r.left, r.bottom + 4, {
        owner: "block",
        keepOpenFor: ".note-block-gutter",
        onClose: function (returnFocus) {
          menuBlock = null;
          handleBtn.setAttribute("aria-expanded", "false");
          if (returnFocus && b.parentNode === el) caretIntoBlock(ed, b);
          refreshGutter();
        },
      });
    }

    // The child the dragged block would land BEFORE (null: at the end).
    function insertionPoint(y) {
      for (var c = el.firstElementChild; c; c = c.nextElementSibling) {
        var r = c.getBoundingClientRect();
        if (y < r.top + r.height / 2) return c;
      }
      return null;
    }

    function paintDropLine(before) {
      var er = el.getBoundingClientRect();
      var rr = root.getBoundingClientRect();
      var y;
      if (before) {
        var prev = before.previousElementSibling;
        var bt = before.getBoundingClientRect().top;
        y = prev ? (prev.getBoundingClientRect().bottom + bt) / 2 : bt - 2;
      } else {
        y = el.lastElementChild.getBoundingClientRect().bottom + 2;
      }
      drag.line.style.top = (y - rr.top - 1) + "px";
      drag.line.style.left = (er.left - rr.left) + "px";
      drag.line.style.width = er.width + "px";
    }

    function beginDrag(b) {
      closePopMenu(false);
      var line = document.createElement("div");
      line.className = "note-drop-line";
      line.setAttribute("data-editor-chrome", "");
      root.appendChild(line);
      drag = { block: b, line: line, before: undefined };
      document.body.classList.add("note-block-dragging");
    }

    function endDrag(commit) {
      if (!drag) return;
      var d = drag;
      drag = null;
      d.line.remove();
      document.body.classList.remove("note-block-dragging");
      if (commit && d.before !== undefined && d.before !== d.block
          && d.before !== d.block.nextElementSibling) {
        var b = d.block;
        runOn(function () {
          el.insertBefore(b, d.before);
          ensureEditableTail(ed);
          caretIntoBlock(ed, b);
          return true;
        });
      }
      refreshGutter();
    }

    handleBtn.addEventListener("mousedown", function (e) {
      if (e.button !== 0 || !target) return;
      e.preventDefault();
      var b = target;
      var wasOpen = !!popMenu && popMenu.owner === "block";
      var sx = e.clientX;
      var sy = e.clientY;
      var moved = false;
      function onMove(ev) {
        if (!moved) {
          if (Math.abs(ev.clientX - sx) + Math.abs(ev.clientY - sy) < 5) return;
          moved = true;
          beginDrag(b);
        }
        drag.before = insertionPoint(ev.clientY);
        paintDropLine(drag.before);
      }
      function onUp() {
        document.removeEventListener("mousemove", onMove, true);
        document.removeEventListener("mouseup", onUp, true);
        if (moved) { endDrag(true); return; }
        if (wasOpen) closePopMenu(true);
        else openBlockMenu(b);
      }
      document.addEventListener("mousemove", onMove, true);
      document.addEventListener("mouseup", onUp, true);
    });
    // Enter/Space on a focused handle arrives as a click with no pointer
    // (detail 0); real mouse clicks are the mousedown/mouseup path above.
    handleBtn.addEventListener("click", function (e) {
      if (e.detail === 0 && target) openBlockMenu(target);
    });
    document.addEventListener("keydown", function onEsc(e) {
      if (disposed) { document.removeEventListener("keydown", onEsc, true); return; }
      if (e.key === "Escape" && drag) { e.preventDefault(); e.stopPropagation(); endDrag(false); }
    }, true);

    // ------------------------------------------------------ selection bar
    function hideBar() {
      if (showTimer) { clearTimeout(showTimer); showTimer = null; }
      bar.hidden = true;
    }

    // Active states ride the real toolbar (syncToolbar sets them there);
    // code has no toolbar state, so ask the selection directly.
    function syncBar() {
      if (bar.hidden) return;
      ["bold", "italic", "strike"].forEach(function (k) {
        var src = root.querySelector('[data-md="' + k + '"]');
        var btn = bar.querySelector('[data-fmt="' + k + '"]');
        var on = !!(src && src.classList.contains("is-on"));
        btn.classList.toggle("is-on", on);
        btn.setAttribute("aria-pressed", on ? "true" : "false");
      });
      var codeOn = !!closestIn(el, "code");
      var cb = bar.querySelector('[data-fmt="code"]');
      cb.classList.toggle("is-on", codeOn);
      cb.setAttribute("aria-pressed", codeOn ? "true" : "false");
    }
    ed.syncFloat = syncBar;

    function selectionRange() {
      var sel = window.getSelection();
      if (!sel || !sel.rangeCount || sel.isCollapsed) return null;
      var r = sel.getRangeAt(0);
      if (!el.contains(r.startContainer) || !el.contains(r.endContainer)) return null;
      if (!String(sel).replace(/[​\s]/g, "")) return null;
      return r;
    }

    function turnMenuOpen() { return !!popMenu && popMenu.owner === "turn"; }

    function showBar() {
      showTimer = null;
      if (disposed || !desktopPointer() || mouseDown || ed.composing) { bar.hidden = true; return; }
      var r = selectionRange();
      if (!r || (document.activeElement !== el && !turnMenuOpen())) { bar.hidden = true; return; }
      var startEl = r.startContainer.nodeType === 3 ? r.startContainer.parentNode : r.startContainer;
      // Code blocks hold literal text: no formatting bar there.
      if (startEl.closest && startEl.closest("pre")) { bar.hidden = true; return; }
      // Table cells take inline marks but not block changes.
      var inCell = !!(startEl.closest && startEl.closest("td, th"));
      bar.querySelector("[data-turn-sep]").hidden = inCell;
      bar.querySelector('[data-fmt="turn"]').hidden = inCell;
      bar.hidden = false;
      syncBar();
      var rect = r.getBoundingClientRect();
      var w = bar.offsetWidth;
      var h = bar.offsetHeight;
      var top = rect.top - h - 8;
      // Never over the pinned formatting toolbar (it would sit on top of the
      // very buttons the selection is about to be formatted with).
      var tb = root.querySelector(".note-toolbar");
      var tbBottom = tb ? tb.getBoundingClientRect().bottom : 0;
      if (top < Math.max(8, tbBottom + 4)) top = rect.bottom + 8;
      top = Math.max(8, Math.min(top, window.innerHeight - h - 8));
      var left = rect.left + rect.width / 2 - w / 2;
      left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
      bar.style.top = top + "px";
      bar.style.left = left + "px";
    }

    function scheduleBar() {
      if (showTimer) clearTimeout(showTimer);
      showTimer = setTimeout(showBar, 80);
    }

    function updateCaretHint() {
      var on = false;
      if (desktopPointer() && document.activeElement === el && !el.classList.contains("is-empty")) {
        var sel = window.getSelection();
        var b = sel && sel.isCollapsed ? caretTop() : null;
        if (b && b.tagName === "P" && ownContentBlank(b) && !b.querySelector("img")) {
          var er = el.getBoundingClientRect();
          var br = b.getBoundingClientRect();
          el.style.setProperty("--caret-hint-top", (br.top - er.top - el.clientTop) + "px");
          el.style.setProperty("--caret-hint-left", (br.left - er.left - el.clientLeft) + "px");
          on = true;
        }
      }
      el.classList.toggle("is-caret-empty", on);
    }

    function onSelection() {
      if (disposed) return;
      if (!el.isConnected) { dispose(); return; }
      updateCaretHint();
      if (!pointerBlock) refreshGutter();
      if (!selectionRange()) { if (!turnMenuOpen()) hideBar(); return; }
      scheduleBar();
    }
    document.addEventListener("selectionchange", onSelection);

    function onDocMouseUp() {
      if (!mouseDown) return;
      mouseDown = false;
      scheduleBar();
    }
    document.addEventListener("mouseup", onDocMouseUp);
    el.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      mouseDown = true;
      hideBar();
    });
    function onWinScroll(e) {
      if (!bar.hidden && !bar.contains(e.target)) hideBar();
    }
    window.addEventListener("scroll", onWinScroll, true);
    el.addEventListener("blur", function (e) {
      var to = e.relatedTarget;
      if (to && (bar.contains(to) || (popMenu && (popMenu.root.contains(to)
          || (popMenu.sub && popMenu.sub.contains(to)))))) return;
      if (turnMenuOpen()) return;
      hideBar();
      updateCaretHint();
    });
    el.addEventListener("focus", updateCaretHint);
    el.addEventListener("input", updateCaretHint);
    el.addEventListener("keydown", function (e) {
      var typing = !e.ctrlKey && !e.metaKey && !e.altKey &&
        (e.key.length === 1 || e.key === "Backspace" || e.key === "Delete" || e.key === "Enter");
      if (typing || e.key === "Escape") hideBar();
    });

    bar.addEventListener("mousedown", function (e) { e.preventDefault(); });
    bar.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-fmt]");
      if (!btn) return;
      e.preventDefault();
      var kind = btn.dataset.fmt;
      if (kind === "bold" || kind === "italic" || kind === "strike") {
        runFormatCommand(ed, kind);
        syncBar();
        return;
      }
      if (kind === "code") {
        ed.command(function () { return toggleInlineCode(ed); });
        syncBar();
        return;
      }
      if (kind === "link") { hideBar(); openLinkCard(ed); return; }
      if (kind !== "turn") return;
      var sel = window.getSelection();
      var saved = sel.rangeCount ? sel.getRangeAt(0).cloneRange() : null;
      var first = saved ? topAt(saved.startContainer) : null;
      var br = btn.getBoundingClientRect();
      function restoreSaved() {
        if (!saved || !saved.startContainer.isConnected || !el.contains(saved.startContainer)) return;
        var s = window.getSelection();
        s.removeAllRanges();
        s.addRange(saved);
      }
      btn.setAttribute("aria-expanded", "true");
      openPopMenu(ed, turnEntries(first ? topKind(first) : null, function (key) {
        restoreSaved();
        el.focus({ preventScroll: true });
        restoreSaved();
        var blocks = blocksInSelection(el);
        ed.command(function () {
          var changed = false;
          blocks.forEach(function (blk) { if (turnTopBlock(ed, blk, key)) changed = true; });
          return changed ? true : false;
        });
        hideBar();
      }), br.left, br.bottom + 6, {
        owner: "turn",
        keepOpenFor: ".note-float-bar",
        onClose: function (returnFocus) {
          btn.setAttribute("aria-expanded", "false");
          restoreSaved();
          if (returnFocus) { el.focus({ preventScroll: true }); restoreSaved(); }
          scheduleBar();
        },
      });
    });
  }

  // ------------------------------------------------------------------ wire

  function markEmpty(ed) {
    var text = ed.el.textContent.replace(/​/g, "").trim();
    var media = ed.el.querySelector("img, hr, input");
    ed.el.classList.toggle("is-empty", !text && !media);
  }

  function makeEditor(el, opts) {
    var ed = {
      el: el,
      root: opts.root,
      fileInput: opts.fileInput || null,
      statusEl: opts.statusEl || null,
      onChange: opts.onChange || function () {},
    };
    ed.status = function (text) {
      if (ed.statusEl) ed.statusEl.textContent = text;
    };
    // Broadcast rather than reaching into the tag widget: the two are wired
    // separately, in different IIFEs with different lifetimes (the modal's
    // editor and its tag field are both created by an htmx swap), and an event
    // lets whichever exists react without either holding a handle on the other.
    ed.announceTags = function (markdown) {
      ed.root.dispatchEvent(new CustomEvent("lifedash:body-tags", {
        detail: { tags: extractTags(markdown) },
        bubbles: true,
      }));
    };
    wireAttachmentRemoval(ed);
    wireAttachmentMenu(ed);
    wireFormatContextMenu(ed);
    wireImageLightbox(ed);
    wireLinkClicks(ed);
    wireBlockEndClicks(ed);
    wireBlockTools(ed);
    // "There is always somewhere to type" -- see ensureEditableTail. Once
    // now, and again after the link card swaps itself for its fetched
    // preview (hx-swap="outerHTML" on the card itself, so the settle lands
    // inside this editor), because that swap is what decides whether the
    // last block is a card at all.
    ensureEditableTail(ed);
    el.addEventListener("htmx:afterSettle", function () { ensureEditableTail(ed); });
    // Serialized ONCE and handed to both consumers. They used to serialize the
    // document separately, which meant walking the whole note twice on every
    // keystroke to produce two strings that were always equal.
    // A structural command: runs `fn` (plain DOM operations) and then
    // ed.changed(). Slice A2 hangs undo history off beforeStructuralChange,
    // which fires once at the top of the OUTERMOST command (a command that
    // runs another does not snapshot twice). `fn` returning false means it
    // changed nothing, so there is nothing to announce.
    //
    // History (undo/redo) is owned by the editor, not the browser: our DOM
    // rewrites invalidate the native stack, so Ctrl+Z is intercepted and
    // answered from `hist` (see wireHistory below). beforeStructuralChange
    // snapshots the state BEFORE a change; typing is coalesced by wireHistory.
    var hist = {
      stack: [],          // snapshots, oldest first: {html, caret:{path, offset}}
      redo: [],
      lastTypeAt: 0,      // time of the last coalesced typing keystroke
      lastStructural: true,   // was the newest stack entry pushed by a command?
      last: null,         // the state after the most recent ed.changed()
      announced: false,   // a snapshot was (or deliberately was not) taken for the change in flight
      restoring: false,
    };
    var HIST_CAP = 200;
    function histAddr() {
      var a = caretAddress(el);
      return a ? { path: a.path, offset: a.offset } : null;
    }
    // A checkbox's `checked` is a PROPERTY the markup does not carry, so a
    // snapshot taken from innerHTML would forget every ticked box on restore.
    // Mirror the property into the attribute first.
    function histHtml() {
      syncChecks(el);
      return el.innerHTML;
    }
    function histSnap() {
      return { html: histHtml(), caret: histAddr() };
    }
    // Returns true when an entry was really added (a snapshot identical to the
    // newest entry is skipped: a command and the typing that triggered it
    // both ask, and an entry per ask would make Ctrl+Z appear to do nothing).
    function histPush(snap, structural) {
      hist.announced = true;
      hist.lastStructural = structural;
      var top = hist.stack[hist.stack.length - 1];
      if (top && top.html === snap.html) return false;
      hist.stack.push(snap);
      if (hist.stack.length > HIST_CAP) hist.stack.shift();
      hist.redo = [];
      return true;
    }
    ed.beforeStructuralChange = function () {
      if (hist.restoring) return false;
      return histPush(histSnap(), true);
    };
    var commandDepth = 0;
    ed.command = function (fn) {
      var outer = !commandDepth;
      var before = null;
      var wasAnnounced = hist.announced;
      var wasStructural = hist.lastStructural;
      var redoBefore = hist.redo;
      var pushed = false;
      if (outer) {
        before = histHtml();
        pushed = ed.beforeStructuralChange();
      }
      commandDepth++;
      var result;
      try {
        result = fn();
      } finally {
        commandDepth--;
      }
      if (result !== false) ed.changed();
      else if (outer && histHtml() === before) {
        // Nothing happened: take the snapshot back out so it neither shows as
        // a no-op undo step nor discards the redo stack.
        if (pushed) { hist.stack.pop(); hist.redo = redoBefore; }
        hist.announced = wasAnnounced;
        hist.lastStructural = wasStructural;
      }
      return result;
    };
    ed.history = hist;
    var paintTimer = null;
    ed.changed = function () {
      // First: a command that just ran (a list/table/divider/upload command,
      // or a native execCommand) may have left a block nested inside a <p>,
      // or bare inline content sitting at the editor root -- see
      // normalizeStructure's own comment. Every later step here, and every
      // command run after this point, assumes the tree is already back in
      // the shape render() would produce.
      normalizeStructure(el);
      markEmpty(ed);
      // Before serializing, so a pasted or freshly-rendered code block has its
      // picker by the time anything reads the DOM. Serialization skips it.
      decorateCodeBlocks(ed);
      var markdown = serialize(el);
      // History bookkeeping. A change nobody announced (a toolbar button, a
      // paste, an upload landing, a menu action) still gets an undo step: the
      // state recorded after the previous change is what it replaced.
      if (!hist.restoring && !commandDepth) {
        var nowHtml = histHtml();
        if (hist.last && nowHtml !== hist.last.html && !hist.announced) {
          histPush(hist.last, true);
        }
        hist.announced = false;
        hist.last = { html: nowHtml, caret: histAddr() };
      }
      ed.announceTags(markdown);
      ed.onChange(markdown);
      // Colours arrive on a pause, not per keystroke: painting rebuilds the
      // block's nodes and puts the caret back by measure, which is safe but
      // not something to do between two letters of a fast word.
      if (paintTimer) clearTimeout(paintTimer);
      paintTimer = setTimeout(function () { paintTimer = null; paintCodeBlocks(ed); }, 350);
    };
    // Never rebuild mid-IME-composition: the composed text is not in the DOM
    // yet, and yanking the nodes out from under the keyboard drops it.
    el.addEventListener("compositionstart", function () { ed.composing = true; });
    el.addEventListener("compositionend", function () {
      ed.composing = false;
      ed.changed();
    });
    decorateCodeBlocks(ed);
    paintCodeBlocks(ed);

    // preventDefault on MOUSEDOWN, not click: pressing a toolbar button would
    // otherwise move focus out of the editable and collapse the selection the
    // command was meant to act on.
    ed.root.addEventListener("mousedown", function (e) {
      if (e.target.closest("[data-md], .note-slash-item, .note-autocomplete-item")) e.preventDefault();
    });

    // The selection is a document-level thing -- there is no "selectionchange"
    // on an element -- so this listens where the event actually fires and
    // removes itself once its editor is gone. The wall is replaced wholesale
    // after every write, so without that they would accumulate one per save.
    function onSelectionChange() {
      if (!el.isConnected) {
        document.removeEventListener("selectionchange", onSelectionChange);
        return;
      }
      // Read BEFORE rememberCaret overwrites it -- this is where the caret
      // WAS, which is the block a still-plain "@claude" it just left would
      // be sitting in (see decorateMentions's own comment: the caret moving
      // away with no further keystroke, e.g. a click or an arrow key, is one
      // of the two ways a mention gets "closed").
      var leftFrom = ed.caret;
      rememberCaret(ed);
      syncToolbar(ed);
      if (leftFrom && leftFrom.startContainer && leftFrom.startContainer.isConnected) {
        decorateMentions(ed, blockOfNode(ed.el, leftFrom.startContainer) || ed.el);
      }
    }
    document.addEventListener("selectionchange", onSelectionChange);

    ed.root.addEventListener("click", function (e) {
      var tool = e.target.closest("[data-md]");
      if (tool) {
        e.preventDefault();
        runFormatCommand(ed, tool.dataset.md);
        return;
      }
      var item = e.target.closest(".note-slash-item");
      if (item) {
        e.preventDefault();
        chooseBlock(ed, item.dataset.block);
        return;
      }
      var acItem = e.target.closest(".note-autocomplete-item");
      if (acItem) {
        e.preventDefault();
        acPick(ed, acItem);
      }
    });

    // ---- history: restore, undo, redo, typing coalescing, shortcut keys ----
    function histRestore(snap) {
      hist.restoring = true;
      try {
        el.innerHTML = snap.html;
        el.focus();
        var placed = snap.caret && placeCaretAt(el, { block: null, path: snap.caret.path, offset: snap.caret.offset });
        if (!placed) ensureCaret(el);
      } finally {
        hist.restoring = false;
      }
      // announced: the restored state IS the new baseline, not an
      // unannounced edit for ed.changed's fallback to snapshot.
      hist.announced = true;
      hist.lastStructural = true;
      hist.lastTypeAt = 0;
      ed.changed();
    }
    function histUndo() {
      if (ed.composing) return;
      var cur = histSnap();
      while (hist.stack.length) {
        var snap = hist.stack.pop();
        if (snap.html === cur.html) continue;
        hist.redo.push(cur);
        histRestore(snap);
        return;
      }
    }
    function histRedo() {
      if (ed.composing) return;
      var cur = histSnap();
      while (hist.redo.length) {
        var snap = hist.redo.pop();
        if (snap.html === cur.html) continue;
        hist.stack.push(cur);
        if (hist.stack.length > HIST_CAP) hist.stack.shift();
        histRestore(snap);
        return;
      }
    }
    ed.undo = histUndo;
    ed.redo = histRedo;
    hist.last = histSnap();

    // collab.js rewrites DOM blocks under us (patchBody) without going
    // through a command, so every older snapshot is missing the remote text:
    // an undo would put the document back as it was BEFORE the collaborator's
    // edit and the next push would erase it. Each snapshot is rebased onto the
    // patch (blocks the patch changed are swapped for the patched ones); a
    // snapshot whose own edit overlapped the patch cannot be, and it and
    // everything older is dropped. The post-patch DOM becomes the baseline,
    // and redo is cleared (it described a document that no longer exists).
    function blocksOfHtml(html) {
      var d = document.createElement("div");
      d.innerHTML = html;
      return Array.prototype.map.call(d.children, function (c) { return c.outerHTML; });
    }
    function rebaseSnap(snap, base, next) {
      var s = blocksOfHtml(snap.html);
      var p = 0;
      while (p < base.length && p < next.length && base[p] === next[p]) p++;
      var q = 0;
      while (q < base.length - p && q < next.length - p
             && base[base.length - 1 - q] === next[next.length - 1 - q]) q++;
      var bEnd = base.length - q;
      var repl = next.slice(p, next.length - q);
      var sp = 0;
      while (sp < s.length && sp < base.length && s[sp] === base[sp]) sp++;
      var ss = 0;
      while (ss < s.length - sp && ss < base.length - sp
             && s[s.length - 1 - ss] === base[base.length - 1 - ss]) ss++;
      var from, to;
      if (bEnd <= sp) { from = p; to = bEnd; }
      else if (p >= base.length - ss) { var shift = s.length - base.length; from = p + shift; to = bEnd + shift; }
      else return null;
      var out = s.slice(0, from).concat(repl, s.slice(to));
      var caret = snap.caret;
      if (caret && caret.path && caret.path.length) {
        var i0 = caret.path[0];
        if (i0 >= to) caret = { path: [i0 + repl.length - (to - from)].concat(caret.path.slice(1)), offset: caret.offset };
        else if (i0 >= from) caret = null;
      }
      return { html: out.join(""), caret: caret };
    }
    el.addEventListener("lifedash:remote-patched", function () {
      var now = histSnap();
      if (!hist.last || hist.last.html === now.html) { hist.last = now; return; }
      var base = blocksOfHtml(hist.last.html);
      var next = blocksOfHtml(now.html);
      var kept = [];
      for (var i = hist.stack.length - 1; i >= 0; i--) {
        var r = rebaseSnap(hist.stack[i], base, next);
        if (!r) break;
        kept.unshift(r);
      }
      hist.stack = kept;
      hist.redo = [];
      hist.last = now;
    });

    // Plain typing: one snapshot BEFORE the first keystroke of a run, none
    // until the run goes quiet for 600ms or a command intervenes. Called first
    // thing from the main beforeinput handler below, so the snapshot predates
    // anything that handler rewrites. iOS shake-to-undo and the Edit menu
    // arrive there as historyUndo / historyRedo. Returns true when it consumed
    // the event.
    function histBeforeInput(e) {
      var type = e.inputType || "";
      if (type === "historyUndo") { e.preventDefault(); histUndo(); return true; }
      if (type === "historyRedo") { e.preventDefault(); histRedo(); return true; }
      if (hist.restoring || !/^(insert|delete)/.test(type)) return false;
      var now = Date.now();
      if (hist.lastStructural || now - hist.lastTypeAt > 600) histPush(histSnap(), false);
      else hist.announced = true;
      hist.redo = [];
      hist.lastTypeAt = now;
      return false;
    }

    el.addEventListener("input", function () {
      // Ahead of autoformat/linkifyTyped: those act on and often rewrite the
      // current block for unrelated reasons (a "- " becoming a list, a URL
      // becoming a link), and either one returning early must not skip the
      // one keystroke that actually finished "@claude " -- decorateMentions
      // is a no-op the instant there is nothing new to wrap.
      decorateMentions(ed, currentBlock(ed.el) || ed.el);
      if (autoformat(ed)) { ed.changed(); return; }
      // Closing marker of **bold** / *italic* / _italic_ / `code` / ~~strike~~
      // -- before linkify, so a URL is never read through its own markers.
      if (inlineAutoformat(ed)) return;
      if (linkifyTyped(ed)) { ed.changed(); return; }
      if (linkifyTypedMarkdown(ed)) { ed.changed(); return; }
      slashUpdate(ed);
      acUpdate(ed);
      ed.changed();
    });

    // beforeinput, not keydown, is what makes to-do lists work on a phone.
    //
    // iOS Safari reports nearly every software-keyboard press as keyCode 229
    // with key "Unidentified" -- it is mid-composition as far as the browser is
    // concerned -- so `e.key === "Enter"` is simply never true there, and Enter
    // inside a checklist produced a plain item with no checkbox. beforeinput
    // describes the INTENT ("insertParagraph") rather than the key that
    // expressed it, so one handler covers a hardware keyboard, a phone
    // keyboard, dictation and autocorrect alike.
    el.addEventListener("beforeinput", function (e) {
      if (histBeforeInput(e)) return;
      var type = e.inputType;
      // Select-all, then delete / type / Enter: the whole note is replaced by
      // ONE clean paragraph rather than left to the browser, whose version
      // leaves stale wrappers behind (a <ul> the next "## " then lands in).
      // Checked before anything else touches the selection. IME composition
      // and cut (the clipboard owns that one) are left alone.
      if (!ed.composing && coversWholeEditor(ed)) {
        if (/^delete/.test(type) && type !== "deleteByCut") {
          e.preventDefault();
          resetEditor(ed, "");
          return;
        }
        if (type === "insertText" && typeof e.data === "string" && e.data) {
          e.preventDefault();
          resetEditor(ed, e.data);
          return;
        }
      }
      // Slice 15D, case 11 of the URL matrix: a selection that covers a
      // link's ENTIRE text, then a keystroke. Left to WebKit, the first
      // character typed lands inside the anchor and the rest outside --
      // "read [n](url)ew here" from selecting "the docs" and typing "new",
      // which is neither the link with a new label nor plain text but a
      // one-letter link glued to a word. So the link goes first, through
      // execCommand("unlink") so one Ctrl+Z still puts everything back, and
      // the keystroke then does to plain text exactly what it would have
      // done. Plain text, not a relabelled link: everything that made it a
      // link on screen was inside the selection, and a person who wants to
      // keep the destination edits inside the label instead (case 7). A
      // selection that covers only PART of a link is left to the browser,
      // which already gets that right (case 12).
      if (/^(insert|delete)/.test(type)) unlinkFullySelected(ed);
      if (e.inputType === "insertParagraph") {
        // A slash menu on screen owns Enter: it means "apply the highlighted
        // block", not "new line". Here rather than in keydown for the same
        // reason as everything else in this handler -- a phone reports the
        // press as key:"Unidentified" (see below), so the keydown branch that
        // applies the menu never ran on iOS. The menu sat there looking
        // ready, the line split underneath it, and the "/h1" you typed
        // stayed behind as literal text.
        var open = ed.root.querySelector(".note-slash");
        if (open) {
          e.preventDefault();
          var active = open.querySelector(".is-active");
          if (active) chooseBlock(ed, active.dataset.block);
          else closeMenu(ed);
          return;
        }
        // Same "beforeinput owns Enter" reasoning, same iOS motivation, for
        // the @/# autocomplete popover (slice 9E) -- see acTriggerInfo's own
        // comment on the widget this mirrors.
        var acOpen = ed.root.querySelector(".note-autocomplete");
        if (acOpen) {
          e.preventDefault();
          var acActive = acOpen.querySelector(".is-active");
          if (acActive) acPick(ed, acActive);
          else closeAutocomplete(ed);
          return;
        }
        if (coversWholeEditor(ed)) {
          e.preventDefault();
          resetEditor(ed, "", true);
          return;
        }
        var enterHandled = false;
        ed.command(function () {
          // Enter at the boundary between an item's own text and a sublist
          // NESTED inside it -- see atOwnContentEnd's own comment for the root
          // cause this owns outright rather than leaving to WebKit's default
          // split, which hands the whole sublist to the new item instead of
          // leaving it where it was.
          var ownerLi = closestIn(ed.el, "li");
          if (ownerLi && ownerLi.querySelector(":scope > ul, :scope > ol")
              && atOwnContentEnd(ownerLi)) {
            splitAtOwnContentEnd(ed, ownerLi);
            enterHandled = true;
            return;
          }
          // Enter inside a code block is a NEWLINE, not a new paragraph. Left to
          // the browser it ends the <pre> or fills it with <div>s, and either way
          // the fence stopped holding the shape of the code in it.
          if (closestIn(ed.el, "pre")) {
            enterHandled = true;
            // Two trailing blank lines already (see exitEmptyCode) means THIS
            // Enter is "I'm done with the block", the same double-blank-line
            // convention exitEmptyQuote uses -- checked first, so the ordinary
            // case (one more line of code) still falls through to plain
            // insertLineBreak below.
            if (exitEmptyCode(ed)) return;
            exec("insertLineBreak");
            return;
          }
          // Enter inside a table cell moves DOWN a row rather than splitting the
          // cell. Left to the browser it makes a <p> inside the <td> -- markup
          // no markdown describes, which the serializer cannot read back, so the
          // note would come back from its next save with the table rearranged.
          // In the last row it adds one, same as Tab from the last cell.
          var cell = caretCell();
          if (cell) {
            moveDownARow(ed, cell);
            enterHandled = true;
            return;
          }
          // Enter on an empty last paragraph inside a quote ends the quote,
          // the same "empty row means I'm done" rule an empty list item
          // follows -- see exitEmptyQuote.
          if (exitEmptyQuote(ed)) { enterHandled = true; return; }
          // A line that ends in a URL becomes a link as it is left, the same way
          // one followed by a space does. (The old browser split put the new
          // paragraph ABOVE the link; owning the split below reads the live
          // selection linkifyTyped just set, so it cannot.)
          linkifyTyped(ed, true);
          enterHandled = splitAtCaret(ed);
          if (!enterHandled) return false;
        });
        if (enterHandled) e.preventDefault();
        return;
      }
      // Shift+Enter (and a phone keyboard's equivalent): a soft line break.
      if (type === "insertLineBreak") {
        var broke = false;
        ed.command(function () {
          broke = softBreak(ed);
          if (!broke) return false;
        });
        if (broke) e.preventDefault();
        return;
      }
      // Backspace / Delete at the edge of a block: the Notion ladder. Anything
      // that is not "caret collapsed at a block edge" is the browser's own.
      if (type === "deleteContentBackward" || type === "deleteContentForward") {
        var edgeHandled = false;
        ed.command(function () {
          edgeHandled = type === "deleteContentBackward" ? backspaceKey(ed) : deleteKey(ed);
          if (!edgeHandled) return false;
        });
        if (edgeHandled) e.preventDefault();
        return;
      }
      // Typing into a to-do whose caret sits before the checkbox writes the
      // text OUTSIDE the item -- it lands to the left of the box, where no
      // markdown can represent it. The caret gets there by tapping the left
      // edge of the line, which on a phone is most of the tap target.
      if (e.inputType.indexOf("insert") === 0) keepCaretPastCheckbox(ed);
    });

    el.addEventListener("keydown", function (e) {
      var menu = ed.root.querySelector(".note-slash");
      if (menu) {
        var items = menuItems(menu);
        var active = menu.querySelector(".is-active");
        var index = items.indexOf(active);
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          var next = items[(index + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length];
          if (active) active.classList.remove("is-active");
          if (next) next.classList.add("is-active");
          return;
        }
        if (e.key === "Enter" || e.key === "Tab") {
          e.preventDefault();
          if (active) chooseBlock(ed, active.dataset.block);
          return;
        }
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeMenu(ed); return; }
      }

      // Same ↑↓/Enter/Tab/Esc ladder for the @/# autocomplete popover
      // (slice 9E) -- see acTriggerInfo's own comment on why it is a
      // separate element from the "/" menu above rather than a second mode
      // of it.
      var acMenu = ed.root.querySelector(".note-autocomplete");
      if (acMenu) {
        var acItems = acMenuItems(acMenu);
        var acActive = acMenu.querySelector(".is-active");
        var acIndex = acItems.indexOf(acActive);
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          var acNext = acItems[(acIndex + (e.key === "ArrowDown" ? 1 : acItems.length - 1)) % acItems.length];
          if (acActive) acActive.classList.remove("is-active");
          if (acNext) acNext.classList.add("is-active");
          return;
        }
        if (e.key === "Enter" || e.key === "Tab") {
          e.preventDefault();
          if (acActive) acPick(ed, acActive);
          return;
        }
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeAutocomplete(ed); return; }
      }

      // Enter is handled in beforeinput instead -- see the comment there.
      // Two handlers would each split the block and one Enter would make two.
      // The exceptions are the keys a browser may not report through
      // beforeinput at all, which a hardware keyboard still sends here:
      //  - Backspace/Delete at the very start/end of the editable: WebKit
      //    fires no beforeinput when it thinks there is nothing to delete, so
      //    a heading or bullet at the top of a note never reached the ladder.
      //  - Shift+Enter: WebKit (as driven by Playwright) reports it as a plain
      //    insertParagraph, with the Shift visible only here.
      // Both call the same functions the beforeinput path does, and a key
      // handled here is preventDefault-ed, so beforeinput never double-runs it.
      if (!e.ctrlKey && !e.metaKey && !e.altKey && !e.isComposing && !ed.composing) {
        if ((e.key === "Backspace" || e.key === "Delete") && !e.shiftKey) {
          var keyHandled = false;
          ed.command(function () {
            keyHandled = e.key === "Backspace" ? backspaceKey(ed) : deleteKey(ed);
            if (!keyHandled) return false;
          });
          if (keyHandled) { e.preventDefault(); return; }
        }
        if (e.key === "Enter" && e.shiftKey) {
          var softHandled = false;
          ed.command(function () {
            softHandled = softBreak(ed);
            if (!softHandled) return false;
          });
          if (softHandled) { e.preventDefault(); return; }
        }
      }

      if ((e.metaKey || e.ctrlKey) && !e.altKey) {
        var key = e.key.toLowerCase();
        if (key === "b") { e.preventDefault(); ed.command(function () { ensureBlock(ed); CMD.bold(ed); }); return; }
        if (key === "i") { e.preventDefault(); ed.command(function () { ensureBlock(ed); CMD.italic(ed); }); return; }
        // Ctrl+A inside a code block selects THE BLOCK, the way every code
        // editor scopes it -- select-all from inside a snippet means "this
        // snippet", almost never "this snippet plus the note around it".
        // Pressing it AGAIN widens to the whole note: the selection already
        // covers the block, so the second press means the bigger thing.
        if (key === "a" && selectCodeBlock(ed)) { e.preventDefault(); return; }
        // Markdown has no underline. Left alone, the browser's own Ctrl+U makes
        // a <u> that looks underlined until the save, at which point the
        // serializer -- with nowhere to put it -- drops it. Refusing the
        // command is honest; formatting that disappears on save is not.
        if (key === "u") { e.preventDefault(); return; }
      }

      // ArrowDown on the LAST line of a code block that ends the note (or
      // sits with nothing editable after it) has nowhere the browser's own
      // caret movement can go -- a <pre> at the end left no way to arrow
      // past it either, the same "no way out" exitEmptyCode fixes for
      // Enter. Only when there is genuinely nothing after: a real next
      // block is left alone, so ordinary ArrowDown into it still works.
      if (e.key === "ArrowDown") {
        var pre = closestIn(ed.el, "pre");
        if (pre && !pre.nextElementSibling) {
          var offset = caretOffsetIn(pre);
          var text = blockTextOf(pre);
          if (offset !== null && offset > text.lastIndexOf("\n")) {
            e.preventDefault();
            insertParagraphAfterBlock(ed, pre);
            return;
          }
        }
      }

      if (e.key === "Tab") {
        e.preventDefault();   // never let Tab escape the editor to the next field
        // In a table, Tab is how you get to the next cell -- which is what it
        // does in every table anybody has ever used, and what indenting a cell
        // instead would be actively surprising about. Checked first, so the
        // list behaviour is untouched everywhere else.
        if (moveCell(ed, e.shiftKey)) return;
        // In a code block Tab is two spaces (Shift+Tab does nothing); in a list
        // item it nests / unnests one level; everywhere else Notion ignores it,
        // so it does nothing -- but never leaves the editor (preventDefault above).
        if (closestIn(el, "pre")) {
          if (!e.shiftKey) exec("insertText", "  ");
          return;
        }
        ed.command(function () {
          var moved = e.shiftKey ? outdentBlock(el) : indentBlock(el);
          if (!moved) return false;
        });
      }
    });

    // Shortcuts, in capture phase with stopPropagation so nothing else on the
    // page (the browser's own undo, other handlers) ever sees them -- see
    // editorShortcut. palette.js's document-level Ctrl+K additionally stands
    // aside while focus is inside an editable.
    el.addEventListener("keydown", function (e) {
      if (e.isComposing || ed.composing) return;
      var mod = e.ctrlKey || e.metaKey;
      var k = (e.key || "").toLowerCase();
      var handled = false;
      if (mod && !e.altKey && k === "z") {
        if (e.shiftKey) histRedo(); else histUndo();
        handled = true;
      } else if (mod && !e.altKey && !e.shiftKey && k === "y") {
        histRedo();
        handled = true;
      } else {
        handled = editorShortcut(ed, e);
      }
      if (handled) { e.preventDefault(); e.stopPropagation(); }
    }, true);

    // The row/column commands live in the context menu, which is a separate
    // component with no idea which editor it is over. It dispatches on the
    // cell; this catches it on the way up. Same shape as the body-tags event,
    // and for the same reason -- the two are wired independently.
    el.addEventListener("lifedash:table-edit", function (e) {
      tableEdit(ed, (e.detail || {}).what);
    });

    el.addEventListener("paste", function (e) {
      if (imageFromClipboard(ed, e)) return;
      e.preventDefault();
      ed.beforeStructuralChange();

      var data = e.clipboardData || window.clipboardData;
      if (!data || !data.getData) return;
      var plain = data.getData("text/plain") || "";

      // Word, Google Docs and Excel all put HTML on the clipboard alongside
      // the text. It is NOT sanitised and never becomes DOM: it is read into
      // markdown (paste_markdown.js) and rendered by the server, so it arrives
      // through the same door a note written over the API does. See the long
      // note at the top of that file.
      var html = data.getData("text/html") || "";

      // Not in a code block -- which holds literal text, so pasted formatting
      // is exactly what must not be interpreted -- and not in a table cell,
      // which cannot hold blocks.
      var literal = closestIn(ed.el, "pre") || caretCell();

      if (html && !literal && window.lifedashPasteMarkdown) {
        var markdown = "";
        try {
          markdown = window.lifedashPasteMarkdown.htmlToMarkdown(html);
        } catch (err) {
          markdown = "";
        }
        // Nothing gained means nothing to pay for: if the markdown is just the
        // text again, the plain path below does the same job without a round
        // trip to the server.
        if (markdown && markdown.trim() !== plain.trim()) {
          pasteRendered(ed, markdown, plain);
          return;
        }
      }

      if (plain && linkSelectionWith(ed, plain)) { ed.changed(); return; }
      if (plain) pasteText(ed, plain);
      ed.changed();
    });

    // A checkbox inside a contenteditable doesn't reliably fire change, and
    // the serializer reads .checked, so catch the click too.
    el.addEventListener("click", function (e) {
      if (e.target.matches && e.target.matches('input[type="checkbox"]')) {
        setTimeout(ed.changed, 0);
      }
    });
    el.addEventListener("change", function (e) {
      if (e.target.matches && e.target.matches('input[type="checkbox"]')) ed.changed();
    });

    if (ed.fileInput) {
      ed.fileInput.addEventListener("change", function () {
        var chosen = ed.fileInput.files;
        if (chosen && chosen.length) {
          // Back to where the caret was BEFORE the picker took the focus --
          // not to the end of the note, which is where it had been landing.
          restoreCaret(ed);
          // Routed through the same queue a drop uses, so picking five files
          // from the dialog behaves exactly like dropping five files.
          uploadDropped(ed, Array.prototype.map.call(chosen, function (f) {
            return { file: f };
          }));
        }
        ed.fileInput.value = "";
      });
    }

    ["dragover", "dragenter"].forEach(function (name) {
      ed.root.addEventListener(name, function (e) {
        if (e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types, "Files") !== -1) {
          e.preventDefault();
          ed.root.classList.add("is-dropping");
        }
      });
    });
    ["dragleave", "dragend"].forEach(function (name) {
      ed.root.addEventListener(name, function () { ed.root.classList.remove("is-dropping"); });
    });
    ed.root.addEventListener("drop", function (e) {
      if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
      e.preventDefault();
      ed.root.classList.remove("is-dropping");
      ensureCaret(el);

      // The DataTransferItemList is emptied the moment this event finishes
      // dispatching, so every entry has to be pulled out SYNCHRONOUSLY here.
      // Anything read after the first await is null, and the failure looks
      // like "folders don't work" rather than like a bug.
      var items = [];
      var dtItems = e.dataTransfer.items;
      if (dtItems && dtItems.length && dtItems[0].webkitGetAsEntry) {
        for (var i = 0; i < dtItems.length; i++) {
          var entry = dtItems[i].webkitGetAsEntry();
          if (entry) items.push({ entry: entry });
        }
      }
      if (!items.length) {
        Array.prototype.forEach.call(e.dataTransfer.files, function (file) {
          items.push({ file: file });
        });
      }
      uploadDropped(ed, items);
    });

    // Self-cancelling. The wall is replaced wholesale after every write, so the
    // editor this closes over is thrown away and a new one wired in its place;
    // a listener that just kept testing a detached element would accumulate one
    // per save for as long as the page stayed open.
    function closeMenuOutside(e) {
      if (!ed.root.isConnected) {
        document.removeEventListener("click", closeMenuOutside);
        return;
      }
      if (!ed.root.contains(e.target)) { closeMenu(ed); closeAutocomplete(ed); }
    }
    document.addEventListener("click", closeMenuOutside);

    markEmpty(ed);
    // The listeners above are what make this element an editor; before they
    // exist, keys fall through to the browser's own contenteditable handling
    // and none of the to-do behavior is there yet. The attribute says the
    // wiring is done -- it is what the WebKit checks in tools/webkit wait
    // for, because automation CAN press Enter inside that gap (a settle tick
    // of ~20ms) and a human never will.
    el.setAttribute("data-note-editor-ready", "1");
    return ed;
  }

  // Every write to a note answers with the whole wall re-rendered, so every
  // write has to say which wall: the one the person is looking at, in the
  // view they are in, filtered the way they filtered it. Four bare hidden
  // inputs at the top of #notes-wall (notes_body.html, no form around them
  // since the composer that used to own them is gone) are where that state
  // lives -- they are re-rendered with it on each swap.
  //
  // `archived` and `shelf` joined `tag`/`q` here for "open a note
  // from the Archive, close it, and the tiles are the live wall while the
  // header still says Archive". They are the same KIND of fact as the other
  // two -- which wall this is -- and the only reason they were ever read
  // somewhere else (refreshWall used to sniff location.search for
  // archived=1, and nothing looked for shelf at all) is that the inputs were
  // rendered on the live wall only.
  var WALL_FILTERS = ["tag", "q", "archived", "shelf"];

  function addWallFilters(params) {
    var wall = document.getElementById("notes-wall");
    WALL_FILTERS.forEach(function (name) {
      var input = wall ? wall.querySelector('input[name="' + name + '"]') : null;
      params.set(name, input ? input.value : "");
    });
    return params;
  }

  // The doc adapter (slice 6D): wirePanel used to hardcode every endpoint as
  // "/ui/notes/" + noteId + "...", which is what a note is but not what a
  // post is. The panel now carries its own base URL and kind on the DOM
  // (data-doc-base, data-doc-kind -- see note_editor_modal.html and the post
  // editor partials), and every URL wirePanel builds goes through here
  // instead of concatenating "/ui/notes/" itself. data-doc-base falls back
  // to the note shape when it's missing so nothing that predates this slice
  // (a stray cached fragment, a test fixture) breaks.
  function docBase(panel) {
    return panel.dataset.docBase || "/ui/notes/" + panel.dataset.noteId;
  }
  function docKind(panel) {
    return panel.dataset.docKind || "note";
  }
  function docUrl(panel, suffix) {
    return docBase(panel) + suffix;
  }

  // docKind's OTHER half of the design: wirePanel (the note modal) is where
  // the URL-building above earns its keep, but a post never opens in that
  // modal at all -- the composer, reply box and edit-in-place box are their
  // own small surfaces (wirePostRich, below), built directly on makeEditor.
  // A post therefore gets none of wirePanel's autosave/collab/colour/pin/
  // reminder/template machinery for free: that machinery is simply never
  // called for it, which is a plainer way to get "posts don't have this"
  // than threading a feature table through every one of those call sites for
  // a kind that never reaches them.

  // The posts editor (slice 6D): a small surface -- composer, reply box,
  // edit-in-place -- built straight on makeEditor + toolbar(), no note-modal
  // chrome around it. Every one of them is the same shape in the DOM
  // (note_fields.html's rich_body macro: `.post-rich > [data-post-rich-input]
  // + [data-post-rich-hidden] + [data-post-rich-file]`), so this wires ALL of
  // them found under `scope` in one pass -- called once for the composer at
  // page load and again after every htmx swap that can introduce a fresh one
  // (a card's Edit toggle reveals a box that was in the DOM but unwired, a
  // wall swap brings back the composer itself). Idempotent via
  // data-post-rich-wired, the same guard wireAll uses for note tiles, since
  // an untouched box re-appears in every #posts-wall swap whether or not this
  // ran on it before.
  //
  // The hidden input is what htmx actually submits (name="body" on the
  // composer, matching every post route's existing Form(...) contract) --
  // makeEditor's onChange keeps it serialized-current on every edit, and this
  // also seeds it once up front, because an edit-in-place box opens already
  // holding real content that Save must submit even if nothing is typed.
  function wirePostRich(scope) {
    (scope || document).querySelectorAll("[data-post-rich]").forEach(function (rich) {
      if (rich.dataset.postRichWired === "1") return;
      rich.dataset.postRichWired = "1";
      var bodyEl = rich.querySelector("[data-post-rich-input]");
      var hidden = rich.querySelector("[data-post-rich-hidden]");
      if (!bodyEl || !hidden) return;
      var ed = makeEditor(bodyEl, {
        root: rich,
        fileInput: rich.querySelector("[data-post-rich-file]"),
        onChange: function (markdown) { hidden.value = markdown; },
      });
      hidden.value = serialize(bodyEl);
      rich.__lifedashPostEditor = ed;

      // Belt-and-suspenders for the bug report this exists to close: "a
      // reply loses its formatting" traced (see HOUSE_RULES) to three
      // candidates -- the hidden field not populated, the box never wired,
      // or the route stripping it. onChange already keeps `hidden` current
      // on every keystroke, so this should be a no-op in the normal case --
      // but a capture-phase submit listener costs nothing and forecloses
      // the "somehow the last edit never reached the hidden field" version
      // of that bug for good, independent of whatever caused it. Capture,
      // not bubble: htmx's own submit handling is what actually reads the
      // form's fields, and it listens on this same <form> in the bubble
      // phase, so this has to run first to matter at all.
      var form = rich.closest("form");
      if (form) {
        form.addEventListener("submit", function () {
          hidden.value = serialize(bodyEl);
        }, true);
      }
    });
  }

  // The last markup actually painted onto #notes-wall, so a refresh that
  // brings back exactly what is already on screen can be told apart from one
  // that has real news. Two callers (refreshWall's own poll-driven repaint
  // and the sync poller's apply()) fire this on a schedule that has nothing
  // to do with whether THIS viewer's wall changed -- another machine's
  // autosave moves notes_sync.js's stamp even when the note it touched isn't
  // visible under this device's own filters, and every 10s tick that lands
  // while nothing here moved was a full-DOM replace and a visible flash for
  // no reason at all.
  var lastWallHtml = null;

  // Anything that redraws the wall WITHOUT going through swapWall -- an
  // htmx action like archiving, filtering, or reordering -- invalidates the
  // cache: what's painted no longer matches what swapWall last painted, so
  // a later poll must not be skipped just because the server round-tripped
  // to markup swapWall happens to have seen before.
  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.target && e.target.closest && e.target.closest("#notes-wall")) {
      lastWallHtml = null;
    }
  });

  // Parses a wall response into a scratch container and applies it, rather
  // than assigning straight to `wall.outerHTML` (the shape every one of
  // this function's callers used before slice 16B) -- slice 16B's own OOB
  // tail (notes_badges_oob.html, appended by _notes_response after
  // notes_body.html) means `html` is no longer always ONE element's worth
  // of markup. `wall.outerHTML = html` would still have inserted every node
  // the string parses to, but as loose siblings dropped in wherever
  // #notes-wall used to sit -- never routed to the header spans they
  // actually carry an id and hx-swap-oob for, and left as a SECOND element
  // wearing an id (notes-shelved-count/notes-archived-count) already worn
  // by the real one in the header. pulse.js's own apply() solves the same
  // problem the same way for Posts/Projects: replace the wall itself, then
  // walk whatever is left over for `hx-swap-oob` and route each one to its
  // real target by id.
  //
  // Exposed on window.lifedashNotes (below) rather than kept private to
  // this IIFE: the checkbox-task toggle, the drag reorder poster and the
  // tile file-drop handler (all further down this file, in their own
  // IIFEs) each POST to a route that also goes through _notes_response and
  // each used to do this same `wall.outerHTML = html` swap inline -- one
  // implementation shared four ways is one place to have this bug instead
  // of four.
  function applyWallHtml(wall, html) {
    var tmp = document.createElement("div");
    tmp.innerHTML = html;
    var fresh = tmp.querySelector("#notes-wall");
    if (!fresh) return;
    wall.replaceWith(fresh);
    if (window.htmx) window.htmx.process(fresh);
    document.body.dispatchEvent(new Event("htmx:afterSettle"));
    // Snapshot first: tmp.children is a LIVE collection and replaceWith()
    // below moves nodes out of it as it goes, so iterating it directly would
    // skip every second sibling once a response carries more than one OOB
    // fragment (this one carries exactly two, the Archive and Trash spans).
    Array.prototype.slice.call(tmp.children).forEach(function (node) {
      if (!node.hasAttribute || !node.hasAttribute("hx-swap-oob") || !node.id) return;
      var target2 = document.getElementById(node.id);
      if (!target2) return;
      target2.replaceWith(node);
      if (window.htmx) window.htmx.process(node);
    });
  }

  function swapWall(html) {
    var wall = document.getElementById("notes-wall");
    if (!wall) return;
    if (html === lastWallHtml) return;   // nothing changed for this viewer
    lastWallHtml = html;
    // A full outerHTML replace throws away the browser's own scroll anchor,
    // and on a wall taller than the window that reads as "the page jumped"
    // -- worst while actually scrolling, when a poll landing mid-gesture used
    // to yank the viewport back to wherever the fresh markup happened to put
    // it. Restored twice: once right after the swap (covers the synchronous
    // case) and once more a frame later, after the masonry pass below has
    // had a chance to change the document's height. Only refreshWall's own
    // poll-driven callers need this -- the other three applyWallHtml callers
    // are a direct response to something the user just clicked right there
    // on the wall, where the browser's own scroll position is already
    // exactly where it should be.
    var scrollY = window.scrollY || window.pageYOffset || 0;
    applyWallHtml(wall, html);
    window.scrollTo(0, scrollY);
    window.requestAnimationFrame(function () { window.scrollTo(0, scrollY); });
  }

  // The wall as the server has it NOW. A GET, because this asks for current
  // state rather than reporting the result of a write.
  //
  // Two callers, and one copy on purpose: the editor when a save failed or
  // lost the response-ordering race, and the sync poller when another machine
  // wrote something. A second implementation is a second place to forget the
  // filters, and forgetting them dumps you out of a #tag view into every note
  // you have ever written.
  function refreshWall() {
    if (!document.getElementById("notes-wall")) return Promise.resolve();
    // Which wall this page IS rides along in addWallFilters' own four
    // inputs now (archived/shelf among them), so there is nothing left for
    // this to sniff off location.search -- and one fewer place to forget the
    // Archive, which is exactly how "close a note and you're back
    // on the live wall" survived the Trash-only version of that sniff.
    var params = addWallFilters(new URLSearchParams());
    return fetch("/ui/notes/wall?" + params.toString(), {
      headers: { "HX-Request": "true" },
    })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      .then(swapWall)
      // Silent. A failed refresh leaves a stale tile, which is what we already
      // had; blanking the wall over it would be worse than the bug.
      .catch(function () {});
  }

  // ----------------------------------------------------------------- modal

  // On a phone the panel IS the screen, and everything below is about keeping
  // it that way. All of it is gated on that width: on a desktop the modal is a
  // box floating over a page that is allowed to behave like a page.
  var PHONE = "(max-width: 640px)";
  function onPhone() {
    return window.matchMedia && window.matchMedia(PHONE).matches;
  }

  // Freeze the page underneath. overscroll-behavior stops a scroll INSIDE the
  // note from continuing into the wall, but it says nothing about a gesture
  // that starts on the panel's own padding, and iOS will happily scroll the
  // document behind a fixed overlay -- "scrolling in a note scrolls the notes
  // in the background". Fixing the body is the only thing that actually holds
  // it still; the offset is kept so the wall is where it was on the way out.
  // Every width, not just phones. A desktop note is a box over a page, but the
  // page underneath is still a page: reaching the end of a long note handed the
  // rest of the gesture to the wall, which then scrolled behind the thing you
  // were reading.
  var lockedAt = null;
  function lockPage() {
    if (lockedAt !== null) return;
    lockedAt = window.scrollY || window.pageYOffset || 0;
    // Fixing the body takes the document scrollbar away with it, and the width
    // it was occupying is width the page immediately spreads into -- the note
    // jumps sideways as it opens. Hand that width back as padding for exactly
    // as long as the lock lasts. Nothing to hand back where scrollbars are
    // drawn over the content, which is every phone and most Macs.
    var bar = window.innerWidth - document.documentElement.clientWidth;
    if (bar > 0) document.body.style.paddingRight = bar + "px";
    document.body.style.position = "fixed";
    document.body.style.top = -lockedAt + "px";
    document.body.style.left = "0";
    document.body.style.right = "0";
    document.body.style.width = "100%";
  }

  function unlockPage() {
    if (lockedAt === null) return;
    document.body.style.position = "";
    document.body.style.top = "";
    document.body.style.left = "";
    document.body.style.right = "";
    document.body.style.width = "";
    document.body.style.paddingRight = "";
    window.scrollTo(0, lockedAt);
    lockedAt = null;
  }

  // A software keyboard does not resize the window, it covers it. Only
  // visualViewport knows the difference, so the panel is sized from that
  // instead of from a viewport height that includes the part under the keys --
  // which is what left a long note scrolling to places you could not see.
  function fitToViewport(modal, panel) {
    var vv = window.visualViewport;
    if (!vv) return function () {};
    function fit() {
      if (!panel.isConnected) return;
      if (!onPhone()) {
        panel.style.removeProperty("--note-vh");
        modal.style.transform = "";
        return;
      }
      panel.style.setProperty("--note-vh", Math.round(vv.height) + "px");
      // The keyboard can also push the visual viewport DOWN the page, and a
      // fixed overlay stays with the layout viewport rather than following it.
      modal.style.transform = vv.offsetTop ? "translateY(" + vv.offsetTop + "px)" : "";
    }
    fit();
    vv.addEventListener("resize", fit);
    vv.addEventListener("scroll", fit);
    return function () {
      vv.removeEventListener("resize", fit);
      vv.removeEventListener("scroll", fit);
    };
  }

  function closeModal(modal, panel) {
    // Announce BEFORE the node goes: a listener that removes itself on this
    // event cannot hear it once the element has been thrown away, and a
    // document-level listener left behind by every note ever opened is a leak
    // that only shows up after an hour of use.
    //
    // On the PANEL, not `modal` -- split view (phase 86) can share one
    // backdrop between two panels, and only the panel that is actually
    // closing should hear about it. collab.js's own cleanup listens on the
    // panel for the same reason (see its wirePanel).
    panel = panel || modal.querySelector(".note-modal-panel");
    if (panel) panel.dispatchEvent(new CustomEvent("lifedash:modal-gone"));
    if (modal.parentNode) modal.parentNode.innerHTML = "";
    unlockPage();
    // A deep link (?note= / ?item=) opened this editor; drop it once no editor
    // is left, or a refresh reopens the note that was just closed.
    if (!document.querySelector(".note-modal-panel")) {
      var u = new URL(window.location.href);
      if (u.searchParams.has("note") || u.searchParams.has("item")) {
        u.searchParams.delete("note");
        u.searchParams.delete("item");
        window.history.replaceState(window.history.state, "", u.pathname + u.search + u.hash);
      }
    }
  }

  // One editor instance -- autosave, colour, reminder, history, duplicate,
  // template, delete, Close and the discard-empty leave() path -- for ONE
  // `.note-modal-panel`. Used to be inlined in wireModal; pulled out for
  // split view (phase 86), where two of these can share a single backdrop
  // and nothing in here may assume it is the only one.
  //
  // `opts` is a plain object the CALLER keeps a reference to (see wireModal,
  // buildSplitBackdrop's mountSplitPanel, movePanelTo and movePanelToFull
  // below). closePanel() and onReopen() are read off it at call time inside
  // leave()/reopen(), not captured once -- so moving a panel between full
  // and split just repoints the two functions on the SAME opts object
  // rather than re-wiring the panel a second time. This function itself
  // never looks past the panel it was handed: every element it needs lives
  // inside `.note-modal-panel`, never on the shared backdrop.
  function wirePanel(panel, opts) {
    var noteId = panel.dataset.noteId;
    var titleEl = panel.querySelector("[data-note-modal-title]");
    var bodyEl = panel.querySelector("[data-note-modal-body]");
    var tagsHidden = panel.querySelector("[data-tag-input] input[type=hidden]");
    var status = panel.querySelector("[data-note-modal-status]");
    // Machine-readable twin of `status`'s own prose ("saving…" vs "edited …")
    // -- a real-browser check (tools/webkit) has no other way to learn "the
    // debounced autosave actually landed" that isn't a guessed sleep.
    // check_subbullet_flatten.mjs used to wait 1000ms past its last
    // keystroke and hope that covered AUTOSAVE_DELAY (800ms, see above) PLUS
    // a save request's own round trip -- flaky by construction the moment a
    // slow save pushed past that guess, which panel.dataset.saveState turns
    // into a `page.waitForFunction` a check can await deterministically
    // instead. "saved" is the ONLY state that means "safe to read back over
    // the API" -- everything before or during a write (freshly opened,
    // typing, in flight, even a failed one) is "pending", not "saved".
    panel.dataset.saveState = "saved";
    // Slice 17A: the status line moved into the "..." menu (the owner's own
    // request: "put the note number and the last edited in there"), so its
    // text now always carries the note's own address ("#47 · ...") rather
    // than standing alone the way it did in the old header. Every one of
    // this file's `status.textContent = "..."` writes goes through here now.
    function setStatus(text) {
      if (status && status.isConnected) status.textContent = "#" + noteId + " · " + text;
    }
    // Same thresholds and wording as the server's own relative_time filter
    // (app/templating.py) -- the menu's "#47 · edited ..." line is rendered
    // with that filter on page load, and this is what keeps it fresh after
    // an autosave without a round trip back to the server just to reformat
    // a timestamp we already have.
    function formatAgo(iso) {
      var secs = (Date.now() - new Date(iso).getTime()) / 1000;
      if (!(secs >= 0)) secs = 0;   // clock skew or a malformed stamp: never negative
      if (secs < 60) return "just now";
      if (secs < 3600) return Math.floor(secs / 60) + "m ago";
      if (secs < 86400) return Math.floor(secs / 3600) + "h ago";
      return Math.floor(secs / 86400) + "d ago";
    }
    function paintEdited(iso) {
      setStatus("edited " + formatAgo(iso));
    }
    var timer = null;
    // The most recent wall HTML an autosave returned, applied when the note
    // closes. See flush().
    var pendingWall = null;
    var inFlight = null;
    var saveBusy = false;
    var queuedSave = null;
    // Which write pendingWall came from. Responses can land out of order --
    // two saves in flight and a slow first one meant the wall was rebuilt from
    // the OLDER response, so the tile came back missing the edit that came
    // after it. Ordering by the write that was SENT, not by the one that
    // answered, is the whole of the fix.
    var writeSeq = 0;
    var walledSeq = -1;
    // What the server said this note was when we opened it, kept current from
    // the HX-Note-Updated header of every save that lands.
    var baseUpdated = panel.dataset.noteUpdated || "";
    var overrideOnce = false;
    // Set while a conflict is on screen: autosave stops rather than retrying
    // into a 409 every 800ms until somebody chooses.
    var conflicted = false;

    // Put the wall back in step with what was just written. Called once, on the
    // way out, so an edit is still reflected the moment the note is closed.
    function applyPendingWall() {
      var html = pendingWall;
      pendingWall = null;
      if (!html) {
        // Nothing held, but something WAS written during this note's life --
        // the last save failed, or its response is the one that lost the
        // ordering race above. Either way the tile behind us is stale and we
        // know it, so ask for the wall rather than leaving a preview that
        // disagrees with the note it came from.
        if (writeSeq > 0) refreshWall();
        return;
      }
      swapWall(html);
    }

    // The colour picker. Deliberately NOT htmx: htmx would swap the wall on the
    // response, which is behind the open note and cannot be seen, and leave the
    // panel you ARE looking at the colour it was. Picking a colour has to show
    // you the colour, now -- so the panel is repainted locally on the click and
    // the write goes out behind it, exactly like the tile's checkbox does.
    function wireColorPicker() {
      var pick = panel.querySelector("[data-note-color-pick]");
      if (!pick) return;
      pick.addEventListener("click", function (e) {
        var dot = e.target.closest("[data-note-color]");
        if (!dot) return;
        var colour = dot.dataset.noteColor;

        pick.querySelectorAll("[data-note-color]").forEach(function (other) {
          other.classList.toggle("is-on", other === dot);
        });
        panel.className = panel.className
          .split(/\s+/)
          .filter(function (name) { return name.indexOf("note-color-") !== 0; })
          .join(" ");
        if (colour) panel.classList.add("note-color-" + colour);

        var payload = new URLSearchParams({ color: colour });
        addWallFilters(payload);
        // The wall it answers with is held like an autosave's and applied on
        // the way out, for the same reason: relaying out every tile underneath
        // an open note is what threw the page to the top on a phone.
        var seq = ++writeSeq;
        inFlight = fetch(docUrl(panel, "/color"), {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded",
            "HX-Request": "true",
          },
          body: payload,
        })
          .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
          .then(function (html) {
            if (seq < walledSeq) return;   // a newer write already answered
            walledSeq = seq;
            pendingWall = html;
          })
          .catch(function () {
            setStatus("Couldn't save");
          });
      });
    }

    // The reminder popover. Unlike the colour picker above, a time is not a
    // one-click choice -- it needs a real input -- so this opens a small box
    // instead of writing straight from the click. Same anchored-popover shape
    // as confirmRemoval's .attach-pop (placeAttachPopover is shared with it,
    // defined once near the top of this file), for the same reason: the
    // decision belongs where the click happened, not in a bar across the
    // bottom of the panel.
    function wireReminder() {
      var button = panel.querySelector("[data-note-remind]");
      if (!button) return;

      // Repaints the chip locally, the same instant-feedback move
      // wireColorPicker uses -- the write goes out behind it, and the wall
      // underneath (which nobody can see behind an open note anyway) picks
      // up the change the way every other write here does, via pendingWall.
      function paint(iso) {
        button.dataset.remindAt = iso || "";
        button.classList.toggle("is-active", !!iso);
        if (!iso) {
          button.textContent = "Remind me";
          button.title = "Remind me about this note";
          return;
        }
        var d = new Date(iso);
        var text = isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, {
          weekday: "short", month: "short", day: "numeric",
          hour: "numeric", minute: "2-digit",
        });
        button.textContent = "\u23F0 " + text;
        button.title = "Change or clear this reminder";
      }

      function write(value) {
        // value is either an ISO string to set or "" to clear. Clearing posts
        // its own remind_clear flag rather than an empty remind_at -- FastAPI
        // cannot tell an explicitly-empty form field apart from one that was
        // never sent for an Optional[str] parameter, so an empty remind_at
        // here would land indistinguishable, server-side, from a plain
        // autosave that never mentions the reminder at all (see ui.py's
        // ui_edit_note). Either way this never sends BOTH remind_at and
        // remind_clear, and a plain autosave sends NEITHER, so the two can
        // never collide.
        var payload = new URLSearchParams(
          value ? { remind_at: value } : { remind_clear: "1" }
        );
        addWallFilters(payload);
        var seq = ++writeSeq;
        inFlight = fetch(docUrl(panel, "/edit"), {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded",
            "HX-Request": "true",
          },
          body: payload,
        })
          .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
          .then(function (html) {
            if (seq < walledSeq) return;
            walledSeq = seq;
            pendingWall = html;
          })
          .catch(function () {
            setStatus("Couldn't save");
          });
      }

      button.addEventListener("click", function () {
        var existing = panel.querySelector(".remind-pop");
        if (existing) existing.remove();

        var box = document.createElement("div");
        box.className = "remind-pop";
        box.setAttribute("role", "dialog");
        box.innerHTML =
          '<input type="datetime-local" class="remind-pop-input">' +
          '<div class="remind-pop-actions">' +
          '<button type="button" class="btn btn-secondary" data-remind-clear>Clear</button>' +
          '<button type="button" class="btn btn-primary" data-remind-set>Set</button>' +
          "</div>";

        // datetime-local reads and writes LOCAL wall-clock time with no
        // timezone of its own -- what is stored and posted is a UTC ISO
        // string, so the current value (if any) has to be converted down to
        // local before it can prefill the input, mirroring the conversion
        // the other direction in the Set handler below.
        var input = box.querySelector(".remind-pop-input");
        var current = button.dataset.remindAt || "";
        if (current) {
          var cur = new Date(current);
          if (!isNaN(cur.getTime())) {
            var pad = function (n) { return (n < 10 ? "0" : "") + n; };
            input.value = cur.getFullYear() + "-" + pad(cur.getMonth() + 1) + "-"
              + pad(cur.getDate()) + "T" + pad(cur.getHours()) + ":" + pad(cur.getMinutes());
          }
        }

        // Capture phase, same reason confirmRemoval's own Escape listener
        // uses it: the note modal's onEscape is already listening on
        // `document`, added long before this popover ever opens, and a
        // same-target bubble-phase listener added now would always lose that
        // race and let Escape close the whole note instead of just this box.
        function cleanup() {
          document.removeEventListener("keydown", onKey, true);
          document.removeEventListener("click", onOutside);
          window.removeEventListener("scroll", onScroll, true);
        }
        function close() { cleanup(); box.remove(); }
        function onKey(e) {
          if (!box.isConnected) { cleanup(); return; }
          if (e.key !== "Escape") return;
          e.preventDefault(); e.stopPropagation();
          close();
        }
        function onOutside(e) {
          if (!box.isConnected) { cleanup(); return; }
          if (box.contains(e.target) || e.target === button) return;
          close();
        }
        function onScroll() {
          if (!box.isConnected) { cleanup(); return; }
          close();
        }

        box.querySelector("[data-remind-set]").addEventListener("click", function () {
          if (!input.value) { close(); return; }
          var iso = new Date(input.value).toISOString();
          paint(iso);
          close();
          write(iso);
        });
        box.querySelector("[data-remind-clear]").addEventListener("click", function () {
          paint("");
          close();
          write("");
        });

        document.addEventListener("keydown", onKey, true);
        window.addEventListener("scroll", onScroll, true);
        // Next tick, not now -- see confirmRemoval's identical comment above:
        // this popover is itself opening from a click still bubbling toward
        // document, and wiring onOutside immediately would close it on that
        // same click the instant it appears.
        setTimeout(function () { document.addEventListener("click", onOutside); }, 0);

        placeAttachPopover(panel, button.getBoundingClientRect(), box);
        input.focus();
      });
    }

    // Returns the write, so closing can wait for the last one to land before
    // refreshing the wall from it.
    function flush() {
      // Collab has joined this note (see collab.js) and OWNS the write from
      // here -- this is autosave standing down, not a second save path
      // racing it. The event is what wakes collab's own ~300ms debounce
      // instead of it waiting out the full ~1.2s cadence, so a keystroke
      // still reads as "saved" about as fast as the old /edit round trip did.
      // inFlight is returned rather than a fresh promise so a caller already
      // waiting on the LAST plain save (leave(), mid-close) still resolves
      // instead of hanging on a write that is never going to happen.
      if (panel.dataset.collab === "1") {
        document.dispatchEvent(new CustomEvent("lifedash:collab-dirty"));
        return inFlight;
      }
      if (timer) { clearTimeout(timer); timer = null; }
      // One /edit in the air at a time. A second POST sent before the first
      // answered carried the OLD base_updated_at and got a 409 for the user's
      // own edit. Chain behind the in-flight one so it reads the fresh stamp
      // (and the latest body) at the moment it is actually sent.
      if (saveBusy) {
        if (!queuedSave) {
          queuedSave = Promise.resolve(inFlight).then(runQueuedSave, runQueuedSave);
        }
        return queuedSave;
      }
      return writeNow();
    }

    function runQueuedSave() {
      queuedSave = null;
      if (conflicted) return inFlight;
      return writeNow();
    }

    function writeNow() {
      var payload = new URLSearchParams({
        body: serialize(bodyEl),
        title: titleEl.value,
        tags: tagsHidden ? tagsHidden.value : "",
      });
      // What this editor believes it is writing on top of. The server refuses
      // the save if the note has moved on since -- the same note open on two
      // machines used to be last-writer-wins with no message, which is a
      // paragraph lost and nobody told.
      //
      // Deliberately omitted after "keep mine": a save with no claim is
      // trusted as it always was, and that is what turns the choice into an
      // override rather than a suggestion.
      if (baseUpdated && !overrideOnce) payload.set("base_updated_at", baseUpdated);
      overrideOnce = false;
      // The response IS the new wall, so it has to be built with the filters
      // the wall is currently showing. Posting empty ones handed back an
      // unfiltered wall, and closing a note you had opened from a #tag view
      // dumped you back into every note you have ever written.
      addWallFilters(payload);
      setStatus("saving…");
      panel.dataset.saveState = "pending";
      var seq = ++writeSeq;
      saveBusy = true;
      inFlight = fetch(docUrl(panel, "/edit"), {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
        body: payload,
      })
        .then(function (r) {
          // 409 is not a failure to save, it is a refusal to overwrite. It
          // gets its own path because "Couldn't save" would be a lie, and
          // because retrying it is exactly the wrong thing to do.
          if (r.status === 409) {
            showConflict();
            return null;
          }
          if (!r.ok) return Promise.reject(new Error(r.status));
          var stamp = r.headers.get("HX-Note-Updated");
          if (stamp) {
            baseUpdated = stamp;
            panel.dataset.noteUpdated = stamp;
          }
          return r.text();
        })
        .then(function (html) {
          if (html === null) return;
          // The write itself already landed on the server the instant `r.ok`
          // was true, above -- everything from here on is only about WHEN the
          // wall this response carries gets applied, which is a display
          // question, not a "did it save" one. Marking saveState here, ahead
          // of the walledSeq race below, is what lets a check that just typed
          // something wait for "saved" and then trust a read straight back
          // off the API, the same body this fetch's own request just sent.
          panel.dataset.saveState = "saved";
          // HOLD the new wall rather than swapping it in now.
          //
          // Rebuilding every tile on the page underneath an open note is what
          // made the screen jump to the top on a phone every time typing
          // paused: the document loses its height for an instant while the old
          // wall is gone, the scroll position is clamped to the new one, and
          // the caret goes with it. Nobody can read the wall behind an open
          // note anyway, so it is applied on close, once. Saving itself is
          // unaffected -- the write already happened above.
          //
          // Unless a newer write has already answered: responses are not
          // guaranteed to arrive in the order they were sent, and keeping the
          // newest RESPONSE rather than the newest WRITE rebuilt the tile from
          // a save that had since been superseded.
          if (seq < walledSeq) return;
          walledSeq = seq;
          pendingWall = html;
          paintEdited(baseUpdated);
        })
        .catch(function () {
          setStatus("Couldn't save");
        })
        .then(function () { saveBusy = false; });
      return inFlight;
    }

    // This note changed somewhere else, and we have edits of our own. Say so
    // and let the person decide -- never merge, and never quietly pick.
    //
    // Same on-page two-button shape as every other decision in this app: no
    // confirm() dialog, which is the browser's rather than ours, and no
    // auto-dismiss, because a question that disappears on its own is a
    // question that got answered by a timeout.
    function showConflict() {
      if (conflicted) return;
      conflicted = true;
      if (timer) { clearTimeout(timer); timer = null; }
      setStatus("Not saved");

      var bar = document.createElement("div");
      bar.className = "attach-confirm note-conflict";
      bar.setAttribute("data-note-conflict", "");
      bar.innerHTML =
        "<span>This note changed on another device.</span>" +
        '<span class="attach-confirm-note">Saving now would write over that' +
        " change, so nothing has been saved yet.</span>" +
        '<button type="button" class="btn btn-secondary" data-conflict-theirs>Load theirs</button>' +
        '<button type="button" class="btn btn-primary" data-conflict-mine>Keep mine</button>';

      // Keep mine: the next save goes without a claim, which is what the
      // server reads as an explicit override. One save only -- the one after
      // it is checked again, against the note this one creates.
      bar.querySelector("[data-conflict-mine]").addEventListener("click", function () {
        bar.remove();
        conflicted = false;
        overrideOnce = true;
        flush();
      });

      // Load theirs: throw away what is in this editor. It asks twice, because
      // it is the only control here that destroys work and it sits next to the
      // one that does the opposite.
      bar.querySelector("[data-conflict-theirs]").addEventListener("click", function (e) {
        var button = e.currentTarget;
        if (button.dataset.armed !== "1") {
          button.dataset.armed = "1";
          button.textContent = "Discard my edits?";
          return;
        }
        conflicted = false;
        reopen();
      });

      panel.querySelector(".note-modal-titlebar").insertAdjacentElement("afterend", bar);
    }

    // Re-fetch this note and swap it for the server's version. Simpler and
    // safer than patching the title and body in place: the modal is one
    // htmx response and re-wiring it is a path that already exists. It
    // destroys the caret, which is why nothing calls this while the editor
    // is focused or dirty except an explicit "load theirs".
    //
    // What "swap it" MEANS depends on where this panel is sitting -- a full
    // modal replaces its whole backdrop, same as always, but a split panel
    // has a sibling beside it that must not go with it. opts.onReopen(html)
    // is that difference, supplied by whoever wired this panel (wireModal,
    // or mountSplitPanel by way of movePanelTo).
    function reopen() {
      fetch(docUrl(panel, "/editing"), {
        method: "POST",
        headers: { "HX-Request": "true" },
      })
        .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
        .then(function (html) { opts.onReopen(html); })
        .catch(function () {
          setStatus("Couldn't reload");
        });
    }

    // Feature 3: "download all as a zip" only makes sense once there is more
    // than nothing to zip. Checked inside schedule() below -- which onChange
    // already calls on every keystroke via ed.changed(), not just on the
    // autosave debounce -- rather than a MutationObserver, because the
    // editor already runs a check on every edit and a second observer would
    // just be answering the same question a second way.
    var filesZip = panel.querySelector("[data-note-files-zip]");
    function updateFilesZipVisibility() {
      if (filesZip) filesZip.hidden = !bodyEl.querySelector("a.note-attachment");
    }

    function schedule() {
      updateFilesZipVisibility();
      // Nothing is written while a conflict is on screen. Retrying into a 409
      // every 800ms would spend the network on being told no, and would put
      // "Couldn't save" over a bar that is asking a question.
      if (conflicted) return;
      setStatus("saving…");
      panel.dataset.saveState = "pending";
      if (timer) clearTimeout(timer);
      timer = setTimeout(flush, AUTOSAVE_DELAY);
    }

    makeEditor(bodyEl, {
      root: panel,
      fileInput: panel.querySelector("[data-note-file]"),
      statusEl: status,
      onChange: schedule,
    });
    updateFilesZipVisibility();   // the note's STARTING body, before any edit
    if (filesZip) {
      filesZip.addEventListener("click", function () {
        window.location.href = docUrl(panel, "/files.zip");
      });
    }

    titleEl.addEventListener("input", schedule);
    // Enter in the title is "start writing": focus moves to the start of the
    // body, and nothing is inserted (the title is a single line). Not while an
    // IME is mid-composition -- there Enter commits the candidate instead.
    titleEl.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" || e.isComposing || e.shiftKey || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      bodyEl.focus();
      var first = bodyEl.firstElementChild;
      if (first && !first.matches(UNEDITABLE)) setCaretIn(first, 0);
      else ensureCaret(bodyEl);
    });
    // The third thing worth saving. The tag widget writes to this hidden input
    // and now says so; without this listener a tag added by clicking a chip
    // changed nothing the autosave was watching, and closing the note threw it
    // away. See write() in the tag widget below.
    if (tagsHidden) tagsHidden.addEventListener("input", schedule);
    wireColorPicker();
    wireReminder();

    // The phone behaviours: nothing moves behind the note, and the panel is
    // only ever as tall as what the keyboard leaves visible. (The header
    // scrolling away is pure CSS -- it is inside the scrolling area.) Both
    // are no-ops on a desktop.
    // Somebody wrote this note somewhere else. The poller found out; only the
    // editor can decide what to do about it, because only the editor knows
    // whether there is unsaved work in here.
    function onRemoteChange() {
      // Collab (collab.js) owns "somebody else wrote this" once it has
      // joined -- it is polling every ~1.2s with a real merge behind it,
      // where this path's only move is "reopen or ask", so the two would
      // otherwise fight over the same note every ten seconds.
      if (panel.dataset.collab === "1") return;
      if (conflicted) return;
      fetch("/api/v1/notes/" + noteId, { cache: "no-store" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (note) {
          if (!note || !note.updated_at) return;
          // Same ten-millisecond tolerance as the server's check, and for the
          // same reason -- see _note_moved_on in routers/ui.py. Wide enough to
          // absorb Date's truncation of microseconds, narrow enough that two
          // people saving inside the same second still counts as two people.
          var theirs = Date.parse(note.updated_at + (/[Zz+]|[+-]\d\d:\d\d$/.test(note.updated_at) ? "" : "Z"));
          var ours = Date.parse(baseUpdated + (/[Zz+]|[+-]\d\d:\d\d$/.test(baseUpdated) ? "" : "Z"));
          if (!theirs || !ours || theirs - ours <= 10) return;

          // Clean and not being typed in: just show what they wrote. Reopening
          // destroys the caret, which is exactly why it is gated on the caret
          // not being in here.
          var dirty = timer !== null;
          var focused = panel.contains(document.activeElement);
          if (!dirty && !focused) {
            reopen();
            return;
          }
          showConflict();
        })
        .catch(function () {});
    }
    document.addEventListener("lifedash:remote-change", onRemoteChange);
    // On the PANEL -- see closeModal's own comment on why this event fires
    // there and not on a `modal` that a split panel might be sharing with
    // another note entirely.
    panel.addEventListener("lifedash:modal-gone", function () {
      document.removeEventListener("lifedash:remote-change", onRemoteChange);
    });

    // Collab's own way of asking for the same bar: a merge it cannot make
    // safely (the push's claimed base fell out of the server's ring buffer)
    // is exactly the same question this bar already asks for a stale plain
    // save -- "this changed elsewhere, yours or theirs?" -- so it reuses the
    // bar rather than growing a second one. Scoped to the panel, not
    // document: collab.js dispatches it there, and the element goes with the
    // modal, so nothing needs an explicit removeEventListener the way the
    // document-level listener above does.
    panel.addEventListener("lifedash:collab-conflict", showConflict);

    // History. Opens the overlay defined above -- see its own comment for
    // the overlay shape and the Escape-race it shares with the file-viewer.
    // Closes the "..." menu FIRST (the owner's own wording for this item) rather
    // than leaving that to the generic menu IIFE's own after-the-fact
    // menuitem-click handler, so the history overlay never has a moment
    // where it and the menu are both visibly open at once.
    var historyButton = panel.querySelector("[data-note-modal-history]");
    if (historyButton) {
      historyButton.addEventListener("click", function () {
        var menuBtn = panel.querySelector("[data-note-modal-menu-btn]");
        var menuList = panel.querySelector("[data-note-modal-menu-list]");
        if (menuBtn) menuBtn.setAttribute("aria-expanded", "false");
        if (menuList) menuList.hidden = true;
        openHistoryViewer(noteId);
      });
    }

    // Duplicate, from inside the note. A quiet copy of what autosave has
    // already written -- same body, tags and colour -- landed by the server
    // at POST /ui/notes/{id}/duplicate, which answers with the same
    // HX-Redirect pattern every other write in this app uses (see
    // _post_redirect in ui.py); the browser is sent straight to the copy's
    // own /notes?note= URL, which opens it in the editor server-side. The
    // button is disabled the instant it is clicked, before the request even
    // goes out, so a double-click cannot mint two copies while the first is
    // still in flight.
    var dupButton = panel.querySelector("[data-note-modal-duplicate]");
    if (dupButton) {
      dupButton.addEventListener("click", function () {
        dupButton.disabled = true;
        // Wait for any pending or in-flight autosave to land first, so the
        // copy is made from what was just typed.
        var saved = (timer || saveBusy) ? flush() : null;
        Promise.resolve(saved)
          .then(function () {
            return fetch(docUrl(panel, "/duplicate"), {
              method: "POST",
              headers: { "HX-Request": "true" },
            });
          })
          .then(function (r) {
            if (!r.ok) return Promise.reject(new Error(r.status));
            var redirect = r.headers.get("HX-Redirect");
            if (redirect) window.location.href = redirect;
          })
          .catch(function () {
            dupButton.disabled = false;
            setStatus("Couldn't duplicate");
          });
      });
    }

    // Save as template / Remove from templates -- same family as Duplicate,
    // a decision about the note's content. The response is the wall (same
    // partial pin/colour/duplicate's own POSTs answer with); held exactly
    // like an autosave's own write and applied once on the way out, since
    // there is nothing left to look at behind this note either way -- a
    // template just left the wall, and a note moved back onto it doesn't
    // need to be watched appear.
    var templateButton = panel.querySelector("[data-note-modal-template]");
    if (templateButton) {
      templateButton.addEventListener("click", function () {
        templateButton.disabled = true;
        var makingTemplate = templateButton.getAttribute("data-on") === "1";
        // Edits still in flight are worth keeping -- unlike Delete below,
        // this note isn't going anywhere, only changing which list it's on.
        // A half-typed, not-yet-committed tag is left alone here, same as it
        // is beside this button for Duplicate and Delete -- committing one is
        // reserved for the three ordinary ways OUT of a note: Close, the
        // backdrop, Escape.
        if (timer) flush();
        var payload = addWallFilters(new URLSearchParams());
        payload.set("on", templateButton.getAttribute("data-on"));
        fetch(docUrl(panel, "/template"), {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
          body: payload,
        })
          .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
          .then(function (html) {
            walledSeq = ++writeSeq;
            pendingWall = html;
            leave();
            window.lifedash.toast(makingTemplate ? "Saved as template." : "Moved back to notes.");
          })
          .catch(function () {
            templateButton.disabled = false;
            setStatus("Couldn't save as template");
          });
      });
    }

    // Archive / un-archive -- the owner's own "put this away" shelf from,
    // separate from Delete just below (which is Trash): same "on"=1/0 toggle
    // shape as Save as template just above, and the same reasoning for
    // asking nothing first -- this is reversible, so nothing here confirms.
    var archiveButton = panel.querySelector("[data-note-modal-archive]");
    if (archiveButton) {
      archiveButton.addEventListener("click", function () {
        archiveButton.disabled = true;
        var archiving = archiveButton.getAttribute("data-on") === "1";
        // Same reasoning as Save as template: the note isn't going anywhere
        // (well -- it's leaving the WALL, but it's still a note, still
        // editable, still linkable), so a half-typed edit is worth keeping.
        if (timer) flush();
        var payload = addWallFilters(new URLSearchParams());
        payload.set("on", archiveButton.getAttribute("data-on"));
        fetch(docUrl(panel, "/archive"), {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
          body: payload,
        })
          .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
          .then(function (html) {
            walledSeq = ++writeSeq;
            pendingWall = html;
            leave();
            window.lifedash.toast(archiving ? "Archived." : "Moved back to notes.");
          })
          .catch(function () {
            archiveButton.disabled = false;
            setStatus("Couldn't archive");
          });
      });
    }

    // Delete, from inside the note. Same endpoint as the tile's button, so it
    // archives rather than destroying -- but it still asks, because unlike the
    // tile this is reachable mid-sentence and sits beside the way out.
    //
    // A small popover anchored just ABOVE the button, not the full-width bar
    // this used to insert after the header -- the owner's own complaint about
    // that bar was that the confirmation for a button at the FOOT of the
    // panel appeared at the very TOP of it, nowhere near where the click
    // happened or where the eye already was. Built with the exact discipline
    // confirmRemoval's own .attach-pop uses (cleanup/close, capture-phase
    // Escape, deferred outside-click registration, window-scroll dismissal)
    // rather than a bespoke shape -- this is the same kind of object, just
    // anchored above its button instead of below a chip.
    var deleteButton = panel.querySelector("[data-note-modal-delete]");
    if (deleteButton) {
      deleteButton.addEventListener("click", function () {
        if (panel.querySelector(".attach-pop")) return;

        // A project card's editor carries the item strip: call it a card.
        var noun = panel.querySelector("#item-strip") ? "card" : "note";
        var box = document.createElement("div");
        box.className = "attach-pop";
        box.setAttribute("role", "dialog");
        box.innerHTML =
          '<div class="attach-pop-name">Delete this ' + noun + '?</div>' +
          '<div class="attach-pop-note">It goes to Trash and is purged after 30 days.</div>' +
          '<div class="attach-pop-actions">' +
          '<button type="button" class="btn btn-secondary" data-del-cancel>Cancel</button>' +
          '<button type="button" class="btn btn-danger" data-del-go>Delete ' + noun + '</button>' +
          '</div>';

        function cleanup() {
          document.removeEventListener("keydown", onKey, true);
          document.removeEventListener("click", onOutside);
          window.removeEventListener("scroll", onScroll, true);
        }
        function close() { cleanup(); box.remove(); }
        // Capture phase for the same reason confirmRemoval's own listener
        // uses it: this note modal's onEscape is already registered on
        // `document`, and only a capture-phase listener added afterward can
        // still run first. onEscape's guard also lists ".attach-pop" as a
        // second line of defense -- see its own comment.
        function onKey(e) {
          if (!box.isConnected) { cleanup(); return; }
          if (e.key !== "Escape") return;
          e.preventDefault(); e.stopPropagation();
          close();
        }
        function onOutside(e) {
          if (!box.isConnected) { cleanup(); return; }
          if (box.contains(e.target)) return;
          close();
        }
        function onScroll() {
          if (!box.isConnected) { cleanup(); return; }
          close();
        }

        box.querySelector("[data-del-cancel]").addEventListener("click", close);
        box.querySelector("[data-del-go]").addEventListener("click", function () {
          // Nothing is flushed first: the note is on its way to the archive
          // and saving the last keystroke into it would be work for nobody.
          if (timer) { clearTimeout(timer); timer = null; }
          fetch(docUrl(panel, "/delete"), {
            method: "POST",
            headers: {
              "Content-Type": "application/x-www-form-urlencoded",
              "HX-Request": "true",
            },
            body: addWallFilters(new URLSearchParams()),
          })
            .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
            .then(function (html) {
              // The wall this returns already has the note gone, so it is
              // applied instead of whatever an earlier autosave left pending
              // -- and it takes the newest sequence number so a slow save that
              // lands afterwards cannot put the deleted note back on screen.
              walledSeq = ++writeSeq;
              pendingWall = html;
              close();
              leave();
            })
            .catch(function () {
              close();
              setStatus("Couldn't delete");
            });
        });

        document.addEventListener("keydown", onKey, true);
        window.addEventListener("scroll", onScroll, true);
        // Next tick, not now -- see confirmRemoval's own comment on the
        // identical setTimeout: this click is still bubbling toward
        // document, and wiring onOutside immediately would put it in that
        // same click's path.
        setTimeout(function () { document.addEventListener("click", onOutside); }, 0);

        placeAttachPopover(panel, deleteButton.getBoundingClientRect(), box, true);
      });
    }

    // The only way out on a phone, where the panel is full-bleed: no backdrop
    // to click and no Escape key to press. Two doors into it now -- the title
    // row's own, which scrolls away with the rest of .note-modal-titlebar, and
    // the one pinned to the toolbar's right edge (note_fields.html,
    // .note-toolbar-close) so an exit survives that scroll. One function,
    // wired to both: this is the only place either button's click is
    // handled, not two copies of the same three lines.
    function doClose() {
      // Only when a save is actually pending. Autosave is on an 800ms
      // debounce and closing inside that window would drop the last thing
      // typed -- but firing a write on every close of a note nobody edited
      // would be a POST per glance. flush() already handles the modal being
      // gone by the time the response lands.
      requestClose();
    }
    // The one close path for Close, Escape and the backdrop. Flushes only
    // when an edit is actually pending (an in-flight save is waited for by
    // leave(), never posted twice), and while a conflict is showing asks
    // before throwing the unsaved edits away.
    function requestClose() {
      commitTags();
      if (conflicted && !window.confirm("Your unsaved changes will be lost. Close anyway?")) return;
      if (timer) flush();
      leave();
    }
    var closeButton = panel.querySelector("[data-note-modal-close]");
    if (closeButton) closeButton.addEventListener("click", doClose);
    var toolbarCloseButton = panel.querySelector("[data-note-toolbar-close]");
    if (toolbarCloseButton) toolbarCloseButton.addEventListener("click", doClose);

    // Every way out runs the same two steps, in this order: close now, refresh
    // the wall when the last write has landed. Closing does not wait -- a
    // dismiss that hangs on the network feels broken -- but the refresh does,
    // or the final edit would be missing from the tile it just came from.
    // A tag still sitting in the entry box is a tag you meant. Blur commits it,
    // but clicking Close races that -- so every way out asks for the commit
    // before it decides whether anything needs flushing.
    function commitTags() {
      if (tagsHidden) {
        tagsHidden.dispatchEvent(new CustomEvent("lifedash:commit-tags"));
      }
    }

    // The other half of /ui/notes/start: a note opened and closed with
    // nothing ever typed into it should leave no trace. Read straight off
    // the DOM the same way flush() itself does -- title, the serialized
    // body, the tag widget's hidden input -- because that IS the shape an
    // autosave payload would have carried if there had been anything to
    // carry. No attachments to check separately: an empty body cannot
    // contain a /media/ link, so "body is empty" already covers it.
    function looksEmpty() {
      var title = titleEl ? titleEl.value.trim() : "";
      var body = serialize(bodyEl).trim();
      var tags = tagsHidden ? tagsHidden.value.trim() : "";
      return !title && !body && !tags;
    }

    // Fired after the close-time flush has settled (see leave() below), so
    // this never races a save that is still on the wire -- a save landing
    // after this checked "empty" and before it posted would otherwise be
    // exactly the paragraph this feature exists to protect.
    //
    // A plain fetch, not a form or an htmx post: there is nothing to render
    // here, only a row to remove. keepalive is the same trick collab.js's
    // leaveSession uses for its own final sync -- the tab that started this
    // request may be gone by the time it lands, and keepalive is what lets
    // the browser finish sending it anyway. The server re-verifies
    // everything from scratch (see ui_discard_empty_note in routers/ui.py);
    // this call is a hint, never a claim the server trusts on its own.
    function discardIfEmpty() {
      if (!looksEmpty()) return Promise.resolve();
      return fetch(docUrl(panel, "/discard-empty"), {
        method: "POST",
        headers: { "HX-Request": "true" },
        keepalive: true,
      })
        .catch(function () {})   // the sweep in section_page catches anything this missed
        .then(refreshWall);
    }

    // How this panel actually goes away depends on where it is sitting --
    // opts.closePanel() is that difference. A full modal unlocks the page
    // and clears its whole backdrop (closeModal); a split panel only ever
    // clears its own slot, and only tears down the shared backdrop once its
    // sibling is gone too (see closeSplitPanel below). Either way the
    // pending wall and the discard-empty sweep are the SAME for every note
    // this app has ever opened, so they stay in here rather than in the
    // per-mode callback.
    function leave() {
      opts.closePanel();
      // inFlight is re-read after the wait: a save queued behind it starts
      // (and replaces inFlight) as soon as the first one answers.
      function settled() { return inFlight; }
      Promise.resolve(inFlight).then(settled, settled)
        .then(applyPendingWall, applyPendingWall)
        .then(discardIfEmpty);
    }

    wirePanelContextMenu(panel);
    panel.__lifedashPanelApi = {
      flush: flush, leave: leave, commitTags: commitTags, requestClose: requestClose,
      noteId: noteId, opts: opts,
    };

    return panel.__lifedashPanelApi;
  }

  // Same escape hatch for the "Link to…" panel as for the slash menu above
  // it, the delete/reminder popovers, and the four document.body overlays
  // (file viewer, lightbox, history, templates library) -- each of those
  // also has its own capture-phase Escape listener that wins the race
  // outright (see confirmRemoval, wireReminder, the file-viewer overlay,
  // openLightbox, buildHistoryOverlay and buildTemplatesLibrary), so this is
  // the second line of defense that convention already establishes, not the
  // first. `document.querySelector` for the last four: they are appended to
  // document.body to sit ABOVE the panel's own stacking context, which also
  // means none of them is a DESCENDANT of it for a scoped query to find.
  function subOverlayOpen(panel) {
    return !!(
      panel.querySelector(".note-slash") ||
      panel.querySelector(".note-autocomplete") ||
      panel.querySelector(".note-link-picker") ||
      panel.querySelector(".note-linkbar") ||
      panel.querySelector(".attach-pop") ||
      panel.querySelector(".remind-pop") ||
      // Slice 17A's own "..." menu -- belt and braces alongside the generic
      // menu IIFE's own capture-phase Escape (which normally wins this race
      // outright and stops the keypress before it ever reaches here).
      panel.querySelector('[data-note-modal-menu-btn][aria-expanded="true"]') ||
      document.querySelector(".file-viewer-backdrop") ||
      document.querySelector(".lightbox-backdrop") ||
      document.querySelector(".note-history-backdrop") ||
      document.querySelector(".note-library-backdrop")
    );
  }

  // Give a freshly opened OR newly-converted full-note backdrop everything a
  // plain full-open note has always had: the page lock, the phone-keyboard
  // viewport fit, a backdrop click and an Escape that both close it. Split
  // panels (mountSplitPanel below) deliberately get NONE of this wired --
  // see the close-rule comment on buildSplitBackdrop for why leaving Escape
  // and the backdrop click unwired there IS the fix, not a gap.
  //
  // Shared by wireModal (the ordinary open) and movePanelToFull (a split
  // panel promoted back to the only note on screen) so there is exactly one
  // place that ever calls wireBackdropClose for a note modal, whichever path
  // got it here.
  function attachFullChrome(modal, panel, api) {
    lockPage();
    var releaseViewport = fitToViewport(modal, panel);
    api.opts.closePanel = function () {
      releaseViewport();
      closeModal(modal, panel);
    };
    api.opts.onReopen = function (html) {
      var host = modal.parentNode;
      if (!host) return;
      releaseViewport();
      unlockPage();
      host.innerHTML = html;
      if (window.htmx) window.htmx.process(host);
      document.body.dispatchEvent(new Event("htmx:afterSettle"));
    };

    wireBackdropClose(modal, function () {
      api.requestClose();
    });

    // Removes itself once its modal is gone -- a new one is fetched and
    // wired every time a note is opened, so leaving these behind meant every
    // Escape ran through every modal the page had ever shown.
    function onEscape(e) {
      if (!modal.isConnected) {
        document.removeEventListener("keydown", onEscape);
        return;
      }
      if (e.key === "Escape" && !subOverlayOpen(panel)) {
        api.requestClose();
      }
    }
    document.addEventListener("keydown", onEscape);
  }

  // ------------------------------------------------------------- split view
  //
  // Two independent editors side by side, sharing ONE backdrop. Panel-level
  // state (autosave, colour, collab, history, ...) already lives entirely in
  // wirePanel above and never assumed a singleton; this is the other half --
  // the page lock, Escape and the backdrop click are genuinely modal-wide,
  // and there is only one of each to go around no matter how many panels are
  // open, so THIS is where "exactly one" gets enforced instead.
  //
  // splitState holds at most one backdrop's worth of panels; null in a slot
  // means that half is empty -- the dimmed wall shows through the backdrop
  // there, and nothing is wired to react to a click on it (see
  // buildSplitBackdrop's own comment on the close rule).
  var splitState = { left: null, right: null };

  function otherSide(side) { return side === "left" ? "right" : "left"; }
  function splitActive() { return !!(splitState.left || splitState.right); }

  // BROWSE MODE: exactly one split panel open. The owner's ask was "let me
  // see the wall while one note is open, to pick the second" -- so with only
  // one side occupied, the page reads as "one note open on this half, the
  // live wall tiling in the other half" instead of a dimmed no-go zone.
  //
  // The free side's NAME is the side the wall reflows into: panel on the
  // left leaves the wall the right half, and vice versa. Two panels (or
  // zero) means no free side and browse mode is off.
  function browseFreeSide() {
    if (splitState.left && !splitState.right) return "right";
    if (splitState.right && !splitState.left) return "left";
    return null;
  }

  // Drives the wall's own reflow. `.main` (base.html) is the one column that
  // holds both the page header (search/Templates/Archive) and #notes-wall on
  // this page, so narrowing IT is what makes the owner's simplest-honest
  // answer true: "the whole notes page content column narrows to the free
  // half while one panel is open." The top controls stay exactly where they
  // are, just in a narrower column -- nothing about them is disabled or
  // hidden, they are just no longer full width.
  //
  // The CSS (app.css, "browse mode") does the actual positioning; this only
  // decides WHICH class applies. Then, because .note-grid's masonry (below,
  // in this file) sizes itself off grid.clientWidth and only ever recomputes
  // on a window "resize" event or an htmx settle, a class toggle alone would
  // leave the tiles laid out for the old width until one of those happened
  // to fire on its own. Dispatching a synthetic resize is the honest fix --
  // it runs the exact same recompute a real window resize would, rather than
  // reaching into that module's private layout() function from over here.
  function updateBrowseMode() {
    var main = document.querySelector(".main");
    var side = browseFreeSide();
    if (main) {
      main.classList.toggle("is-notes-browse-left", side === "left");
      main.classList.toggle("is-notes-browse-right", side === "right");
    }
    // The backdrop's own dark tint (app.css, .note-modal-backdrop) is what
    // used to read as "disabled" over the free half -- it is still there for
    // the two-panel case (both slots are opaque panels anyway, so the tint
    // never shows through either one) but browse mode turns it off, because
    // the free half is not a dimmed no-go zone any more, it's the live wall.
    var backdrop = document.querySelector("#note-modal [data-split-modal]");
    if (backdrop) backdrop.classList.toggle("is-browse", !!side);
    // The page-scroll lock follows the same line the tint does. Two panels:
    // locked, exactly like a full modal -- everything on screen scrolls
    // inside a panel. ONE panel: the free half is the live wall, and a wall
    // that cannot scroll is a wall in name only -- so browse mode releases
    // the lock buildSplitBackdrop took. Neither: leave the lock alone; the
    // full-modal chrome and teardownSplitBackdrop each own their own state.
    if (side) unlockPage();
    else if (splitState.left || splitState.right) lockPage();
    window.dispatchEvent(new Event("resize"));
  }

  // One shared backdrop, built the first time a note opens left or right and
  // reused for the second. Deliberately wires NEITHER a backdrop click NOR
  // an Escape listener -- that is the whole of the owner's close rule
  // ("the only way to close a note should be the close button") once split
  // is active: with nothing registered to catch either gesture here, they
  // fall through and do nothing, and each panel's own Close button (wired by
  // wirePanel, unchanged by any of this) is the only thing that still calls
  // leave(). The overlays a panel can open on top of itself (attachments,
  // the slash menu, history, the lightbox, ...) keep their own independent
  // capture-phase Escape handlers regardless, so Escape still closes THOSE.
  function buildSplitBackdrop() {
    var existing = document.querySelector("#note-modal [data-split-modal]");
    if (existing) return existing;

    var root = document.getElementById("note-modal");
    if (!root) return null;
    root.innerHTML =
      '<div class="note-modal-backdrop is-split" data-note-modal data-split-modal>' +
      '<div class="note-split-slot" data-split-slot="left"></div>' +
      '<div class="note-split-slot" data-split-slot="right"></div>' +
      "</div>";
    var backdrop = root.querySelector("[data-split-modal]");
    // Carries data-note-modal too -- collab.js's own wirePanel does
    // `panel.closest("[data-note-modal]")` to find its anchor and refuses to
    // join a shape it does not recognise (see its own comment there) if that
    // comes back null. Marked wired up front so the generic wireAll() sweep
    // below (which runs after every htmx settle looking for exactly that
    // selector) leaves it alone -- this backdrop is wired by hand, right
    // here, never by wireModal.
    backdrop.dataset.noteModalWired = "1";
    lockPage();
    return backdrop;
  }

  // Torn down the instant the last panel in it closes -- there is nothing
  // left for a shared backdrop to be shared BETWEEN at that point, and
  // leaving an empty one behind would keep the page locked over nothing.
  function teardownSplitBackdrop() {
    var root = document.getElementById("note-modal");
    if (root) root.innerHTML = "";
    unlockPage();
  }

  // Wires a FRESHLY FETCHED panel into one slot of the shared backdrop --
  // openInSplit's own fetch and a "Load theirs" reopen inside split both
  // land here. Never called on a panel that is already wired; moving an
  // EXISTING one between slots is placePanelInSplit below, which reuses the
  // same api/opts rather than wiring a second, competing instance over one
  // still holding live autosave state.
  function mountSplitPanel(backdrop, side, panelEl, noteId) {
    var slot = backdrop.querySelector('[data-split-slot="' + side + '"]');
    slot.innerHTML = "";
    slot.appendChild(panelEl);
    if (window.htmx) window.htmx.process(slot);
    var opts = {};
    var api = wirePanel(panelEl, opts);
    opts.closePanel = function () { closeSplitPanel(side); };
    opts.onReopen = function (html) { reopenSplitPanel(backdrop, side, html, panelEl); };
    splitState[side] = { noteId: String(noteId), panel: panelEl, api: api };
    updateBrowseMode();
    document.body.dispatchEvent(new Event("htmx:afterSettle"));
    return api;
  }

  function reopenSplitPanel(backdrop, side, html, oldPanel) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var freshPanel = doc.querySelector(".note-modal-panel");
    if (!freshPanel) return;
    var entry = splitState[side];
    var noteId = entry ? entry.noteId : oldPanel.dataset.noteId;
    oldPanel.dispatchEvent(new CustomEvent("lifedash:modal-gone"));
    mountSplitPanel(backdrop, side, freshPanel, noteId);
  }

  // A panel this module already wired (full or the other split slot),
  // relocated rather than rebuilt -- repointing opts.closePanel/onReopen is
  // enough, because leave()/reopen() read them off the SAME opts object at
  // call time (see wirePanel's own comment on why it takes opts at all).
  function placePanelInSplit(backdrop, side, panel, api, noteId) {
    var slot = backdrop.querySelector('[data-split-slot="' + side + '"]');
    slot.appendChild(panel);
    if (window.htmx) window.htmx.process(slot);
    api.opts.closePanel = function () { closeSplitPanel(side); };
    api.opts.onReopen = function (html) { reopenSplitPanel(backdrop, side, html, panel); };
    splitState[side] = { noteId: String(noteId), panel: panel, api: api };
    updateBrowseMode();
  }

  function closeSplitPanel(side) {
    var entry = splitState[side];
    if (!entry) return;
    splitState[side] = null;
    entry.panel.dispatchEvent(new CustomEvent("lifedash:modal-gone"));
    if (entry.panel.parentNode) entry.panel.parentNode.innerHTML = "";
    if (!splitActive()) teardownSplitBackdrop();
    updateBrowseMode();
  }

  // "Open full" (from the in-panel menu) closes whatever was on the OTHER
  // side first -- properly, through its own leave(), so an unsaved edit
  // there still gets flushed and a truly empty note still gets discarded,
  // exactly as if its own Close button had been clicked.
  function closeOtherSplitSide(mySide) {
    var entry = splitState[otherSide(mySide)];
    if (!entry) return;
    entry.api.commitTags();
    entry.api.flush();
    entry.api.leave();
  }

  // Fetch a note fresh and open it into one split slot. The wall's own
  // context menu is the only caller with no live panel to hand over yet --
  // everything else (moving a panel that is already open) goes through
  // movePanelTo/movePanelToFull below instead, which never re-fetch.
  function openInSplit(noteId, side) {
    noteId = String(noteId);
    var here = splitState[side];
    if (here && here.noteId === noteId) {
      var t = here.panel.querySelector("[data-note-modal-title]");
      if (t) t.focus();
      return;
    }
    // Same note, other side: refuse rather than run two independent editor
    // instances (two autosave loops, two collab sessions) against one row.
    // Focusing the existing one is the polite version of "already open".
    var there = splitState[otherSide(side)];
    if (there && there.noteId === noteId) {
      if (window.lifedash && window.lifedash.toast) window.lifedash.toast("That note is already open.");
      var t2 = there.panel.querySelector("[data-note-modal-title]");
      if (t2) t2.focus();
      return;
    }
    // Already open as the single full note: move the LIVE instance instead
    // of fetching and wiring a second one over the same row.
    var fullPanel = document.querySelector(
      '#note-modal [data-note-modal]:not([data-split-modal]) .note-modal-panel[data-note-id="' + noteId + '"]'
    );
    if (fullPanel && fullPanel.__lifedashPanelApi) {
      movePanelTo(fullPanel, fullPanel.__lifedashPanelApi, side);
      return;
    }

    fetch("/ui/notes/" + noteId + "/editing", { method: "POST", headers: { "HX-Request": "true" } })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      .then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var freshPanel = doc.querySelector(".note-modal-panel");
        if (!freshPanel) return;
        if (here) { here.api.commitTags(); here.api.flush(); here.api.leave(); }
        var backdrop = buildSplitBackdrop();
        if (!backdrop) return;
        mountSplitPanel(backdrop, side, freshPanel, noteId);
      })
      .catch(function () {
        if (window.lifedash && window.lifedash.toast) window.lifedash.toast("Couldn't open that note.");
      });
  }

  // Move an already-wired panel -- full, or the other split slot -- into
  // `side`. Used by the in-panel context menu (wirePanelContextMenu below)
  // and by openInSplit's own "already full" case above.
  function movePanelTo(panel, api, side) {
    var backdrop = panel.closest("[data-split-modal]");
    var currentSlot = panel.parentNode;
    var currentSide = backdrop && currentSlot ? currentSlot.dataset.splitSlot : null;
    if (currentSide === side) return;

    var noteId = api.noteId;
    var blockedBy = splitState[otherSide(side)];
    if (blockedBy && blockedBy.panel !== panel && blockedBy.noteId === noteId) {
      if (window.lifedash && window.lifedash.toast) window.lifedash.toast("That note is already open.");
      return;
    }
    var occupant = splitState[side];
    if (occupant && occupant.panel !== panel) {
      occupant.api.commitTags();
      occupant.api.flush();
      occupant.api.leave();
    }

    if (backdrop) {
      splitState[currentSide] = null;
      placePanelInSplit(backdrop, side, panel, api, noteId);
      return;
    }

    // Currently the single full note: detach it and stand up a split
    // backdrop around it.
    panel.remove();
    unlockPage();
    var root = document.getElementById("note-modal");
    if (root) root.innerHTML = "";
    var freshBackdrop = buildSplitBackdrop();
    placePanelInSplit(freshBackdrop, side, panel, api, noteId);
    if (window.htmx) window.htmx.process(freshBackdrop);
    document.body.dispatchEvent(new Event("htmx:afterSettle"));
  }

  // The wall's own "Open" (full), for a tile that is neither split panel --
  // closes whatever split IS open first, properly (commitTags/flush/leave on
  // each live side, the same three calls movePanelToFull's own
  // closeOtherSplitSide makes), rather than letting the htmx fetch behind
  // "Open" blow away #note-modal's split backdrop out from under a panel
  // that never got to autosave-flush or hand off its collab session. Snapshot
  // both sides before calling leave() on either -- leave() mutates splitState
  // (via closePanel -> closeSplitPanel) as a side effect, so reading it fresh
  // for the second side would find the first already cleared.
  function closeAllSplitPanels() {
    [splitState.left, splitState.right].filter(Boolean).forEach(function (entry) {
      entry.api.commitTags();
      entry.api.flush();
      entry.api.leave();
    });
  }

  // "Open full": closes the sibling (if any) and promotes this panel back to
  // being the only note on screen, with the ordinary full-modal chrome
  // (backdrop click, Escape) wired onto it fresh.
  function movePanelToFull(panel, api) {
    var backdrop = panel.closest("[data-split-modal]");
    if (!backdrop) return;   // already full; nothing to do
    var mySide = panel.parentNode && panel.parentNode.dataset.splitSlot;
    closeOtherSplitSide(mySide);
    splitState[mySide] = null;
    updateBrowseMode();
    panel.remove();
    unlockPage();
    var root = document.getElementById("note-modal");
    if (!root) return;
    root.innerHTML = '<div class="note-modal-backdrop" data-note-modal></div>';
    var modal = root.firstElementChild;
    modal.dataset.noteModalWired = "1";   // hand-wired below, not by wireAll()
    modal.appendChild(panel);
    attachFullChrome(modal, panel, api);
    if (window.htmx) window.htmx.process(modal);
    document.body.dispatchEvent(new Event("htmx:afterSettle"));
  }

  // ------------------------------------------------- in-panel context menu
  //
  // Right-click ANYWHERE on an open panel -- the owner's own ask (note #… "that
  // should be an option inside the note window anywhere except in the text
  // boxes"), which used to be true only over the header or the foot. Still
  // never the editable body, a title/tag/search `<input>`/`<textarea>`, or an
  // already-open menu of this file's own -- a right-click there keeps the
  // browser's native menu (spell-check, paste), which is the whole reason
  // those are excluded rather than swallowed into this one. Desktop only,
  // same as the wall's own version of this menu below: split never applies
  // under the phone breakpoint, and a phone already has its own long-press
  // menu for the body's own controls.
  var panelMenu = null;
  function closePanelMenu() { if (panelMenu) panelMenu.hidden = true; }
  function buildPanelMenu() {
    if (!panelMenu) {
      panelMenu = document.createElement("div");
      panelMenu.className = "ctx-menu";
      panelMenu.setAttribute("role", "menu");
      panelMenu.hidden = true;
      document.body.appendChild(panelMenu);
    }
    panelMenu.innerHTML = "";
    return panelMenu;
  }
  function addPanelMenuItem(m, label, handler) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ctx-item";
    b.setAttribute("role", "menuitem");
    b.textContent = label;
    b.addEventListener("click", function () { closePanelMenu(); handler(); });
    m.appendChild(b);
  }
  function placePanelMenu(m, x, y) {
    m.hidden = false;
    m.style.left = "0px";
    m.style.top = "0px";
    var box = m.getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(x, window.innerWidth - box.width - 8)) + "px";
    m.style.top = Math.max(8, Math.min(y, window.innerHeight - box.height - 8)) + "px";
    var first = m.querySelector("button");
    if (first) first.focus();
  }
  document.addEventListener("click", function (e) {
    if (panelMenu && !panelMenu.hidden && !e.target.closest(".ctx-menu")) closePanelMenu();
  });
  // Capture phase AND stopPropagation once this menu is the one Escape
  // means to close -- CLAUDE.md's own rule (a keydown handler inside the
  // note editor that consumes a key must do both). Without the second half
  // this closed only the .ctx-menu, then let Escape keep bubbling to the
  // note modal's own onEscape (below), closing the whole note right behind
  // it -- exactly the Linked-panel-search bug this same rule already
  // fixed once, recurring here now that item 2 (BRIEF_16A) makes this menu
  // reachable from -- and dismissible with Escape from -- anywhere on the
  // panel, not just the header.
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && panelMenu && !panelMenu.hidden) {
      e.stopPropagation();
      closePanelMenu();
    }
  }, true);

  function openPanelPositionMenu(panel, x, y) {
    var api = panel.__lifedashPanelApi;
    if (!api) return;
    var m = buildPanelMenu();
    addPanelMenuItem(m, "Open on left", function () { movePanelTo(panel, api, "left"); });
    addPanelMenuItem(m, "Open on right", function () { movePanelTo(panel, api, "right"); });
    addPanelMenuItem(m, "Open full", function () { movePanelToFull(panel, api); });
    placePanelMenu(m, x, y);
  }

  // Bound once per panel, in wirePanel, and never rebound across a
  // full<->split conversion: the panel DOM node is the same node the whole
  // time (moved, never recreated -- see movePanelTo/movePanelToFull), and
  // which position it is currently in is read fresh from the DOM on every
  // right-click rather than captured in a closure, so there is nothing here
  // that conversion could leave stale.
  function wirePanelContextMenu(panel) {
    if (onPhone()) return;
    panel.addEventListener("contextmenu", function (e) {
      // input/textarea covers the title, the tag entry box and the Linked
      // panel's own search box in one go -- every text box on this panel is
      // one of those two elements or a contenteditable, never a third kind.
      if (e.target.closest('[contenteditable="true"], input, textarea')) return;
      if (e.target.closest(".ctx-menu, .attach-pop, .remind-pop")) return;
      // The block gutter (handle + "+") floats over the body's left padding:
      // it is part of the editor, not bare panel.
      if (e.target.closest(".note-block-gutter")) return;
      e.preventDefault();
      openPanelPositionMenu(panel, e.clientX, e.clientY);
    });
  }

  function wireModal(modal) {
    if (modal.dataset.noteModalWired === "1") return;
    modal.dataset.noteModalWired = "1";
    var panel = modal.querySelector(".note-modal-panel");
    var opts = {};
    var api = wirePanel(panel, opts);
    attachFullChrome(modal, panel, api);
  }

  function wireAll() {
    document.querySelectorAll("[data-note-modal]").forEach(wireModal);
  }

  document.addEventListener("DOMContentLoaded", wireAll);
  // The wall is swapped wholesale after every write, so a modal in the
  // response (opened via ?note= on first load) is a brand-new element that
  // has never been wired.
  document.body.addEventListener("htmx:afterSettle", wireAll);
  wireAll();

  // Exposed for the tile drop handler at the bottom of this file, which needs
  // the same upload path and the same folder walk but has no editor to insert
  // into -- it posts the markdown to the note instead.
  window.lifedashNotes = {
    serialize: serialize,
    postUpload: postUpload,
    // For notes_sync.js, so there is one implementation of "put the wall back
    // in step" rather than two that can disagree about the filters.
    refreshWall: refreshWall,
    // The phone gate, for the wall's own right-click menu (below) to share
    // rather than hard-coding the breakpoint a second place.
    onPhone: onPhone,
    // The wall's context menu's "Open on left/right" -- see openInSplit.
    openSplit: openInSplit,
    // Browse mode: which side is free (wall-tiled) right now, or null with
    // zero or two panels open. Read by the plain-click-to-open handler below
    // so a click on a tile while browsing lands beside the open note instead
    // of replacing the screen. See browseFreeSide's own comment.
    browseFreeSide: browseFreeSide,
    // The wall's context menu's plain "Open" -- see closeAllSplitPanels.
    closeAllSplitPanels: closeAllSplitPanels,
    // Posts (section_posts.html, post_card.html) have no editor IIFE of
    // their own -- this is the one entry point their inline page script
    // calls, on load and after every htmx swap, to turn a fresh
    // `[data-post-rich]` box into a real editor. See wirePostRich's own
    // comment above.
    wirePostRich: wirePostRich,
    // Shared by every OTHER place in this file that swaps #notes-wall from
    // a plain fetch() rather than through htmx itself (the checkbox-task
    // toggle, the drag-reorder poster, the tile file-drop handler) -- see
    // applyWallHtml's own comment above for why one implementation matters.
    applyWallHtml: applyWallHtml,
    walkEntries: function (entries, out, max) {
      return entries.reduce(function (chain, entry) {
        return chain.then(function () {
          return out.length >= max ? null : walkEntry(entry, "", out);
        });
      }, Promise.resolve());
    },
  };
})();

// Right-click a link that was posted on its own line: show the page's preview
// card, or just the URL.
//
// The choice is remembered per URL on the server (models.LinkPreview.show_card)
// rather than written into the note. The body is markdown source that an agent
// reads and writes too, and "draw this one small" is a preference about looking
// at a note, not a fact about it.
//
// Same .ctx-menu component the Files page uses, including the long-press, which
// is the only way to reach a context menu on the phone this gets opened on
// constantly.
(function () {
  "use strict";

  var menu = null;

  function closeMenu() {
    if (menu) menu.hidden = true;
  }

  function buildMenu() {
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "ctx-menu";
      menu.setAttribute("role", "menu");
      menu.hidden = true;
      document.body.appendChild(menu);
    }
    menu.innerHTML = "";
    return menu;
  }

  function addItem(m, label, handler) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ctx-item";
    b.setAttribute("role", "menuitem");
    b.textContent = label;
    b.addEventListener("click", function () {
      closeMenu();
      handler();
    });
    m.appendChild(b);
  }

  function place(m, x, y) {
    m.hidden = false;
    m.style.left = "0px";
    m.style.top = "0px";
    var box = m.getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(x, window.innerWidth - box.width - 8)) + "px";
    m.style.top = Math.max(8, Math.min(y, window.innerHeight - box.height - 8)) + "px";
    var first = m.querySelector("button");
    if (first) first.focus();
  }

  function setStyle(link, style) {
    var body = new URLSearchParams({ u: link.dataset.linkUrl, style: style });
    fetch("/ui/link-preview/style", {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "HX-Request": "true",
      },
      body: body,
    })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      .then(function (html) {
        // Swap the link itself, in place. Re-rendering the wall would relayout
        // every tile to change one of them.
        var target = link.closest(".link-card-plain") || link;
        target.outerHTML = html;
      })
      .catch(function () { /* the link still works; it just kept its shape */ });
  }

  function openMenu(link, x, y) {
    var m = buildMenu();
    var url = link.dataset.linkUrl || "";
    if (link.dataset.linkStyle === "card") {
      addItem(m, "Show the URL", function () { setStyle(link, "plain"); });
    } else {
      // Only offered when there is a card to show. Turning one on for a page
      // that never gave us one would do nothing and look broken.
      addItem(m, "Show a preview", function () { setStyle(link, "card"); });
    }
    addItem(m, "Open in a new tab", function () {
      window.open(url, "_blank", "noopener");
    });
    addItem(m, "Copy the link", function () {
      if (navigator.clipboard) navigator.clipboard.writeText(url);
    });
    place(m, x, y);
  }

  function linkAt(target) {
    var link = target.closest("[data-link-url]");
    // A plain link only gets the menu when a preview is actually available.
    if (link && link.dataset.linkStyle === "plain" && !link.dataset.linkCanCard) return null;
    return link;
  }

  // A table cell, but only inside something being edited. On a read-only tile
  // there is nothing to add a row to, and offering it would be offering a
  // control that does nothing.
  function editableCellAt(target) {
    var cell = target.closest ? target.closest("td, th") : null;
    if (!cell) return null;
    var host = cell.closest('[contenteditable="true"]');
    return host ? cell : null;
  }

  function openTableMenu(cell, x, y) {
    var m = buildMenu();
    function command(label, what) {
      addItem(m, label, function () {
        cell.dispatchEvent(new CustomEvent("lifedash:table-edit", {
          bubbles: true, detail: { what: what },
        }));
      });
    }
    command("Insert row above", "row-above");
    command("Insert row below", "row-below");
    command("Insert column left", "col-left");
    command("Insert column right", "col-right");
    command("Delete row", "row-delete");
    command("Delete column", "col-delete");
    command("Delete table", "delete");
    place(m, x, y);
  }

  document.addEventListener("contextmenu", function (e) {
    // A table first: a link inside a cell would otherwise take the menu, and
    // the row you are trying to delete is the thing you right-clicked.
    var cell = editableCellAt(e.target);
    if (cell) {
      e.preventDefault();
      openTableMenu(cell, e.clientX, e.clientY);
      return;
    }
    var link = linkAt(e.target);
    if (!link) return;
    e.preventDefault();
    openMenu(link, e.clientX, e.clientY);
  });

  var touchTimer = null;
  var touchStart = null;

  document.addEventListener("touchstart", function (e) {
    // The long press is the ONLY way to a context menu on a phone, so a table
    // has to be reachable by it or the row controls do not exist there at all.
    var cell = editableCellAt(e.target);
    var link = cell ? null : linkAt(e.target);
    if (!cell && !link) return;
    var touch = e.touches[0];
    touchStart = { x: touch.clientX, y: touch.clientY };
    touchTimer = setTimeout(function () {
      touchTimer = null;
      if (cell) openTableMenu(cell, touchStart.x, touchStart.y);
      else openMenu(link, touchStart.x, touchStart.y);
    }, 500);
  }, { passive: true });

  function cancelTouch() {
    if (touchTimer) { clearTimeout(touchTimer); touchTimer = null; }
  }
  document.addEventListener("touchmove", function (e) {
    if (!touchTimer || !touchStart) return;
    var touch = e.touches[0];
    if (Math.abs(touch.clientX - touchStart.x) > 10 ||
        Math.abs(touch.clientY - touchStart.y) > 10) cancelTouch();
  }, { passive: true });
  document.addEventListener("touchend", cancelTouch);
  document.addEventListener("touchcancel", cancelTouch);

  document.addEventListener("click", function (e) {
    if (menu && !menu.hidden && !e.target.closest(".ctx-menu")) closeMenu();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeMenu();
  });
  window.addEventListener("scroll", closeMenu, true);
  window.addEventListener("resize", closeMenu);
  document.body.addEventListener("htmx:beforeSwap", closeMenu);
})();

// Tag entry as buttons: the bordered box makes a tag that doesn't exist yet,
// and the buttons beside it are the tags that already do.
//
// A space-separated text field asks you to remember both the syntax and what
// you already typed. A chip is the tag itself -- it's there or it isn't, and
// removing one is a click rather than careful cursor work in a string.
//
// The chips are decoration over a hidden input that holds the canonical
// space-separated value, so every form still posts exactly what it posted
// before and nothing server-side had to learn about this.
(function () {
  "use strict";

  var SEPARATORS = [",", " ", "Enter", "Tab"];

  function clean(raw) {
    return String(raw || "")
      .trim()
      .replace(/^[#@]+/, "")
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 32);
  }

  function wire(box) {
    if (box.dataset.tagWired === "1") return;
    box.dataset.tagWired = "1";

    // "#" everywhere this widget was used before slice 9E; Settings' own
    // muted/followed-handles fields (note_fields.html's tag_field `prefix`
    // param) are the same widget over actor handles, where "@handle" reads
    // right instead.
    var prefix = box.dataset.tagPrefix || "#";
    var hidden = box.querySelector("input[type=hidden]");
    var entry = box.querySelector(".tag-input-entry");
    var chips = box.querySelector("[data-tag-chips]");
    if (!hidden || !entry || !chips) return;

    function values() {
      return hidden.value.split(/[\s,]+/).map(clean).filter(Boolean);
    }

    function write(list) {
      var seen = [];
      list.forEach(function (t) {
        if (t && seen.indexOf(t) === -1) seen.push(t);
      });
      var before = hidden.value;
      hidden.value = seen.join(" ");
      render();
      // Say so. This widget is decoration over a hidden input, and a hidden
      // input fires nothing when script writes to it -- so the open note's
      // autosave, which listens to the title and the body, never learned that
      // a tag had been added. Clicking a chip changed neither of the two
      // things being watched, and Close only flushes when a save is already
      // pending, so the tag was dropped on the way out. It looked like tags
      // saved "sometimes": they saved if and only if you typed something else
      // afterwards.
      //
      // A bubbling `input` event rather than a direct call into the modal's
      // own autosave, because this same widget also serves Settings' plain
      // form field (no autosave there either, just a submit) -- a bubbling
      // event is the one signal both surfaces already understand, and
      // neither has to know the other exists.
      if (hidden.value !== before) {
        hidden.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }

    function toggle(tag) {
      var list = values();
      var at = list.indexOf(tag);
      if (at === -1) list.push(tag);
      else list.splice(at, 1);
      write(list);
    }

    function render() {
      chips.textContent = "";
      // ONLY the tags actually on this note. This used to render every tag in
      // the app, with the unapplied ones shown as inactive chips -- which read
      // as "this note is tagged #medical" to anyone glancing at it mid-edit.
      // Discovering existing tags is the datalist's job now: type and the
      // browser suggests, without anything unapplied ever appearing here.
      values().forEach(function (tag) {
        var chip = document.createElement("button");
        chip.type = "button";
        chip.className = "tag-chip is-active";
        chip.title = "Remove " + prefix + tag;
        chip.innerHTML =
          '<span class="tag-chip-text">' + prefix + tag + "</span>" +
          '<span class="tag-chip-x">&times;</span>';
        // No focus() here. Removing a tag used to send the caret to the entry
        // box below, which scrolls it into view -- so taking two tags off in a
        // row meant chasing the chips back up the panel between clicks. The
        // click already landed where the user was looking; leave it there.
        chip.addEventListener("click", function () {
          toggle(tag);
        });
        chips.appendChild(chip);
      });
      renderSuggestions();
    }

    // The greyed suggestion row -- today only Settings' "hide these tags on
    // this device" field asks for it (suggest=true in note_fields.html); the
    // composer used to be the other caller before phase 85 removed it. A tag
    // that has been applied disappears from this row -- it is a real chip
    // above by then, and leaving a grey copy behind is exactly the "is it on
    // or isn't it" confusion this row is only allowed to exist because it
    // avoids.
    function renderSuggestions() {
      var applied = values();
      box.querySelectorAll("[data-tag-suggestion]").forEach(function (chip) {
        chip.hidden = applied.indexOf(chip.dataset.tagSuggestion) !== -1;
      });
    }

    box.addEventListener("click", function (e) {
      var chip = e.target.closest("[data-tag-suggestion]");
      if (!chip) return;
      toggle(chip.dataset.tagSuggestion);
      // No focus() here. entry has a datalist via list=, and focusing it right
      // after the click is what popped the browser's suggestion dropdown open
      // over the chip you just clicked -- so adding one tag by hand landed you
      // in an unrelated menu instead of back on the row of suggestions.
    });

    function commit() {
      var tag = clean(entry.value);
      if (tag) write(values().concat([tag]));
      entry.value = "";
    }

    entry.addEventListener("keydown", function (e) {
      if (SEPARATORS.indexOf(e.key) !== -1) {
        // Tab only commits when there's something to commit, so it still moves
        // focus out of an empty field.
        if (e.key === "Tab" && !entry.value.trim()) return;
        e.preventDefault();
        commit();
      }
      // Backspace in an empty field deliberately does NOTHING. It used to pop
      // the last committed tag, which is the convention in most tag inputs and
      // is wrong here: the tags are right there as chips with their own x, and
      // a backspace meant for a typo you already cleared would silently throw
      // away a tag you'd finished with. Removing a tag is the x, only.
    });
    // Picking a tag from the datalist dropdown fires no key at all, so
    // SEPARATORS above never sees it -- the tag just sat in entry.value until
    // some later key or a blur happened to commit it. Chromium marks that pick
    // "insertReplacementText" on the input event; engines that fill the field
    // without an inputType (some autofill paths) get the same treatment. Plain
    // typing is "insertText" and must NOT commit here, or every character
    // typed would try to turn itself into a tag.
    entry.addEventListener("input", function (e) {
      if (e.inputType && e.inputType !== "insertReplacementText") return;
      if (entry.value.trim()) commit();
    });
    // Tags typed inline in the BODY, kept live.
    //
    // The reconciliation is the whole trick: a tag can arrive two ways, and
    // deleting "#msp" from the text must remove that tag while leaving a tag
    // added by clicking a chip completely alone. So the ones last seen in the
    // body are remembered, and an update is "drop the ones the body no longer
    // has, add the ones it now does" -- never "replace the list".
    var fromBody = [];

    function syncBodyTags(next) {
      var manual = values().filter(function (t) { return fromBody.indexOf(t) === -1; });
      var merged = manual.slice();
      next.forEach(function (t) {
        if (merged.indexOf(t) === -1) merged.push(t);
      });
      fromBody = next.slice();
      if (merged.join(" ") !== hidden.value) write(merged);
    }

    // The editor and this widget live in the same panel (modal) or form
    // (Settings' own hidden-tags field), so the event reaches here by
    // bubbling.
    var host = box.closest("form, .note-modal-panel") || document;
    host.addEventListener("lifedash:body-tags", function (e) {
      syncBodyTags((e.detail && e.detail.tags) || []);
    });

    // A tag half-typed when the form is submitted is a tag you meant.
    entry.addEventListener("blur", commit);
    // ...and so is one half-typed when you reach for Close. Blur fires then
    // too, but the modal's click handler can run first, and the two racing
    // decided whether the tag survived. The way out asks for the commit
    // explicitly instead of hoping it already happened.
    hidden.addEventListener("lifedash:commit-tags", commit);
    var form = box.closest("form");
    if (form) form.addEventListener("submit", commit);

    render();
  }

  function wireAll() {
    document.querySelectorAll("[data-tag-input]").forEach(wire);
  }

  document.addEventListener("DOMContentLoaded", wireAll);
  document.body.addEventListener("htmx:afterSettle", wireAll);
  wireAll();
})();

// Open a note by clicking it, not by finding the pencil.
//
// The tile is mostly text, and the thing you want when you look at a note is
// almost always to open it. Clicks on something that already does something --
// a link, a checkbox, one of the corner actions -- are left alone, and so is a
// click that ends a text selection, because selecting a line and losing it to
// an editor is worse than having to aim for the pencil. A completed drag from
// the "My order" reorder feature (SortableJS, further down this file) never
// reaches this handler at all: Sortable's own click-suppression (same
// mechanism the Kanban board's cards already lean on, projects.js) swallows
// the click a drag-and-drop gesture would otherwise still fire on mouseup, so
// there is no flag to check here for it, unlike the native-HTML5-DnD version
// this replaced.
(function () {
  "use strict";

  document.addEventListener("click", function (e) {
    var tile = e.target.closest(".note-tile");
    if (!tile || tile.classList.contains("is-editing")) return;
    if (e.target.closest("a, button, input, textarea, label, .note-tile-actions")) return;
    if (String(window.getSelection())) return;

    // Browse mode (exactly one split panel open, the wall tiled into the
    // free half -- see browseFreeSide/updateBrowseMode above): the whole
    // point of browsing while one note is open is picking the SECOND one, so
    // a plain click here opens beside it rather than replacing the screen.
    var freeSide = window.lifedashNotes && window.lifedashNotes.browseFreeSide
      && window.lifedashNotes.browseFreeSide();
    if (freeSide) {
      var noteId = (tile.id || "").replace(/^note-/, "");
      if (noteId) { window.lifedashNotes.openSplit(noteId, freeSide); return; }
    }

    var edit = tile.querySelector('[hx-post$="/editing"]');
    if (edit) edit.click();
  });

  // Same reflex from the keyboard: the tile itself is tabbable
  // (note_tile.html carries tabindex="0" for exactly this, and app.css's
  // own .note-tile:focus-visible ring was sitting unused before this
  // existed to land it on), so Enter/Space on the tile opens it the same
  // way a click on its body does -- without this, a keyboard user could
  // only reach the note by tabbing all the way to the small Edit pencil.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter" && e.key !== " ") return;
    var tile = e.target.closest && e.target.closest(".note-tile");
    if (!tile || tile !== e.target || tile.classList.contains("is-editing")) return;
    e.preventDefault();
    var edit = tile.querySelector('[hx-post$="/editing"]');
    if (edit) edit.click();
  });
})();

// Right-click a tile: the same three ways a note can open (plain, left half,
// right half), reachable without dragging it into the editor first.
//
// Desktop only -- gated on the same width/pointer check the rest of the
// editor uses for phone detection (window.lifedashNotes.onPhone, notes.js's
// own PHONE media query), because split view itself never applies below
// that breakpoint (see app.css). A phone's contextmenu event is already
// spoken for by the OS's own long-press, and there is nowhere to put a
// second, smaller half of the screen on one that size anyway.
//
// Same ctx-menu discipline as the attachment/language menus elsewhere in
// this file: built once on document.body, a deferred outside-click closer
// (registered on the NEXT tick, not this one, or the very click that opened
// the menu would also be the click that closes it), a capture-phase Escape.
(function () {
  "use strict";

  var menu = null;

  function closeMenu() { if (menu) menu.hidden = true; }

  function buildMenu() {
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "ctx-menu";
      menu.setAttribute("role", "menu");
      menu.hidden = true;
      document.body.appendChild(menu);
    }
    menu.innerHTML = "";
    return menu;
  }

  function addItem(m, label, handler) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ctx-item";
    b.setAttribute("role", "menuitem");
    b.textContent = label;
    b.addEventListener("click", function () { closeMenu(); handler(); });
    m.appendChild(b);
  }

  function place(m, x, y) {
    m.hidden = false;
    m.style.left = "0px";
    m.style.top = "0px";
    var box = m.getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(x, window.innerWidth - box.width - 8)) + "px";
    m.style.top = Math.max(8, Math.min(y, window.innerHeight - box.height - 8)) + "px";
    var first = m.querySelector("button");
    if (first) first.focus();
  }

  function onPhone() {
    return !!(window.lifedashNotes && window.lifedashNotes.onPhone && window.lifedashNotes.onPhone());
  }

  document.addEventListener("contextmenu", function (e) {
    var tile = e.target.closest(".note-tile");
    if (!tile || tile.classList.contains("is-editing")) return;
    if (e.target.closest("a, button, input, textarea, label, .note-tile-actions")) return;
    if (onPhone()) return;   // no menu at all below the phone breakpoint

    var edit = tile.querySelector('[hx-post$="/editing"]');
    var noteId = (tile.id || "").replace(/^note-/, "");
    if (!edit || !noteId) return;

    e.preventDefault();
    var m = buildMenu();
    addItem(m, "Open", function () {
      if (window.lifedashNotes && window.lifedashNotes.closeAllSplitPanels) {
        window.lifedashNotes.closeAllSplitPanels();
      }
      edit.click();
    });
    addItem(m, "Open on left", function () {
      if (window.lifedashNotes) window.lifedashNotes.openSplit(noteId, "left");
    });
    addItem(m, "Open on right", function () {
      if (window.lifedashNotes) window.lifedashNotes.openSplit(noteId, "right");
    });
    place(m, e.clientX, e.clientY);
  });

  document.addEventListener("click", function (e) {
    if (menu && !menu.hidden && !e.target.closest(".ctx-menu")) closeMenu();
  });
  // A second right-click elsewhere on the page should close this one rather
  // than leaving it hanging while a different menu (or none) opens.
  document.addEventListener("contextmenu", function (e) {
    if (menu && !menu.hidden && !e.target.closest(".note-tile")) closeMenu();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && menu && !menu.hidden) closeMenu();
  }, true);
})();

// True masonry: newest tiles run across the TOP row, not down the first
// column.
//
// The CSS `columns` fallback (see app.css) fills column 1 top-to-bottom before
// starting column 2 -- so the newest note sits top-left, but the SECOND-newest
// ends up near the bottom of column 1 once there's more than a screenful. That
// reads backwards for a wall sorted newest-first. True masonry places each
// tile into whichever column is currently SHORTEST, which for the first N
// notes (N = column count) puts one in every column across the top row before
// any column gets a second tile -- the reading order a feed actually wants.
//
// No shipping browser does shortest-column placement in CSS alone (`columns`
// only offers the fill-order this replaces), hence the JS pass. Registered
// BEFORE the is-clipped marker below so it runs first on every shared event:
// positioning changes a tile's width, which changes how its text wraps, which
// changes the height the clipped-check reads.
(function () {
  "use strict";

  var GAP = 12;         // must match .note-grid's column-gap in app.css
  var MIN_COL = 250;    // must match the "250px" in `columns: 4 250px`
  var MAX_COLS = 4;      // must match the "4" in `columns: 4 250px`

  // A chosen column count. Per-device in a cookie, like the Files view toggle:
  // how wide you like your notes is a property of the screen you are reading
  // them on, not of the notes, and a 27-inch monitor and a laptop want
  // different answers.
  var COLS_COOKIE = "lifedash_note_cols";
  var CHOICES = [1, 2, 4];   // must match the buttons in notes_body.html
  var DEFAULT_COLS = 4;

  // Anything the picker can no longer say -- an "Auto" 0 or a 3 from an older
  // build -- reads as the default rather than as itself, so a cookie left over
  // from a version that offered them doesn't leave this device on a setting it
  // can no longer see or change.
  function preferredColumns() {
    var match = document.cookie.match(/(?:^|;\s*)lifedash_note_cols=(\d)/);
    var value = match ? parseInt(match[1], 10) : 0;
    return CHOICES.indexOf(value) === -1 ? DEFAULT_COLS : value;
  }

  function setPreferredColumns(value) {
    document.cookie = COLS_COOKIE + "=" + value + ";path=/;max-age="
      + (10 * 365 * 24 * 3600) + ";samesite=lax";
    document.querySelectorAll("[data-note-cols]").forEach(function (btn) {
      btn.classList.toggle("is-on", String(value) === btn.dataset.noteCols);
    });
    layout();
  }

  function columnCount(width) {
    // The width still wins over the preference: forcing four columns onto a
    // phone would give four 60px slivers, which is not what anybody choosing
    // "4" is asking for. The choice is a ceiling, not an override.
    var fits = MAX_COLS;
    while (fits > 1 && (width - GAP * (fits - 1)) / fits < MIN_COL) fits--;
    return Math.min(preferredColumns(), fits);
  }

  function layout() {
    var grid = document.querySelector(".note-grid");
    if (!grid) return;
    var tiles = [].slice.call(grid.children).filter(function (el) {
      return el.classList.contains("note-tile");
    });
    if (!tiles.length) return;

    // A tile being edited spans the full width (.note-tile.is-editing), which
    // masonry positioning would fight -- so editing steps aside entirely and
    // leaves the plain CSS `columns` fallback in place, exactly the case it
    // exists for. Clearing any inline styles matters when Cancel un-edits a
    // tile without a fresh page load.
    var editing = tiles.some(function (t) {
      return t.classList.contains("is-editing");
    });
    if (editing) {
      tiles.forEach(function (t) {
        t.style.position = t.style.left = t.style.top = t.style.width = "";
      });
      grid.style.height = "";
      return;
    }

    var width = grid.clientWidth;
    var count = columnCount(width);
    var colWidth = (width - GAP * (count - 1)) / count;
    var heights = new Array(count).fill(0);

    // Two passes: a tile's height depends on its width (text rewraps), so
    // every width has to be applied before any height is read.
    tiles.forEach(function (t) {
      t.style.position = "absolute";
      t.style.width = colWidth + "px";
    });

    tiles.forEach(function (t) {
      var col = heights.indexOf(Math.min.apply(Math, heights));
      t.style.left = col * (colWidth + GAP) + "px";
      t.style.top = heights[col] + "px";
      heights[col] += t.offsetHeight + GAP;
    });

    // The grid itself collapses to nothing once its children are all
    // position:absolute -- an explicit height is what keeps the page below it
    // (the "earlier briefings" style footer, if Notes ever grows one) in place.
    grid.style.height = Math.max.apply(Math, heights) + "px";
  }

  var pending = null;
  function scheduleLayout() {
    if (pending) return;
    pending = requestAnimationFrame(function () {
      pending = null;
      layout();
    });
  }

  document.addEventListener("DOMContentLoaded", scheduleLayout);
  document.body.addEventListener("htmx:afterSettle", scheduleLayout);
  // The archive's own confirmation, shown on the page rather than as a browser
  // alert -- an alert cannot say what it is about to destroy, and this is the
  // one control whose entire purpose is skipping the grace period.
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-archive-empty]")) {
      var box = document.querySelector("[data-archive-confirm]");
      if (box) box.hidden = false;
      return;
    }
    if (e.target.closest("[data-archive-cancel]")) {
      var panel = document.querySelector("[data-archive-confirm]");
      if (panel) panel.hidden = true;
    }
  });

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-note-cols]");
    if (!btn) return;
    e.preventDefault();
    setPreferredColumns(parseInt(btn.dataset.noteCols, 10));
  });

  window.addEventListener("resize", scheduleLayout);
  // Images arrive after layout and change the height under us -- both the
  // whole-page load and any single <img> finishing later than its tile.
  window.addEventListener("load", scheduleLayout);

  // The wall re-renders on every write, which replaces these buttons, so the
  // active one is marked from the cookie rather than from the server.
  function markColumnChoice() {
    var value = String(preferredColumns());
    document.querySelectorAll("[data-note-cols]").forEach(function (btn) {
      btn.classList.toggle("is-on", btn.dataset.noteCols === value);
    });
  }
  document.addEventListener("DOMContentLoaded", markColumnChoice);
  document.body.addEventListener("htmx:afterSettle", markColumnChoice);
  markColumnChoice();
  document.addEventListener(
    "load",
    function (e) {
      if (e.target && e.target.tagName === "IMG") scheduleLayout();
    },
    true
  );
  scheduleLayout();
})();

// The wall's sort toggle ("Date" / "My order", notes_body.html): the chip
// itself is a plain hx-get link built server-side, same division of labour
// as files.js's own SORT_COOKIE listener for the Files page's sort chips --
// htmx does the actual request and swap, and this only keeps the cookie in
// step so a write that doesn't ask for a specific order (a pin, a save, a
// delete) lands back on whatever was last chosen instead of resetting to
// "Date".
(function () {
  "use strict";

  var ORDER_COOKIE = "lifedash_note_order";

  document.addEventListener("click", function (e) {
    var chip = e.target.closest("[data-note-order]");
    if (!chip) return;
    document.cookie = ORDER_COOKIE + "=" + chip.dataset.noteOrder +
                      ";path=/;max-age=" + (10 * 365 * 24 * 3600) + ";samesite=lax";
  });
})();

// Drag-and-drop reordering, "My order" only -- SortableJS now, the same
// library (and the same `delay: 120, delayOnTouchOnly: true` shape) the
// Kanban board's own cards use (projects.js). The hand-rolled native-HTML5
// version this replaced worked, but never fired a `dragstart` at all from a
// synthetic mouse-driven gesture under Windows WebKit (a real engine
// limitation of native drag-initiation there, not this app's own code --
// see tools/webkit/README.md's "Known platform skip"); check_board_drag.mjs
// already proved Sortable's OWN drag (which falls back to its own
// mouse-tracked emulation once a `delay` is configured, rather than relying
// on the browser's native dragstart) passes on that same host, which is why
// this slice moves the wall onto it too.
//
// A tile only carries `draggable="true"` when the wall is rendered with
// order=="custom" (note_tile.html) -- in "Date" the attribute is simply
// absent. Rather than tracking that separately in JS, Sortable's own
// `draggable` OPTION is scoped to that exact selector
// (`.note-tile[draggable="true"]`), and wire() below refuses to even
// construct an instance when the grid has none -- so switching to "Date" or
// opening the archive (neither of which ever renders the attribute) leaves
// nothing for Sortable to grab, with no extra "is this the right order"
// check duplicated here. check_reorder.mjs's own
// `dateOrderHasNoDraggableTiles` assertion is a check on that HTML
// attribute directly, not on Sortable's internal state, and this leaves it
// untouched either way.
//
// `sort: false` -- MASONRY IS WHY. Sortable's normal live-reorder algorithm
// decides which neighbour to swap with by comparing DOM SIBLINGS' bounding
// boxes, which assumes an ordinary in-flow list (true for the Kanban
// board's own card lists) but not here: masonry (layout() above) positions
// every tile with `position: absolute`, shortest-column placement, so two
// adjacent DOM siblings routinely sit in different columns and are nowhere
// near each other on screen. Confirmed live (webkit's check_reorder.mjs,
// `aNowBeforeCAfterDrag`): with ordinary `sort` left on, a drop aimed at the
// top of one tile could still land the dragged tile somewhere else
// entirely, because Sortable's own proximity heuristic had nothing sensible
// to compare against. So this instance never rearranges the DOM itself --
// it exists purely to turn a real, OS-trusted drag gesture into an onEnd
// callback carrying the pointer's own final screen position, and
// dropTarget() below does the actual "which tile, which half" math the
// removed native-DnD dragover handler used to do live, once, the way a
// masonry wall actually has to be read: `document.elementFromPoint`, then
// the same vertical-midpoint rule as before. `before_id` still comes out of
// DOM order either way (the target tile's own `nextElementSibling`) -- the
// same linear order reorder_note() (services/notes.py) has always taken,
// masonry's own column layout never having touched it in the first place.
//
// PINNED RULE, client half: onEnd refuses to POST a reorder across the
// pinned/unpinned boundary -- the clamp in reorder_note() stays the
// backstop for a stale drag or a race, not the thing doing the work on
// every ordinary gesture.
//
// The OS-file drop onto a tile (further up this file, "Dropping files onto
// a note TILE") is untouched: it keys off `dataTransfer.types` including
// "Files", which a file dragged in from the Finder carries and a
// Sortable-driven internal drag never does (Sortable's own document-level
// dragover listener likewise only ever acts while ITS OWN drag is active,
// so an incoming file drag is invisible to it too) -- the two coexist the
// same way the native-DnD version and the file-drop code always did.
(function () {
  "use strict";

  if (!window.Sortable) return;
  if (!window.lifedashNotes) window.lifedashNotes = {};

  var instance = null;

  function destroy() {
    if (instance) { instance.destroy(); instance = null; }
  }

  function postReorder(noteId, beforeId) {
    var wall = document.getElementById("notes-wall");
    var tagInput = wall ? wall.querySelector('input[name="tag"]') : null;
    var qInput = wall ? wall.querySelector('input[name="q"]') : null;
    var body = new URLSearchParams({
      note_id: noteId, before_id: beforeId || "",
      tag: tagInput ? tagInput.value : "",
      q: qInput ? qInput.value : "",
    });

    fetch("/ui/notes/reorder", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
      body: body,
    })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
      .then(function (html) {
        if (!wall) return;
        window.lifedashNotes.applyWallHtml(wall, html);
      })
      // Silent, same as the checkbox-task and file-drop handlers elsewhere in
      // this file: a failed reorder leaves the wall exactly where it was,
      // which is what we already had (Sortable's own DOM move already
      // happened optimistically; the wall re-render either confirms it or,
      // on failure, the next real write puts the server's own order back).
      .catch(function () {});
  }

  function wire() {
    var grid = document.querySelector(".note-grid");
    // Already wired on THIS grid: leave it alone. Sortable's destroy()
    // strips the draggable attribute the server rendered, so a second
    // wire() on the same grid used to tear the first instance down and then
    // find "nothing draggable" -- and never rebuild. One htmx:afterSettle
    // used to mean one wire(); since v1.42 the wall's write responses carry
    // out-of-band header counts (slice 16B) and htmx settles each of those
    // separately, so the same grid now sees wire() more than once. The
    // check that caught it: tools/webkit/check_reorder.mjs, red on the host
    // and invisible from Docker.
    if (grid && instance && instance.el === grid) return;
    destroy();
    if (!grid) return;
    // order != "custom", or the archive: nothing carries draggable="true",
    // so there is nothing for Sortable to do here at all.
    if (!grid.querySelector('.note-tile[draggable="true"]')) return;

    // `sort: false` -- Sortable's normal live-swap algorithm decides which
    // neighbour to insert next to by comparing bounding boxes of DOM
    // SIBLINGS, an assumption that holds for an ordinary in-flow list (the
    // Kanban board's own card lists) but not for this one: masonry
    // (layout() above) positions tiles with `position: absolute`, so two
    // adjacent tiles in DOM order can sit in different columns and be
    // nowhere near each other on screen. Confirmed live: with `sort` left
    // on, a drag dropped near the TOP of a target tile could still land the
    // dragged tile somewhere else entirely, because Sortable's own
    // proximity heuristic had nothing sensible to compare. So this instance
    // never rearranges anything itself -- it exists purely to turn a real,
    // OS-trusted drag gesture (mouse today, `delayOnTouchOnly` on a touch
    // device) into an onEnd callback with the pointer's own final screen
    // position, and dropAfterTargetId() below does the actual "which tile,
    // which half" math the old dragover handler used to do live, once,
    // where a masonry wall is what the pointer is actually looking at:
    // `document.elementFromPoint`, then the SAME vertical-midpoint rule.
    instance = new window.Sortable(grid, {
      sort: false,
      delay: 120,
      delayOnTouchOnly: true,
      draggable: '.note-tile[draggable="true"]',
      // Clicks on a corner action or the copy-link chip must reach THEM, not
      // start a drag -- same selector the old click-to-open handler already
      // bails out on.
      filter: "a, button, input, textarea, label, .note-tile-actions",
      preventOnFilter: false,
      ghostClass: "note-tile-ghost",
      chosenClass: "note-tile-chosen",
      onEnd: function (evt) {
        var tile = evt.item;
        var noteId = (tile.id || "").replace(/^note-/, "");
        if (!noteId) return;

        var point = pointerPoint(evt.originalEvent);
        var target = point && dropTarget(point.x, point.y, tile);
        if (!target) return;   // dropped nowhere useful -- a no-op, same as before

        // PINNED RULE, client half: refuse a drop that would cross the
        // pinned/unpinned boundary, the same backstop reorder_note()
        // (services/notes.py) enforces server-side for a stale drag or a
        // race.
        if (target.tile.classList.contains("is-pinned") !== tile.classList.contains("is-pinned")) return;

        var beforeId;
        if (target.before) {
          beforeId = (target.tile.id || "").replace(/^note-/, "");
        } else {
          var next = target.tile.nextElementSibling;
          beforeId = next ? (next.id || "").replace(/^note-/, "") : "";
        }
        if (beforeId === noteId) return;   // dropped back where it started
        postReorder(noteId, beforeId);
      },
    });
  }

  function pointerPoint(originalEvent) {
    if (!originalEvent) return null;
    if (originalEvent.changedTouches && originalEvent.changedTouches.length) {
      var t = originalEvent.changedTouches[0];
      return { x: t.clientX, y: t.clientY };
    }
    if (typeof originalEvent.clientX === "number") {
      return { x: originalEvent.clientX, y: originalEvent.clientY };
    }
    return null;
  }

  // Which tile the pointer ended up over, and which half of it -- the exact
  // rule the removed native-DnD dragover handler used to apply live on
  // every hovered tile, now applied once, at drop, against whatever
  // elementFromPoint finds there.
  function dropTarget(x, y, draggedTile) {
    var el = document.elementFromPoint(x, y);
    var tile = el && el.closest && el.closest('.note-tile[draggable="true"]');
    if (!tile || tile === draggedTile) return null;
    var box = tile.getBoundingClientRect();
    return { tile: tile, before: y < box.top + box.height / 2 };
  }

  document.addEventListener("DOMContentLoaded", wire);
  document.body.addEventListener("htmx:afterSettle", wire);
  wire();
})();

// Fade only where the note is actually cut off. CSS cannot ask "did this
// overflow", so the class is set here and the gradient hangs off it -- without
// this, every one-line note wore a fade implying more text below. The fade is
// the only affordance: the tile itself is the click target, so there is no
// separate "Open" control to show or hide (removed 2026-09-07).
(function () {
  "use strict";

  function mark() {
    document.querySelectorAll(".note-tile").forEach(function (tile) {
      var body = tile.querySelector(".note-tile-body");
      if (!body) return;
      var clipped = body.scrollHeight - body.clientHeight > 4;
      body.classList.toggle("is-clipped", clipped);
    });
  }

  document.addEventListener("DOMContentLoaded", mark);
  document.body.addEventListener("htmx:afterSettle", mark);
  window.addEventListener("resize", mark);
  // Images arrive after layout and change the height under us.
  window.addEventListener("load", mark);
  mark();
})();

// Ticking a to-do on a tile writes it back into the note.
//
// Posted through htmx so it takes the same path as every other write here --
// the wall comes back re-rendered, which also keeps a note open in two tabs
// from disagreeing about what is ticked.
(function () {
  "use strict";

  document.addEventListener("change", function (e) {
    var box = e.target;
    if (!box.matches || !box.matches('.note-tile-body input[type="checkbox"][data-task]')) return;

    var tile = box.closest(".note-tile");
    var id = tile && tile.id.replace("note-", "");
    if (!id) return;

    var wall = document.getElementById("notes-wall");
    // Trash is read-only: a ticked box there must not edit the note.
    var trashFlag = wall ? wall.querySelector('input[name="archived"]') : null;
    if (trashFlag && trashFlag.value === "1") {
      box.checked = !box.checked;
      return;
    }

    // The same view filters every other wall write sends, so the answer is
    // the wall this tile is on (Archive, etc.) and not the live one.
    var body = addWallFilters(new URLSearchParams({ index: box.dataset.task }));

    // Optimistic: the box stays where the user put it while the round trip
    // happens, and the re-render confirms it a moment later.
    fetch("/ui/notes/" + id + "/task", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" },
      body: body,
    })
      .then(function (r) {
        return r.ok ? r.text() : Promise.reject(new Error(r.status));
      })
      .then(function (html) {
        if (wall) window.lifedashNotes.applyWallHtml(wall, html);
      })
      .catch(function () {
        // Put it back rather than leaving a tick the note doesn't have.
        box.checked = !box.checked;
      });
  });
})();


// A to-do's checkbox gets a finger-sized target on touch screens.
//
// The box is a native <input> hung absolutely in the list's gutter (see LIST
// GEOMETRY in app.css), about 15px at phone sizes, and a miss on a tile
// opened the note instead of ticking it. An <input> can't grow its hit box
// without growing what it draws, and the markup can't change (the
// serializer owns its shape), so a tap that lands within a 44px square
// centred on a box is handed to that box here. Capture phase, so the tile's
// open-on-click handler never sees it. The box's own click() does the rest:
// it toggles, and fires the same click/change the editor and the tile
// already listen for.
(function () {
  "use strict";

  var COARSE = window.matchMedia("(pointer: coarse)");
  var REACH = 22;   // half of the 44px touch-target floor

  document.addEventListener("click", function (e) {
    if (!COARSE.matches || e.button !== 0) return;
    // Anything that already does something on a tap keeps it.
    if (!e.target.closest || e.target.closest("a, button, input, textarea, select")) return;
    // The panel or tile, not just the note body: the gutter left of a box
    // can sit in the panel's own padding, outside .note-rich.
    var scope = e.target.closest(".note-tile, .note-modal-panel, .note-rich");
    if (!scope) return;

    var best = null, bestDist = Infinity;
    scope.querySelectorAll('.note-tile-body li.note-task > input[type="checkbox"], .note-rich li.note-task > input[type="checkbox"]').forEach(function (box) {
      if (box.disabled) return;
      var r = box.getBoundingClientRect();
      var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      var dx = Math.abs(e.clientX - cx), dy = Math.abs(e.clientY - cy);
      if (dx > REACH || dy > REACH) return;
      var d = dx * dx + dy * dy;
      if (d < bestDist) { best = box; bestDist = d; }
    });
    if (!best) return;

    e.preventDefault();
    e.stopPropagation();
    best.click();
  }, true);
})();


// Dropping files onto a note TILE -- the read-only card on the wall.
//
// The modal wraps a live editor that knows where the caret is. A tile is
// server-rendered HTML with no editor attached, so there is exactly one
// sensible place for a dropped file to go: the end of the note.
// It uploads through the same endpoint and then posts the resulting markdown
// to /ui/notes/{id}/attach, which appends it and re-renders the wall.
(function () {
  "use strict";

  var MAX_DROP_FILES = 200;

  function toast(message) {
    if (window.lifedash && window.lifedash.toast) window.lifedash.toast(message);
  }

  // Depth counter, not a bare class toggle: dragging across a child element
  // fires dragleave on the parent, and the naive version flickers the whole
  // time the pointer is moving over the card.
  var depth = 0;
  var active = null;

  function clear() {
    depth = 0;
    if (active) active.classList.remove("is-dropping");
    active = null;
  }

  document.addEventListener("dragenter", function (e) {
    var tile = e.target.closest && e.target.closest(".note-tile");
    if (!tile || !e.dataTransfer) return;
    if (Array.prototype.indexOf.call(e.dataTransfer.types, "Files") === -1) return;
    e.preventDefault();
    if (active !== tile) { clear(); active = tile; }
    depth += 1;
    tile.classList.add("is-dropping");
  });

  document.addEventListener("dragover", function (e) {
    if (!active) return;
    if (e.target.closest && e.target.closest(".note-tile") === active) e.preventDefault();
  });

  document.addEventListener("dragleave", function (e) {
    if (!active) return;
    if (!e.target.closest || e.target.closest(".note-tile") !== active) return;
    depth -= 1;
    if (depth <= 0) clear();
  });

  document.addEventListener("dragend", clear);

  document.addEventListener("drop", function (e) {
    var tile = e.target.closest && e.target.closest(".note-tile");
    if (!tile || !e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
    e.preventDefault();
    clear();

    var noteId = (tile.id || "").replace("note-", "");
    if (!noteId) return;

    // Same synchronous-read rule as the editor's own drop handler: the item
    // list is emptied when this event finishes dispatching.
    var entries = [];
    var items = e.dataTransfer.items;
    if (items && items.length && items[0].webkitGetAsEntry) {
      for (var i = 0; i < items.length; i++) {
        var entry = items[i].webkitGetAsEntry();
        if (entry) entries.push(entry);
      }
    }

    var files = [];
    var walk = entries.length
      ? window.lifedashNotes.walkEntries(entries, files, MAX_DROP_FILES)
      : Promise.resolve(Array.prototype.forEach.call(e.dataTransfer.files, function (f) {
          files.push({ file: f, path: "" });
        }));

    tile.classList.add("is-uploading");
    walk
      .then(function () {
        if (!files.length) return null;
        if (files.length > MAX_DROP_FILES) {
          files = files.slice(0, MAX_DROP_FILES);
          toast("Only the first " + MAX_DROP_FILES + " files were attached.");
        }
        // Sequential, so the note ends up with them in the order they sit on
        // disk rather than in whatever order the network finished.
        var markdown = [];
        return files.reduce(function (chain, item) {
          return chain.then(function () {
            return window.lifedashNotes.postUpload(item.file, item.path)
              .then(function (data) { markdown.push(data.markdown); })
              .catch(function (err) {
                // Silent skip, same as everywhere else a cancel surfaces --
                // the file just isn't in `markdown`, and the queue moves on.
                if (err.cancelled) return;
                toast("Couldn't attach " + (item.path || item.file.name) + ": " + err.message);
              });
          });
        }, Promise.resolve()).then(function () { return markdown.join("\n\n"); });
      })
      .then(function (markdown) {
        if (!markdown) { tile.classList.remove("is-uploading"); return; }
        var body = new URLSearchParams();
        body.set("markdown", markdown);
        return fetch("/ui/notes/" + noteId + "/attach", {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded",
            "HX-Request": "true",
          },
          body: body,
        })
          .then(function (r) { return r.ok ? r.text() : Promise.reject(new Error(r.status)); })
          .then(function (html) {
            var wall = document.getElementById("notes-wall");
            if (!wall) return;
            window.lifedashNotes.applyWallHtml(wall, html);
          });
      })
      .catch(function () {
        tile.classList.remove("is-uploading");
        toast("Couldn't attach that to the note.");
      });
  });
})();

// The note's number is its address, and clicking it hands you that address.
//
// #47 on a tile, or in the open editor's header, has always been the note's
// id -- but an id nobody can act on is trivia, and "/notes?note=47" is a real
// deep link that reopens exactly this note. So the chip copies it instead of
// sitting there decoratively, the same way a bookmark tile copies a value on
// click -- see [data-bm-copy] in bookmarks.js, which this mirrors, down to
// how it flashes.
//
// It is a <button> now rather than a bare span, which is what actually keeps
// this click from opening the note: the tile's own open-on-click handler
// (above, "Open a note by clicking it") already bails on anything matching
// `closest("a, button, input, textarea, label, .note-tile-actions")`, and a
// <button> satisfies that on its own, in either registration order. The
// modal's backdrop-click-to-close is separately safe on its own terms -- it
// only fires when the click TARGET is the backdrop element itself, which a
// click on a header button never is. preventDefault/stopPropagation below are
// not what is holding either of those open; they are what stop this click
// from being reinterpreted by anything else that ever gets added to the tile
// or the modal later, without that code having to know this button exists.
(function () {
  "use strict";

  // One timer per chip: clicking a second note's number while the first is
  // still showing "copied" must not cancel the first one's revert, and
  // clicking the SAME chip again before it reverts must not stack two
  // reverts that race to decide what text is left behind.
  var timers = new WeakMap();
  // The label to restore once "copied" reverts. Slice 17A gave this shared
  // handler a second caller whose label ISN'T "#47" -- the note menu's own
  // Copy link item reads "Copy link" (the number moved to the menu's
  // separate, non-interactive header line) -- so the revert can no longer
  // assume "#" + the id. Captured per chip rather than read fresh off
  // chip.textContent at revert time, because by then that always says
  // "copied": a second click landing mid-flash needs the ORIGINAL label,
  // not whatever the chip happens to say right now.
  var originals = new WeakMap();

  function flash(chip) {
    var prev = timers.get(chip);
    if (prev) window.clearTimeout(prev);
    if (!chip.classList.contains("is-copied")) {
      originals.set(chip, chip.textContent);
    }
    chip.classList.add("is-copied");
    chip.textContent = "copied";
    timers.set(chip, window.setTimeout(function () {
      chip.classList.remove("is-copied");
      chip.textContent = originals.get(chip) || ("#" + chip.dataset.noteLink);
      timers.delete(chip);
    }, 900));
  }

  document.addEventListener("click", function (e) {
    var chip = e.target.closest("[data-note-link]");
    if (!chip) return;
    e.preventDefault();
    e.stopPropagation();

    var url = location.origin + "/notes?note=" + chip.dataset.noteLink;

    // Same ladder as bookmarks.js's [data-bm-copy], and the middle rung is
    // the one that matters: the async clipboard API needs a secure context,
    // this dashboard is plain HTTP and never getting a certificate, so
    // execCommand("copy") through an off-screen textarea is the path that
    // actually runs here. What it does NOT share with bookmarks.js is the
    // window.prompt last resort -- this file has a standing rule against
    // prompt (it blocks the tab and shoves the page around on a phone; see
    // the in-page link entry that replaced one), so total failure says so in
    // a toast instead of a dialog.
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
      if (ok) flash(chip);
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
      done.then(function () { flash(chip); }, manual);
      return;
    }
    manual();
  });
})();

// Slice 16B: the header's "?" became a "..." menu (Column options, Trash,
// Help) -- the owner's own request, so a real screen-reader/keyboard user gets
// real menu semantics rather than a div that merely looks like one. This is
// a plain, from-scratch implementation rather than a widened copy of the
// help drawer's own focus trap (app.js) or files.js's <details>-based "more"
// menu: neither of those exposes role="menu"/aria-expanded, and the brief
// asks for exactly that, plus arrow-key travel and click-outside, which a
// <details> disclosure doesn't give you for free either.
//
// The Help item inside the menu keeps its OWN [data-help-open] /
// hx-get="/ui/help/notes" / aria-label -- the exact attributes the bare "?"
// button always carried -- so app.js's Shift+/ handler
// (`document.querySelector("[data-help-open]").click()`) and
// tests/test_phase137_phone_headers.py's sibling assertions about that
// button keep working unmodified even though it now lives inside a
// dropdown instead of standing alone in the header.
//
// Slice 17A generalised this into ONE implementation shared with the note
// editor's own "..." menu (note_editor_modal.html), rather than forking a
// second copy for it: any element is a menu root as long as it carries a
// descendant with aria-haspopup="menu" (the button) and one with role="menu"
// (the list) -- true of both the wall's [data-notes-menu] and the note
// modal's [data-note-modal-menu], with no attribute renaming needed on
// either. `document.querySelectorAll` picks up whichever of the two (or
// both, if a note happens to be open over the wall) exist on the page at
// the moment of the click/keypress, so nothing here special-cases which
// page it is running on.
(function () {
  "use strict";

  function menuRoots() {
    return [].slice.call(document.querySelectorAll("[data-notes-menu], [data-note-modal-menu]"));
  }
  function menuBtn(root) { return root && root.querySelector('[aria-haspopup="menu"]'); }
  function menuList(root) { return root && root.querySelector('[role="menu"]'); }
  function items(root) {
    var list = menuList(root);
    if (!list) return [];
    // :not([hidden]) -- the note menu's own Download files carries
    // role="menuitem" even while hidden (no attachment to zip yet); without
    // this an arrow key could land on it and .focus() it into nothing.
    return [].slice.call(list.querySelectorAll('[role="menuitem"]:not([hidden])'));
  }

  function isOpen(root) {
    var btn = menuBtn(root);
    return !!btn && btn.getAttribute("aria-expanded") === "true";
  }

  function open(root, focusIndex) {
    var btn = menuBtn(root), list = menuList(root);
    if (!btn || !list) return;
    btn.setAttribute("aria-expanded", "true");
    list.hidden = false;
    var all = items(root);
    if (!all.length) return;
    var i = focusIndex;
    if (i === undefined || i < 0) i = 0;
    if (i >= all.length) i = all.length - 1;
    all[i].focus();
  }

  function close(root, returnFocus) {
    var btn = menuBtn(root), list = menuList(root);
    if (!btn || !list) return;
    btn.setAttribute("aria-expanded", "false");
    list.hidden = true;
    if (returnFocus) btn.focus();
  }

  // Every other open root -- belt and braces in case two are ever open at once.
  function closeOthers(except_) {
    menuRoots().forEach(function (r) {
      if (r !== except_ && isOpen(r)) close(r, false);
    });
  }

  document.addEventListener("click", function (e) {
    var btnRoot = e.target.closest("[data-notes-menu], [data-note-modal-menu]");
    if (btnRoot && e.target.closest('[aria-haspopup="menu"]')) {
      e.preventDefault();
      var wasOpen = isOpen(btnRoot);
      closeOthers(btnRoot);
      if (wasOpen) close(btnRoot, false);
      else open(btnRoot, 0);
      return;
    }
    // A menuitem click (Trash's <a>, a column chip, Help, the note menu's
    // Copy link/Revisions/Download files) closes the menu, same as any
    // native one does once you've picked something. The note menu's colour
    // swatches carry no role="menuitem" so picking one does NOT hit this.
    var itemRoot = e.target.closest("[data-notes-menu], [data-note-modal-menu]");
    if (itemRoot && e.target.closest('[role="menuitem"]')) {
      close(itemRoot, false);
      return;
    }
    // Click-outside: anywhere else while a root is open.
    menuRoots().forEach(function (root) {
      if (isOpen(root) && !root.contains(e.target)) close(root, false);
    });
  });

  // Capture phase, same reasoning as the help drawer's own Escape listener
  // (app.js) and the Linked panel's (notes.js, above): only registered
  // behaviour-wise while open (checked inside, not by attach/detach, since
  // this fires globally but isOpen() makes every other keypress on the page
  // a no-op two property reads deep) and it has to win the race against the
  // note editor's own bubble-phase Escape if a note happens to be open at
  // the same time as this menu -- which, since slice 17A, it legitimately
  // can be: Escape with the note's own "..." menu open must close only the
  // menu, never the note behind it. subOverlayOpen's own guard in wireModal
  // is the second line of defense for exactly that race.
  document.addEventListener("keydown", function (e) {
    var root = menuRoots().filter(isOpen)[0];
    if (!root) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close(root, true);
      return;
    }
    var all = items(root);
    if (!all.length) return;
    var current = all.indexOf(document.activeElement);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      all[(current + 1 + all.length) % all.length].focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      all[(current - 1 + all.length) % all.length].focus();
    } else if (e.key === "Home") {
      e.preventDefault();
      all[0].focus();
    } else if (e.key === "End") {
      e.preventDefault();
      all[all.length - 1].focus();
    } else if (e.key === "Tab") {
      // A real menu doesn't hand focus off to the rest of the page while
      // open -- Tab closes it first, same as clicking away does, rather
      // than leaving a dropdown open behind whatever gets focused next.
      close(root, false);
    }
  }, true);

  // The wall re-renders (a write, or pulse.js's own apply()) replace the
  // whole header's menu markup wholesale on some responses and leave it
  // alone on others -- either way, a menu that was open when its DOM got
  // swapped out from under it would otherwise leave the OLD button's
  // aria-expanded stuck "true" with no listener left pointing at the new
  // one. Simplest fix: any afterSettle closes whatever menu exists now,
  // fresh markup always starts collapsed same as a real page load.
  document.body.addEventListener("htmx:afterSettle", function () {
    menuRoots().forEach(function (root) { close(root, false); });
  });
})();
