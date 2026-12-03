// Slice 17F: the Lists page, driven by a real browser -- SortableJS drag,
// the add box's autocomplete popover, and right-click/long-press, none of
// which a DOM-shim test can prove (see check_reorder.mjs's own header for
// the same reasoning on the notes wall).
//
// Reports JSON on stdout; the pytest wrapper (test_phase180_lists_ui.py)
// owns the assertions. Exit codes: 0 report produced; 2 environment missing.

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_lists.mjs <base-url>");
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

const report = {};
const ctx = await browser.newContext({ viewport: { width: 1280, height: 1000 } });
const page = await ctx.newPage();
async function createBoard(requester, name, kind) {
  // `requester` must belong to a still-open context -- reusing the first
  // context's `page.request` after that context is closed (as this script
  // does for the mobile long-press check, then again for the todo board)
  // throws "context or browser has been closed" on the request and this
  // never posts, which is a check bug, not an app one.
  const r = await requester.post(BASE + "/ui/lists", {
    form: { name, kind }, maxRedirects: 0,
  }).catch((e) => e);
  // A 303 redirect names the new board's id.
  const loc = r.headers ? r.headers()["location"] : "";
  const m = /board=(\d+)/.exec(loc || "");
  return m ? Number(m[1]) : null;
}

function itemRow(name) {
  return page.locator(".list-item-row", { hasText: name }).first();
}

// Every list write swaps #list-board wholesale and dispatches
// `htmx:afterSettle` when that swap finishes (see CLAUDE.md's own rule on
// pulse.js/dynamic swaps) -- a page-level counter turns that into something
// `waitForFunction` can block on, so a check can tell "the write actually
// landed" from "an arbitrary sleep probably ran long enough by now" (audit
// finding d-P3: this file used to be 15 fixed `waitForTimeout` calls and
// never read the one signal the app already gives writes). Installed once
// per page/navigation; `settleWaiter` hands back a per-page counter so two
// browser contexts (the shopping page and the todo page2 below) don't share
// state.
async function installSettleCounter(pg) {
  await pg.evaluate(() => {
    window.__afterSettleCount = 0;
    document.body.addEventListener("htmx:afterSettle", () => {
      window.__afterSettleCount = (window.__afterSettleCount || 0) + 1;
    });
  });
}

function settleWaiter(pg) {
  let want = 0;
  return async function waitSettle(times) {
    want += times === undefined ? 1 : times;
    await pg.waitForFunction((w) => window.__afterSettleCount >= w, want, { timeout: 5000 });
  };
}

// SortableJS mutes any dragover/mousemove that lands within ~30ms of the
// previous one, so a `{ steps: N }` sweep -- which Playwright fires back to
// back with no real wall-clock gap between them, `steps` only interpolates
// coordinates, not time -- never trips it: the pointer teleports and
// mouseup fires before Sortable has processed a single move, so the drop
// lands nowhere and the list keeps its original order. This is exactly the
// bug check_board_drag.mjs's own header describes for the Kanban board's
// identical SortableJS setup; its `pacedMove`/`settleAt` shape (a real
// `waitForTimeout` between every move, plus a few 1px jitters before
// mouseup so the LAST move before drop is never the one that gets muted)
// is what actually reproduces a human drag in this engine, so this helper
// borrows it rather than the native-HTML5-drag `mouseDrag` in
// check_reorder.mjs/check_files_ui.mjs (those tiles use `draggable="true"`
// and are a different, Windows-WebKit-broken mechanism entirely -- see
// tools/webkit/README.md's "Known platform skip").
const STEP_MS = 45;

async function pacedMove(fromX, fromY, toX, toY, steps) {
  for (let i = 1; i <= steps; i++) {
    await page.mouse.move(fromX + (toX - fromX) * (i / steps), fromY + (toY - fromY) * (i / steps));
    await page.waitForTimeout(STEP_MS);
  }
}

async function mouseDrag(srcLocator, destLocator, destYFraction, waitSettle) {
  const src = await srcLocator.boundingBox();
  const startX = src.x + src.width / 2;
  const startY = src.y + src.height / 2;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await pacedMove(startX, startY, startX + 8, startY - 8, 4);
  const dest = await destLocator.boundingBox();
  const destX = dest.x + dest.width / 2;
  const destY = dest.y + dest.height * (destYFraction === undefined ? 0.5 : destYFraction);
  await pacedMove(startX + 8, startY - 8, destX, destY, 12);
  for (let i = 0; i < 3; i++) {
    await page.mouse.move(destX + (i % 2), destY);
    await page.waitForTimeout(STEP_MS + 15);
  }
  await page.mouse.up();
  // SortableJS's own onEnd fires the drop's csrfSafePost synchronously, so
  // waiting on the resulting #list-board swap (not a fixed sleep) is enough
  // to know the drop is actually done, not just "probably done by now".
  await waitSettle();
}

