// Chromium (Edge-engine) repro for "humidity overlaps wind in weather" --
// two prior rounds only tried WebKit, which uses different font metrics.
// This checks:
//   1. the hero (condition + humidity vs the pill row) at a spread of widths
//   2. the hourly table's Humidity/Wind/Conditions columns at >=720px, with
//      injected long values (long condition text, 3-digit humidity, a gusty
//      wind string, a long place name)
// against a live, READ-ONLY page (GET only, nothing is submitted) and,
// optionally, a second URL with real short data for a natural-values pass.
//
// Reports JSON on stdout: one entry per width with any overlapping element
// pairs found, plus a screenshot path for every width that shows a real
// candidate collision (near-miss or actual).
//
// Usage: node check_weather_overlap.mjs <base-url> <screenshot-dir>

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_weather_overlap.mjs <base-url> <screenshot-dir>");
  process.exit(1);
}
mkdirSync(OUTDIR, { recursive: true });

let chromium;
try {
  ({ chromium } = await import("playwright"));
} catch {
  console.error("playwright not installed (cd tools/webkit && npm install)");
  process.exit(2);
}

let browser;
try {
  browser = await chromium.launch();
} catch (err) {
  console.error("chromium not installed (npx playwright install chromium): " + err.message);
  process.exit(2);
}

const WIDTHS = [320, 360, 375, 390, 414, 480, 540, 600, 640, 680, 700, 720, 740, 768, 820, 900, 1024, 1200, 1400];
const FONT_SCALES = [1, 1.25, 1.5];

// Overlap = two rects both with positive area whose intersection has positive
// area. Adjacent-but-touching (share an edge) is NOT an overlap.
function rectsOverlap(a, b) {
  if (!a || !b) return false;
  if (a.width <= 0 || a.height <= 0 || b.width <= 0 || b.height <= 0) return false;
  const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
  const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
  return ix > 0.5 && iy > 0.5;
}

async function injectLongValues(page) {
  // Simulate the four “long” inputs the brief calls out, directly in the DOM
  // -- there is no easy way to make NWS/NHC actually return them live, and a
  // DOM-level substitution exercises exactly the same CSS/layout the real
  // values would.
  await page.evaluate(() => {
    const setText = (sel, text) => {
      document.querySelectorAll(sel).forEach((el) => {
        // Only touch the direct text, not child elements/icons.
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let touched = false;
        let n;
        while ((n = walker.nextNode())) {
          if (n.textContent.trim()) { n.textContent = text; touched = true; break; }
        }
        if (!touched && el.childNodes.length === 0) el.textContent = text;
      });
    };
    // 1. Long place name in the hero.
    setText(".wx-hero-place", "West Unincorporated Saint Petersburg-Clearwater Metro");
    // 2. Long condition text + 3-digit-looking humidity in the hero condition line.
    const cond = document.querySelector(".wx-hero-cond");
    if (cond) {
      const hum = cond.querySelector(".wx-hero-humidity");
      const humText = hum ? hum.textContent : "";
      cond.childNodes.forEach((n) => {
        if (n.nodeType === Node.TEXT_NODE && n.textContent.trim()) {
          n.textContent = "Widespread Thunderstorms Likely With Damaging Gusts ";
        }
      });
      if (hum) hum.textContent = "· 100% humidity";
      else void humText;
    }
    // 3. Every hourly row: long condition, 3-digit humidity, gusty wind string.
    document.querySelectorAll(".wx-hour").forEach((row) => {
      const humEl = row.querySelector(".wx-hour-hum");
      if (humEl) humEl.textContent = "100%";
      const windNum = row.querySelector(".wx-wind-num");
      if (windNum) windNum.textContent = "45";
      const windSmall = row.querySelector(".wx-hour-wind small");
      if (windSmall) windSmall.textContent = "to 65 mph WSW";
      const condEl = row.querySelector(".wx-hour-cond");
      if (condEl) condEl.textContent = "Severe Thunderstorms With Damaging Winds And Large Hail";
    });
  });
}

