// Slice 16B: the notes header's "..." menu (real ARIA menu semantics) and
// the app-wide fast tooltip. Same shape as check_help.mjs -- a real WebKit,
// because focus movement, aria-expanded toggling on a real click, and a CSS
// ::after's actual computed opacity over time are none of them things a
// plain pytest assertion on rendered HTML can exercise.
//
// Reports JSON on stdout; the pytest wrapper (test_phase169_notes_header.py)
// owns the assertions. Exit codes: 0 report produced; 2 environment missing.

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_notes_header.mjs <base-url>");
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
const report = {};

await page.goto(BASE + "/notes");

// ---------------------------------------------------------------- the menu

await page.click("[data-notes-menu-btn]");
await page.waitForSelector('[data-notes-menu-list]:not([hidden])', { timeout: 10000 });
report.menuOpensOnClick = await page.evaluate(() => {
  const list = document.querySelector("[data-notes-menu-list]");
  return !!list && !list.hidden;
});
report.ariaExpandedTracksOpen = await page.evaluate(
  () => document.querySelector("[data-notes-menu-btn]").getAttribute("aria-expanded") === "true"
);

// First item (a Column-options chip) gets focus on open.
const firstFocused = await page.evaluate(() => {
  const items = [...document.querySelectorAll('[role="menuitem"]')];
  return document.activeElement === items[0];
});

await page.keyboard.press("ArrowDown");
report.arrowDownMovesFocus = await page.evaluate(() => {
  const items = [...document.querySelectorAll('[role="menuitem"]')];
  return document.activeElement === items[1];
}) && firstFocused;

await page.keyboard.press("Escape");
await page.waitForFunction(
  () => document.querySelector("[data-notes-menu-list]").hidden === true,
  { timeout: 10000 },
);
report.escapeClosesAndReturnsFocus = await page.evaluate(
  () => document.activeElement === document.querySelector("[data-notes-menu-btn]")
);

// Click-outside.
await page.click("[data-notes-menu-btn]");
await page.waitForSelector('[data-notes-menu-list]:not([hidden])', { timeout: 10000 });
await page.click("h1");
report.clickOutsideCloses = await page.evaluate(
  () => document.querySelector("[data-notes-menu-list]").hidden === true
);

// ------------------------------------------------------------- the tooltip

// Before any hover: no tooltip should be visible on the menu button itself
// (an icon-only control with just a title/aria-label -- exactly what item 3
// is about).
report.tooltipHiddenBeforeHover = await page.evaluate(() => {
  const el = document.querySelector("[data-notes-menu-btn]");
  const cs = getComputedStyle(el, "::after");
  // Hidden means EITHER no pseudo-element at all (content: none -- the
  // resting state since app.js only lifts title into data-tip while
  // hovered, so an unhovered button has no [data-tip]::after to speak of)
  // OR one that exists at opacity 0. Reading opacity alone reports "1"
  // for a pseudo-element that is not rendered.
  return cs.content === "none" || cs.content === "" || parseFloat(cs.opacity) === 0;
});

await page.hover("[data-notes-menu-btn]");
const deadline = Date.now() + 400;
let visible = false;
while (Date.now() < deadline) {
  visible = await page.evaluate(() => {
    const el = document.querySelector("[data-notes-menu-btn]");
    const cs = getComputedStyle(el, "::after");
    return parseFloat(cs.opacity) > 0;
  });
  if (visible) break;
  await page.waitForTimeout(20);
}
report.tooltipVisibleWithin400ms = visible;

await browser.close();
console.log(JSON.stringify(report));
