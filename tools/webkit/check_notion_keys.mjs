// Notion-style editor history, inline markdown autoformat and keyboard
// shortcuts (slice A2): Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z owned by notes.js,
// `**bold**` / `*i*` / `_i_` / `code` / `~~s~~` on the closing marker, and the
// Ctrl+E / Ctrl+Shift+X / Ctrl+K / Ctrl+Shift+0-8 / Ctrl+D / Alt+Shift+Arrow set.
//
// Real keystrokes into the real editor, nothing mocked; this script reports
// the resulting DOM and the pytest wrapper owns the assertions.
//
// Usage: node check_notion_keys.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_notion_keys.mjs <base-url> <webkit|chromium>");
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

const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
const api = page.request;
const out = {};
const SELECT_ALL = process.platform === "darwin" ? "Meta+A" : "Control+A";
// The shortcuts accept Ctrl or Cmd; Control is what both engines send here.
const MOD = "Control";
const BODY = "[data-note-modal-body]";

async function type(text) {
  await page.keyboard.type(text, { delay: 20 });
}
async function press(key, times = 1) {
  for (let i = 0; i < times; i++) await page.keyboard.press(key);
}
// The zero-width space the editor parks the caret on is scaffolding, not content.
async function bodyHtml() {
  const html = await page.evaluate((sel) => document.querySelector(sel).innerHTML, BODY);
  return html.replace(/​/g, "");
}
async function settle() {
  await page.waitForTimeout(80);
}

async function freshNote(body = "x") {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title: "notion-keys", body } })).json();
  await page.goto(BASE + "/notes?note=" + note.id);
  await page.waitForSelector(`${BODY}[data-note-editor-ready="1"]`);
  await page.click(BODY);
  await page.keyboard.press(SELECT_ALL);
  await page.keyboard.press("Delete");
  await settle();
  return note;
}
async function drop(note) {
  try {
    await page.click("[data-note-modal-close]");
    await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 5000 });
  } catch { /* the report is what matters */ }
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
}

async function scenario(name, fn) {
  const note = await freshNote();
  try {
    const extra = await fn();
    out[name] = { html: await bodyHtml(), ...(extra || {}) };
  } catch (err) {
    out[name] = { error: String(err && err.message || err) };
  }
  await drop(note);
}

// Shift+Left n times: select the n characters before the caret.
async function selectBack(n) {
  for (let i = 0; i < n; i++) await page.keyboard.press("Shift+ArrowLeft");
}

// ------------------------------------------------------- inline autoformat

await scenario("boldAuto", async () => {
  await type("**bold**");
  const typed = await bodyHtml();
  await type(" x");
  return { typed };
});
await scenario("codeAuto", async () => {
  await type("`c`");
  const typed = await bodyHtml();
  await type(" x");
  return { typed };
});
await scenario("strikeAuto", async () => {
  await type("~~s~~");
  const typed = await bodyHtml();
  await type(" x");
  return { typed };
});
await scenario("emStarAuto", async () => {
  await type("*i*");
  const typed = await bodyHtml();
  await type(" x");
  return { typed };
});
await scenario("emUnderscoreAuto", async () => {
  await type("_i_");
  const typed = await bodyHtml();
  await type(" x");
  return { typed };
});
await scenario("snakeCase", async () => {
  await type("snake_case_name and a*b*c");
});
await scenario("spacedMarkersStayText", async () => {
  await type("** not bold **");
});
// Mid-text: the run lands between the words and the next letter is plain.
await scenario("boldMidText", async () => {
  await type("xy");
  await press("ArrowLeft");
  await type("**b**");
  const typed = await bodyHtml();
  await type("Z");
  return { typed };
});
// Not inside code, and works in a list item and a heading.
await scenario("noAutoformatInCode", async () => {
  await type("```");
  await type(" ");
  await type("**x**");
});
await scenario("boldInListItem", async () => {
  await type("- ");
  await type("a **b**");
  await type(" c");
});
// One undo step: Ctrl+Z puts the raw markers back.
await scenario("boldAutoUndo", async () => {
  await type("**bold**");
  await press(`${MOD}+z`);
  await settle();
});

// ---------------------------------------------------------------- shortcuts