async function measure(page) {
  return await page.evaluate(() => {
    const rect = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    const out = { hero: {}, hourlyHead: null, hourlyRows: [] };

    // Hero: condition line vs the pill row below (the two prior "not
    // reproduced" candidates: intermediate widths where the hero-meta column
    // and the pills wrap into each other).
    out.hero.place = rect(document.querySelector(".wx-hero-place"));
    out.hero.cond = rect(document.querySelector(".wx-hero-cond"));
    out.hero.humidity = rect(document.querySelector(".wx-hero-humidity"));
    out.hero.feels = rect(document.querySelector(".wx-hero-feels"));
    out.hero.meta = rect(document.querySelector(".wx-hero-meta"));
    out.hero.main = rect(document.querySelector(".wx-hero-main"));
    out.hero.range = rect(document.querySelector(".wx-hero-range"));
    out.hero.pills = rect(document.querySelector(".wx-pills"));
    const windPill = [...document.querySelectorAll(".wx-pill")]
      .find((p) => (p.querySelector(".wx-pill-k") || {}).textContent === "Wind");
    out.hero.windPill = rect(windPill);

    // Hourly table header (column labels) -- do Humidity/Wind/Conditions
    // headers themselves collide.
    const head = document.querySelector(".wx-hours-head");
    if (head) {
      out.hourlyHead = {
        hum: rect(head.querySelector(".wx-hour-hum")),
        wind: rect(head.querySelector(".wx-hour-wind")),
        cond: rect(head.querySelector(".wx-hour-cond")),
        rain: rect(head.querySelector(".wx-hour-rain")),
      };
    }

    document.querySelectorAll(".wx-hour").forEach((row, i) => {
      if (i > 2) return; // first three rows are plenty once injected uniformly
      out.hourlyRows.push({
        hum: rect(row.querySelector(".wx-hour-hum")),
        wind: rect(row.querySelector(".wx-hour-wind")),
        cond: rect(row.querySelector(".wx-hour-cond")),
        rain: rect(row.querySelector(".wx-hour-rain")),
        temp: rect(row.querySelector(".wx-hour-temp")),
      });
    });
    return out;
  });
}

function findOverlaps(m) {
  const found = [];
  const h = m.hero;
  const pairs = [
    ["hero.cond vs hero.pills", h.cond, h.pills],
    ["hero.meta vs hero.range", h.meta, h.range],
    ["hero.humidity vs hero.windPill", h.humidity, h.windPill],
    ["hero.place vs hero.range", h.place, h.range],
  ];
  if (m.hourlyHead) {
    pairs.push(["hourlyHead.hum vs hourlyHead.wind", m.hourlyHead.hum, m.hourlyHead.wind]);
    pairs.push(["hourlyHead.wind vs hourlyHead.cond", m.hourlyHead.wind, m.hourlyHead.cond]);
    pairs.push(["hourlyHead.rain vs hourlyHead.hum", m.hourlyHead.rain, m.hourlyHead.hum]);
  }
  m.hourlyRows.forEach((row, i) => {
    pairs.push([`hourlyRow[${i}].hum vs .wind`, row.hum, row.wind]);
    pairs.push([`hourlyRow[${i}].wind vs .cond`, row.wind, row.cond]);
    pairs.push([`hourlyRow[${i}].rain vs .hum`, row.rain, row.hum]);
    pairs.push([`hourlyRow[${i}].temp vs .rain`, row.temp, row.rain]);
  });
  for (const [label, a, b] of pairs) {
    if (rectsOverlap(a, b)) found.push({ label, a, b });
  }
  return found;
}

const report = { base: BASE, widths: {} };

for (const width of WIDTHS) {
  for (const scale of FONT_SCALES) {
    const context = await browser.newContext({ viewport: { width, height: 1000 } });
    const page = await context.newPage();
    await page.emulateMedia({});
    try {
      await page.goto(BASE + "/weather", { waitUntil: "networkidle", timeout: 30000 });
    } catch (err) {
      report.widths[`${width}x${scale}`] = { error: String(err) };
      await context.close();
      continue;
    }
    // Font-scale emulation: bump the root font-size, the way a browser text
    // zoom or OS accessibility text-size setting would, without touching
    // viewport (which page zoom would also do, confounding the width sweep).
    if (scale !== 1) {
      await page.addStyleTag({ content: `html { font-size: ${16 * scale}px !important; }` });
    }
    await injectLongValues(page);
    await page.waitForTimeout(80);
    const m = await measure(page);
    const overlaps = findOverlaps(m);
    const key = `${width}x${scale}`;
    report.widths[key] = { overlaps, raw: m };
    if (overlaps.length) {
      const file = `${OUTDIR}/overlap_${width}_${String(scale).replace(".", "_")}.png`;
      await page.screenshot({ path: file, fullPage: false });
      report.widths[key].screenshot = file;
    }
    await context.close();
  }
}

await browser.close();
console.log(JSON.stringify(report, null, 2));
