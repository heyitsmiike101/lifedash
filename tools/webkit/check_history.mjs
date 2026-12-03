// Phase 79: a history panel in the note editor -- past versions of a note,
// each one viewable and restorable.
//
// Three things only a real browser can answer: does the history overlay
// actually sit ABOVE the note modal (which stays open behind it) rather than
// replacing it, does Escape close only the topmost thing open, and does
// clicking Restore really put the old body back in the editor that's still
// open on screen.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_history.mjs <base-url>");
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

async function openNote(title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

async function appendLine(text) {
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type(text);
  // Past AUTOSAVE_DELAY (800ms in notes.js) with room to spare.
  await page.waitForTimeout(1200);
}

const note = await openNote("History check", SEED_BODY);

// Two edits, distinct bodies, each waiting past the autosave debounce -- the
// FIRST one is what leaves the seed body behind as a revision (update_note's
// snapshot rule always records the very first change to a note; see
// services/notes.py). The second is here because the feature request
// specifically asks for "edited twice" -- coalescing may or may not fold it
// into the same revision, and this check does not depend on which.
await appendLine("edit one");
await appendLine("edit two");

// Slice 17A: Revisions moved into the note's own "..." menu -- open it first,
// same as a real click would have to.
await page.click("[data-note-modal-menu-btn]");
await page.click("[data-note-modal-history]");
await page.waitForSelector(".note-history-backdrop");

const historyZ = await page.evaluate(() =>
  parseInt(getComputedStyle(document.querySelector(".note-history-backdrop")).zIndex, 10));
const modalZ = await page.evaluate(() =>
  parseInt(getComputedStyle(document.querySelector(".note-modal-backdrop")).zIndex, 10));
report.historyAboveModal = historyZ > modalZ;
report.modalStillOpenBehindHistory = (await page.$("[data-note-modal]")) !== null;

await page.waitForSelector(".note-history-row");
report.hasAtLeastOneRevision = (await page.locator(".note-history-row").count()) > 0;

// Escape closes ONLY the history overlay -- the note modal underneath stays
// open, same "topmost wins" race the file-viewer and lightbox already prove.
await page.keyboard.press("Escape");
await page.waitForTimeout(150);
report.historyGoneAfterEscape = (await page.$(".note-history-backdrop")) === null;
report.modalStillOpenAfterHistoryEscape = (await page.$("[data-note-modal]")) !== null;

// Reopen, view the revision, and restore it.
await page.click("[data-note-modal-menu-btn]");
await page.click("[data-note-modal-history]");
await page.waitForSelector(".note-history-row");
await page.click(".note-history-row");
await page.waitForSelector(".note-history-rendered");

const viewText = await page.textContent(".note-history-rendered");
report.viewShowsTheOldBody = viewText.includes(SEED_BODY);

await page.click("[data-history-restore]");
// Restore follows an HX-Redirect to /notes?note=<id>, which is a full
// navigation -- wait for the editor to come back rather than for any one
// element to detach.
await page.waitForFunction(() => {
  const b = document.querySelector("[data-note-modal-body]");
  return b && b.dataset.noteEditorReady === "1";
}, { timeout: 15000 });

const restoredBody = await page.textContent("[data-note-modal-body]");
report.restoreBroughtBackTheOldBody = restoredBody.includes(SEED_BODY);
report.restoredBodyNoLongerHasTheLaterEdits =
  !restoredBody.includes("edit one") && !restoredBody.includes("edit two");

await page.click("[data-note-modal-close]");
await page.waitForTimeout(300);
await drop(note);

await browser.close();
console.log(JSON.stringify(report));
