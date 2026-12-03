// Real-WebKit checks for the note editor's Enter handling.
//
// Why this exists: desktop Chrome cannot show the class of bug this guards
// against. WebKit's editing commands consult LAYOUT to decide what a key
// does -- a flex task <li> made iOS Safari split the text <span> instead of
// the item ("pressing enter just does a tab or column"), and an item still
// holding its checkbox <input> never counts as empty, so a checklist could
// not be ended. Both shipped invisibly because every automated check here
// ran on Chromium or on a DOM shim. This script presses real keys in real
// WebKit -- the engine every browser on an iPhone uses -- against a running
// dev instance.
//
// It only REPORTS: one JSON object on stdout with the serialized markdown
// after each scenario. The pytest wrapper owns the assertions.
//
// Exit codes: 0 report produced; 2 environment missing (pytest skips);
// anything else is a real failure.
//
// Setup (dev Mac only; the Docker suite skips):
//   cd tools/webkit && npm install && npx playwright install webkit

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_enter.mjs <base-url>");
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

const page = await browser.newPage();
await page.goto(BASE + "/notes");
await page.click(".note-tile:has-text('WebKit check') .note-tile-body");
// The modal's DOM appears a settle-tick before its editor listeners do, and
// automation can press Enter inside that gap. The attribute is set by
// makeEditor when the wiring is done; keys before it are not a real test.
await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');

async function caretAtEndOf(match) {
  await page.evaluate((m) => {
    const ed = document.querySelector("[data-note-modal-body]");
    const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
    let node = null;
    while (walker.nextNode()) {
      if (walker.currentNode.textContent.includes(m)) node = walker.currentNode;
    }
    const r = document.createRange();
    r.setStart(node, node.textContent.length);
    r.collapse(true);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    ed.focus();
  }, match);
}

const serialized = () =>
  page.evaluate(() =>
    window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));

const report = {};

// Scenario 1 -- Enter mid-checklist makes a NEW to-do, not a column.
await caretAtEndOf("first task");
await page.keyboard.press("Enter");
await page.waitForTimeout(150);          // continueTask repairs on a timeout
await page.keyboard.type("typed on webkit");
await page.waitForTimeout(150);
report.split = await serialized();

// Scenario 2 -- Enter on the empty to-do that follows ends the list, and
// what is typed next is a paragraph after it, not another to-do.
await caretAtEndOf("second task");
await page.keyboard.press("Enter");      // new (empty) to-do
await page.waitForTimeout(150);
await page.keyboard.press("Enter");      // exit the list
await page.waitForTimeout(150);
await page.keyboard.type("after the list");
await page.waitForTimeout(150);
report.exit = await serialized();

// Scenarios 3-5 -- phase 82: "Deleting a subbullet list item just pushes the
// second bullet to be on the same line as the primary bullet and doesn't
// delete." The old code ran exec("outdent") on an emptied sub-bullet, and
// WebKit's own outdent -- run on an item with a following sibling -- did not
// remove the item at all: it left a stray, sometimes invalidly-nested, empty
// <li> behind. The fossil evidence in the owner's own note was a saved body
// reading "- " (an empty item) followed by "  - child" (the sibling still
// nested, its own text untouched, just orphaned next to a bullet that had
// lost its). These legs build the same shape by hand and delete a sub-item
// the way a person actually would: backspace it to empty, then once more.
const api = page.request;
async function openFreshNote(title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const dropNote = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

async function backspaceAway(word) {
  for (let i = 0; i < word.length; i++) await page.keyboard.press("Backspace");
  await page.keyboard.press("Backspace");   // one more: delete the now-empty item
}

// 3 -- a middle sub-bullet, with a sibling after it: deleting it must not
// concatenate that sibling onto the parent's line, and must not leave an
// empty item behind.
{
  const note = await openFreshNote(
    "Sub-bullet delete check",
    "- parent text\n  - child A\n  - child B",
  );
  await caretAtEndOf("child A");
  await backspaceAway("child A");
  await page.waitForTimeout(150);
  report.subBulletDeleted = await serialized();
  // The old exec("outdent") did not always remove the item -- it sometimes
  // left an extra, invalidly-nested <li> behind (a stray <li> parked as a
  // DIRECT CHILD of another <li>, which no HTML parser would ever produce
  // but a live DOM left after execCommand can hold). A plain <li> count
  // catches that even in the (single-item) cases where the extra node is
  // empty enough that serialize() silently drops it from the text and the
  // markdown comes out looking fine anyway.
  report.subBulletDeleteLiCount = await page.evaluate(() =>
    document.querySelectorAll("[data-note-modal-body] li").length);
  // A DIRECT li > li never happens in a well-formed nested list -- a real
  // sublist always inserts a <ul>/<ol> in between (li > ul > li). This
  // matches only the corruption shape the old outdent left behind.
  report.subBulletDeleteNoDirectLiChild = await page.evaluate(() =>
    document.querySelector("[data-note-modal-body] li > li") === null);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await dropNote(note);
}

// 4 -- the ONLY child of a nested list: deleting it has nothing left to be a
// sublist OF, so the whole sublist goes and the parent keeps its own text
// (rather than the parent itself losing text, which is the other half of the
// fossil: "- " with nothing before the child's line).
{
  const note = await openFreshNote(
    "Sub-bullet only-child check",
    "- parent text\n  - only child",
  );
  await caretAtEndOf("only child");
  await backspaceAway("only child");
  await page.waitForTimeout(150);
  report.subBulletOnlyChildCollapsed = await serialized();
  report.subBulletOnlyChildLiCount = await page.evaluate(() =>
    document.querySelectorAll("[data-note-modal-body] li").length);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await dropNote(note);
}

// 5 -- the same gesture on a Tab-indented sub-item (execCommand's own
// "sibling of the <li>" nesting shape, not render()'s "child of the <li>"
// shape -- see notes_serialize.js's comment on the two shapes) has to come
// out the same way.
{
  const note = await openFreshNote("Sub-bullet tab-indent check", "- alpha\n- beta\n- gamma");
  await caretAtEndOf("beta");
  await page.keyboard.press("Tab");
  await page.waitForTimeout(100);
  await backspaceAway("beta");
  await page.waitForTimeout(150);
  report.tabIndentedSubBulletDeleted = await serialized();
  report.tabIndentedSubBulletLiCount = await page.evaluate(() =>
    document.querySelectorAll("[data-note-modal-body] li").length);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await dropNote(note);
}

await browser.close();
console.log(JSON.stringify(report));
