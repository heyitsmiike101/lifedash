// Projects: click outside a selection clears it, a card's title opens it even
// mid-selection, the right-click card menu (Mark done, Delete + Undo on a
// selection, keyboard Shift+F10), the per-project column Width, and
// drag-to-pan on a board wider than the window. Real UI, real browser;
// tests/test_phase261_projects_card_menu.py owns the assertions.
//
// Usage: node check_projects_card_menu.mjs <base-url> <chromium|webkit>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_projects_card_menu.mjs <base-url> <chromium|webkit>");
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

const created = await api.post(BASE + "/ui/projects", { form: { name: "Menu " + ts } });
const projectId = Number(new URL(created.url()).searchParams.get("project"));

async function openBoard(view = "board") {
  await page.goto(`${BASE}/projects?project=${projectId}&view=${view}`, { waitUntil: "load" });
  await page.waitForSelector(view === "board" ? ".board-col-strip" : ".projects-table");
}
await openBoard();
const bucketIds = await page.evaluate(() =>
  [...document.querySelectorAll(".board-col")].map((c) => c.dataset.bucketId));
for (const [t, b] of [["Alpha", 0], ["Beta", 0], ["Gamma", 0], ["Delta", 1]]) {
  await api.post(`${BASE}/ui/projects/${projectId}/quick-add`, {
    form: { title: t, bucket_id: String(bucketIds[b]), view: "board" },
  });
}
await openBoard();

const card = (t) => page.locator(".board-card", { has: page.locator(".board-card-title", { hasText: new RegExp(`^${t}$`) }) });
const select = async (t) => { await card(t).hover(); await card(t).locator(".board-card-checkbox").click({ force: true }); };
const selectedCount = () => page.evaluate(() => document.querySelectorAll(".board-card.is-selected").length);
const barVisible = () => page.locator("[data-bulk-bar]").isVisible();
const modalOpen = () => page.evaluate(() => !!document.querySelector("#note-modal [data-note-modal-body]"));
const columnTitles = (i) => page.$$eval(`.board-col:nth-child(${i + 1}) .board-card-title`,
  (els) => els.map((e) => e.textContent.trim()));
const menuItems = () => page.$$eval("[data-card-menu] [role=menuitem]", (els) => els.map((e) => e.textContent.trim()));
async function closeModal() {
  await page.click("[data-note-modal-close]");
  await page.waitForFunction(() => !document.querySelector("#note-modal [data-note-modal-body]"), null, { timeout: 8000 });
  await page.waitForTimeout(700); // the board refresh after an editor closes
}

// ------------------------------------------------ 1. click outside clears
await select("Alpha");
await select("Beta");
out.selectedBefore = await selectedCount();
await page.locator("[data-bulk-count]").click();   // the bar itself keeps it
out.afterBarClick = await selectedCount();
await page.locator(".project-title-text").click();  // plain page chrome
await page.waitForTimeout(200);
out.afterOutsideClick = { selected: await selectedCount(), bar: await barVisible() };

// ------------------------------------- 2. title click opens mid-selection
await select("Alpha");
await select("Beta");
await card("Gamma").locator(".board-card-title").click();
await page.waitForSelector("#note-modal [data-note-modal-body]", { timeout: 8000 });
out.unselectedTitleOpens = { modal: await modalOpen(), selected: await selectedCount() };
await closeModal();
await select("Alpha");
await select("Beta");
await card("Alpha").locator(".board-card-title").click();
await page.waitForSelector("#note-modal [data-note-modal-body]", { timeout: 8000 });
out.selectedTitleOpens = { modal: await modalOpen(), selected: await selectedCount() };
await closeModal();
out.selectionAfterEditorClose = await selectedCount();
// the checkbox (and the padding round it) still toggles rather than opens
const box = await card("Gamma").locator(".board-card-select").boundingBox();
await card("Gamma").hover();
await page.mouse.click(box.x + 2, box.y + 2);
await page.waitForTimeout(200);
out.nearCheckbox = { modal: await modalOpen(), gammaSelected: await card("Gamma").evaluate((el) => el.classList.contains("is-selected")) };
await page.keyboard.press("Escape");   // clears the selection
await page.waitForTimeout(100);

