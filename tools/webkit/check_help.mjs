// Slice 6E: the per-page help drawer. Same shape as check_a11y.mjs (a real
// WebKit, because app.js's focus trap reacts to DOM mutations and keyboard
// events neither jsdom nor a plain pytest assertion on rendered HTML can
// exercise) -- does Shift+/ open it, does Tab stay inside it, does Escape
// close it and hand focus back to the "?" button that opened it.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_help.mjs <base-url>");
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

await page.goto(BASE + "/posts");

// ---- opened by clicking the "?" button
await page.click("[data-help-open]");
await page.waitForSelector("[data-help-drawer]", { timeout: 15000 });

report.focusLandedInsideDrawerOnOpen = await page.evaluate(() => {
  const drawer = document.querySelector("[data-focus-trap]");
  return !!drawer && drawer.contains(document.activeElement);
});

// Tab all the way around a real, finite loop -- same "40 is comfortably
// more than this panel has" reasoning check_a11y.mjs uses for the note modal.
let leftTheDrawer = false;
for (let i = 0; i < 40; i++) {
  await page.keyboard.press("Tab");
  const inside = await page.evaluate(() => {
    const drawer = document.querySelector("[data-focus-trap]");
    return !!drawer && drawer.contains(document.activeElement);
  });
  if (!inside) { leftTheDrawer = true; break; }
}
report.tabNeverLeftTheDrawer = !leftTheDrawer;

// The four tabs actually switch which panel is visible.
await page.click('[data-help-tab-btn="connect"]');
report.connectTabVisibleAfterClick = await page.evaluate(() => {
  const panel = document.querySelector('[data-help-tab-panel="connect"]');
  const using = document.querySelector('[data-help-tab-panel="using"]');
  return !!panel && !panel.hidden && !!using && using.hidden;
});

// Escape closes it and hands focus back to the "?" button.
await page.keyboard.press("Escape");
await page.waitForSelector("[data-help-drawer]", { state: "detached", timeout: 10000 });
report.focusReturnedToOpenerOnEscape = await page.evaluate(
  () => document.activeElement === document.querySelector("[data-help-open]")
);

// ---- opened by the Shift+/ shortcut instead of a click
await page.click("body");
await page.keyboard.press("Shift+Slash");
await page.waitForSelector("[data-help-drawer]", { timeout: 15000 });
report.shiftSlashOpenedTheDrawer = await page.evaluate(
  () => !!document.querySelector("[data-help-drawer]")
);

await browser.close();
console.log(JSON.stringify(report));
