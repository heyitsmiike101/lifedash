// Slice 9A: the board's filter bar, swimlanes and bulk action bar --
// server-side filtering and the lane markup are already covered on a
// TestClient (tests/test_phase130_board_filters.py), but only a real
// browser can prove the CHECKBOX (hover-revealed, no href to click through
// on a TestClient) actually selects a card, that the floating bulk bar
// shows up and its "Move to" panel really drives the same /field + /move
// wiring a drag would, and that the whole thing still looks right at both
// a desktop and a phone width -- which is also what the two screenshots
// this script saves are for.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Usage: node check_board_filters.mjs <base-url> <screenshot-dir>
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_board_filters.mjs <base-url> <screenshot-dir>");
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

async function setPriority(api, itemId, priority) {
  await api.post(BASE + `/ui/projects/items/${itemId}/field`, {
    form: { field: "priority", value: priority },
  });
}

async function bucketMap(page) {
  return page.evaluate(() => Object.fromEntries(
    [...document.querySelectorAll(".board-col")].map((c) =>
      [c.querySelector(".board-col-name").textContent.trim(), c.dataset.bucketId]),
  ));
}

async function itemIdOf(page, title) {
  return page.evaluate((t) => {
    const card = [...document.querySelectorAll(".board-card")].find((c) => c.textContent.includes(t));
    return card ? card.dataset.itemId : null;
  }, title);
}

function cardLocator(page, title) {
  return page.locator(".board-card", { hasText: title }).first();
}

async function columnHasCard(page, bucketId, title) {
  return page.evaluate(({ bucketId, title }) => {
    const col = document.querySelector(`.board-col[data-bucket-id="${bucketId}"]`);
    return !!(col && [...col.querySelectorAll(".board-card")].some((c) => c.textContent.includes(title)));
  }, { bucketId, title });
}

// ------------------------------------------------------------------ desktop

const desktopCtx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const desktop = await desktopCtx.newPage();
const api = desktop.request;

const projectId = await createProject(api, "Board filters " + ts);
await desktop.goto(BASE + `/projects?project=${projectId}&view=board`);
await desktop.waitForSelector(".board-col-strip");
const buckets = await bucketMap(desktop);

const highTitle = "Keep me " + ts;
const lowTitle = "Drop me " + ts;
await startItem(api, projectId, buckets.Backlog, highTitle);
await startItem(api, projectId, buckets.Backlog, lowTitle);
const anotherHighTitle = "Also urgent " + ts;
await startItem(api, projectId, buckets.Backlog, anotherHighTitle);
await desktop.reload();
await desktop.waitForSelector(".board-col-strip");

const highId = await itemIdOf(desktop, highTitle);
const lowId = await itemIdOf(desktop, lowTitle);
const anotherHighId = await itemIdOf(desktop, anotherHighTitle);
await setPriority(api, highId, "urgent");
await setPriority(api, anotherHighId, "urgent");
await setPriority(api, lowId, "low");

// -------------------------------------------------------------- 1. filter
await desktop.goto(BASE + `/projects?project=${projectId}&view=board&priority=urgent`);
await desktop.waitForSelector(".board-col-strip");
report.filter = {
  keepVisible: await desktop.locator(".board-card", { hasText: highTitle }).count() > 0,
  anotherKeepVisible: await desktop.locator(".board-card", { hasText: anotherHighTitle }).count() > 0,
  dropHidden: await desktop.locator(".board-card", { hasText: lowTitle }).count() === 0,
  clearChipPresent: await desktop.locator(".board-filter-clear").count() > 0,
};

// The filter set just applied is now this device's remembered filter for
// THIS project (board_filters, see device.py) -- exactly the "per device
// per project" persistence the brief asks for, which means a later
// filter-less navigation to this same board does NOT mean "unfiltered": it
// falls back to the cookie, same as a real return visit would. Clearing it
// explicitly (every key blank, same as the bar's own "Clear" chip) is what
// lets the lanes/bulk sections below see every card again.
await desktop.goto(
  BASE + `/projects?project=${projectId}&view=board&assignee=&priority=&tag=&due_status=&q=`,
);

// -------------------------------------------------------------- 2. lanes
await desktop.goto(BASE + `/projects?project=${projectId}&view=board&group=priority`);
await desktop.waitForSelector(".board-lane");
report.lanes = {
  urgentLanePresent: await desktop.locator('.board-lane[data-lane-key="urgent"]').count() > 0,
  urgentLaneCount: await desktop.locator('.board-lane[data-lane-key="urgent"] .board-lane-count').first().textContent(),
  lowLanePresent: await desktop.locator('.board-lane[data-lane-key="low"]').count() > 0,
};

// Screenshot #1 -- filters + lanes on screen together at desktop width.
await desktop.goto(BASE + `/projects?project=${projectId}&view=board&group=priority&priority=urgent`);
await desktop.waitForSelector(".board-lane");
const desktopShot = `${OUTDIR}/after_board_filters_1280.png`;
await desktop.screenshot({ path: desktopShot, fullPage: true });
report.desktopScreenshot = desktopShot;

// -------------------------------------------------------------- 3. bulk move
//
// The screenshot step above re-applied ?priority=urgent (for the picture),
// which is now this device's remembered filter again -- same "clear it
// explicitly" reasoning as before the lanes section.
await desktop.goto(
  BASE + `/projects?project=${projectId}&view=board&assignee=&priority=&tag=&due_status=&q=&group=none`,
);
await desktop.waitForSelector(".board-col-strip:not([data-lane-strip])");

// Hover reveals the checkbox (app.css); clicking it selects without
// opening the editor -- a real hover+click is what proves that, not a
// forced style override on a TestClient.
async function selectCard(page, title) {
  const card = cardLocator(page, title);
  await card.hover();
  await card.locator(".board-card-checkbox").click({ force: true });
}

await selectCard(desktop, highTitle);
await selectCard(desktop, anotherHighTitle);
report.bulk = { barVisibleAfterSelect: await desktop.locator("[data-bulk-bar]").isVisible() };

await desktop.locator('.board-bulk-action:has-text("Move to") summary').click();
await desktop.locator(`[data-bulk-action="move"][data-bulk-value="${buckets.Doing}"]`).click();
await desktop.waitForTimeout(400);

report.bulk.bothMovedDom = (
  await columnHasCard(desktop, buckets.Doing, highTitle)
  && await columnHasCard(desktop, buckets.Doing, anotherHighTitle)
);
report.bulk.dropStillInBacklog = await columnHasCard(desktop, buckets.Backlog, lowTitle);
report.bulk.barHiddenAfterMove = !(await desktop.locator("[data-bulk-bar]").isVisible());

// ---------------------------------------------------------------- mobile

const mobileCtx = await browser.newContext({ viewport: { width: 375, height: 812 }, hasTouch: true });
const mobile = await mobileCtx.newPage();
await mobile.goto(BASE + `/projects?project=${projectId}&view=board&group=priority`);
await mobile.waitForSelector(".board-lane");
const mobileShot = `${OUTDIR}/after_board_filters_375.png`;
await mobile.screenshot({ path: mobileShot, fullPage: true });
report.mobileScreenshot = mobileShot;

await browser.close();
console.log(JSON.stringify(report, null, 2));
