// Slice 12D (BRIEF_12D_projects_mobile.md): Projects redesigned for a phone.
// Everything this checks is a LAID-OUT fact -- does the view switcher fit
// without scrolling, is a control 44px, does the seven-column calendar
// actually fit seven columns, does the day sheet open with the day's items
// in it -- and a TestClient can answer none of them: it has no layout engine
// at all. Same shape as every other check in this directory: drive the real
// app in real WebKit at 375x812, print ONE JSON report on stdout, and let
// tests/test_phase153_projects_mobile.py own the assertions.
//
// Usage: node check_projects_mobile.mjs <base-url> [screenshot-dir]
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || "";
if (!BASE) {
  console.error("usage: node check_projects_mobile.mjs <base-url> [screenshot-dir]");
  process.exit(1);
}
if (OUTDIR) mkdirSync(OUTDIR, { recursive: true });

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

const report = { views: {} };
const ts = Date.now();

// --------------------------------------------------------------- setup
// One project with cards in two of its three buckets, one of them dated,
// one of them tagged -- enough for the board's own strip, the list's meta
// line, the Gantt's scheduled list and a calendar cell with a dot in it.

const setupCtx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const setupPage = await setupCtx.newPage();
const api = setupPage.request;

const createResp = await api.post(BASE + "/ui/projects", { form: { name: "Phone projects " + ts } });
const projectId = Number(new URL(createResp.url()).searchParams.get("project"));
await setupPage.goto(BASE + `/projects?project=${projectId}&view=board`);
await setupPage.waitForSelector(".board-col-strip");
const bucketIds = await setupPage.evaluate(() =>
  [...document.querySelectorAll(".board-col")].map((c) => c.dataset.bucketId));

const today = new Date();
const iso = (offsetDays) => {
  const d = new Date(today.getTime() + offsetDays * 86400000);
  return d.toISOString().slice(0, 10);
};

async function addCard(bucketId, title, due) {
  const started = await api.post(BASE + "/ui/notes/start", {
    form: { kind: "item", project_id: String(projectId), bucket_id: String(bucketId) },
  });
  const noteId = Number(new URL(started.url()).searchParams.get("item"));
  await api.post(BASE + `/ui/notes/${noteId}/edit`, { form: { title, tags: "phone" } });
  if (due) {
    // The board card's own item id, which the dates route wants (the note
    // id and the item id are different rows -- see services/projects.py).
    await setupPage.goto(BASE + `/projects?project=${projectId}&view=board`);
    const itemId = await setupPage.evaluate(
      (n) => document.querySelector(`.board-card[data-note-id="${n}"]`)?.dataset.itemId, noteId);
    if (itemId) {
      await api.post(BASE + `/ui/projects/items/${itemId}/dates`, {
        form: { start_date: due, due_date: due, project: String(projectId), view: "board" },
      });
    }
  }
  return noteId;
}

await addCard(bucketIds[0], "A card with a long enough title to wrap on a phone", iso(2));
await addCard(bucketIds[0], "Second backlog card", null);
await addCard(bucketIds[1], "One in Doing", iso(0));
await setupCtx.close();

// --------------------------------------------------------------- phone

const ctx = await browser.newContext({
  viewport: { width: 375, height: 812 }, hasTouch: true, isMobile: true,
});
const page = await ctx.newPage();

// Every control the brief names as primary on this page. Measured as a real
// bounding box, because a CSS `min-height` says nothing about what a flex
// parent actually gave the element.
const TARGETS = [
  ".project-tab", ".project-back-link", ".project-menu > summary",
  ".project-head .help-btn", ".quick-add-popover > summary",
  ".board-col-indicator-pill", ".view-options-btn", ".board-card",
  ".board-col-add-btn", ".projects-table-title", ".calendar-day-open",
  ".calendar-nav-btn", ".gantt-phone-row",
];

function measure(page, targets) {
  return page.evaluate((sels) => {
    const de = document.documentElement;
    const small = [];
    sels.forEach((sel) => {
      document.querySelectorAll(sel).forEach((el) => {
        const r = el.getBoundingClientRect();
        if (!r.width && !r.height) return;      // not rendered in this view
        if (r.height < 44 || r.width < 44) {
          small.push({ sel, w: Math.round(r.width), h: Math.round(r.height) });
        }
      });
    });
    const strip = document.querySelector(".project-tabs");
    return {
      scrollWidth: de.scrollWidth,
      innerWidth: window.innerWidth,
      // A segmented control that fits is one whose track has nothing
      // scrolled out of it -- the old strip hid its own scrollbar, so
      // "looks fine" and "Calendar is off the edge" were the same picture.
      tabsOverflow: strip ? strip.scrollWidth - strip.clientWidth : null,
      tabs: [...document.querySelectorAll(".project-tab")].map((t) => ({
        label: t.textContent.trim(),
        selected: t.getAttribute("aria-selected"),
        role: t.getAttribute("role"),
      })),
      tablist: !!document.querySelector('.project-tabs[role="tablist"][aria-label]'),
      smallTargets: small,
    };
  }, targets);
}

