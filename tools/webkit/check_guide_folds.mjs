// BRIEF_10I item 1: /guide was ~11,000px on a phone even after 10H's own
// sticky jump-bar -- getting to a section still meant scrolling past every
// OTHER section's full prose first. Each module now renders as a
// `<details class="guide-fold" open>` server-side (always open -- a page
// with JS disabled, or a search engine indexing it, still gets the whole
// page), and this page's own inline script closes them all on load ONLY
// below 768px, reopening whichever one the URL's hash (or a jump-bar tap)
// points at.
//
// Three things only a real browser can answer: does the phone-width load
// actually end up with folds closed, does desktop-width stay fully open
// (nothing here should ever run there), and does a jump-bar tap leave its
// target open and scrolled into view rather than closed-but-scrolled-to.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_guide_folds.mjs <base-url>");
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

// The id lives on the <h2> inside each fold's <summary> (test_phase144's
// own regression already expects `<h2 id="...">`), not on the <details>
// itself, so a fold is identified by its heading's id, one level down.
async function openStates(page) {
  return page.evaluate(() =>
    [...document.querySelectorAll(".guide-fold")].map((d) => ({
      id: d.querySelector("summary h2")?.id || "",
      open: d.open,
    })));
}

async function foldOpenFor(page, headingId) {
  return page.evaluate((id) => {
    const heading = document.getElementById(id);
    const fold = heading && heading.closest(".guide-fold");
    return fold ? fold.open : null;
  }, headingId);
}

// ---------------------------------------------------------------- desktop
{
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  await page.goto(BASE + "/guide", { waitUntil: "load", timeout: 20000 });
  const states = await openStates(page);
  report.desktopAllOpen = states.length > 0 && states.every((s) => s.open);
  await page.close();
}

// ------------------------------------------------------------------ phone
{
  const page = await (await browser.newContext({ viewport: { width: 375, height: 812 } })).newPage();
  await page.goto(BASE + "/guide", { waitUntil: "load", timeout: 20000 });
  await page.waitForTimeout(150);   // the collapse script runs on load, synchronously, but give layout a beat
  const states = await openStates(page);
  report.phoneAllClosedOnPlainLoad = states.length > 0 && states.every((s) => !s.open);

  // A direct #posts load lands already expanded, not closed-but-scrolled-to.
  await page.goto(BASE + "/guide#posts", { waitUntil: "load", timeout: 20000 });
  await page.waitForTimeout(150);
  report.phoneHashTargetOpensOnDirectLoad = (await foldOpenFor(page, "posts")) === true;
  const othersStillClosed = await page.evaluate(() =>
    [...document.querySelectorAll(".guide-fold")]
      .filter((d) => d.querySelector("summary h2")?.id !== "posts")
      .every((d) => !d.open));
  report.phoneOtherFoldsStayClosedOnHashLoad = othersStillClosed;

  // A jump-bar tap on a DIFFERENT section, from a plain (no-hash) load,
  // opens that section's own fold.
  await page.goto(BASE + "/guide", { waitUntil: "load", timeout: 20000 });
  await page.waitForTimeout(150);
  await page.click('.guide-toc a[href="#notes"]');
  await page.waitForTimeout(150);
  report.phoneJumpBarTapOpensItsTarget = (await foldOpenFor(page, "notes")) === true;

  await page.close();
}

await browser.close();

console.log(JSON.stringify(report));
