// Does the note-number chip copy a link instead of opening the note, and
// does "/" actually reach the page's search box instead of the editor?
//
// Both questions are about which element ends up with the click or the
// keystroke, which is exactly the kind of thing a source assertion cannot
// see: the tile's open-on-click handler and the chip's own click handler are
// both listening on the same click, and only a real browser can say which
// one the note actually obeyed. Same story for "/" -- the editor's own
// slash-command menu listens for the same key the search shortcut does, and
// the only proof that they stay out of each other's way is pressing it for
// real, in both places.
//
// The clipboard write is stubbed rather than exercised for real: reading the
// system clipboard back out needs a permission WebKit will not grant
// headlessly, so the check swaps navigator.clipboard.writeText for a plain
// recorder before the first click and reads that instead.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_search.mjs <base-url>");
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

const context = await browser.newContext();
const page = await context.newPage();

async function makeNote(title, body) {
  return (await page.request.post(BASE + "/api/v1/notes",
    { data: { title, body, tags: [] } })).json();
}

const drop = (n) => page.request.delete(BASE + `/api/v1/notes/${n.id}`);

// Polls until `fn` returns something truthy, for the ~900ms flash rather
// than a fixed sleep that either races it or wastes most of a second.
async function poll(fn, timeoutMs = 2000, stepMs = 50) {
  const start = Date.now();
  for (;;) {
    const value = await fn();
    if (value) return value;
    if (Date.now() - start > timeoutMs) return false;
    await new Promise((r) => setTimeout(r, stepMs));
  }
}

const report = {};
const note = await makeNote("Search check", "a body for the link check");
report.noteId = note.id;

await page.goto(BASE + "/notes");
// Stubbed BEFORE the click it is meant to observe: reading the real
// clipboard back needs a permission WebKit will not grant headlessly, so the
// write itself is what gets recorded instead.
await page.evaluate(() => {
  window.__copied = [];
  navigator.clipboard.writeText = (text) => {
    window.__copied.push(text);
    return Promise.resolve();
  };
});

// 1 -- clicking the tile's chip copies the link and does NOT open the note.
const tileChip = `#note-${note.id} .note-id`;
await page.click(tileChip);
report.chipFlashedToCopied = !!(await poll(() => page.evaluate(
  (sel) => document.querySelector(sel)?.textContent.trim() === "copied", tileChip
)));
await page.waitForTimeout(500);
report.chipDidNotOpenModal = (await page.$("[data-note-modal]")) === null;
report.copiedLink1 = await page.evaluate(() => window.__copied[0] || null);

// 2 -- opening the note for real (clicking the tile body, not the chip),
// then clicking the "..." menu's own copy-link item (slice 17A moved it off
// the old header into there): the editor stays open and the clipboard gains
// a second, identical link.
await page.click(`#note-${note.id} .note-tile-body`);
await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
await page.click("[data-note-modal-menu-btn]");
await page.click(".note-modal-id");
report.chipFlashedToCopiedInModal = !!(await poll(() => page.evaluate(
  () => document.querySelector(".note-modal-id")?.textContent.trim() === "copied"
)));
await page.waitForTimeout(300);
report.modalStaysOpenAfterChipClick = (await page.$("[data-note-modal]")) !== null;
report.copiedLink2 = await page.evaluate(() => window.__copied[1] || null);
await page.click("[data-note-modal-close]");

// 3 -- the homepage: "/" focuses .home-search, and the "/" itself does not
// land in the box once focus gets there.
await page.goto(BASE + "/");
await page.keyboard.press("/");
report.homeSlashFocusesSearch = await page.evaluate(
  () => document.activeElement === document.querySelector(".home-search input")
);
await page.keyboard.type("zzz");
report.homeSearchValueAfterTyping = await page.evaluate(
  () => document.querySelector(".home-search input").value
);

// 4 -- Notes: "/" focuses the page's own search box (name="q") ...
await page.goto(BASE + "/notes");
await page.keyboard.press("/");
report.notesSlashFocusesSearch = await page.evaluate(
  () => document.activeElement === document.querySelector('input[name="q"]')
);

// ... but "/" typed INSIDE an open note's contenteditable body must stay
// there -- that keystroke belongs to the editor's own slash-command menu,
// not to this shortcut. (This used to be checked against the composer's own
// contenteditable; phase 85 removed the composer, so this opens the real
// modal instead -- the only editing surface left.)
await page.click(`#note-${note.id} .note-tile-body`);
await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
await page.click(".note-modal-body");
await page.keyboard.press("/");
await page.waitForTimeout(150);
report.editorSlashKeepsFocus = await page.evaluate(
  () => !!document.activeElement?.closest(".note-modal-body")
);
await page.click("[data-note-modal-close]");
await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 10000 });

// 5 -- Phase 83: typing in the page's search box filters the wall live, with
// no Enter, and the box keeps focus and its own typed value across the swap
// (the box has to live outside #notes-wall for that, since the whole wall is
// what the debounced request replaces).
const needle = await makeNote("Needle note", "zzzwebkitneedle content");
const other = await makeNote("Unrelated note", "nothing to do with the query");
await page.goto(BASE + "/notes");
await page.click('input[name="q"]');
await page.keyboard.type("zzzwebkitneedle");
report.liveSearchFilteredWithoutEnter = !!(await poll(async () => {
  const wall = await page.evaluate(() => document.getElementById("notes-wall").innerText);
  return wall.includes("Needle note") && !wall.includes("Unrelated note");
}, 2000, 50));
report.searchBoxKeptFocusAfterSwap = await page.evaluate(
  () => document.activeElement === document.querySelector('input[name="q"]')
);
report.searchBoxKeptTypedValue = await page.evaluate(
  () => document.querySelector('input[name="q"]').value
);
await drop(needle);
await drop(other);

await drop(note);
await browser.close();
console.log(JSON.stringify(report));
