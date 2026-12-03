// Phase 84: a note templates library, and the delete confirmation moving
// from a full-width bar at the top of the note to a small popover anchored
// above the Delete button.
//
// Four things only a real browser can answer: does saving a note as a
// template actually make it disappear from the wall behind the modal, does
// the library overlay open above the wall and its own preview open Use into
// a real editor titled with the date suffix, and does the delete
// confirmation now appear as a popover near the FOOT of the panel rather
// than a bar across its top.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_templates.mjs <base-url>");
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

async function createNote(title, body) {
  return (await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json());
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

async function openNoteById(id) {
  await page.goto(BASE + "/notes?note=" + id);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

// ---------------------------------------------------------- save as template

const note = await createNote("Templates check", "the agenda");
await openNoteById(note.id);

await page.click("[data-note-modal-template]");
// leave() closes the modal and applies the wall it was handed once the
// write lands -- wait for the modal itself to go rather than for any one
// tile, since the wall swap and the modal's removal are not the same event.
await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 10000 });

report.tileGoneFromWallAfterSavingAsTemplate =
  (await page.locator(".note-tile", { hasText: "Templates check" }).count()) === 0;

// -------------------------------------------------------------- the library

await page.click("[data-notes-templates-open]");
await page.waitForSelector(".note-library-backdrop");

const libraryZ = await page.evaluate(() =>
  parseInt(getComputedStyle(document.querySelector(".note-library-backdrop")).zIndex, 10));
report.libraryAboveEverything = libraryZ >= 150;

await page.waitForSelector("[data-library-open]");
report.cardShowsInTheLibrary =
  (await page.locator("[data-library-open]", { hasText: "Templates check" }).count()) > 0;

await page.locator("[data-library-open]", { hasText: "Templates check" }).click();
await page.waitForSelector("[data-library-use]");
report.previewShowsTheBody = (await page.textContent(".note-library-preview-body")).includes("the agenda");

// ------------------------------------------------------------------- use it

await page.click("[data-library-use]");
// Use follows an HX-Redirect to /notes?note=<id> -- a full navigation, so
// wait for the editor rather than for the library overlay to detach.
await page.waitForFunction(() => {
  const b = document.querySelector("[data-note-modal-body]");
  return b && b.dataset.noteEditorReady === "1";
}, { timeout: 15000 });

const newTitle = await page.inputValue("[data-note-modal-title]");
// "Templates check — Aug 24"-shaped: the template's own title, an em dash,
// then a "Mon D" stamp -- not pinned to today's exact date, which would make
// this check flaky depending on when it runs.
report.copyTitleHasTheDateSuffix = /^Templates check — [A-Z][a-z]{2} \d{1,2}$/.test(newTitle);
report.copyIsNotItselfATemplate = (await page.getAttribute("[data-note-modal-template]", "data-on")) === "1";

const newNoteId = parseInt(new URL(page.url()).searchParams.get("note"), 10);

// -------------------------------------------------------- the delete popover

await page.click("[data-note-modal-delete]");
await page.waitForSelector(".attach-pop");

const geometry = await page.evaluate(() => {
  const pop = document.querySelector(".attach-pop").getBoundingClientRect();
  const panel = document.querySelector(".note-modal-panel").getBoundingClientRect();
  return { popTop: pop.top, panelTop: panel.top, panelBottom: panel.bottom };
});
const panelMid = geometry.panelTop + (geometry.panelBottom - geometry.panelTop) / 2;
// The owner's own complaint: the confirmation used to appear at the very TOP
// of the note for a button that lives at its FOOT. This is the one assertion
// that actually tells the two apart -- a bar inserted after the header would
// report a top well above the panel's own vertical midpoint.
report.deletePopoverIsBelowThePanelMidpoint = geometry.popTop > panelMid;
report.noOldTopBarPresent = (await page.$(".attach-confirm")) === null;

await page.click("[data-del-cancel]");
await page.waitForSelector(".attach-pop", { state: "detached" });
report.cancelDismissesThePopover = true;
report.noteStillOpenAfterCancel = (await page.$("[data-note-modal]")) !== null;

await page.click("[data-note-modal-close]");
await page.waitForTimeout(300);

await drop({ id: newNoteId });
await drop(note);

await browser.close();
console.log(JSON.stringify(report));
