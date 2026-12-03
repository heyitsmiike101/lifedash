// Lists, Notion-style inline editing, driven by a real browser: click an item's
// text to edit it in place, Enter saves and opens a new item right below,
// Enter on an empty one stops, Backspace on an empty one deletes it and lands
// in the previous item, Tab / Shift+Tab nest and un-nest a to-do, Alt+Shift+
// Up/Down reorder, arrow keys walk between items, "+ section" is an inline
// field (no window.prompt), and a tap on a phone edits too.
//
// What the SERVER ended up holding is read back through /api/v1/lists/{id}
// after each gesture (never just the DOM), so "saved" means saved.
//
// Usage: node check_lists_keys.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_lists_keys.mjs <base-url> <webkit|chromium>");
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

const out = {};
const ts = Date.now();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 1000 } });
const page = await ctx.newPage();
const dialogs = [];
page.on("dialog", (d) => { dialogs.push(d.type()); d.dismiss().catch(() => {}); });

async function createBoard(name, kind) {
  const r = await page.request.post(BASE + "/ui/lists", { form: { name, kind }, maxRedirects: 0 });
  const m = /board=(\d+)/.exec(r.headers()["location"] || "");
  return m ? Number(m[1]) : null;
}
async function addItem(board, name, extra) {
  await page.request.post(`${BASE}/ui/lists/${board}/items`, { form: { name, ...(extra || {}) } });
}
async function addSection(board, name) {
  await page.request.post(`${BASE}/ui/lists/${board}/sections`, { form: { name } });
}

// Every item the SERVER holds, in position order, as {id,name,parent,section,category}.
async function server(board) {
  const j = await page.evaluate(async (id) => {
    const r = await fetch(`/api/v1/lists/${id}`);
    return r.json();
  }, board);
  const items = (j.items || []).slice().sort((a, b) => a.position - b.position);
  return items.map((i) => ({
    id: i.id, name: i.name, parent: i.parent_id, section: i.section_id, category: i.category,
  }));
}
const names = (items) => items.map((i) => i.name);

async function waitFor(fn, arg, ms = 4000) {
  try {
    await page.waitForFunction(fn, arg, { timeout: ms });
    return true;
  } catch { return false; }
}
// Wait until the server's item names (in order) equal `want`.
async function serverNames(board, want, ms = 4000) {
  const end = Date.now() + ms;
  let last = [];
  while (Date.now() < end) {
    last = names(await server(board));
    if (JSON.stringify(last) === JSON.stringify(want)) return last;
    await page.waitForTimeout(80);
  }
  return last;
}
async function open(board) {
  await page.goto(`${BASE}/lists?board=${board}`);
  await page.waitForSelector("[data-list-board]");
}
const nameOf = (text) => page.locator(".list-item-row:not(.is-pending) .list-item-name", { hasText: new RegExp("^" + text + "$") }).first();
const editor = () => page.locator(".list-item-edit");
async function editing() {
  return page.evaluate(() => {
    const a = document.activeElement;
    return a && a.classList.contains("list-item-edit")
      ? { value: a.value, start: a.selectionStart, draft: a.closest(".list-item-row").classList.contains("is-draft") }
      : null;
  });
}
async function type(text) { await page.keyboard.type(text, { delay: 20 }); }
async function selectAllInField() { await page.keyboard.press("Control+A"); }