// -------------------------------------------------------------- shopping

const ts = Date.now();
const shopId = await createBoard(page.request, "WebKit Shopping " + ts, "shopping");
await page.goto(BASE + "/lists?board=" + shopId);
await page.waitForSelector("[data-list-board]");
await installSettleCounter(page);
const waitSettle = settleWaiter(page);

// Seed one "milk" so the autocomplete vocabulary has something to suggest.
await page.fill("[data-list-add]", "milk");
await page.keyboard.press("Enter");
await waitSettle();
// Delete it via the edit popover so vocab (not the item) survives.
await itemRow("milk").click({ button: "right" });
// page.waitForSelector on this compound :not([hidden]) selector was
// observed to hang indefinitely in this Playwright/webkit/Node combo even
// once the element was already open, visible and matched by the exact
// same selector under a Locator -- the locator-based .waitFor() below is
// the modern replacement and does not share the bug.
await page.locator("[data-list-edit-popover]:not([hidden])").waitFor();
await page.click("[data-list-edit-delete]");
await waitSettle();

// Typing "mil" should now suggest "milk" from the vocab bump above. This is
// a debounced fetch, not an htmx swap (see lists.js's own acRender), so it's
// a DOM-condition wait rather than a settle-count one -- resolves as soon as
// the suggestion renders instead of racing a fixed sleep.
await page.fill("[data-list-add]", "mil");
await page.waitForSelector(".list-autocomplete-item", { timeout: 2000 }).catch(() => {});
report.suggestionAppeared = await page.locator(".list-autocomplete-item", { hasText: "milk" }).count() > 0;

// Add milk for real -- lands under Dairy.
await page.fill("[data-list-add]", "milk");
await page.keyboard.press("Escape");   // close the autocomplete without picking
await page.keyboard.press("Enter");
await waitSettle();
report.milkUnderDairy = await page.locator('[data-list-group="dairy"] .list-item-row', { hasText: "milk" }).count() > 0;

// Add eggs too (also Dairy), so a same-category drag has something to reorder.
await page.fill("[data-list-add]", "eggs");
await page.keyboard.press("Enter");
await waitSettle();

// Check milk -- greyed, moved to the bottom "Done" group.
await itemRow("milk").locator(".list-item-check").check();
await waitSettle();
report.checkedMovesToDone = await page.locator('[data-list-group="__done__"] .list-item-row', { hasText: "milk" }).count() > 0;
report.checkedIsGreyed = await itemRow("milk").evaluate((el) => el.classList.contains("is-checked"));

// Uncheck -- back under Dairy.
await itemRow("milk").locator(".list-item-check").uncheck();
await waitSettle();
report.uncheckedBackInDairy = await page.locator('[data-list-group="dairy"] .list-item-row', { hasText: "milk" }).count() > 0;

// Right-click milk -> change category to a typed "Snacks". The Save button
// chains TWO writes (rename, then category -- see lists.js's own comment on
// why they can't fire concurrently against the same #list-board target).
// Verified against a live server that htmx only ever dispatches ONE
// `htmx:afterSettle` for this pair, not two -- starting the second request
// on the same target before the first one's settle phase has run appears
// to fold into it rather than queuing a second, independent settle cycle.
// `waitSettle()` (not `waitSettle(2)`) accounts for the ONE guaranteed
// event; the actual DOM condition this step cares about -- milk landing in
// the Snacks group -- is what's worth waiting on directly afterward, not a
// second settle count that may never arrive.
await itemRow("milk").click({ button: "right" });
// page.waitForSelector on this compound :not([hidden]) selector was
// observed to hang indefinitely in this Playwright/webkit/Node combo even
// once the element was already open, visible and matched by the exact
// same selector under a Locator -- the locator-based .waitFor() below is
// the modern replacement and does not share the bug.
await page.locator("[data-list-edit-popover]:not([hidden])").waitFor();
await page.selectOption("[data-list-edit-category]", "__new__");
await page.fill("[data-list-edit-category-new]", "Snacks");
await page.click("[data-list-edit-save]");
await waitSettle();
await page.locator('[data-list-group="Snacks"] .list-item-row', { hasText: "milk" })
  .waitFor({ timeout: 3000 }).catch(() => {});
report.categoryMovedToSnacks = await page.locator('[data-list-group="Snacks"] .list-item-row', { hasText: "milk" }).count() > 0;