for (const view of ["board", "list", "gantt", "calendar"]) {
  await page.goto(BASE + `/projects?project=${projectId}&view=${view}`, { waitUntil: "load" });
  await page.waitForTimeout(700);
  report.views[view] = await measure(page, TARGETS);
  if (OUTDIR) await page.screenshot({ path: `${OUTDIR}/after_12d_${view}.png` });
}

// ------------------------------------------------------------- the board
// 10H's contract, unchanged by this slice and re-checked here because this
// slice rewrote the block those rules live beside: the strip snaps one
// column at a time, and the class that suspends snapping for the span of a
// card drag (without which SortableJS's autoscroll is dead in WebKit) is
// still what the stylesheet keys that off.

await page.goto(BASE + `/projects?project=${projectId}&view=board`, { waitUntil: "load" });
await page.waitForSelector(".board-col-strip");
await page.waitForTimeout(500);
report.board = await page.evaluate(() => {
  const strip = document.querySelector(".board-col-strip");
  const cs = getComputedStyle(strip);
  const before = cs.scrollSnapType;
  strip.classList.add("is-dragging-card");
  const during = getComputedStyle(strip).scrollSnapType;
  strip.classList.remove("is-dragging-card");
  const col = strip.querySelector(".board-col");
  const card = document.querySelector(".board-card");
  const main = document.querySelector(".main");
  return {
    snapType: before,
    snapDuringDrag: during,
    colWidth: Math.round(col.getBoundingClientRect().width),
    // A peek of the next column: the strip is wider than one column, and
    // one column is narrower than the viewport, which together are what
    // says "there are more of these" without a second row of chrome.
    peek: Math.round(window.innerWidth - col.getBoundingClientRect().width),
    firstCardTop: card ? Math.round(card.getBoundingClientRect().top) : null,
    indicatorPills: document.querySelectorAll(".board-col-indicator-pill").length,
    // The board owns the viewport now instead of running under the fixed
    // tab bar: .main is capped and the CARD LIST is the scroller.
    mainHeight: main ? Math.round(main.getBoundingClientRect().height) : null,
    listScrolls: (() => {
      const list = document.querySelector(".board-list");
      return list ? list.scrollHeight > list.clientHeight + 1 : false;
    })(),
    bodyScrolls: document.documentElement.scrollHeight > window.innerHeight + 1,
  };
});

// ----------------------------------------------------------- view options
// The sheet covers the summary that opened it, so it has to close from
// inside itself.
await page.click(".view-options-btn");
await page.waitForTimeout(300);
report.viewOptionsSheet = await page.evaluate(() => {
  const details = document.querySelector(".view-options-sheet");
  const scrim = details.querySelector(".sheet-scrim");
  return {
    open: details.open,
    scrimVisible: scrim ? scrim.getClientRects().length > 0 : false,
    hasDone: !!details.querySelector("[data-sheet-close].sheet-done"),
  };
});
await page.click(".view-options-panel [data-sheet-close]");
await page.waitForTimeout(200);
report.viewOptionsSheet.closedByDone =
  !(await page.evaluate(() => document.querySelector(".view-options-sheet").open));