// ------------------------------------------- 3. context menu: Mark done
await card("Delta").click({ button: "right" });
await page.waitForSelector("[data-card-menu]");
out.singleMenu = { items: await menuItems(), head: await page.locator(".card-menu-head").count() };
await page.locator("[data-card-menu] [role=menuitem]", { hasText: "Mark done" }).click();
await page.waitForFunction(() => [...document.querySelectorAll(".board-col.is-done-col .board-card-title")]
  .some((e) => e.textContent.trim() === "Delta"), null, { timeout: 8000 });
out.markDone = { doneColumn: await page.$$eval(".board-col.is-done-col .board-card-title", (els) => els.map((e) => e.textContent.trim())),
                 menuOpen: await page.locator("[data-card-menu]").count() };

// Move to submenu drills in and back; Escape closes.
await card("Gamma").click({ button: "right" });
await page.waitForSelector("[data-card-menu]");
await page.locator("[data-card-menu] [role=menuitem]", { hasText: "Move to" }).click();
out.moveSub = await menuItems();
await page.keyboard.press("Escape");   // back to the main list
out.moveSubBack = await menuItems();
await page.keyboard.press("Escape");   // closed
out.menuClosedByEscape = (await page.locator("[data-card-menu]").count()) === 0;

// Right-clicking an unselected card leaves the selection alone.
await select("Alpha");
await card("Gamma").click({ button: "right" });
await page.waitForSelector("[data-card-menu]");
out.unselectedMenu = { head: await page.locator(".card-menu-head").count(), selected: await selectedCount() };
await page.mouse.click(5, 300);        // click-away only closes the menu
await page.waitForTimeout(150);
out.clickAway = { menu: await page.locator("[data-card-menu]").count(), selected: await selectedCount() };

// --------------------------- 4. context menu Delete on a selection + Undo
await select("Beta");                  // Alpha + Beta selected
await card("Beta").click({ button: "right" });
await page.waitForSelector("[data-card-menu]");
out.multiMenu = { head: await page.locator(".card-menu-head").textContent(), items: await menuItems() };
await page.locator("[data-card-menu] [role=menuitem]", { hasText: "Delete" }).click();
await page.waitForFunction(() => ![...document.querySelectorAll(".board-card-title")]
  .some((e) => ["Alpha", "Beta"].includes(e.textContent.trim())), null, { timeout: 8000 });
out.afterDelete = { titles: await columnTitles(0), toast: await page.locator(".toast").last().textContent() };
await page.locator(".toast button", { hasText: "Undo" }).click();
await page.waitForFunction(() => ["Alpha", "Beta"].every((t) => [...document.querySelectorAll(".board-card-title")]
  .some((e) => e.textContent.trim() === t)), null, { timeout: 8000 });
out.afterUndo = { titles: (await columnTitles(0)).sort(), selected: await selectedCount() };

// ----------------------------------------- 5. keyboard: Shift+F10 opens
await card("Gamma").focus();
await page.keyboard.press("Shift+F10");
await page.waitForSelector("[data-card-menu]");
out.keyboardMenu = {
  focusInMenu: await page.evaluate(() => !!document.activeElement.closest("[data-card-menu]")),
};
await page.keyboard.press("ArrowDown");
out.keyboardMenu.secondFocused = await page.evaluate(() => document.activeElement.textContent.trim());
await page.keyboard.press("Escape");
out.keyboardMenu.closed = (await page.locator("[data-card-menu]").count()) === 0;
out.keyboardMenu.focusBack = await page.evaluate(() =>
  document.activeElement.classList.contains("board-card") &&
  document.activeElement.querySelector(".board-card-title").textContent.trim());

// --------------------------------------------- 6. list view + calendar
await openBoard("list");
await page.locator(".projects-table tr", { hasText: "Gamma" }).locator(".projects-table-title").click({ button: "right" });
await page.waitForSelector("[data-card-menu]");
out.listMenu = await menuItems();
await page.keyboard.press("Escape");
await openBoard("board");

