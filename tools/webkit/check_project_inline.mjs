// Projects "Notion-style" editing: inline rename of card titles (Board + List)
// and column titles, quick-add that stays open, and the keyboard model for a
// focused card (Enter opens, Alt+Arrows move). Real UI, real browser, nothing
// mocked; tests/test_phase230_projects_inline_edit.py owns the assertions.
//
// Usage: node check_project_inline.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_project_inline.mjs <base-url> <webkit|chromium>");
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
  console.error(`unknown engine "${ENGINE}"`);
  process.exit(1);
}
let browser;
try {
  browser = await launcher.launch();
} catch (err) {
  console.error(`${ENGINE} not installed: ${err.message}`);
  process.exit(2);
}

const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const page = await ctx.newPage();
const api = page.request;
const out = {};
const ts = Date.now();

const created = await api.post(BASE + "/ui/projects", { form: { name: "Inline " + ts } });
const projectId = Number(new URL(created.url()).searchParams.get("project"));
const boardUrl = `${BASE}/projects?project=${projectId}&view=board`;

async function openBoard(view = "board") {
  await page.goto(`${BASE}/projects?project=${projectId}&view=${view}`, { waitUntil: "load" });
  await page.waitForSelector(view === "board" ? ".board-col-strip" : ".projects-table");
}
await openBoard();
const bucketIds = await page.evaluate(() =>
  [...document.querySelectorAll(".board-col")].map((c) => c.dataset.bucketId));

for (const t of ["Alpha", "Beta", "Gamma"]) {
  await api.post(`${BASE}/ui/projects/${projectId}/quick-add`, {
    form: { title: t, bucket_id: String(bucketIds[0]), view: "board" },
  });
}

const modalOpen = () => page.evaluate(() => !!document.querySelector("#note-modal [data-note-modal-body], #note-modal .note-modal"));
const cardTitles = (sel = ".board-col:first-child .board-card-title") =>
  page.$$eval(sel, (els) => els.map((e) => e.textContent.trim()));
const cardByTitle = (t) =>
  page.locator(".board-card", { has: page.locator(".board-card-title", { hasText: new RegExp(`^${t}$`) }) });
const titleLoc = (t) => cardByTitle(t).locator(".board-card-title");
// Rename = the pencil (double-click no longer renames: it would delay every click).
const rename = async (host) => { await host.hover(); await host.locator("[data-title-edit-btn]").click(); };
async function waitTitle(t) {
  await page.waitForFunction(
    (x) => [...document.querySelectorAll(".board-card-title, .projects-table-title")]
      .some((e) => e.textContent.trim() === x), t, { timeout: 8000 });
}

// ---------------------------------------------------------------- 1. cards
await openBoard();
await page.evaluate(() => { window.__noReload = true; });

// pencil -> in-place input, no modal; Enter saves
await rename(cardByTitle("Alpha"));
await page.waitForSelector(".board-card .title-edit-input");
out.renameInput = {
  focused: await page.evaluate(() => document.activeElement.classList.contains("title-edit-input")),
  prefilled: await page.inputValue(".title-edit-input"),
  modal: await modalOpen(),
};
await page.keyboard.press("Control+a");
await page.keyboard.type("Alpha renamed", { delay: 20 });
await page.keyboard.press("Enter");
await waitTitle("Alpha renamed");
await page.waitForTimeout(400);
out.enterSaves = {
  titles: await cardTitles(),
  modal: await modalOpen(),
  inputs: await page.locator(".title-edit-input").count(),
  sameDocument: await page.evaluate(() => window.__noReload === true),
};

// Escape reverts
await rename(cardByTitle("Alpha renamed"));
await page.waitForSelector(".title-edit-input");
await page.keyboard.press("Control+a");
await page.keyboard.type("SHOULD NOT SAVE", { delay: 20 });
await page.keyboard.press("Escape");
await page.waitForTimeout(500);
out.escapeReverts = {
  titles: await cardTitles(),
  inputs: await page.locator(".title-edit-input").count(),
  modal: await modalOpen(),
};

