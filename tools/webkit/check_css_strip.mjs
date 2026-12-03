// BRIEF_10I item 3: app.main._VersionedStatic now strips `/* ... */` block
// comments out of app.css at SERVE time (see app/main.py's own comment) to
// bring it under test_phase139's gzip budget without a build step this repo
// isn't allowed to have. Stripping only comments should never change what a
// single rule of CSS actually says -- this is the real-browser proof of
// that, not just a byte-count assertion: it loads the page (which pulls in
// the SERVED, stripped app.css the normal way, via the versioned <link>) and
// counts the CSSOM rules that stylesheet parsed into, then separately hands
// WebKit the RAW, unstripped file text (read straight off disk, same file
// this check compares against) as a second stylesheet and counts ITS rules
// too. Comments contribute zero CSSOM rules, so if stripping only removed
// comments -- and never accidentally ate part of a real rule -- both counts
// come out identical.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { readFileSync } from "node:fs";

const BASE = process.argv[2];
const CSS_PATH = process.argv[3];
if (!BASE || !CSS_PATH) {
  console.error("usage: node check_css_strip.mjs <base-url> <path-to-app.css-on-disk>");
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

const rawCss = readFileSync(CSS_PATH, "utf-8");

const page = await (await browser.newContext()).newPage();
await page.goto(BASE + "/", { waitUntil: "load", timeout: 20000 });

const servedRuleCount = await page.evaluate(() => {
  for (const sheet of document.styleSheets) {
    if (sheet.href && sheet.href.includes("app.css")) {
      return sheet.cssRules.length;
    }
  }
  return -1;
});

// A handful of computed styles, spot-checked on real elements already on the
// page -- not just a rule count, but that the rules which survived still
// compute to the same thing a person would see.
const servedComputed = await page.evaluate(() => {
  function snap(sel) {
    const el = document.querySelector(sel);
    if (!el) return null;
    const cs = getComputedStyle(el);
    return { color: cs.color, backgroundColor: cs.backgroundColor, fontSize: cs.fontSize, padding: cs.padding };
  }
  return { body: snap("body"), navLink: snap(".nav-link, a"), btn: snap(".btn") };
});

const rawRuleCount = await page.evaluate((css) => {
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);
  const sheet = [...document.styleSheets].find((s) => s.ownerNode === style);
  const count = sheet ? sheet.cssRules.length : -1;
  style.remove();
  return count;
}, rawCss);

await browser.close();

console.log(JSON.stringify({ servedRuleCount, rawRuleCount, servedComputed }));
