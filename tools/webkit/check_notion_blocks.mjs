// Notion-style block keys in the note editor: Enter / Shift+Enter / Backspace /
// Delete / Tab / Shift+Tab, the select-all wipe, and Enter in the title.
//
// notes.js owns these keys itself (plain DOM operations in makeEditor's
// beforeinput handler -- see "Notion-style block keys" in notes.js), instead of
// leaving them to execCommand, whose versions are where the stray wrappers came
// from. Everything here drives REAL keystrokes into the real editor (nothing is
// mocked) and reports the resulting DOM; the pytest wrapper owns assertions.
//
// Usage: node check_notion_blocks.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_notion_blocks.mjs <base-url> <webkit|chromium>");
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

// A small inter-keystroke delay: WebKit can drop or misfire the app's own
// input listeners when Playwright's type() fires keys back-to-back.
async function type(text) {
  await page.keyboard.type(text, { delay: 20 });
}
async function press(key, times = 1) {
  for (let i = 0; i < times; i++) await page.keyboard.press(key);
}
async function bodyHtml() {
  return page.evaluate(() => document.querySelector("[data-note-modal-body]").innerHTML);
}
// Real keystrokes are async; give the app's own handlers a beat to settle.
async function settle() {
  await page.waitForTimeout(80);
}

async function freshNote() {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title: "notion-blocks", body: "x" } })).json();
  await page.goto(BASE + "/notes?note=" + note.id);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  await page.click("[data-note-modal-body]");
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

// Run one scenario against a fresh note; record the DOM it ends on.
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

// (a) Enter on a filled item adds an item; Enter on the empty one leaves the list.
await scenario("bulletEnterExit", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press("Enter");
  await press("Enter");
  await type("after");
});

// (b) A heading's tail is a paragraph -- no heading continuation.
await scenario("headingEnter", async () => {
  await type("## Head");
  await press("Enter");
  await type("para");
});

// (c) Tab nests under the previous item with real DOM nesting; Shift+Tab undoes it.
await scenario("tabNest", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press("Tab");
  await type("c");
  await settle();
  return { nested: await bodyHtml(), };
});
// ... and the unnest, continued on the same shape in a second note.
await scenario("tabUnnest", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press("Tab");
  await type("c");
  await press("Shift+Tab");
});

// (d) Enter on an EMPTY item exits to a paragraph.
await scenario("emptyItemExits", async () => {
  await type("- a");
  await press("Enter");
  await press("Enter");
  await type("x");
});

// (e) ... to-dos too.
await scenario("emptyTodoExits", async () => {
  await type("[] t");
  await press("Enter");
  await press("Enter");
});
// ... and a new to-do after Enter on a filled one is an unchecked to-do.
await scenario("todoContinues", async () => {
  await type("[] t");
  await press("Enter");
  await type("u");
});

// (f) Backspace at the start of a heading makes it a paragraph (no merge upward).
await scenario("headingBackspace", async () => {
  await type("## Head");
  await press("Home");
  await press("Backspace");
});

// (g) Backspace at the start of a bullet makes it a paragraph; a to-do goes
// to-do -> bullet -> paragraph, one rung per press.
await scenario("bulletBackspace", async () => {
  await type("- x");
  await press("Home");
  await press("Backspace");
});
await scenario("todoBackspaceLadder", async () => {
  await type("[] x");
  await press("Home");
  await press("Backspace");
  const rung1 = await bodyHtml();
  await press("Backspace");
  return { rung1 };
});

// (h) Select-all + Delete leaves ONE clean paragraph, so the next "## Head"
// is a lone heading with no stale wrapper around it.
await scenario("selectAllDelete", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press(SELECT_ALL);
  await press("Delete");
  const afterDelete = await bodyHtml();
  await type("## Head");
  return { afterDelete };
});
await scenario("selectAllType", async () => {
  await type("## a");
  await press("Enter");
  await type("b");
  await press(SELECT_ALL);
  await type("z");
});

// (i) Shift+Enter is a soft break inside the same paragraph.
await scenario("softBreak", async () => {
  await type("line");
  await press("Shift+Enter");
  await type("next");
});

// (k) Delete at the end of a block pulls the next block up.
await scenario("deleteJoins", async () => {
  await type("a");
  await press("Enter");
  await type("b");
  await press("ArrowUp");
  await press("End");
  await press("Delete");
});

// Backspace at the start of a paragraph joins it onto the one above, and the
// caret lands at the join.
await scenario("paragraphBackspaceJoins", async () => {
  await type("ab");
  await press("Enter");
  await type("cd");
  await press("Home");
  await press("Backspace");
  await type("X");
});

// A heading split mid-text: the tail is a paragraph.
await scenario("headingSplit", async () => {
  await type("## Head");
  await press("ArrowLeft", 2);
  await press("Enter");
});

// Tab in a plain paragraph does nothing (no blockquote wrapping).
await scenario("tabInParagraph", async () => {
  await type("plain");
  await press("Tab");
  await type("!");
});

// Nested to-do: Enter on an empty nested item steps out one level.
await scenario("nestedEmptyOutdents", async () => {
  await type("- a");
  await press("Enter");
  await type("b");
  await press("Tab");
  await press("Enter");
  await press("Enter");
});

// Enter mid-item splits it.
await scenario("itemSplit", async () => {
  await type("- abcd");
  await press("ArrowLeft", 2);
  await press("Enter");
});

// Enter at the end of a line that ends in a link: a new plain paragraph, the
// link intact and not duplicated into an empty second anchor.
await scenario("enterAfterLink", async () => {
  await type("go https://example.com/x");
  await press("Enter");
  await type("next");
  const anchors = await page.evaluate(() => document.querySelectorAll("[data-note-modal-body] a").length);
  return { anchors };
});

// (j) Enter in the title moves focus to the body and inserts nothing.
{
  await page.goto(BASE + "/notes");
  await page.getByRole("button", { name: "Start a note" }).first().click();
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  await page.click("[data-note-modal-title]");
  await type("My title");
  await press("Enter");
  await settle();
  await type("body text");
  const state = await page.evaluate(() => {
    const body = document.querySelector("[data-note-modal-body]");
    const title = document.querySelector("[data-note-modal-title]");
    return {
      focusInBody: body.contains(document.activeElement) || document.activeElement === body,
      title: title.value,
      html: body.innerHTML,
    };
  });
  out.titleEnter = state;
  const id = await page.evaluate(() => document.querySelector(".note-modal-panel")?.dataset.noteId);
  try {
    await page.click("[data-note-modal-close]");
    await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 5000 });
  } catch { /* the report is what matters */ }
  if (id) await api.delete(BASE + `/api/v1/notes/${id}`);
}

console.log(JSON.stringify(out));
await browser.close();
