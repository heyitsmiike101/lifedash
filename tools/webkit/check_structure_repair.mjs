// Regression checks for a family of editor bugs traced to the same root
// cause: a browser command that means to REPLACE the current (often empty)
// <p> instead nests the new block INSIDE it (execCommand("insertUnorderedList"
// /"insertOrderedList") on some engines, and Range.insertNode -- insertTable,
// insertUpload), and a bare inline text node can end up sitting directly at
// the editor root with no <p> at all (the very first line of a fresh note,
// or the line right after insertHorizontalRule). Both are repaired by
// notes.js's normalizeStructure(), run from ed.changed() after every edit.
//
// Also covers three unrelated fixes bundled into the same slice:
//  - exec()'s explicit `null` value stamped id="null" on every <hr> inserted
//    by the Divider command (insertHorizontalRule reads a present value as
//    a literal id).
//  - a code block at the end of a note had no way to exit it (Enter always
//    added another line; ArrowDown on its last line went nowhere).
//  - the slash-menu query regex closed the menu on the first space, so
//    "/heading 1" / "/code block" / "/to-do list" could never be typed out.
//
// Usage: node check_structure_repair.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_structure_repair.mjs <base-url> <webkit|chromium>");
  process.exit(1);
}

let playwright;
try {
  playwright = await import("playwright");
} catch {
  console.error("playwright not installed (cd tools/webkit && npm install)");
  process.exit(2);
}
const launcher = playwright[ENGINE];
if (!launcher) {
  console.error(`unknown engine "${ENGINE}" (want webkit or chromium)`);
  process.exit(1);
}

let browser;
try {
  browser = await launcher.launch();
} catch (err) {
  console.error(`${ENGINE} not installed (npx playwright install ${ENGINE}): ${err.message}`);
  process.exit(2);
}

const page = await browser.newPage();
const api = page.request;
const out = {};

// A small inter-keystroke delay: WebKit (unlike Chromium) can drop or
// misfire the app's own input listeners when Playwright's type() fires keys
// back-to-back with no delay at all -- "- " then "one" landed as three
// separate characters instead of triggering the bullet autoformat rule.
async function type(text) {
  await page.keyboard.type(text, { delay: 20 });
}

// "- " (the bullet autoformat shortcut) leaves the Selection in the editor
// ROOT on WebKit, past the new (empty) <ul> rather than inside its <li> --
// a pre-existing WebKit quirk in execCommand("insertUnorderedList") itself,
// unrelated to this slice's own fix, but real enough that typing straight
// through it here would drop every next keystroke as its own stray <p> at
// the root instead of the list's first item. A real click into the new
// (empty, so any point inside its box lands the same) <li> is what a person
// tapping the screen would do anyway, and sidesteps it in both engines.
async function startBullet() {
  await type("- ");
  const li = await page.$("[data-note-modal-body] li:last-of-type");
  if (li) await li.click();
}

// Playwright's own default -- NO inter-keystroke delay at all. This is
// what actually exposed the missing-checkbox regression (case 12/13 below):
// at delay:20 the split's own late fix-up macrotask reliably wins the race
// against typing; at delay:0 it does not, on Chromium specifically.
async function typeFast(text) {
  await page.keyboard.type(text);
}

async function domHtml() {
  return page.evaluate(() => document.querySelector("[data-note-modal-body]").innerHTML);
}

async function waitSaved(timeout = 10000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const state = await page.evaluate(() => {
      const mine = document.querySelector("[data-conflict-mine]");
      if (mine) { mine.click(); return "conflict"; }
      return document.querySelector(".note-modal-panel")?.dataset.saveState || "none";
    });
    if (state === "saved") return true;
    await page.waitForTimeout(100);
  }
  return false;
}

async function freshNote() {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title: "structure-repair", body: "x" } })).json();
  await page.goto(BASE + "/notes?note=" + note.id);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  await page.click("[data-note-modal-body]");
  await page.keyboard.press(process.platform === "darwin" ? "Meta+A" : "Control+A");
  await page.keyboard.press("Delete");
  return note;
}
async function closeAndDrop(note) {
  try {
    await page.click("[data-note-modal-close]");
    await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 5000 });
  } catch { /* report is what matters */ }
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
}
async function storedBody(note) {
  return (await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json()).body;
}

// ---------------------------------------------------------- 1: list-in-<p>
{
  const note = await freshNote();
  await type("Intro");
  await page.keyboard.press("Enter");
  await startBullet();
  await type("Bullet A");
  await page.keyboard.press("Enter");
  await type("Bullet B");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");   // exits the list
  await type("After");
  out.listExit = { html: await domHtml() };
  await waitSaved();
  out.listExit.stored = await storedBody(note);
  await closeAndDrop(note);
}

