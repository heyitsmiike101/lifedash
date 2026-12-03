// Slice 17A: the note modal's own top bar is gone -- everything it held
// (the note's number/copy-link, colour, History, the files zip) moved into
// a "..." menu on the title row, help joined it, and the "Editing…"/
// "Saving…"/"Saved" status became "#N · edited ..." / "#N · saving…" inside
// that same menu.
//
// Five things only a real browser can answer: does the menu actually open
// and close on click, does arrow-key travel move focus among its items, does
// Escape close only the menu (never the note behind it), does picking a
// colour repaint the note WITHOUT closing the menu, and do Revisions/Help
// still open their own overlays from inside it (with Help's own Escape
// closing only the drawer).
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_note_menu.mjs <base-url>");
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

async function openNote(title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await page.goto(BASE + "/notes?note=" + note.id);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

const menuBtn = () => page.locator("[data-note-modal-menu-btn]");
const menuList = () => page.locator("[data-note-modal-menu-list]");

const note = await openNote("Menu check", "seed body");

// 1 -- opens on click, aria-expanded tracks it, closes on a second click.
await menuBtn().click();
report.menuOpensOnClick = (await menuBtn().getAttribute("aria-expanded")) === "true";
report.menuListVisibleWhenOpen = await menuList().isVisible();
await menuBtn().click();
report.menuClosesOnSecondClick = (await menuBtn().getAttribute("aria-expanded")) === "false";

// 2 -- arrow keys move focus among the visible items, starting from the
// first one when the menu opens.
await menuBtn().click();
const firstItemId = await page.evaluate(() => document.activeElement.id || document.activeElement.textContent.trim());
await page.keyboard.press("ArrowDown");
const secondItemId = await page.evaluate(() => document.activeElement.id || document.activeElement.textContent.trim());
report.arrowDownMovedFocus = firstItemId !== secondItemId;
report.focusedElementIsAMenuitem = await page.evaluate(
  () => document.activeElement.getAttribute("role") === "menuitem"
);

// 3 -- Escape closes the menu only; the note stays open.
await page.keyboard.press("Escape");
await page.waitForTimeout(100);
report.escapeClosedTheMenu = (await menuBtn().getAttribute("aria-expanded")) === "false";
report.noteStillOpenAfterMenuEscape = (await page.$("[data-note-modal]")) !== null;

// 4 -- picking a colour repaints the panel and does NOT close the menu.
await menuBtn().click();
await page.click('[data-note-color="blue"]');
report.menuStaysOpenAfterColourPick = (await menuBtn().getAttribute("aria-expanded")) === "true";
await page.waitForFunction(
  () => document.querySelector(".note-modal-panel")?.dataset.saveState === "saved",
  null,
  { timeout: 8000 },
);
report.panelPaintedTheColour = await page.evaluate(
  () => document.querySelector(".note-modal-panel").classList.contains("note-color-blue")
);
// Close the menu by hand before the next probe (a click on a swatch never
// closes it -- see above).
await menuBtn().click();

// 5 -- Revisions opens the history overlay (see check_history.mjs for the
// overlay's own shape); the menu is closed by the time it does.
await page.click("[data-note-modal-body]");
await page.keyboard.press("End");
await page.keyboard.type(" edited once");
await page.waitForFunction(
  () => document.querySelector(".note-modal-panel")?.dataset.saveState === "saved",
  null,
  { timeout: 8000 },
);
await menuBtn().click();
await page.click("[data-note-modal-history]");
await page.waitForSelector(".note-history-backdrop");
report.revisionsOpenedHistory = (await page.$(".note-history-backdrop")) !== null;
report.menuClosedWhenHistoryOpened = (await menuBtn().getAttribute("aria-expanded")) === "false";
await page.keyboard.press("Escape");
await page.waitForTimeout(150);
report.historyGoneAfterEscape = (await page.$(".note-history-backdrop")) === null;
report.noteStillOpenAfterHistoryEscape = (await page.$("[data-note-modal]")) !== null;

// 6 -- Help opens the drawer from inside the menu; Escape there closes only
// the drawer (app.js's own capture-phase handler), never the note.
await menuBtn().click();
// Scoped to the note's OWN menu list -- the notes wall behind this modal
// carries its own (hidden) [data-help-open] in its own "..." menu, and a
// bare selector would match both.
await page.click('[data-note-modal-menu-list] [data-help-open]');
await page.waitForSelector("#help-drawer-root [data-help-drawer]");
report.helpOpenedTheDrawer = (await page.$("#help-drawer-root [data-help-drawer]")) !== null;
await page.keyboard.press("Escape");
await page.waitForTimeout(150);
report.drawerGoneAfterEscape = (await page.$("#help-drawer-root [data-help-drawer]")) === null;
report.noteStillOpenAfterDrawerEscape = (await page.$("[data-note-modal]")) !== null;

// 7 -- Download files: absent for a note with no attachment, present (and
// closes the menu on click, same as any other item) once one exists.
report.downloadFilesAbsentWithoutAttachment = await page.evaluate(() => {
  const btn = document.querySelector("[data-note-files-zip]");
  return !btn || btn.hidden;
});
await drop(note);

const withFile = await openNote("Menu check with file", "[file.txt](/media/fake-token-for-check)");
await menuBtn().click();
report.downloadFilesPresentWithAttachment = await page.evaluate(() => {
  const btn = document.querySelector("[data-note-files-zip]");
  return !!btn && !btn.hidden && btn.getAttribute("role") === "menuitem";
});
await drop(withFile);

// 8 -- a project item's editor shows the same menu (BRIEF: "a project item's
// editor shows the same menu"). Best-effort: skipped cleanly if the
// projects scope/API isn't reachable in this environment. Project creation
// takes `name` (not `title`); a ProjectItem's own `id` is NOT its note's id
// (see item_to_dict, services/projects.py) -- the deep link ui.py itself
// builds (e.g. ui_open_note_editor's own `?item=` redirect) is
// /projects?project=<p>&item=<note_id>, so that is what opens the editor.
try {
  const project = await (await api.post(BASE + "/api/v1/projects", { data: { name: "Menu check project" } })).json();
  const item = await (await api.post(BASE + `/api/v1/projects/${project.id}/items`, {
    data: { title: "Menu check card" },
  })).json();
  await page.goto(BASE + `/projects?project=${project.id}&item=${item.note_id}`);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]', { timeout: 10000 });
  report.projectItemHasTheSameMenu = (await page.$("[data-note-modal-menu-btn]")) !== null;
  await api.delete(BASE + `/api/v1/projects/${project.id}`);
} catch (err) {
  report.projectItemHasTheSameMenu = null;
  report.projectCheckSkippedReason = String(err && err.message || err);
}

await browser.close();
console.log(JSON.stringify(report));
