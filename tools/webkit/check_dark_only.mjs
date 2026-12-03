// Real-WebKit check that the dark-only theme actually stays dark.
//
// Why this exists: Life Dash has exactly one palette, but two independent
// things once told a light-preference browser it could ignore that --
// <meta name="color-scheme" content="dark light"> in base.html, and a
// leftover @media (prefers-color-scheme: light) block in app.css that really
// did redefine every color token. Together they turned the whole app light
// in Edge on a light-mode Windows box, with no error and no layout break --
// just every --bg/--text token swapping to its light value. A desktop
// Chromium dev session with an OS set to dark would never see it, which is
// how it shipped. This script launches two WebKit contexts -- colorScheme
// 'light' and 'dark' -- against a running dev instance and diffs the
// computed backgrounds, the same way an Edge user's OS preference would.
//
// It only REPORTS: one JSON object on stdout. The pytest wrapper owns the
// assertions.
//
// Exit codes: 0 report produced; 2 environment missing (pytest skips);
// anything else is a real failure.
//
// Setup (dev Mac only; the Docker suite skips):
//   cd tools/webkit && npm install && npx playwright install webkit

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_dark_only.mjs <base-url>");
  process.exit(1);
}

let webkit;
try {
  ({ webkit } = await import("playwright"));
} catch {
  console.error("playwright not installed (cd tools/webkit && npm install)");
  process.exit(2);
}

async function computedTheme(colorScheme) {
  let browser;
  try {
    browser = await webkit.launch();
  } catch (err) {
    console.error("webkit not installed (npx playwright install webkit): " + err.message);
    process.exit(2);
  }
  try {
    const context = await browser.newContext({ colorScheme });
    const page = await context.newPage();
    await page.goto(BASE + "/", { waitUntil: "networkidle" });
    return await page.evaluate(() => {
      const bg = (sel) => {
        const el = document.querySelector(sel);
        return el ? getComputedStyle(el).backgroundColor : null;
      };
      return {
        htmlColorScheme: getComputedStyle(document.documentElement).colorScheme,
        htmlBg: bg("html"),
        bodyBg: bg("body"),
        sidebarBg: bg(".sidebar"),
      };
    });
  } finally {
    await browser.close();
  }
}

const light = await computedTheme("light");
const dark = await computedTheme("dark");
console.log(JSON.stringify({ light, dark }));