if (OUTDIR) {
  await page.click(".view-options-btn");
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUTDIR}/after_12d_viewoptions.png` });
  await page.click(".view-options-panel [data-sheet-close]");
}

// ------------------------------------------------------------- the editor
await page.goto(BASE + `/projects?project=${projectId}&view=board`, { waitUntil: "load" });
await page.waitForSelector(".board-card");
await page.click(".board-card");
await page.waitForSelector(".item-strip", { timeout: 10000 });
await page.waitForTimeout(800);
report.editor = await page.evaluate(() => {
  const de = document.documentElement;
  const panel = document.querySelector(".note-modal-panel");
  const strip = document.querySelector(".item-strip");
  const body = document.querySelector(".note-modal-body");
  const small = [];
  document.querySelectorAll(".item-strip select, .item-strip input[type='date'], .item-strip input[type='number']")
    .forEach((el) => {
      const r = el.getBoundingClientRect();
      if (r.height && r.height < 44) small.push({ tag: el.tagName, h: Math.round(r.height) });
      if (r.right > window.innerWidth + 1) small.push({ tag: el.tagName, overflows: true });
    });
  return {
    scrollWidth: de.scrollWidth,
    innerWidth: window.innerWidth,
    panelOverflow: panel ? panel.scrollWidth - panel.clientWidth : null,
    // The strip is what you opened a card for; it used to sit under a body
    // that is empty on most cards.
    stripAboveBody: strip && body
      ? strip.getBoundingClientRect().top < body.getBoundingClientRect().top
      : null,
    stripSmallControls: small,
  };
});
if (OUTDIR) await page.screenshot({ path: `${OUTDIR}/after_12d_editor.png` });

// -------------------------------------------------------------- calendar
await page.goto(BASE + `/projects?project=${projectId}&view=calendar`, { waitUntil: "load" });
await page.waitForSelector(".calendar-grid");
await page.waitForTimeout(500);
report.calendar = await page.evaluate(() => {
  const grid = document.querySelector(".calendar-grid");
  const cells = [...document.querySelectorAll(".calendar-weekday")];
  return {
    gridOverflow: grid.scrollWidth - grid.clientWidth,
    // Seven weekday headers, and the last of them ends inside the viewport
    // rather than off the right of a grid sized by its longest chip title.
    weekdayCount: cells.length,
    lastWeekdayRight: cells.length
      ? Math.round(cells[cells.length - 1].getBoundingClientRect().right) : null,
    innerWidth: window.innerWidth,
    dayOpeners: document.querySelectorAll(".calendar-day-open").length,
    chipTitlesVisible: [...document.querySelectorAll(".calendar-grid .calendar-chip-title")]
      .filter((t) => t.getClientRects().length > 0).length,
  };
});

// The day sheet: tap a cell that has something in it, and the items land in
// the sheet as the SAME hx-posting buttons the cell holds.
const dayOpened = await page.evaluate(() => {
  const cell = [...document.querySelectorAll(".calendar-cell")]
    .find((c) => c.querySelector(".calendar-chip"));
  if (!cell) return false;
  cell.querySelector(".calendar-day-open").click();
  return true;
});
await page.waitForTimeout(400);
report.daySheet = await page.evaluate((opened) => {
  const sheet = document.querySelector("[data-day-sheet]");
  const rows = sheet ? sheet.querySelectorAll(".calendar-day-list .calendar-chip") : [];
  return {
    opened,
    visible: sheet ? !sheet.hidden : false,
    rows: rows.length,
    rowsCarryHx: [...rows].every((r) => !!r.getAttribute("hx-post")),
    titleText: sheet ? sheet.querySelector("[data-day-sheet-title]").textContent.trim() : "",
    tallEnough: rows.length
      ? Math.min(...[...rows].map((r) => r.getBoundingClientRect().height)) >= 44 : null,
  };
}, dayOpened);
if (OUTDIR) await page.screenshot({ path: `${OUTDIR}/after_12d_calendar_day.png` });
await page.keyboard.press("Escape");
await page.waitForTimeout(200);
report.daySheet.closedByEscape =
  await page.evaluate(() => document.querySelector("[data-day-sheet]").hidden);

// ----------------------------------------------------------------- gantt
await page.goto(BASE + `/projects?project=${projectId}&view=gantt`, { waitUntil: "load" });
await page.waitForTimeout(900);
report.gantt = await page.evaluate(() => {
  const chart = document.querySelector(".gantt-chart");
  const toolbar = document.querySelector(".gantt-toolbar");
  const phone = document.querySelector(".gantt-phone");
  return {
    chartVisible: chart ? chart.getClientRects().length > 0 : false,
    toolbarVisible: toolbar ? toolbar.getClientRects().length > 0 : false,
    phoneVisible: phone ? phone.getClientRects().length > 0 : false,
    phoneRows: document.querySelectorAll(".gantt-phone-row").length,
    // The read-only state points somewhere rather than apologising.
    noteLinks: [...document.querySelectorAll(".gantt-phone-note a")]
      .map((a) => a.getAttribute("href")),
    unscheduledStillThere: !!document.querySelector(".gantt-unscheduled"),
  };
});
if (OUTDIR) await page.screenshot({ path: `${OUTDIR}/after_12d_gantt.png` });

await browser.close();
console.log(JSON.stringify(report, null, 2));