// ------------------------------------------------- 2: quote after a list
{
  const note = await freshNote();
  await type("Intro");
  await page.keyboard.press("Enter");
  await startBullet();
  await type("Bullet A");
  await page.keyboard.press("Enter");
  await type("Bullet B");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await type("After");
  await page.keyboard.press("Enter");
  await type("/");
  await page.waitForSelector(".note-slash");
  await type("quote");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  await type("Quoted");
  out.quoteAfterList = { html: await domHtml() };
  await waitSaved();
  out.quoteAfterList.stored = await storedBody(note);
  await closeAndDrop(note);
}

// ----------------------------------------------------- 3: table-in-<p>
{
  const note = await freshNote();
  await type("Line before table");
  await page.keyboard.press("Enter");
  await type("/");
  await page.waitForSelector(".note-slash");
  await type("table");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  out.tableInsert = { html: await domHtml() };
  await closeAndDrop(note);
}

// ------------------------------------------ 4: divider, bare text, id=null
{
  const note = await freshNote();
  await type("Top");
  await page.keyboard.press("Enter");
  await type("/");
  await page.waitForSelector(".note-slash");
  await type("divider");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  await type("Below divider");
  out.divider = { html: await domHtml() };
  await closeAndDrop(note);
}

// -------------------------------------------- 5: first line of a fresh note
{
  const note = await freshNote();
  await type("First line");
  out.firstLine = { html: await domHtml() };
  await closeAndDrop(note);
}

// ------------------------------------------------ 6: backtick code shortcut
{
  const note = await freshNote();
  await type("```");
  await type(" ");
  out.backtickShortcut = { html: await domHtml() };
  await closeAndDrop(note);
}

// ------------------------------------------------- 7: exit a code block
{
  const note = await freshNote();
  await type("/");
  await page.waitForSelector(".note-slash");
  await type("codeblock");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  await type("let a = 1;");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");   // third Enter on two already-blank lines: exit
  await type("After code");
  out.exitCodeBlock = { html: await domHtml() };
  await closeAndDrop(note);
}

// ------------------------------------------- 8: ArrowDown out of a code block
{
  const note = await freshNote();
  await type("/");
  await page.waitForSelector(".note-slash");
  await type("codeblock");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  await type("x = 1");
  await page.keyboard.press("ArrowDown");
  await type("After arrowdown");
  out.arrowDownOutOfCode = { html: await domHtml() };
  await closeAndDrop(note);
}

// --------------------------------------------- 9: slash query with spaces
{
  const note = await freshNote();
  await type("/");
  await page.waitForSelector(".note-slash");
  await type("heading 1");
  await page.waitForTimeout(150);
  const menuState = await page.evaluate(() => {
    const menu = document.querySelector(".note-slash");
    if (!menu) return { open: false };
    const active = menu.querySelector(".is-active");
    return { open: true, activeLabel: active ? active.querySelector(".note-slash-label").textContent : null };
  });
  out.slashWithSpace = { menuState: menuState };
  if (menuState.open) {
    await page.keyboard.press("Enter");
    await type("Heading text");
    out.slashWithSpace.html = await domHtml();
  }
  await closeAndDrop(note);
}

// --------------------- 10: deleting the second-to-last bullet (backspace)
{
  const note = await freshNote();
  await startBullet();
  await type("one");
  await page.keyboard.press("Enter");
  await type("two");
  await page.keyboard.press("Enter");
  await type("three");
  await page.keyboard.press("Enter");
  await type("four");
  await page.evaluate(() => {
    const lis = [...document.querySelectorAll("[data-note-modal-body] li")];
    const target = lis.find((li) => li.textContent === "three");
    const sel = window.getSelection();
    const r = document.createRange();
    r.selectNodeContents(target);
    r.collapse(false);
    sel.removeAllRanges();
    sel.addRange(r);
  });
  for (let i = 0; i < 6; i++) await page.keyboard.press("Backspace");
  out.bulletBackspace = { html: await domHtml() };
  await waitSaved();
  out.bulletBackspace.stored = await storedBody(note);
  await closeAndDrop(note);
}

// -------------------- 11: deleting the second-to-last bullet (selection)
{
  const note = await freshNote();
  await startBullet();
  await type("one");
  await page.keyboard.press("Enter");
  await type("two");
  await page.keyboard.press("Enter");
  await type("three");
  await page.keyboard.press("Enter");
  await type("four");
  await page.evaluate(() => {
    const lis = [...document.querySelectorAll("[data-note-modal-body] li")];
    const twoLi = lis.find((li) => li.textContent === "two");
    const threeLi = lis.find((li) => li.textContent === "three");
    const sel = window.getSelection();
    const r = document.createRange();
    r.setStart(twoLi.firstChild, 0);
    r.setEnd(threeLi.firstChild, threeLi.firstChild.textContent.length);
    sel.removeAllRanges();
    sel.addRange(r);
  });
  await page.keyboard.press("Delete");
  await page.keyboard.press("Backspace");
  out.bulletSelection = { html: await domHtml() };
  await waitSaved();
  out.bulletSelection.stored = await storedBody(note);
  await closeAndDrop(note);
}