// ----------------------------------------------------------- shopping board
{
  const shop = await createBoard("Keys Shop " + ts, "shopping");
  await addItem(shop, "milk");
  await addItem(shop, "eggs");
  await addItem(shop, "bread");
  await open(shop);

  // 1. Click the text -> an in-place input, checkbox untouched.
  await nameOf("milk").click();
  await editor().waitFor({ timeout: 2000 });
  out.clickEdits = (await editing())?.value === "milk";
  out.clickDidNotToggle = !(await page.locator(".list-item-row", { hasText: "milk" }).first()
    .evaluate((el) => el.classList.contains("is-checked")));
  out.noFormInEditor = await page.locator("[data-list-board] form").count() === 0;

  // 1+2. Rename and Enter: saves, then a NEW empty item opens right below.
  await selectAllInField();
  await type("whole milk");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".list-item-row.is-draft .list-item-edit", { timeout: 2000 });
  const ed = await editing();
  out.enterOpensDraft = !!ed && ed.draft === true && ed.value === "";
  out.draftIsDirectlyBelow = await page.evaluate(() => {
    const d = document.querySelector(".list-item-row.is-draft");
    const p = d && d.previousElementSibling;
    return !!p && p.querySelector(".list-item-name")?.textContent === "whole milk";
  });
  await type("butter");
  await page.keyboard.press("Enter");          // commits butter, opens another draft
  await page.waitForFunction(() => !!document.querySelector(".list-item-row[data-list-item] .list-item-name") &&
    [...document.querySelectorAll(".list-item-name")].some((n) => n.textContent === "butter"), null, { timeout: 4000 });
  await type("cream");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");          // Enter on the EMPTY draft: gone, edit mode over
  out.emptyEnterEndsEditing = await waitFor(() => !document.querySelector(".list-item-row.is-draft") &&
    !document.querySelector(".list-item-edit"), null);
  out.shoppingBelowOrder = await serverNames(shop, ["whole milk", "butter", "cream", "eggs", "bread"]);
  const sv = await server(shop);
  out.noEmptyItemsOnServer = sv.every((i) => i.name.trim() !== "");
  out.newItemsKeepCategory = sv.filter((i) => ["butter", "cream"].includes(i.name))
    .every((i) => i.category === sv.find((x) => x.name === "whole milk").category);

  // Same-category placement when the keyword table would say otherwise.
  await nameOf("bread").click();
  await page.keyboard.press("Enter");
  await type("zzzunknown");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await serverNames(shop, ["whole milk", "butter", "cream", "eggs", "bread", "zzzunknown"]);
  const sv2 = await server(shop);
  out.shoppingInheritsCategory = sv2.find((i) => i.name === "zzzunknown")?.category ===
    sv2.find((i) => i.name === "bread")?.category;

  // Escape reverts an edit.
  await open(shop);
  await nameOf("eggs").click();
  await selectAllInField();
  await type("XXXX");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(250);
  out.escapeReverts = (await nameOf("eggs").count()) === 1 && names(await server(shop)).includes("eggs") &&
    !names(await server(shop)).includes("XXXX");

  // Blur saves.
  await nameOf("eggs").click();
  await selectAllInField();
  await type("free range eggs");
  await page.locator("h1.list-board-name-h1").click({ position: { x: 2, y: 2 } }).catch(() => {});
  await page.locator(".list-header .list-board-count").click();
  out.blurSaves = (await serverNames(shop, ["whole milk", "butter", "cream", "free range eggs", "bread", "zzzunknown"])).includes("free range eggs");

  // 3. Backspace on an empty item deletes it, focus lands at the END of the previous one.
  await open(shop);
  await nameOf("cream").click();
  await selectAllInField();
  await page.keyboard.press("Backspace");      // clears the text
  await page.keyboard.press("Backspace");      // now empty: delete the item
  const gone = await serverNames(shop, ["whole milk", "butter", "free range eggs", "bread", "zzzunknown"]);
  out.backspaceDeletes = gone.length === 5 && !gone.includes("cream");
  await page.waitForTimeout(250);
  const after = await editing();
  out.backspaceFocusesPreviousAtEnd = !!after && after.value === "butter" && after.start === "butter".length;
  await page.keyboard.press("Escape");

  // 5. Alt+Shift+Arrow moves the item (same server move as a drag).
  await open(shop);
  await nameOf("butter").click();
  await page.keyboard.press("Alt+Shift+ArrowUp");
  out.altShiftUp = (await serverNames(shop, ["butter", "whole milk", "free range eggs", "bread", "zzzunknown"])).join("|") ===
    "butter|whole milk|free range eggs|bread|zzzunknown";
  out.altShiftKeepsEditing = !!(await editing()) && (await editing()).value === "butter";
  await page.keyboard.press("Alt+Shift+ArrowDown");
  out.altShiftDown = (await serverNames(shop, ["whole milk", "butter", "free range eggs", "bread", "zzzunknown"])).join("|") ===
    "whole milk|butter|free range eggs|bread|zzzunknown";

  // 6. Arrow keys walk between items; Space on a focused row toggles it.
  await page.keyboard.press("Escape");
  await nameOf("whole milk").click();
  await page.keyboard.press("ArrowDown");
  const walked = await editing();
  out.arrowDownWalks = !!walked && walked.value === "butter";
  await page.keyboard.press("ArrowUp");
  out.arrowUpWalks = (await editing())?.value === "whole milk";
  await page.keyboard.press("Escape");
  await page.locator(".list-item-row", { hasText: "bread" }).first().focus();
  await page.keyboard.press("Space");
  out.spaceToggles = await waitFor(() =>
    [...document.querySelectorAll(".list-item-row")].some((r) =>
      r.querySelector(".list-item-name")?.textContent === "bread" && r.classList.contains("is-checked")), null);

  // Nothing wrote a form anywhere.
  out.noDialogs = dialogs.length === 0;
}

