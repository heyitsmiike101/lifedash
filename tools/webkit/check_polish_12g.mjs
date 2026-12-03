// Slice 12G: two things about the review-pass polish that only a real, laid
// out browser can answer.
//
// 1. The bookmarks editor (BRIEF_12G item 1) used to read as up to three
//    stacked rows per bookmark -- traced to a single typo in app.css (a
//    CSS comment on the move-arrows closed with Jinja's `#}` instead of
//    `*/`, which left the comment unterminated and swallowed the very next
//    `@media (max-width: 640px)` block, including the `.bm-row { flex-wrap:
//    wrap }` rule it was supposed to gate -- so that rule applied at EVERY
//    width, not just a phone's). Measured at 1280 (every control on one
//    line) and 375 (no horizontal overflow, which the file's own intentional
//    phone-only two-line shape does not violate).
// 2. (Removed in slice 16A: the note modal's backdrop Close this file used
//    to also check no longer exists -- the owner asked for it gone, BRIEF_16A
//    item 3. See tests/test_phase155_polish.py's own "4. backdrop close"
//    section for the story.)
//
// Reports JSON on stdout; the pytest wrapper (tests/test_phase155_polish.py)
// owns the assertions.
// Usage: node check_polish_12g.mjs <base-url> [screenshot-dir]
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_polish_12g.mjs <base-url> [screenshot-dir]");
  process.exit(1);
}
mkdirSync(OUTDIR, { recursive: true });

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

// ==================================================== 1. bookmarks editor

{
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  await page.goto(BASE + "/bookmarks");
  await page.click("[data-bm-edit]");
  await page.waitForSelector(".bm-modal-panel");
  await page.click("[data-bm-add-category]");
  await page.waitForSelector(".bm-cat-name");
  await page.fill(".bm-cat-name", "Group Alpha");
  await page.fill(".bm-row-name", "Alpha link");
  await page.fill(".bm-row-value", "https://example.com/Alpha");

  report.desktop = await page.evaluate(() => {
    const row = document.querySelector(".bm-row");
    const catHead = document.querySelector(".bm-cat-head");
    // "One line" means the row's own box is only as tall as its tallest
    // control (the 44px move arrows) -- align-items: center gives shorter
    // siblings (the text inputs) a slightly different `top` even on a
    // single real line, so comparing heights (not each child's own top) is
    // what actually tells "one line" apart from the bug's three stacked
    // ones, which ran to well over 100px.
    return {
      rowHeight: row.getBoundingClientRect().height,
      catHeadHeight: catHead.getBoundingClientRect().height,
    };
  });

  const shot1280 = `${OUTDIR}/after_12g_bookmarks_edit_1280.png`;
  await page.screenshot({ path: shot1280 });
  report.screenshot1280 = shot1280;

  await page.setViewportSize({ width: 375, height: 812 });
  await page.waitForTimeout(150);
  report.mobile = await page.evaluate(() => ({
    bodyScrollWidth: document.body.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  const shot375 = `${OUTDIR}/after_12g_bookmarks_edit_375.png`;
  await page.screenshot({ path: shot375 });
  report.screenshot375 = shot375;

  await context.close();
}

await browser.close();
console.log(JSON.stringify(report));