// blur saves (click on empty page space)
await rename(cardByTitle("Beta"));
await page.waitForSelector(".title-edit-input");
await page.keyboard.press("Control+a");
await page.keyboard.type("Beta blurred", { delay: 20 });
await page.mouse.click(5, 5);
await waitTitle("Beta blurred");
out.blurSaves = { titles: await cardTitles(), modal: await modalOpen() };

// pencil affordance (hover reveals it); click -> editor, no modal
await cardByTitle("Gamma").hover();
const pencil = cardByTitle("Gamma").locator("[data-title-edit-btn]");
await page.waitForTimeout(300);
out.pencilVisibleOnHover = await pencil.evaluate((el) => getComputedStyle(el).opacity === "1");
await pencil.click();
await page.waitForSelector(".title-edit-input");
out.pencil = {
  focused: await page.evaluate(() => document.activeElement.classList.contains("title-edit-input")),
  modal: await modalOpen(),
};
await page.keyboard.press("Escape");

// a blank title never wipes the stored one
await rename(cardByTitle("Gamma"));
await page.waitForSelector(".title-edit-input");
await page.keyboard.press("Control+a");
await page.keyboard.press("Backspace");
await page.keyboard.press("Enter");
await page.waitForTimeout(400);
out.blankKeeps = { titles: await cardTitles(), inputs: await page.locator(".title-edit-input").count() };

// a single click still opens the card
await openBoard();
await titleLoc("Gamma").click();
await page.waitForSelector("#note-modal [data-note-modal-body]", { timeout: 8000 });
out.singleClickOpens = true;

// ---------------------------------------------------------------- 2. list
await openBoard("list");
await rename(page.locator(".projects-table tr", { has: page.locator(".projects-table-title", { hasText: "Gamma" }) }));
await page.waitForSelector(".projects-table .title-edit-input");
out.listEditor = { modal: await modalOpen() };
await page.keyboard.press("Control+a");
await page.keyboard.type("Gamma listed", { delay: 20 });
await page.keyboard.press("Enter");
await waitTitle("Gamma listed");
out.listRename = {
  rows: await page.$$eval(".projects-table-title", (els) => els.map((e) => e.textContent.trim())),
  modal: await modalOpen(),
};
await page.locator(".projects-table-title", { hasText: "Gamma listed" }).click();
await page.waitForSelector("#note-modal [data-note-modal-body]", { timeout: 8000 });
out.listSingleClickOpens = true;

// ---------------------------------------------------------------- 3. column
await openBoard();
out.menuHasNoRename = await page.evaluate(() => ({
  renameInput: !!document.querySelector('.board-col-menu-panel input[name="name"]'),
  wipInput: !!document.querySelector('.board-col-menu-panel input[name="limit"]'),
}));
const firstName = page.locator(".board-col").first().locator(".board-col-name");
await firstName.click();
await page.waitForSelector(".col-edit-input");
out.colEditor = {
  focused: await page.evaluate(() => document.activeElement.classList.contains("col-edit-input")),
  prefilled: await page.inputValue(".col-edit-input"),
};
await page.keyboard.press("Control+a");
await page.keyboard.type("Inbox", { delay: 20 });
await page.keyboard.press("Escape");
await page.waitForTimeout(400);
out.colEscape = await page.$$eval(".board-col-name", (els) => els.map((e) => e.textContent.trim()));
await page.locator(".board-col").first().locator(".board-col-name").click();
await page.waitForSelector(".col-edit-input");
await page.keyboard.press("Control+a");
await page.keyboard.type("Inbox", { delay: 20 });
await page.keyboard.press("Enter");
await page.waitForFunction(() => document.querySelector(".board-col-name")?.textContent.trim() === "Inbox");
out.colEnter = await page.$$eval(".board-col-name", (els) => els.map((e) => e.textContent.trim()));
await openBoard();
out.colPersisted = await page.$$eval(".board-col-name", (els) => els.map((e) => e.textContent.trim()));