// Drag eggs above milk within the same category, reload, and check it stuck.
// (Both are now in different categories after the recategorize above -- add
// a fresh pair in the SAME category to prove same-list drag persistence.)
await page.fill("[data-list-add]", "cheese");
await page.keyboard.press("Enter");
await waitSettle();
await page.fill("[data-list-add]", "yogurt");
await page.keyboard.press("Enter");
await waitSettle();
const cheeseBefore = await page.locator('[data-list-group="dairy"] .list-item-row').allTextContents();
await mouseDrag(itemRow("yogurt").locator(".list-item-drag"), itemRow("cheese"), 0.1, waitSettle);
await page.reload();
await page.waitForSelector("[data-list-board]");
const dairyRows = await page.locator('[data-list-group="dairy"] .list-item-row .list-item-name').allTextContents();
report.dragOrderPersisted = dairyRows.indexOf("yogurt") < dairyRows.indexOf("cheese");

// Mobile long-press opens the same edit popover.
await ctx.close();
const mobileCtx = await browser.newContext({
  viewport: { width: 390, height: 844 },
  hasTouch: true, isMobile: true,
});
const mpage = await mobileCtx.newPage();
await mpage.goto(BASE + "/lists?board=" + shopId);
await mpage.waitForSelector("[data-list-board]");
const cheeseRow = mpage.locator(".list-item-row", { hasText: "cheese" }).first();
const box = await cheeseRow.boundingBox();
// Dispatch touchstart and hold past the 500ms timer by hand -- a real
// tap()/touchscreen gesture is instantaneous and would never trip the
// long-press path files.js's pattern (and lists.js's own copy of it) uses.
await cheeseRow.dispatchEvent("touchstart", {
  touches: [{ clientX: box.x + 10, clientY: box.y + 10 }],
});
// lists.js's own long-press timer is a real 500ms setTimeout (see its
// comment on why -- distinguishing a hold from a tap-to-check needs an
// actual wall-clock wait, unlike everything else in this file that was
// waiting on an htmx swap or a fetch that had already landed). Waiting on
// the popover itself still beats a fixed sleep: it resolves the moment the
// timer fires instead of always paying the full margin.
await mpage.waitForSelector("[data-list-edit-popover]:not([hidden])", { timeout: 2000 }).catch(() => {});
report.longPressOpensPopover = await mpage.locator("[data-list-edit-popover]:not([hidden])").count() > 0;
await mobileCtx.close();

// ------------------------------------------------------------------ todo

const ctx2 = await browser.newContext({ viewport: { width: 1280, height: 1000 } });
const page2 = await ctx2.newPage();
const todoId = await createBoard(page2.request, "WebKit Todo " + ts, "todo");
await page2.goto(BASE + "/lists?board=" + todoId);
await page2.waitForSelector("[data-list-board]");
await installSettleCounter(page2);
const waitSettle2 = settleWaiter(page2);

// "+ section" is an inline field now (no window.prompt) -- Enter saves.
await page2.click("[data-list-add-section-go]");
await page2.fill("[data-list-section-new]", "Kitchen");
await page2.keyboard.press("Enter");
await page2.waitForSelector(".list-section-name");
report.sectionAdded = await page2.locator(".list-section-name").count() > 0;
// waitSettle2 counts from 0 -- these first two writes are confirmed via a
// DOM condition instead of the counter, but still have to bump `want` to
// match reality, or the NEXT waitSettle2() call below (which starts
// counting from whatever `want` already is) would find the counter already
// past its target from THESE writes and return immediately, before the
// write it's actually meant to confirm has landed.
await waitSettle2();

await page2.fill("[data-list-add]", "wash dishes");
await page2.keyboard.press("Enter");
await page2.waitForSelector(".list-item-row");
report.topItemAdded = await page2.locator(".list-item-row", { hasText: "wash dishes" }).count() > 0;
await waitSettle2();

await page2.click('[data-list-item-add-sub]');
await page2.fill("[data-list-add]", "rinse first");
await page2.keyboard.press("Enter");
await waitSettle2();
report.subItemAdded = await page2.locator(".list-item-child", { hasText: "rinse first" }).count() > 0;

await page2.locator(".list-item-child", { hasText: "rinse first" }).locator(".list-item-check").check();
await waitSettle2();
const childRows = await page2.locator(".list-item-children .list-item-name").allTextContents();
report.checkedChildAtBottomOfParent = childRows[childRows.length - 1] === "rinse first";

await ctx2.close();

