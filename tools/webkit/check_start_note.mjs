// Phase 85: "Start a note" replaces the composer. Clicking the line creates
// a real, empty note immediately (POST /ui/notes/start) and opens it in the
// same editor modal an existing note already uses.
//
// Three things only a real browser can answer: does the click actually land
// on a FRESH editor rather than reopening something stale, does a note typed
// into that editor really end up on the wall once closed, and does closing
// one that was never typed into leave the wall exactly as it was -- no
// leftover empty tile from the instant-create. A fourth leg regression-tests
// the templates library's own "Use" flow, since it shares the same
// open-by-redirect path (HX-Redirect to /notes?note=<id>) this feature does.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_start_note.mjs <base-url>");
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

const TITLE = "Started from the wall " + Date.now();
const BODY = "typed straight into the fresh editor";

async function waitForFreshEditor() {
  await page.waitForFunction(() => {
    const b = document.querySelector("[data-note-modal-body]");
    return b && b.dataset.noteEditorReady === "1";
  }, { timeout: 15000 });
}

async function closeModal() {
  await page.click("[data-note-modal-close]");
  await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 10000 });
}

// -------------------------------------------------------- click opens fresh

await page.goto(BASE + "/notes");
const tilesBefore = await page.locator(".note-tile").count();

await page.click("[data-notes-start]");
await waitForFreshEditor();

const openedTitle = await page.inputValue("[data-note-modal-title]");
const openedBody = (await page.textContent("[data-note-modal-body]")).trim();
report.clickOpensAFreshEditor = openedTitle === "" && openedBody === "";

const noteId = parseInt(new URL(page.url()).searchParams.get("note"), 10);

// ------------------------------------------------------- type, close, land

await page.fill("[data-note-modal-title]", TITLE);
await page.click("[data-note-modal-body]");
await page.keyboard.type(BODY);
// Autosave debounces at 800ms; give it time to actually fire before closing,
// since Close only flushes a write if a timer is already pending.
await page.waitForTimeout(200);
await closeModal();

await page.waitForFunction(
  (title) => document.querySelector(".note-tile")?.textContent.includes(title)
    || [...document.querySelectorAll(".note-tile")].some((t) => t.textContent.includes(title)),
  TITLE,
  { timeout: 10000 },
);
report.typedNoteEndsUpOnTheWall =
  (await page.locator(".note-tile", { hasText: TITLE }).count()) === 1;

// ------------------------------------------ start again, close empty, no tile

const tilesAfterFirst = await page.locator(".note-tile").count();

await page.click("[data-notes-start]");
await waitForFreshEditor();
await closeModal();
// leave()'s own discard-empty call is a fetch, not an htmx swap -- give it a
// moment to land and refreshWall() to redraw the wall before counting tiles.
await page.waitForTimeout(600);

report.closingEmptyDoesNotAddATile =
  (await page.locator(".note-tile").count()) === tilesAfterFirst;

// ------------------------------------------------- templates "Use" regression

async function createNote(title, body) {
  return (await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json());
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

const templateSeed = await createNote("Start-note regression template", "seed body");
await page.goto(BASE + "/notes?note=" + templateSeed.id);
await waitForFreshEditor();
await page.click("[data-note-modal-template]");
await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 10000 });

await page.click("[data-notes-templates-open]");
await page.waitForSelector("[data-library-open]");
await page.locator("[data-library-open]", { hasText: "Start-note regression template" }).click();
await page.waitForSelector("[data-library-use]");
await page.click("[data-library-use]");
await page.waitForFunction(() => {
  const b = document.querySelector("[data-note-modal-body]");
  return b && b.dataset.noteEditorReady === "1";
}, { timeout: 15000 });

const usedTitle = await page.inputValue("[data-note-modal-title]");
report.templateUseStillWorks = usedTitle.startsWith("Start-note regression template — ");
const usedId = parseInt(new URL(page.url()).searchParams.get("note"), 10);

await closeModal();

// ------------------------------------------------------------------- cleanup

const wallNote = await (await api.get(BASE + "/api/v1/notes?q=" + encodeURIComponent(TITLE))).json();
for (const n of wallNote) await drop(n);
await drop({ id: usedId });
await drop({ id: templateSeed.id });
void tilesBefore;   // recorded for a human reading a failed report, not asserted on

await browser.close();
console.log(JSON.stringify(report));