// ------------------------------------------------------------ 4. quick-add
await openBoard();
await page.evaluate(() => { window.__noReload = true; });
await page.keyboard.press("n");
await page.waitForSelector("[data-quick-add][open] [data-quick-add-title]");
await page.keyboard.type("Quick one", { delay: 20 });
await page.keyboard.press("Enter");
await waitTitle("Quick one");
await page.waitForTimeout(300);
out.quickAfterEnter = await page.evaluate(() => ({
  value: document.querySelector("[data-quick-add-title]").value,
  focused: document.activeElement === document.querySelector("[data-quick-add-title]"),
  open: document.querySelector("[data-quick-add]").open,
  sameDocument: window.__noReload === true,
}));
await page.keyboard.type("Quick two", { delay: 20 });
await page.keyboard.press("Enter");
await waitTitle("Quick two");
await page.waitForTimeout(300);
out.quickSecond = {
  titles: await cardTitles(),
  focused: await page.evaluate(() => document.activeElement === document.querySelector("[data-quick-add-title]")),
};
await page.keyboard.press("Escape");
out.quickEscape = await page.evaluate(() => ({
  open: document.querySelector("[data-quick-add]").open,
}));

// ------------------------------------------------------- 5. keyboard model
await openBoard();
const order = () => page.$$eval(".board-col:first-child .board-card-title", (els) => els.map((e) => e.textContent.trim()));
out.keyboardStart = await order();
const first = page.locator(".board-col:first-child .board-card").first();
out.cardFocusable = await first.evaluate((el) => el.getAttribute("tabindex"));
await page.keyboard.press("Tab");
await first.focus();
out.focusRing = await first.evaluate((el) => {
  const cs = getComputedStyle(el);
  return { style: cs.outlineStyle, width: cs.outlineWidth };
});
const focusedTitle = () => page.evaluate(() =>
  document.activeElement?.classList.contains("board-card")
    ? document.activeElement.querySelector(".board-card-title").textContent.trim() : null);

async function waitOrder(expected) {
  await page.waitForFunction(
    (exp) => JSON.stringify([...document.querySelectorAll(".board-col:first-child .board-card-title")]
      .map((e) => e.textContent.trim())) === JSON.stringify(exp), expected, { timeout: 8000 });
}
const startTitle = (await order())[0];
await page.keyboard.press("Alt+ArrowDown");
await waitOrder([...out.keyboardStart.slice(1, 2), startTitle, ...out.keyboardStart.slice(2)]);
out.altDown = { order: await order(), focused: null };
await page.waitForFunction(() => document.activeElement?.classList.contains("board-card"), null, { timeout: 5000 });
out.altDown.focused = await focusedTitle();
await page.keyboard.press("Alt+ArrowUp");
await waitOrder(out.keyboardStart);
await page.waitForFunction(() => document.activeElement?.classList.contains("board-card"), null, { timeout: 5000 });
out.altUp = { order: await order(), focused: await focusedTitle() };
// persisted server-side
await page.keyboard.press("Alt+ArrowDown");
await waitOrder([...out.keyboardStart.slice(1, 2), startTitle, ...out.keyboardStart.slice(2)]);
await openBoard();
out.altDownPersisted = await order();
// Alt+Up on the first card and Alt+Down on the last are no-ops
const lastTitle = (await order()).slice(-1)[0];
await page.locator(".board-col:first-child .board-card").last().focus();
await page.keyboard.press("Alt+ArrowDown");
await page.waitForTimeout(400);
out.altDownAtEnd = await order();
// Alt+Right still moves across columns, and focus follows the card
const movedTitle = lastTitle;
await page.locator(".board-col:first-child .board-card").last().focus();
await page.keyboard.press("Alt+ArrowRight");
await page.waitForFunction(
  (t) => [...document.querySelectorAll(".board-col:nth-child(2) .board-card-title")].some((e) => e.textContent.trim() === t),
  movedTitle, { timeout: 8000 });
await page.waitForFunction(() => document.activeElement?.classList.contains("board-card"), null, { timeout: 5000 });
out.altRight = { focused: await focusedTitle(), movedTitle };
// Enter opens the focused card
await page.keyboard.press("Enter");
await page.waitForSelector("#note-modal [data-note-modal-body]", { timeout: 8000 });
out.enterOpens = true;

console.log(JSON.stringify(out));
await browser.close();