// ------------------------------------------------------- mobile (375px)
//
// Regression coverage for the three iOS Safari bugs fixed alongside this
// check: (1) the page itself scrolling sideways at phone width because an
// input under 16px made iOS auto-zoom in and never zoom back out (see
// app.css's own comment on `.list-add-input` etc.), (2) the add box's
// `postAddItem` losing focus (and the keyboard) because the old code swapped
// out the very `<input>` being typed into, and (3) `[data-list-item-more]`'s
// click handler not calling stopPropagation, so the same click that opened
// the edit popover also closed it via document's own closeAllPopovers.
const ctx3 = await browser.newContext({ viewport: { width: 375, height: 812 } });
const page3 = await ctx3.newPage();
const mobileId = await createBoard(page3.request, "WebKit Mobile " + ts, "todo");
await page3.goto(BASE + "/lists?board=" + mobileId);
await page3.waitForSelector("[data-list-board]");
await installSettleCounter(page3);
const waitSettle3 = settleWaiter(page3);

report.mobileNoHorizontalOverflowOnLoad = await page3.evaluate(
  () => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
report.mobileAddInputFontSize = await page3.locator("[data-list-add]").evaluate(
  (el) => parseFloat(getComputedStyle(el).fontSize));

// Tag the live input so activeElement can be compared by IDENTITY, not just
// by selector -- a fresh replacement input would match the same selector
// but be a different object, which is exactly the bug this pins.
await page3.evaluate(() => { document.querySelector("[data-list-add]").__isOriginalAddInput = true; });
const scrollYBeforeAdd = await page3.evaluate(() => window.scrollY);
await page3.fill("[data-list-add]", "first item");
await page3.keyboard.press("Enter");
await waitSettle3();
await page3.locator(".list-item-row", { hasText: "first item" }).waitFor({ timeout: 3000 }).catch(() => {});
report.mobileFocusSurvivesAdd = await page3.evaluate(
  () => document.activeElement != null && document.activeElement.__isOriginalAddInput === true);
report.mobileInputEmptyAfterAdd = (await page3.locator("[data-list-add]").inputValue()) === "";
report.mobileScrollUnchangedAfterAdd = (await page3.evaluate(() => window.scrollY)) === scrollYBeforeAdd;
report.mobileFirstItemAdded = await page3.locator(".list-item-row", { hasText: "first item" }).count() > 0;
report.mobileNoHorizontalOverflowAfterAdd = await page3.evaluate(
  () => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

// A second item right behind the first -- proves the add box is still fully
// alive (not just focused-but-inert) after the first swap.
await page3.fill("[data-list-add]", "second item");
await page3.keyboard.press("Enter");
await waitSettle3();
await page3.locator(".list-item-row", { hasText: "second item" }).waitFor({ timeout: 3000 }).catch(() => {});
report.mobileSecondItemAdded = await page3.locator(".list-item-row", { hasText: "second item" }).count() > 0;

// "..." opens the popover and it STAYS open.
await page3.locator("[data-list-item-more]").first().click();
await page3.waitForTimeout(100);
report.mobileMoreOpensPopover = await page3.locator("[data-list-edit-popover]:not([hidden])").count() > 0;
// Click elsewhere (plain DOM click, not a coordinate that might land on the
// "< Lists" link or another control) -- document's own closeAllPopovers
// listener should hide it.
await page3.evaluate(() => document.body.click());
await page3.waitForTimeout(100);
report.mobileMoreClosesOnOutsideClick = await page3.locator("[data-list-edit-popover][hidden]").count() > 0;

// Regression: pulse.js's own poll fingerprint moving because of OUR OWN
// write (adding "second item" above), not a foreign change, used to get
// flagged `stale` while the add box was still focused (busy()==true) --
// then the very next focusout (from clicking "...", which blurs the add
// box) queued a real apply() that could race the click and occasionally
// win, replacing #list-board (and detaching the "..." button being
// clicked) before the click's own listener ever ran. `data-pulse-interval`
// on this board is 8000ms (see list_board.html); one real poll tick has to
// land while the add box is still focused for the bug to reproduce, so
// this waits past it rather than faking the timer.
await page3.fill("[data-list-add]", "third item");
await page3.keyboard.press("Enter");
await waitSettle3();
await page3.locator(".list-item-row", { hasText: "third item" }).waitFor({ timeout: 3000 }).catch(() => {});
await page3.waitForTimeout(9000);
await page3.locator("[data-list-item-more]").last().click();
await page3.waitForTimeout(100);
report.mobileMoreOpensAfterPulseLapse =
  await page3.locator("[data-list-edit-popover]:not([hidden])").count() > 0;

await ctx3.close();

await browser.close();
console.log(JSON.stringify(report));