// Fast typing straight through several Enters: nothing typed while an add is
// still in flight may be lost or land out of order.
{
  const fast = await createBoard("Keys Fast " + ts, "todo");
  await addItem(fast, "first");
  await addItem(fast, "last");
  await open(fast);
  await nameOf("first").click();
  await page.keyboard.press("Enter");
  for (const w of ["s1", "s2", "s3", "s4"]) {
    await page.keyboard.type(w, { delay: 5 });
    await page.keyboard.press("Enter");
  }
  await page.keyboard.press("Enter");
  out.fastTypingOrder = await serverNames(fast, ["first", "s1", "s2", "s3", "s4", "last"], 6000);
  out.fastTypingNoDraftLeft = await waitFor(() => !document.querySelector(".list-item-row.is-draft, .list-item-row.is-pending"), null);
}

// ---------------------------------------------------------------- todo board
{
  const todo = await createBoard("Keys Todo " + ts, "todo");
  await addItem(todo, "alpha");
  await addItem(todo, "beta");
  await addItem(todo, "gamma");
  await open(todo);

  // 4. Tab nests under the previous sibling; Shift+Tab lifts back out.
  await nameOf("beta").click();
  await page.keyboard.press("Tab");
  await waitFor(() => !!document.querySelector(".list-item-children .list-item-row"), null);
  let sv = await server(todo);
  const alphaId = sv.find((i) => i.name === "alpha").id;
  out.tabNests = sv.find((i) => i.name === "beta").parent === alphaId;
  out.tabKeepsEditing = (await editing())?.value === "beta";
  await page.keyboard.press("Shift+Tab");
  await waitFor(() => !document.querySelector(".list-item-children .list-item-row"), null);
  sv = await server(todo);
  out.shiftTabUnnests = sv.find((i) => i.name === "beta").parent === null &&
    names(sv).join("|") === "alpha|beta|gamma";

  // Tab on the FIRST item has nothing to nest under.
  await nameOf("alpha").click();
  await page.keyboard.press("Tab");
  await page.waitForTimeout(250);
  out.tabOnFirstIsNoop = (await server(todo)).find((i) => i.name === "alpha").parent === null;
  await page.keyboard.press("Escape");

  // One level only: a child can't take a child, and a parent can't become one.
  await nameOf("gamma").click();
  await page.keyboard.press("Tab");            // gamma -> child of beta
  await waitFor(() => document.querySelectorAll(".list-item-children .list-item-row").length === 1, null);
  await page.keyboard.press("Escape");
  await addItem(todo, "delta");
  await open(todo);
  await nameOf("beta").click();                // beta now HAS a child
  await page.keyboard.press("Tab");            // would nest a parent -> refused
  await page.waitForTimeout(300);
  sv = await server(todo);
  out.parentWithChildCannotNest = sv.find((i) => i.name === "beta").parent === null;
  await page.keyboard.press("Escape");
  await nameOf("gamma").click();
  await page.keyboard.press("Tab");            // already a child: refused (no 2nd level)
  await page.waitForTimeout(300);
  sv = await server(todo);
  out.childCannotGoDeeper = sv.find((i) => i.name === "gamma").parent === sv.find((i) => i.name === "beta").id &&
    sv.every((i) => i.parent === null || sv.find((p) => p.id === i.parent).parent === null);
  await page.keyboard.press("Escape");

  // Enter on a CHILD makes a child draft; Tab on a draft nests it too.
  await nameOf("gamma").click();
  await page.keyboard.press("Enter");
  await type("gamma two");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await serverNames(todo, ["alpha", "beta", "gamma", "gamma two", "delta"]);
  sv = await server(todo);
  out.enterOnChildMakesChild = sv.find((i) => i.name === "gamma two")?.parent === sv.find((i) => i.name === "beta").id;
  await nameOf("alpha").click();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await type("alpha child");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await waitFor(() => [...document.querySelectorAll(".list-item-name")].some((n) => n.textContent === "alpha child"), null);
  sv = await server(todo);
  out.tabOnDraftNests = sv.find((i) => i.name === "alpha child")?.parent === sv.find((i) => i.name === "alpha").id;

  // 8. "+ section" is an inline field, not window.prompt.
  const before = dialogs.length;
  await page.click("[data-list-add-section-go]");
  await page.locator("[data-list-section-new]").waitFor({ timeout: 2000 });
  out.sectionInlineInput = true;
  await page.keyboard.press("Escape");
  out.sectionEscapeCancels = (await page.locator("[data-list-section-new]").count()) === 0 &&
    (await page.locator(".list-section-name").count()) === 0 &&
    await page.locator("[data-list-add-section-go]").isVisible();
  await page.click("[data-list-add-section-go]");
  await page.locator("[data-list-section-new]").waitFor({ timeout: 2000 });
  await type("Kitchen");
  await page.keyboard.press("Enter");
  await page.locator(".list-section-name").first().waitFor({ timeout: 4000 }).catch(() => {});
  out.sectionEnterSaves = (await page.locator(".list-section-name").evaluateAll((els) => els.map((e) => e.value))).includes("Kitchen");
  out.sectionUsedNoPrompt = dialogs.length === before;

  // Enter in a sectioned item keeps the new one in the same section.
  const kitchen = (await page.evaluate(async (id) => (await (await fetch(`/api/v1/lists/${id}`)).json()).sections, todo))
    .find((s) => s.name === "Kitchen");
  await addItem(todo, "sink", { section_id: String(kitchen.id) });
  await addItem(todo, "stove", { section_id: String(kitchen.id) });
  await open(todo);
  await nameOf("sink").click();
  await page.keyboard.press("Enter");
  await type("fridge");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await waitFor(() => [...document.querySelectorAll(".list-item-name")].some((n) => n.textContent === "fridge"), null);
  sv = await server(todo);
  const kitchenNames = sv.filter((i) => i.section === kitchen.id).map((i) => i.name);
  out.todoSectionKept = kitchenNames.join("|") === "sink|fridge|stove";
}