await scenario("ctrlECode", async () => {
  await type("hello world");
  await selectBack(5);
  await press(`${MOD}+e`);
  const on = await bodyHtml();
  await press(`${MOD}+e`);
  return { on };
});
await scenario("ctrlShiftXStrike", async () => {
  await type("hello world");
  await selectBack(5);
  await press(`${MOD}+Shift+x`);
  const on = await bodyHtml();
  await press(`${MOD}+Shift+x`);
  return { on };
});
// Ctrl+K opens the link card and the palette stays shut.
await scenario("ctrlKLink", async () => {
  await type("see docs");
  await selectBack(4);
  await press(`${MOD}+k`);
  await settle();
  return {
    linkCard: await page.evaluate(() => !!document.querySelector(".link-entry")),
    paletteOpen: await page.evaluate(() => {
      const b = document.querySelector(".palette-backdrop, [data-palette]");
      return !!(b && !b.hidden && getComputedStyle(b).display !== "none");
    }),
    focusInEditor: await page.evaluate(
      (sel) => document.querySelector(sel).contains(document.activeElement), BODY),
  };
});
await scenario("headings", async () => {
  await type("para");
  await press(`${MOD}+Shift+1`);
  const h2 = await bodyHtml();
  await press(`${MOD}+Shift+0`);
  const p = await bodyHtml();
  await press(`${MOD}+Shift+2`);
  const h3 = await bodyHtml();
  await press(`${MOD}+Shift+3`);
  const h4 = await bodyHtml();
  await press(`${MOD}+Shift+3`);   // same heading again toggles off
  const off = await bodyHtml();
  return { h2, p, h3, h4, off };
});
await scenario("listShortcuts", async () => {
  await type("para");
  await press(`${MOD}+Shift+5`);
  const bullet = await bodyHtml();
  await press(`${MOD}+Shift+4`);
  const todo = await bodyHtml();
  await press(`${MOD}+Shift+5`);
  const backToBullet = await bodyHtml();
  await press(`${MOD}+Shift+6`);
  const numbered = await bodyHtml();
  await press(`${MOD}+Shift+6`);
  const leftList = await bodyHtml();
  return { bullet, todo, backToBullet, numbered, leftList };
});
await scenario("todoFromParagraph", async () => {
  await type("task");
  await press(`${MOD}+Shift+4`);
  await type("!");
});
await scenario("codeBlockShortcut", async () => {
  await type("code here");
  await press(`${MOD}+Shift+8`);
  const pre = await page.evaluate((sel) => !!document.querySelector(sel + " pre"), BODY);
  await press(`${MOD}+Shift+8`);
  return { pre };
});
await scenario("duplicate", async () => {
  await type("one");
  await press("Enter");
  await type("two");
  await press(`${MOD}+d`);
  const dup = await bodyHtml();
  await type("X");
  return { dup };
});
await scenario("duplicateListItem", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press(`${MOD}+d`);
});
await scenario("moveUp", async () => {
  await type("a");
  await press("Enter");
  await type("b");
  await press("Enter");
  await type("c");
  await press("Alt+Shift+ArrowUp");
  await type("!");
});
await scenario("moveDown", async () => {
  await type("a");
  await press("Enter");
  await type("b");
  await press("ArrowUp");
  await press("End");
  await press("Alt+Shift+ArrowDown");
  await type("!");
});
await scenario("moveListItem", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press("Alt+Shift+ArrowUp");
  const up = await bodyHtml();
  await press("Alt+Shift+ArrowUp");   // already first: stays inside the list
  return { up };
});

// Ctrl+B / Ctrl+I still work with an empty editor (pending-format toggles).
await scenario("boldItalicKeys", async () => {
  await press(`${MOD}+b`);
  await type("x");
  await press(`${MOD}+b`);
  await press(`${MOD}+i`);
  await type("y");
  await press(`${MOD}+i`);
  await type("z");
});

// ------------------------------------------------------------------ history

