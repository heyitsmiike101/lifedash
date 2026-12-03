// Slice 14D: two things about the merged People & agents panel and the
// device-name field that only a real, laid-out browser can answer.
//
// 1. The device-name field's own Save button (BRIEF_14D item 2) has to
//    actually appear once the field goes dirty, actually save, and the
//    saved name has to survive a reload -- none of which a rendered-HTML
//    assertion alone can prove, since the button starts hidden and app.js
//    is what un-hides it on a keystroke.
// 2. The identity panel (People & agents, now carrying every actor's own
//    keys nested under it) must not overflow horizontally at 375 -- the
//    exact "alignment issues" complaint this slice exists to fix, checked
//    the same way test_phase155_polish.py's own bookmarks-editor check does.
//
// Reports JSON on stdout; the pytest wrapper (tests/test_phase161_settings_identity.py)
// owns the assertions.
// Usage: node check_settings_identity.mjs <base-url> [screenshot-dir]
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_settings_identity.mjs <base-url> [screenshot-dir]");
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
const ts = Date.now();
const DEVICE_NAME = "WebKit Check " + ts;

// ============================================== 1. device name save button

{
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  await page.goto(BASE + "/settings");
  await page.click('[data-tab-btn="device"]');
  await page.waitForSelector("#device-name-input");

  report.saveHiddenBeforeEdit = await page.evaluate(
    () => document.getElementById("device-name-save").hidden,
  );

  await page.fill("#device-name-input", DEVICE_NAME);
  await page.waitForFunction(
    () => document.getElementById("device-name-save").hidden === false,
  );
  report.saveVisibleAfterEdit = await page.evaluate(
    () => document.getElementById("device-name-save").hidden === false,
  );

  const shot1280 = `${OUTDIR}/after_14d_device_name_dirty_1280.png`;
  await page.screenshot({ path: shot1280 });
  report.screenshot1280Dirty = shot1280;

  await page.click("#device-name-save");
  await page.waitForFunction(
    () => document.getElementById("device-name-save").hidden === true,
    null, { timeout: 5000 },
  );
  report.saveHiddenAfterSave = await page.evaluate(
    () => document.getElementById("device-name-save").hidden === true,
  );
  report.toastShown = await page.evaluate(() => {
    const toasts = Array.from(document.querySelectorAll("#toast-root .toast"));
    return toasts.some((t) => /saved/i.test(t.textContent || ""));
  });

  await page.reload();
  await page.click('[data-tab-btn="device"]');
  await page.waitForSelector("#device-name-input");
  report.nameSurvivedReload = await page.inputValue("#device-name-input");

  await context.close();
}

// ==================================== 2. identity panel overflow at 375

{
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  await page.goto(BASE + "/settings");
  await page.waitForSelector("#agents-table");

  const shot1280 = `${OUTDIR}/after_14d_identity_panel_1280.png`;
  await page.screenshot({ path: shot1280 });
  report.screenshot1280Identity = shot1280;

  await page.setViewportSize({ width: 375, height: 812 });
  await page.waitForTimeout(150);
  report.mobile = await page.evaluate(() => ({
    bodyScrollWidth: document.body.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  const shot375 = `${OUTDIR}/after_14d_identity_panel_375.png`;
  await page.screenshot({ path: shot375 });
  report.screenshot375Identity = shot375;

  await context.close();
}

await browser.close();
console.log(JSON.stringify(report));