// ----------------- 12: a to-do item's checkbox is there synchronously,
// even while typing continues into the NEXT item before the next tick --
// "[]" + Space start
{
  const note = await freshNote();
  await typeFast("[]");
  await typeFast(" ");
  await typeFast("Alpha task");
  await page.keyboard.press("Enter");
  await typeFast("Beta task");
  // ~100ms, no save wait at all -- long enough for continueTask's own
  // setTimeout(0) fix-up to have run at least once, nowhere near long
  // enough for an autosave/collab round trip to have supplied the box
  // instead. The regression this guards: at typeFast speed, Chromium's own
  // native list-item split kept the box on the OTHER half of the split (see
  // taskCascade's own comment below), and identity-based "wasn't here
  // before" tracking silently never touched the caret's own half at all --
  // not late, just never, until the next save re-rendered the note whole.
  await page.waitForTimeout(100);
  // Whitespace-collapsed: the slash-menu path can leave an insignificant
  // text node between <ul> and its first <li> (the same harmless kind
  // wrapBareInlineAtRoot already knows to leave alone) that a plain string
  // match would otherwise be sensitive to.
  out.taskContinuation = { html: (await domHtml()).replace(/>\s+</g, "><") };
  await closeAndDrop(note);
}

// ----------------- 13: same, started from the slash menu's "To-do list"
{
  const note = await freshNote();
  await page.keyboard.type("/");
  await page.waitForSelector(".note-slash");
  await page.keyboard.type("to-do");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  await typeFast("Task one");
  await page.keyboard.press("Enter");
  await typeFast("Task two");
  await page.waitForTimeout(100);
  out.taskContinuationSlash = { html: (await domHtml()).replace(/>\s+</g, "><") };
  await closeAndDrop(note);
}

// ----------------- 14: the full cascading sequence the checkbox-timing bug
// produced -- exit the list, then a code block, a paragraph, and a table
// must all land at TOP LEVEL, nothing trapped inside the to-do's own <li>.
// Includes the 2s pause the report called out (autosave/collab landing
// mid-sequence, a real round trip, not just the in-page timer).
{
  const note = await freshNote();
  await type("[]");
  await type(" ");
  await type("Alpha task");
  await page.keyboard.press("Enter");
  await type("Beta task");
  await page.waitForTimeout(2000);
  await waitSaved();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");   // exits the list
  await type("```");
  await type(" ");
  await type("const x = 1;");
  await page.keyboard.press("Enter");
  await type("return x;");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");   // exits the code block
  await type("After code");
  await page.keyboard.press("Enter");
  await page.keyboard.type("/");
  await page.waitForSelector(".note-slash");
  await page.keyboard.type("table");
  await page.waitForTimeout(150);
  await page.keyboard.press("Enter");
  await type("Col1");
  await page.keyboard.press("Tab");
  await type("Col2");
  out.taskCascade = { html: await domHtml() };
  await waitSaved();
  out.taskCascade.stored = await storedBody(note);
  await closeAndDrop(note);
}

// ----------- 15: "/link" right after a trailing space keeps the space
// BEFORE the link, not after it -- clearSlashText's own delete used to
// leave the caret one short of where "/link" actually started (immediately
// before that trailing space rather than after it), and a stale ed.caret
// (selectionchange never got a turn before focus left the editor for the
// picker's search box) used to build the link against an unrelated EARLIER
// position entirely.
{
  const linkTarget = await (await api.post(BASE + "/api/v1/notes",
    { data: { title: "structure-repair link target", body: "target" } })).json();
  const note = await freshNote();
  await type("Below divider see ");
  await page.keyboard.type("/link");
  await page.waitForSelector(".note-slash");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".note-link-picker input");
  await type(linkTarget.title);
  await page.waitForFunction(
    (title) => {
      const item = document.querySelector(".note-link-picker-item");
      return !!item && item.textContent.includes(title);
    },
    linkTarget.title,
    { timeout: 5000 },
  );
  await page.keyboard.press("Enter");
  out.linkAfterTrailingSpace = { html: await domHtml() };
  await waitSaved();
  out.linkAfterTrailingSpace.stored = await storedBody(note);
  await closeAndDrop(note);
  await api.delete(BASE + `/api/v1/notes/${linkTarget.id}`);
}

console.log(JSON.stringify(out));
await browser.close();
