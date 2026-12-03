// One upload, one bar. Shared by every page that uploads anything.
//
// The old Files strip was a single bar showing "12 of 240", which is honest
// about the queue and useless about the file: a 3GB video and a 4KB text file
// looked identical while one of them sat there for a minute. A row per file
// makes the slow one obvious, and makes a failure point at the file that
// failed instead of at the batch.
//
// It lives on document.body rather than inside a page's own markup because
// uploads outlive the thing that started them: navigating a folder swaps the
// Files pane out from under an in-flight upload, and a progress bar that is a
// child of that pane disappears mid-transfer.
window.lifedashUploads = (function () {
  "use strict";

  var stack = null;
  // Failures stay up long enough to be read, then leave on their own; a
  // success has nothing to say and goes immediately.
  var FAILURE_LINGER_MS = 6000;

  function container() {
    if (stack && stack.isConnected) return stack;
    stack = document.createElement("div");
    stack.className = "upload-stack";
    stack.setAttribute("role", "status");
    stack.setAttribute("aria-live", "polite");
    document.body.appendChild(stack);
    return stack;
  }

  function prune() {
    if (stack && stack.isConnected && !stack.children.length) {
      stack.remove();
      stack = null;
    }
  }

  function shortName(name) {
    var text = String(name || "file");
    // Keep the END: "trip/day1/IMG_0042.jpg" and a long filename both differ
    // from their neighbours at the tail, not the head.
    return text.length > 42 ? "…" + text.slice(-41) : text;
  }

  // Returns a handle. Every method is safe to call more than once and safe to
  // call after the row is gone -- an upload queue with retries will do both.
  //
  // A row appears the moment it is created, before its transfer starts. That
  // matters because uploads run in ORDER (a dropped folder should land in the
  // order it sits on disk), so without this only the in-flight file would have
  // a bar and a ten-file drop would look like a one-file drop.
  function start(name, queued) {
    var row = document.createElement("div");
    row.className = "upload-row";

    var label = document.createElement("span");
    label.className = "upload-name";
    label.textContent = shortName(name);

    var bar = document.createElement("progress");
    bar.max = 100;
    bar.value = 0;

    var pct = document.createElement("span");
    pct.className = "upload-pct";
    pct.textContent = queued ? "…" : "0%";
    if (queued) row.classList.add("is-queued");

    // One button, whether the row is queued or already in flight -- a cancel
    // is a cancel either way, and send() (below) is what tells the two cases
    // apart. Not built for the failed state: fail() below removes it, because
    // a row already explaining what went wrong has nothing left to cancel.
    var cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "upload-cancel";
    cancelBtn.setAttribute("aria-label", "Cancel upload");
    cancelBtn.textContent = "×";

    row.appendChild(label);
    row.appendChild(bar);
    row.appendChild(pct);
    row.appendChild(cancelBtn);
    container().appendChild(row);

    var finished = false;
    // Set by send() once the XHR for THIS row exists. Still null for a row
    // that is only queued -- there is nothing to abort yet, only a flag to
    // raise so send() can skip opening the request when this file's turn
    // comes round.
    var xhr = null;
    var cancelled = false;

    var handle = {
      // Called when this file's turn actually comes round.
      begin: function () {
        if (finished || !row.isConnected) return;
        row.classList.remove("is-queued");
        pct.textContent = "0%";
      },
      update: function (loaded, total) {
        if (finished || !row.isConnected) return;
        row.classList.remove("is-queued");
        if (!total) return;
        var value = Math.max(0, Math.min(100, (loaded / total) * 100));
        bar.value = value;
        pct.textContent = Math.round(value) + "%";
      },
      done: function () {
        if (finished) return;
        finished = true;
        row.remove();
        prune();
      },
      fail: function (message) {
        if (finished) return;
        finished = true;
        row.classList.add("is-failed");
        bar.remove();
        pct.remove();
        cancelBtn.remove();
        label.textContent = shortName(name) + " — " + (message || "failed");
        setTimeout(function () {
          row.remove();
          prune();
        }, FAILURE_LINGER_MS);
      },
      // Internal -- used only by send(), not part of the contract a caller
      // like notes.js or files.js relies on.
      _attachXhr: function (x) { xhr = x; },
      _cancelled: function () { return cancelled; },
    };

    cancelBtn.addEventListener("click", function () {
      if (finished) return;
      cancelled = true;
      // In flight: abort the real request. xhr.onabort (wired in send())
      // resolves the transfer as {ok:false, cancelled:true} -- it does not
      // touch the row itself, because the row is already gone by the time
      // that fires.
      if (xhr) xhr.abort();
      // A cancel is not a failure -- no lingering, no message, gone now,
      // whether the file was mid-transfer or still waiting its turn.
      finished = true;
      row.remove();
      prune();
    });

    return handle;
  }

  // XHR rather than fetch, and this is the entire reason the helper exists:
  // fetch cannot report upload progress at all. The streaming request body
  // that would fix that is not available in every browser this is opened in.
  // `nameOrHandle` takes an existing handle so a queue can show every file up
  // front and hand each row to its own transfer when it starts.
  function send(url, formData, nameOrHandle, extraHeaders) {
    var handle = (nameOrHandle && typeof nameOrHandle.update === "function")
      ? nameOrHandle
      : start(nameOrHandle);
    // Cancelled while still queued: this file's turn has come round in a
    // sequential queue (files.js, notes.js's folder drop), but the × was
    // already clicked and the row already removed itself. No request ever
    // goes out for it -- resolving here is what lets the queue move on to
    // the next file without opening one.
    if (handle._cancelled && handle._cancelled()) {
      return Promise.resolve({ ok: false, cancelled: true });
    }
    handle.begin();
    return new Promise(function (resolve) {
      var xhr = new XMLHttpRequest();
      if (handle._attachXhr) handle._attachXhr(xhr);
      xhr.open("POST", url);
      xhr.setRequestHeader("HX-Request", "true");
      Object.keys(extraHeaders || {}).forEach(function (k) {
        xhr.setRequestHeader(k, extraHeaders[k]);
      });
      xhr.upload.onprogress = function (e) {
        if (e.lengthComputable) handle.update(e.loaded, e.total);
      };
      xhr.onload = function () {
        var data = null;
        try { data = JSON.parse(xhr.responseText); } catch (err) { /* not json */ }
        var ok = xhr.status >= 200 && xhr.status < 300 && (!data || data.ok !== false);
        if (ok) {
          handle.done();
          resolve({ ok: true, data: data, text: xhr.responseText });
        } else {
          var why = (data && (data.error || data.detail)) || ("failed (" + xhr.status + ")");
          handle.fail(why);
          resolve({ ok: false, error: why });
        }
      };
      xhr.onerror = function () {
        handle.fail("network error");
        resolve({ ok: false, error: "network error" });
      };
      // The cancel button already removed the row by the time this fires --
      // see its click handler above -- so this only resolves the transfer.
      // Not handle.fail(): a cancel is not a failure, and fail() is safe to
      // call late anyway but would be doing work (lingering, a message)
      // nobody asked for.
      xhr.onabort = function () {
        resolve({ ok: false, cancelled: true });
      };
      xhr.send(formData);
    });
  }

  return { start: start, send: send };
})();
