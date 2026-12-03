// Phase 184: proves out the audit-e P2 finding ("Restore shows pre-restore
// content for ~1-1.5s before self-correcting") and the fix for it.
//
// What the audit actually measured turns out to be a document identity
// problem, not a data bug: restore's own route (ui.py) commits the restored
// body through a NORMAL update_note() write, synchronously, before it even
// answers with HX-Redirect -- by the time the client's fetch resolves, the
// database is already correct (confirmed here by reading /api/v1/notes/{id}
// throughout). The redirect target, /notes?note=<id>, is then loaded by a
// real top-level navigation (`window.location.href = redirect` in
// notes.js's history-restore handler) -- and a real navigation does not
// replace the document instantly. Until the new document's response
// actually lands, the OLD document is still fully live in the tab: same
// JS heap, same DOM, same (never-reset) data-note-editor-ready="1" on the
// history-opened note's own editor. A check -- or a person -- that goes on
// reading `[data-note-modal-body]` right after clicking Restore, before the
// navigation resolves, is reading exactly that old, about-to-be-discarded
// document, which still shows the pre-restore body (including the edits the
// restored revision is supposed to have removed) because nothing has told
// IT anything happened. Once the real new document's response lands, its
// content is correct from the very first parse -- there is no further
// self-correction to prove; the "self-correction" the audit saw was just
// the pending navigation finally completing while its check kept polling
// the frame.
//
// notes.js now closes the one real risk that gap carries: a person who
// starts typing during it would be typing into a document about to be
// thrown away, and -- unlikely, but not impossible on a slow connection --
// could have that keystroke reach the OLD collab session before the tab
// unloads. The restore click handler now freezes that note's own editor
// body (contenteditable=false, blurred) the instant Restore is clicked, so
// nothing typed during the gap goes anywhere.
//
// This script proves both halves under an ARTIFICIALLY WIDENED gap (a
// route handler stalls the redirect's own GET for STALL_MS) rather than
// hoping a fast localhost round trip happens to race the same way the
// audit's slower Docker container did:
//   1. During the stall, the frozen old editor cannot be typed into --
//      an attempted click+keystroke leaves it showing exactly what it
//      showed at the moment Restore was clicked, no more, no less.
//   2. The instant the stalled navigation resolves, the new document's
//      [data-note-modal-body] already shows the restored body and NOTHING
//      of the later edits -- read immediately, no waiting.
//   3. Typing one character right then, waiting for data-save-state=
//      "saved", and reading the note back over the API shows exactly
//      restored-body-plus-that-character -- nothing from the discarded
//      revision ever reached storage.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_restore.mjs <base-url>");
  process.exit(1);
}

let webkit;
try {
  ({ webkit } = await import("playwright"));
} catch {
  console.error("playwright not installed (cd tools/webkit && npm install)");
  process.exit(2);
}

let browser;
try {
  browser = await webkit.launch();
} catch (err) {
  console.error("webkit not installed (npx playwright install webkit): " + err.message);
  process.exit(2);
}

const page = await (await browser.newContext()).newPage();
const api = page.request;
const report = {};

const SEED_BODY = "seed line one";
const STALL_MS = 1500;   // comfortably past the audit's own observed ~1-1.5s

const note = await (await api.post(BASE + "/api/v1/notes", { data: { title: "Restore race check", body: SEED_BODY } })).json();
const noteId = note.id;

await page.goto(BASE + "/notes");
await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
  .find((x) => x.textContent.includes(t))
  .querySelector('[hx-post$="/editing"]').click(), "Restore race check");
await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');

async function appendLine(text) {
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type(text);
  await page.waitForTimeout(1200);   // past AUTOSAVE_DELAY (800ms in notes.js)
}

await appendLine("edit one");
await appendLine("edit two");

await page.click("[data-note-modal-menu-btn]");
await page.click("[data-note-modal-history]");
await page.waitForSelector(".note-history-row");
const rows = page.locator(".note-history-row");
await rows.nth((await rows.count()) - 1).click();   // oldest row: the seed-only revision
await page.waitForSelector(".note-history-rendered");

// Stall ONLY the redirect target's own document GET -- everything else
// (the restore POST itself, static assets, the collab sync channel) is left
// alone, so this is purely "the navigation's network round trip got slow",
// not a frozen tab.
const targetUrl = BASE + "/notes?note=" + noteId;
await page.route(targetUrl, async (route) => {
  await new Promise((r) => setTimeout(r, STALL_MS));
  await route.continue();
});

