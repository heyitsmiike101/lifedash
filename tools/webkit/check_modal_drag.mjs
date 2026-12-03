// Phase 82: "When clicking and holding (such as selecting a lot of text), if
// you let go of the mouse outside of the note, it closes the note."
//
// The note modal's backdrop closed on any click whose TARGET was the
// backdrop element -- which is exactly what the mouseup half of a
// text-selection drag looks like when the drag started inside the panel and
// the mouse left it before letting go. Only a real browser can tell a drag
// apart from a click by where the gesture STARTED, which is what this
// checks: a mousedown inside the body, a move out past the panel's edge, and
// a mouseup on the backdrop must leave the note open; a plain click on the
// backdrop still closes it.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_modal_drag.mjs <base-url>");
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
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

// 1 -- a drag that starts inside the body and ends on the backdrop must not
// close the note, even though the mouseup's own target is the backdrop.
{
  const note = await openNote("Modal drag check", "some prose worth selecting across a whole line");
  const body = await page.$("[data-note-modal-body]");
  const box = await body.boundingBox();

  // The body now has a 28px left padding (room for the block gutter), so start
  // the drag inside the text, not in the padding: from the padding the anchor is
  // offset 0 and a drag up-left onto the backdrop selects nothing.
  await page.mouse.move(box.x + 60, box.y + 10);
  await page.mouse.down();
  await page.mouse.move(box.x + 220, box.y + 10, { steps: 5 });
  await page.mouse.move(5, 5, { steps: 10 });   // off the panel, onto the backdrop
  await page.mouse.up();
  await page.waitForTimeout(200);
  report.modalStaysOpenAfterDragToBackdrop = (await page.$("[data-note-modal-body]")) !== null;

  // The drag actually made a selection -- this is not just "nothing
  // happened to close": text was genuinely selected across the drag.
  report.selectionMadeByDrag = await page.evaluate(() => {
    const sel = window.getSelection();
    return !!sel && !sel.isCollapsed && sel.toString().length > 0;
  });

  await drop(note);
}

// 2 -- a plain click on the backdrop (down AND up both there) still closes
// the note -- the fix must not disable the feature entirely.
{
  const note = await openNote("Modal click check", "close me with a real click");
  await page.mouse.click(5, 5);
  await page.waitForTimeout(200);
  report.modalClosesOnRealBackdropClick = (await page.$("[data-note-modal-body]")) === null;
  // If it didn't close, clean up via the button so the note still gets
  // dropped and doesn't linger for the next run.
  if (await page.$("[data-note-modal-close]")) {
    await page.click("[data-note-modal-close]");
    await page.waitForTimeout(200);
  }
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
