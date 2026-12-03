// Slice 9B screenshots: the weather page at desktop (1280) and phone (375)
// widths, after the alert-detail/radar/hourly-strip work. Read-only (GET),
// nothing submitted.
//
// Usage: node shoot_weather_9b.mjs <base-url> <screenshot-dir>

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node shoot_weather_9b.mjs <base-url> <screenshot-dir>");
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

async function shoot(width, height, file) {
  const context = await browser.newContext({ viewport: { width, height } });
  const page = await context.newPage();
  await page.goto(BASE + "/weather", { waitUntil: "networkidle", timeout: 30000 });
  // Open the alert details and the 48h toggle (if present) so the
  // screenshot shows the expanded state, not just the collapsed default.
  await page.evaluate(() => {
    document.querySelectorAll(".nws-alert").forEach((d) => (d.open = true));
    const toggle = document.querySelector(".wx-hours-toggle");
    if (toggle) toggle.open = true;
  });
  await page.waitForTimeout(150);
  await page.screenshot({ path: `${OUTDIR}/${file}`, fullPage: true });
  await context.close();
}

await shoot(1280, 900, "after_weather_desktop.png");
await shoot(375, 900, "after_weather_phone.png");

await browser.close();
console.log("done");