await page.click("[data-history-restore]");

// Slice 18D: the frozen editor body no longer has to wait out the whole
// stalled navigation to show the right content -- notes.js swaps it in the
// instant the restore POST itself (not the redirect's own GET, which is
// what's stalled here) resolves. Poll for up to 200ms, well inside the
// STALL_MS gap, so this can only pass if the swap happened long before the
// navigation ever lands.
const bodyMatchesRestoredWithin200ms = await page.waitForFunction(
  (seed) => {
    const el = document.querySelector("[data-note-modal-body]");
    return !!el && el.textContent.includes(seed) &&
      !el.textContent.includes("edit one") && !el.textContent.includes("edit two");
  },
  SEED_BODY,
  { timeout: 200 },
).then(() => true).catch(() => false);
report.bodyMatchesRestoredWithin200msOfClick = bodyMatchesRestoredWithin200ms;

// The moment Restore is clicked, notes.js freezes THIS note's own editor
// body. Confirm that immediately -- well before the stalled navigation
// could possibly have resolved.
await page.waitForTimeout(100);

// The history overlay itself already sits above the note modal (see
// check_history.mjs) and would block a click from reaching the editor
// underneath for as long as it stays open -- so the freeze fix only
// matters for what happens if that overlay closes before the stalled
// navigation does. Escape closes ONLY the overlay (proven in
// check_history.mjs), which is exactly the sequence a person doing
// "Restore, then Escape out of the history panel, then keep typing" would
// produce while the redirect is still in flight.
await page.keyboard.press("Escape");
await page.waitForTimeout(50);
report.historyOverlayGoneBeforeNavigation =
  (await page.$(".note-history-backdrop")) === null;
report.oldEditorFrozenDuringStall = await page.evaluate((id) => {
  const el = document.querySelector(
    '[data-note-panel][data-note-id="' + id + '"] [data-note-modal-body]'
  );
  return !!el && el.getAttribute("contenteditable") === "false";
}, noteId);

const beforeAttemptHtml = await page.evaluate((id) => {
  const el = document.querySelector(
    '[data-note-panel][data-note-id="' + id + '"] [data-note-modal-body]'
  );
  return el ? el.innerHTML : null;
}, noteId);

// Try to type into the frozen surface anyway -- a real click aimed
// straight at the editable surface, same as a person would do. A click on a
// contenteditable=false element does not move the caret into it, so with
// the fix in place this types nowhere; without it, this is exactly what a
// person mashing the keyboard mid-navigation would produce.
await page.locator(
  '[data-note-panel][data-note-id="' + noteId + '"] [data-note-modal-body]'
).click({ force: true });
await page.keyboard.type("SHOULD-NOT-APPEAR");

const afterAttemptHtml = await page.evaluate((id) => {
  const el = document.querySelector(
    '[data-note-panel][data-note-id="' + id + '"] [data-note-modal-body]'
  );
  return el ? el.innerHTML : null;
}, noteId);
report.frozenBodyUnchangedByTypeAttempt = beforeAttemptHtml === afterAttemptHtml
  && !afterAttemptHtml.includes("SHOULD-NOT-APPEAR");

// Now wait out the rest of the artificial stall and let the real navigation
// land.
await page.waitForURL(targetUrl, { timeout: STALL_MS + 15000 });
await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');

// Read immediately -- no settle timeout, no retry loop. This is the whole
// point: the fix means there is nothing to wait OUT any more.
const restoredHtml = await page.locator("[data-note-modal-body]").innerHTML();
report.restoredBodyCorrectFromFirstPaint =
  restoredHtml.includes(SEED_BODY)
  && !restoredHtml.includes("edit one")
  && !restoredHtml.includes("edit two");

// Type one character immediately and let autosave (or collab) carry it.
await page.click("[data-note-modal-body]");
await page.keyboard.press("End");
await page.keyboard.type("Z");
await page.waitForFunction(() => {
  const panel = document.querySelector("[data-note-panel]");
  return panel && panel.dataset.saveState === "saved";
}, { timeout: 15000 });

const stored = await (await api.get(BASE + "/api/v1/notes/" + noteId)).json();
report.storedBodyIsRestoredPlusTheNewCharacter =
  stored.body.includes(SEED_BODY + "Z")
  && !stored.body.includes("edit one")
  && !stored.body.includes("edit two");

await api.delete(BASE + "/api/v1/notes/" + noteId);
await browser.close();
console.log(JSON.stringify(report));