// ------------------------------------------------- empty board autofocus
{
  const empty = await createBoard("Keys Empty " + ts, "todo");
  await open(empty);
  await page.waitForTimeout(150);
  out.emptyBoardAutofocus = await page.evaluate(() => document.activeElement?.matches("[data-list-add]") === true);
  const busy = await createBoard("Keys NotEmpty " + ts, "todo");
  await addItem(busy, "x");
  await open(busy);
  await page.waitForTimeout(150);
  out.nonEmptyBoardNoAutofocus = await page.evaluate(() => document.activeElement?.matches("[data-list-add]") !== true);

  // Add-box still adds, still clears and keeps focus.
  await page.fill("[data-list-add]", "typed");
  await page.keyboard.press("Enter");
  await waitFor(() => [...document.querySelectorAll(".list-item-name")].some((n) => n.textContent === "typed"), null);
  out.addBoxKeepsFocus = await page.evaluate(() => document.activeElement?.matches("[data-list-add]") === true &&
    document.activeElement.value === "");
}
await ctx.close();

// ------------------------------------------------------------- touch (phone)
{
  const mctx = await browser.newContext({
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true,
  });
  const mpage = await mctx.newPage();
  const r = await mpage.request.post(BASE + "/ui/lists", { form: { name: "Keys Touch " + ts, kind: "todo" }, maxRedirects: 0 });
  const id = /board=(\d+)/.exec(r.headers()["location"] || "")[1];
  await mpage.request.post(`${BASE}/ui/lists/${id}/items`, { form: { name: "tap me" } });
  await mpage.goto(`${BASE}/lists?board=${id}`);
  await mpage.waitForSelector("[data-list-board]");
  await mpage.locator(".list-item-name", { hasText: "tap me" }).tap();
  out.touchTapEdits = await mpage.locator(".list-item-edit").waitFor({ timeout: 2000 }).then(() => true).catch(() => false);
  out.touchEditFontSize = out.touchTapEdits
    ? await mpage.locator(".list-item-edit").evaluate((el) => parseFloat(getComputedStyle(el).fontSize)) : 0;
  await mpage.keyboard.press("Escape");
  await mpage.locator(".list-item-check").first().tap();
  out.touchCheckboxStillToggles = await mpage.waitForFunction(
    () => document.querySelector(".list-item-row")?.classList.contains("is-checked"), null, { timeout: 3000 })
    .then(() => true).catch(() => false);
  out.touchNoOverflow = await mpage.evaluate(
    () => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
  await mctx.close();
}

await browser.close();
console.log(JSON.stringify(out));
