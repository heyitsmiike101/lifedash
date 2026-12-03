// Slice 9H (BRIEF_9H_phone_headers.md): every page header has to read as ONE
// row on a phone -- the title on the left, the "?" help button and at most
// one primary action on the right, with any search/filter box forced onto
// its own full-width line below rather than left to flex-wrap's own
// judgement. Before this slice /files' own "?" wrapped onto a THIRD row
// (title, then the filter box, then "?" alone) and the Projects board had no
// "?" at all -- plus its own header ran wide enough to grow the page a
// horizontal scrollbar reaching "+ Add".
//
// Only a real, laid-out browser can see any of that: bounding boxes and
// scrollWidth are meaningless on a TestClient. This checks seven pages at
// 375px (the width every other WebKit check in this repo uses) for the two
// things the brief calls out -- "?" on the title's own row, and no page-wide
// horizontal overflow -- plus the board's own "first card near the top"
// target, and saves the screenshots the brief asks for along the way.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Usage: node check_phone_headers.mjs <base-url> <screenshot-dir>
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_phone_headers.mjs <base-url> <screenshot-dir>");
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

const report = { pages: {} };
const ts = Date.now();

// ------------------------------------------------------------- setup: board
// A project with one item, so the board's own "first card within 260px of
// the top" leg has an actual card to measure.

const setupCtx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const setupPage = await setupCtx.newPage();
const api = setupPage.request;

const createResp = await api.post(BASE + "/ui/projects", { form: { name: "Phone headers " + ts } });
const projectId = Number(new URL(createResp.url()).searchParams.get("project"));
await setupPage.goto(BASE + `/projects?project=${projectId}&view=board`);
await setupPage.waitForSelector(".board-col-strip");
const backlogId = await setupPage.evaluate(() => {
  const col = [...document.querySelectorAll(".board-col")]
    .find((c) => c.querySelector(".board-col-name").textContent.trim() === "Backlog");
  return col && col.dataset.bucketId;
});
const startResp = await api.post(BASE + "/ui/notes/start", {
  form: { kind: "item", project_id: String(projectId), bucket_id: String(backlogId) },
});
const noteId = Number(new URL(startResp.url()).searchParams.get("item"));
await api.post(BASE + `/ui/notes/${noteId}/edit`, { form: { title: "First card" } });
await setupCtx.close();

// -------------------------------------------------------------------- pages

const PAGES = {
  board: `/projects?project=${projectId}&view=board`,
  files: "/files",
  posts: "/posts",
  notes: "/notes",
  bookmarks: "/bookmarks",
  settings: "/settings",
  weather: "/weather",
};

const context = await browser.newContext({ viewport: { width: 375, height: 812 }, hasTouch: true });
const page = await context.newPage();

for (const [name, path] of Object.entries(PAGES)) {
  await page.goto(BASE + path);
  await page.waitForSelector(".page-header h1");

  // Settings ships two tabs; the header itself is identical on either, so
  // this just confirms the default (Global) tab renders the same one-row
  // header everything else does.
  const h1Box = await page.locator(".page-header h1").first().boundingBox();
  // The notes page's "?" became a "..." menu in v1.42 (slice 16B) with Help
  // as its last item, so on that page the header control on the h1's row is
  // the menu button; every other page keeps its bare "?". Either is "the
  // one header control" this check is measuring the row of.
  const helpBox = await page.locator(
    ".page-header [data-help-open], .page-header [data-notes-menu-btn]",
  ).first().boundingBox();
  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));

  const entry = {
    h1Box, helpBox,
    // Vertical centers, not tops -- the "?" is a 28px circle and the h1 an
    // ~20-24px line, so comparing tops alone would flag a header that is
    // genuinely one row but simply centers its two different-height
    // children (align-items:center, .page-header's own rule) around a
    // shared middle instead of a shared top edge.
    sameRow: h1Box && helpBox
      ? Math.abs((h1Box.y + h1Box.height / 2) - (helpBox.y + helpBox.height / 2)) < 8
      : false,
    noHorizontalOverflow: overflow.scrollWidth <= overflow.innerWidth,
    overflow,
  };
  report.pages[name] = entry;

  if (name === "board") {
    await page.waitForSelector(".board-col-strip");
    const cardTop = await page.evaluate(() => {
      const el = document.querySelector(".board-card, .board-col-new");
      return el ? el.getBoundingClientRect().top : null;
    });
    entry.firstCardTop = cardTop;
    const shot = `${OUTDIR}/after_phone_headers_board_375.png`;
    await page.screenshot({ path: shot, fullPage: true });
    report.boardScreenshot375 = shot;
  }

  if (name === "files") {
    const shot = `${OUTDIR}/after_phone_headers_files_375.png`;
    await page.screenshot({ path: shot, fullPage: true });
    report.filesScreenshot375 = shot;
  }

  if (name === "settings") {
    await page.locator('[data-tab-btn="device"]').click();
    await page.waitForSelector("#settings-tab-device:not([hidden])");
    const shot = `${OUTDIR}/after_phone_headers_settings_device_375.png`;
    await page.screenshot({ path: shot, fullPage: true });
    report.settingsDeviceScreenshot375 = shot;
  }
}

// -------------------------------------------------------------- 1280 board

const desktopCtx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const desktopPage = await desktopCtx.newPage();
await desktopPage.goto(BASE + `/projects?project=${projectId}&view=board`);
await desktopPage.waitForSelector(".board-col-strip");
const desktopShot = `${OUTDIR}/after_phone_headers_board_1280.png`;
await desktopPage.screenshot({ path: desktopShot, fullPage: true });
report.boardScreenshot1280 = desktopShot;

// Item 5: on desktop the ⋮ sits next to the switcher, not orphaned after
// + Add -- checked as DOM/visual order, left to right.
report.desktopMenuNextToSwitcher = await desktopPage.evaluate(() => {
  const head = document.querySelector(".project-head");
  const kids = [...head.children].filter((el) =>
    el.matches(".project-switcher-menu, .project-menu, .quick-add-popover, .project-tabs"));
  const order = kids.map((el) => el.className.split(" ")[0]);
  const switcherAt = order.indexOf("project-switcher-menu");
  const menuAt = order.indexOf("project-menu");
  return switcherAt >= 0 && menuAt === switcherAt + 1;
});

await browser.close();
console.log(JSON.stringify(report, null, 2));
