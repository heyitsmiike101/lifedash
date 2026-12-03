// The command palette (Ctrl+K / Cmd+K, palette.js), end to end.
//
// Three things only a real browser can answer: does the OS-level shortcut
// actually reach this page's own keydown listener rather than a browser
// chrome binding (Control+K on the homepage, no page of the app's own to
// fight it here), does typing a known note's title turn into a clickable
// row, and does pressing Enter on it navigate to /notes?note=<id> with the
// modal already open server-side -- the same "reopen and check the DOM"
// shape check_links.mjs uses for its own note-ref chip. The last leg reopens
// the palette and checks that Escape closes ONLY the palette: the page
// underneath (scroll position aside) is untouched, same question
// check_links.mjs asks about Escape and the "Link to…" picker.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_palette.mjs <base-url>");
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

const NOTE_TITLE = "Pickable Palette Note xyzzy";
const note = await (await api.post(BASE + "/api/v1/notes",
  { data: { title: NOTE_TITLE, body: "findable from the palette" } })).json();
report.noteId = note.id;

try {
  // 1 -- Control+K on a plain page (the homepage) opens the palette. Sent as
  // the OS-agnostic chord since this harness runs on whatever platform CI
  // does; palette.js itself checks metaKey OR ctrlKey (see the source
  // assertions in the pytest wrapper), so either modifier proves the same
  // listener.
  await page.goto(BASE + "/");
  await page.keyboard.press("Control+k");
  await page.waitForSelector(".palette-backdrop:not([hidden])");
  report.openedOnCtrlK = true;

  // 2 -- typing a known title finds it, as its own row.
  await page.fill(".palette-input", "xyzzy");
  await page.waitForFunction((title) =>
    [...document.querySelectorAll(".palette-item")]
      .some((b) => b.textContent.includes(title)), NOTE_TITLE, { timeout: 3000 });
  report.foundNoteRow = true;

  // 3 -- Enter on the (only, therefore active) hit navigates to
  // /notes?note=<id> and the modal opens server-side -- no client-side
  // routing to fake, just following the link the row was given.
  await page.keyboard.press("Enter");
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  report.urlAfterEnter = page.url();
  report.modalOpenAfterEnter = await page.evaluate(() => !!document.querySelector("[data-note-modal]"));
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(200);

  // 4 -- reopen, Escape closes ONLY the palette. Nothing else on the page
  // (the note modal, in particular, since it was just closed by hand above
  // rather than left open) should react to this Escape.
  await page.keyboard.press("Control+k");
  await page.waitForSelector(".palette-backdrop:not([hidden])");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  report.paletteGoneAfterEscape = await page.evaluate(() => {
    const b = document.querySelector(".palette-backdrop");
    return !b || b.hidden;
  });
  report.noteModalUntouchedAfterEscape = (await page.$("[data-note-modal]")) === null;
  report.urlAfterEscape = page.url();
} finally {
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
  await browser.close();
}

console.log(JSON.stringify(report));