// ------------------------------------------------------ 7. column width
// A saved project setting in the project menu (⋮), not the filter bar.
const colWidth = () => page.$eval(".board-col", (el) => Math.round(el.getBoundingClientRect().width));
const widthSelect = () => page.locator(".project-menu-form select[name=col_width]");
const saveWidth = async (value) => {
  await page.locator(".project-menu > summary").click();
  await widthSelect().selectOption(value);
  await page.locator(".project-menu-form button[type=submit]").click();
  await page.waitForFunction((v) => document.getElementById("projects-body").dataset.boardColWidth === v, value);
  await page.waitForTimeout(100);
};
out.widthInFilterBar = await page.locator(".board-filter-bar [name=col_width], .board-filter-bar [data-col-width-select]").count();
out.widthDefault = { value: await page.evaluate(() => document.querySelector(".project-menu-form select[name=col_width]").value), px: await colWidth() };
await saveWidth("xwide");
out.widthXwide = await colWidth();
await openBoard();
out.widthAfterReload = {
  value: await page.evaluate(() => document.querySelector(".project-menu-form select[name=col_width]").value),
  attr: await page.evaluate(() => document.getElementById("projects-body").dataset.boardColWidth),
  px: await colWidth(),
};
await saveWidth("narrow");
out.widthNarrow = await colWidth();
await saveWidth("xwide");
await openBoard();

// ---------------------------------------------------------- 8. drag-pan
const strip = page.locator(".board-col-strip");
const scrollLeft = () => strip.evaluate((el) => el.scrollLeft);
out.pannable = await strip.evaluate((el) => ({ can: el.classList.contains("can-pan"), over: el.scrollWidth > el.clientWidth }));
await select("Alpha");
// empty space under the last card of the second column
const list2 = await page.locator(".board-col:nth-child(2) .board-list").boundingBox();
const sx = list2.x + list2.width / 2, sy = list2.y + list2.height - 30;
await page.mouse.move(sx, sy);
await page.mouse.down();
await page.mouse.move(sx - 150, sy, { steps: 5 });
await page.mouse.move(sx - 300, sy, { steps: 5 });
out.panCursor = await strip.evaluate((el) => el.classList.contains("is-panning"));
await page.mouse.up();
out.panScroll = await scrollLeft();
out.selectionAfterPan = await selectedCount();
// the strip keeps its own horizontal scrollbar (headless browsers hide the
// bar itself, so this checks the overflow that draws it)
out.overflowX = await strip.evaluate((el) => getComputedStyle(el).overflowX);

// the `...` column menu still opens on a click, and pressing on it never pans
await strip.evaluate((el) => { el.scrollLeft = 0; });
const kebab = page.locator(".board-col:nth-child(1) .board-col-menu > summary");
await kebab.click();
out.kebabOpens = await page.locator(".board-col:nth-child(1) .board-col-menu").evaluate((d) => d.open);
await kebab.click();
const kb = await kebab.boundingBox();
await page.mouse.move(kb.x + kb.width / 2, kb.y + kb.height / 2);
await page.mouse.down();
await page.mouse.move(kb.x - 120, kb.y + kb.height / 2, { steps: 6 });
const kebabPanning = await strip.evaluate((el) => el.classList.contains("is-panning"));
await page.mouse.up();
await page.waitForTimeout(600);
out.kebabNoPan = { panning: kebabPanning, scroll: await scrollLeft() };

// a press on a card drags the card (Sortable), never pans the board
await openBoard();
await strip.evaluate((el) => { el.scrollLeft = 0; });
const cb = await card("Gamma").boundingBox();
await page.mouse.move(cb.x + cb.width / 2, cb.y + cb.height / 2);
await page.mouse.down();
await page.mouse.move(cb.x + cb.width / 2 - 60, cb.y + cb.height / 2 + 5, { steps: 6 });
const cardPanning = await strip.evaluate((el) => el.classList.contains("is-panning"));
await page.mouse.up();
await page.waitForTimeout(600);
out.cardNoPan = { panning: cardPanning, scroll: await scrollLeft() };

// ------------------------------------------- 9. phone: width is desktop-only
const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: ENGINE !== "firefox" });
const pp = await phone.newPage();
await pp.goto(`${BASE}/projects?project=${projectId}&view=board`);
await pp.waitForSelector(".board-col-strip");
out.phone = await pp.evaluate(() => {
  const col = document.querySelector(".board-col").getBoundingClientRect().width;
  const sel = document.querySelector(".board-filter-bar [name=col_width]");
  return { col: Math.round(col), vw: document.documentElement.clientWidth,
           widthControlShown: !!(sel && sel.offsetParent),
           pageOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth };
});
await phone.close();

console.log(JSON.stringify(out));
await browser.close();
