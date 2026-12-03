// BRIEF_12C: the board fills the page instead of cutting off, and the
// project composer's colour picker is swatch buttons rather than radios.
// server-side/CSS-text assertions cover the markup and the removed
// `calc(100vh - ...)` pin (tests/test_phase150_projects_board_layout.py);
// only a REAL browser can prove the last column's own bottom edge is
// actually inside the viewport once real layout (a wrapped header, an open
// filter panel, active-filter chips, an item editor overlay) has run, and
// that clicking a colour swatch really selects it.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Usage: node check_board_layout.mjs <base-url> <screenshot-dir>
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_board_layout.mjs <base-url> <screenshot-dir>");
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

async function createProject(api, name) {
  const resp = await api.post(BASE + "/ui/projects", { form: { name } });
  return Number(new URL(resp.url()).searchParams.get("project"));
}

async function startItem(api, projectId, bucketId, title) {
  const resp = await api.post(BASE + "/ui/notes/start", {
    form: { kind: "item", project_id: String(projectId), bucket_id: String(bucketId) },
  });
  const noteId = Number(new URL(resp.url()).searchParams.get("item"));
  await api.post(BASE + `/ui/notes/${noteId}/edit`, { form: { title } });
  return noteId;
}

async function bucketMap(page) {
  return page.evaluate(() => Object.fromEntries(
    [...document.querySelectorAll(".board-col")].map((c) =>
      [c.querySelector(".board-col-name").textContent.trim(), c.dataset.bucketId]),
  ));
}

// The check this whole slice exists for: does the LAST column's own bottom
// edge sit inside the viewport, and does its own card list scroll rather
// than the page growing a second scrollbar underneath it.
async function lastColumnFits(page) {
  return page.evaluate(() => {
    const strips = [...document.querySelectorAll(".board-col-strip")];
    const strip = strips[strips.length - 1];
    if (!strip) return { found: false };
    const cols = [...strip.querySelectorAll(":scope > .board-col")];
    const col = cols[cols.length - 1];
    if (!col) return { found: false };
    const rect = col.getBoundingClientRect();
    // Any column's card list, not just the last one -- the overloaded
    // column (25 cards, see below) proves the internal-scroll mechanism
    // actually works, regardless of which bucket happens to sit last.
    const anyScrollable = [...document.querySelectorAll(".board-list")]
      .some((list) => list.scrollHeight > list.clientHeight + 1);
    return {
      found: true,
      bottomWithinViewport: rect.bottom <= window.innerHeight + 1, // +1: sub-pixel rounding
      anyListScrollable: anyScrollable,
      pageHasNoSecondScrollbar: document.documentElement.scrollHeight <= window.innerHeight + 1,
    };
  });
}

const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const page = await ctx.newPage();
const api = page.request;

const projectId = await createProject(api, "Board layout " + ts);
await page.goto(BASE + `/projects?project=${projectId}&view=board`);
await page.waitForSelector(".board-col-strip");
const buckets = await bucketMap(page);

// Overload one column so it would clip under the old `calc(100vh - 260px)`
// pin if that guess were still wrong for this header.
for (let i = 0; i < 25; i++) {
  await startItem(api, projectId, buckets.Backlog, `Card ${i} ${ts}`);
}

// -------------------------------------------------------- 1. plain board
await page.goto(BASE + `/projects?project=${projectId}&view=board`);
await page.waitForSelector(".board-col-strip");
report.plain = await lastColumnFits(page);
await page.screenshot({ path: `${OUTDIR}/after_12c_board_1280.png`, fullPage: false });

// ------------------------------------------------------ 2. filters open
await page.locator(".board-filter-btn").first().click();
await page.waitForSelector(".board-filter-panel");
report.filtersOpen = await lastColumnFits(page);

// ------------------------------------------------ 3. active-filter chips
await page.goto(BASE + `/projects?project=${projectId}&view=board&priority=urgent`);
await page.waitForSelector(".board-col-strip");
report.activeChips = {
  ...(await lastColumnFits(page)),
  chipPresent: await page.locator(".board-filter-active").count() > 0,
};
await page.screenshot({ path: `${OUTDIR}/after_12c_board_1280_filters_open.png`, fullPage: false });
// Clear the remembered filter (device cookie) before the swimlanes leg below.
await page.goto(
  BASE + `/projects?project=${projectId}&view=board&assignee=&priority=&tag=&due_status=&q=`,
);

// -------------------------------------------------------- 4. swimlanes on
await page.goto(BASE + `/projects?project=${projectId}&view=board&group=priority`);
await page.waitForSelector(".board-lane");
report.swimlanes = await lastColumnFits(page);
await page.goto(
  BASE + `/projects?project=${projectId}&view=board&group=none`,
);

// -------------------------------------------------- 5. item editor open
// `?item=` on /projects is the underlying NOTE's id, not ProjectItem.id --
// ui.py::_projects_context does session.get(Note, item_id), the same
// note<->item distinction links_svc.normalise() draws. This used to read
// data-item-id, which only matched while both tables happened to share ids
// on a fresh database; on any DB where they had drifted the deep link found
// no note, no modal opened, and this leg timed out for a release.
const cards = await page.evaluate(() =>
  [...document.querySelectorAll(".board-card")].map((c) => c.dataset.noteId));
const itemId = cards[0];
await page.goto(BASE + `/projects?project=${projectId}&view=board&item=${itemId}`);
await page.waitForSelector(".note-modal-panel");
report.itemEditorOpen = await lastColumnFits(page);
await page.screenshot({ path: `${OUTDIR}/after_12c_board_1280_item_open.png`, fullPage: false });

// ---------------------------------------------------------- 6. 1024 width
await ctx.close();
const ctx1024 = await browser.newContext({ viewport: { width: 1024, height: 800 } });
const page1024 = await ctx1024.newPage();
await page1024.goto(BASE + `/projects?project=${projectId}&view=board`);
await page1024.waitForSelector(".board-col-strip");
report.width1024 = await lastColumnFits(page1024);
await ctx1024.close();

// -------------------------------------------------- 7. colour swatches
const ctx2 = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const page2 = await ctx2.newPage();
await page2.goto(BASE + "/projects");
await page2.waitForSelector("[data-project-color-pick]");

const redSwatch = page2.locator('[data-project-color="red"]');
await redSwatch.click();
report.colorSwatch = await page2.evaluate(() => {
  const pick = document.querySelector("[data-project-color-pick]");
  const input = document.querySelector("[data-project-color-input]");
  const red = pick.querySelector('[data-project-color="red"]');
  const none = pick.querySelector('[data-project-color=""]');
  return {
    inputValue: input.value,
    redIsOn: red.classList.contains("is-on"),
    redPressed: red.getAttribute("aria-pressed"),
    noneIsOn: none.classList.contains("is-on"),
    nonePressed: none.getAttribute("aria-pressed"),
  };
});
await page2.screenshot({ path: `${OUTDIR}/after_12c_project_form_swatches.png`, fullPage: false });
await ctx2.close();

await browser.close();
console.log(JSON.stringify(report, null, 2));