// the owner's original bug: select-all + Delete, then Ctrl+Z, must bring the body back.
await scenario("selectAllDeleteUndo", async () => {
  await type("line one");
  await press("Enter");
  await type("line two");
  await press(SELECT_ALL);
  await press("Delete");
  const wiped = await bodyHtml();
  await press(`${MOD}+z`);
  await settle();
  return { wiped };
});
await scenario("listEnterUndo", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press(`${MOD}+z`);
  await settle();
  const afterFirst = await bodyHtml();
  await press(`${MOD}+z`);
  await settle();
  return { afterFirst };
});
await scenario("typingRunUndoRedo", async () => {
  await type("hello world");
  await press(`${MOD}+z`);
  await settle();
  const undone = await bodyHtml();
  await press(`${MOD}+y`);
  await settle();
  const redoneY = await bodyHtml();
  await press(`${MOD}+z`);
  await settle();
  await press(`${MOD}+Shift+z`);
  await settle();
  return { undone, redoneY };
});
// A pause splits typing into separate undo steps.
await scenario("typingPauseSplits", async () => {
  await type("one");
  await page.waitForTimeout(800);
  await type(" two");
  await press(`${MOD}+z`);
  await settle();
});
await scenario("tabUndo", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press("Tab");
  const nested = await bodyHtml();
  await press(`${MOD}+z`);
  await settle();
  return { nested };
});
await scenario("autoformatUndo", async () => {
  await type("## ");
  const heading = await bodyHtml();
  await press(`${MOD}+z`);
  await settle();
  return { heading };
});
await scenario("headingShortcutUndo", async () => {
  await type("para");
  await press(`${MOD}+Shift+1`);
  await press(`${MOD}+z`);
  await settle();
});
await scenario("newEditClearsRedo", async () => {
  await type("abc");
  await press(`${MOD}+z`);
  await settle();
  await type("X");
  await page.waitForTimeout(50);
  await press(`${MOD}+y`);
  await settle();
});
await scenario("undoWithNothingToUndo", async () => {
  await press(`${MOD}+z`);
  await press(`${MOD}+z`);
  await press(`${MOD}+y`);
});
// A ticked box survives undo/redo (checked is a property, not markup).
await scenario("checkedSurvivesUndo", async () => {
  await type("[] t");
  await page.click(`${BODY} input[type=checkbox]`);
  await settle();
  await page.click(BODY);
  await press("End");
  await type("!");
  await page.waitForTimeout(700);
  await press(`${MOD}+Shift+5`);
  await press(`${MOD}+z`);
  await settle();
  return { checked: await page.evaluate((sel) => document.querySelector(sel + " input")?.checked, BODY) };
});
// Edits that run no editor command (toolbar button) are undoable too.
await scenario("toolbarBoldUndo", async () => {
  await type("hello world");
  await selectBack(5);
  await page.click('[data-md="bold"]');
  const bold = await bodyHtml();
  await press(`${MOD}+z`);
  await settle();
  return { bold };
});

// --------------------------------------------------------------- posts editor
// The same editor is wired by data-doc-base in the post composer: history must
// work there with no autosave.
{
  try {
    await page.goto(BASE + "/posts");
    await page.click("[data-composer-bar]");
    const ed = page.locator("#post-composer [data-post-rich-input]");
    await ed.click();
    await press(`${MOD}+b`);
    await type("B");
    await press(`${MOD}+b`);
    await type("p");
    out.postsBold = { html: await ed.innerHTML() };
    await press(`${MOD}+a`);
    await press("Delete");
    await settle();
    await type("first");
    await press("Enter");
    await type("second");
    const typed = await ed.innerHTML();
    await press(`${MOD}+z`);
    await settle();
    const afterOne = await ed.innerHTML();
    await press(`${MOD}+z`);
    await settle();
    const afterTwo = await ed.innerHTML();
    await press(`${MOD}+y`);
    await settle();
    const redone = await ed.innerHTML();
    await press(`${MOD}+k`);
    await settle();
    out.postsHistory = {
      typed, afterOne, afterTwo, redone,
      paletteOpen: await page.evaluate(() => {
        const b = document.querySelector(".palette-backdrop, [data-palette]");
        return !!(b && !b.hidden && getComputedStyle(b).display !== "none");
      }),
    };
  } catch (err) {
    out.postsHistory = { error: String(err && err.message || err) };
  }
}

console.log(JSON.stringify(out));
await browser.close();
