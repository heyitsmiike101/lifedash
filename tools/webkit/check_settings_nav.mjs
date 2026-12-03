// Slice 6G: the Settings jump-nav. Desktop's rail highlight is driven by an
// IntersectionObserver (scroll position isn't known at render time, so this
// can't be proven from rendered HTML alone -- same reasoning check_help.mjs
// gives for the focus trap), and the phone accordion depends on a real
// viewport width plus a real URL hash landing.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_settings_nav.mjs <base-url>");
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

// ---------------------------------------------------------------- desktop
{
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  await page.goto(BASE + "/settings");
  await page.waitForSelector("[data-settings-rail]");

  report.railVisibleOnDesktop = await page.evaluate(() => {
    const rail = document.querySelector("[data-settings-rail]");
    return !!rail && rail.getClientRects().length > 0;
  });

  // Click the "Documentation" rail link -- last panel on the page, so a
  // click that did nothing would leave the viewport exactly where it started.
  const before = await page.evaluate(() => window.scrollY);
  await page.click('[data-rail-for="docs"]');
  await page.waitForTimeout(400);
  const after = await page.evaluate(() => window.scrollY);
  report.clickingARailLinkScrolled = after > before;

  // The IntersectionObserver should have promoted "docs" to current once its
  // panel crossed the trigger line.
  await page.waitForTimeout(300);
  report.docsIsCurrentAfterScrollingToIt = await page.evaluate(() => {
    const link = document.querySelector('[data-rail-for="docs"]');
    return !!link && link.classList.contains("is-current");
  });

  await page.close();
}

// ------------------------------------------------------------------ phone
{
  const page = await (await browser.newContext({ viewport: { width: 390, height: 844 } })).newPage();

  // No hash: every panel should render server-side, but collapse itself once
  // the phone-width JS runs (nothing here was ever "open" without a hash).
  await page.goto(BASE + "/settings");
  await page.waitForSelector('[data-collapsible]');
  await page.waitForTimeout(200);
  report.railHiddenOnPhone = await page.evaluate(() => {
    const rail = document.querySelector("[data-settings-rail]");
    return !!rail && rail.getClientRects().length === 0;
  });
  report.everyPanelClosedWithNoHash = await page.evaluate(() =>
    [...document.querySelectorAll("[data-collapsible]")].every(
      (p) => !p.classList.contains("is-open")
    )
  );

  // A hash landing on a panel opens exactly that one.
  await page.goto(BASE + "/settings#trash");
  await page.waitForSelector('[data-collapsible]');
  await page.waitForTimeout(200);
  report.hashTargetIsOpenOnLoad = await page.evaluate(() => {
    const trash = document.getElementById("trash");
    return !!trash && trash.classList.contains("is-open");
  });
  report.onlyTheHashTargetIsOpen = await page.evaluate(() => {
    const open = [...document.querySelectorAll("[data-collapsible].is-open")];
    return open.length === 1 && open[0].id === "trash";
  });

  // Clicking a collapsed panel's own heading opens it.
  const menuVisibleBefore = await page.evaluate(() => {
    const p = document.getElementById("menu");
    return p ? p.classList.contains("is-open") : null;
  });
  await page.click("#menu > h2");
  await page.waitForTimeout(150);
  const menuVisibleAfter = await page.evaluate(() => {
    const p = document.getElementById("menu");
    return p ? p.classList.contains("is-open") : null;
  });
  report.clickingAClosedHeadingOpensIt = menuVisibleBefore === false && menuVisibleAfter === true;

  await page.close();
}

await browser.close();
console.log(JSON.stringify(report));
