// Calendar drag-to-reschedule -- the piece slice 3C left undone. Each day
// cell's chips (partials/projects_calendar.html) are their own SortableJS
// list, `group: "calendar"` (projects.js), so a chip can be dragged from
// one day into another's; the drop posts due_date = the day it landed on
// plus keep_duration=1, and the matching start_date shift is computed
// SERVER-side in ui_set_item_dates (app/routers/ui.py) off the item's own
// prior start/due, not client-side -- see that route's own comment on why.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_calendar_drag.mjs <base-url>");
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

const report = {};
const ts = Date.now();

const ctx = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
const page = await ctx.newPage();
const api = page.request;

async function createProject(name) {
  const resp = await api.post(BASE + "/ui/projects", { form: { name } });
  return Number(new URL(resp.url()).searchParams.get("project"));
}

async function mintProjectsKey() {
  const resp = await api.post(BASE + "/ui/settings/api-keys", {
    form: {
      name: "webkit-calendar-check-" + ts,
      actor_handle: "webkitcalendarcheck",
      actor_display_name: "WebKit Calendar Check",
      projects_r: "1", projects_w: "1",
    },
  });
  const html = await resp.text();
  return html.match(/id="api-key-plaintext" value="([^"]+)"/)[1];
}

function isoPlusDays(iso, days) {
  const d = new Date(iso + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

// A due date solidly mid-month and mid-week, with two clear days of room on
// either side within the SAME visible month grid -- picking "today" would
// risk landing the chip's start date in a different, not-yet-open month
// when the drop shifts it back, and this file only ever opens the current
// month's own calendar view.
const now = new Date();
const monthIso = `${now.getUTCFullYear()}-${String(now.getUTCMonth() + 1).padStart(2, "0")}`;
const dueDay = 15;
const dueIso = `${monthIso}-${String(dueDay).padStart(2, "0")}`;
const startIso = isoPlusDays(dueIso, -3);
const targetIso = isoPlusDays(dueIso, 2);   // drop two days later

const projectId = await createProject("Calendar drag check " + ts);
const key = await mintProjectsKey();

const itemResp = await api.post(BASE + `/api/v1/projects/${projectId}/items`, {
  headers: { Authorization: `Bearer ${key}` },
  data: { title: "Calendar item " + ts, start_date: startIso, due_date: dueIso },
});
const item = await itemResp.json();

async function itemDates() {
  const r = await api.get(BASE + `/api/v1/items/${item.id}`, {
    headers: { Authorization: `Bearer ${key}` },
  });
  return r.json();
}

await page.goto(BASE + `/projects?project=${projectId}&view=calendar`);
await page.waitForSelector(".calendar-grid");

function cellList(iso) {
  return page.locator(`.calendar-chip-list[data-date="${iso}"]`);
}
function chip(iso, title) {
  return cellList(iso).locator(".calendar-chip", { hasText: title }).first();
}

const title = "Calendar item " + ts;
await page.waitForSelector(`.calendar-chip[data-item-id="${item.id}"]`);

const src = await chip(dueIso, title).boundingBox();
const dest = await cellList(targetIso).boundingBox();
report.foundOnSourceDay = !!src;
report.foundTargetCell = !!dest;

const postRequest = page.waitForRequest((req) =>
  req.url().includes(`/ui/projects/items/${item.id}/dates`) && req.method() === "POST");

await page.mouse.move(src.x + src.width / 2, src.y + src.height / 2);
await page.mouse.down();
await page.mouse.move(src.x + src.width / 2 + 8, src.y + src.height / 2 + 8, { steps: 5 });
await page.mouse.move(dest.x + dest.width / 2, dest.y + Math.min(dest.height / 2, 10), { steps: 10 });
await page.mouse.move(dest.x + dest.width / 2, dest.y + Math.min(dest.height / 2, 10), { steps: 3 });
await page.mouse.up();

const req = await postRequest;
report.dragPostBody = req.postData();

await page.waitForTimeout(400);
const after = await itemDates();
report.afterDrag = { start_date: after.start_date, due_date: after.due_date };
report.dueMovedToTarget = after.due_date === targetIso;
report.startShiftedByTwoDays = after.start_date === isoPlusDays(startIso, 2);
report.durationPreserved = (() => {
  const s = new Date(after.start_date + "T00:00:00Z");
  const d = new Date(after.due_date + "T00:00:00Z");
  return Math.round((d - s) / 86400000) === 3;
})();

// The chip actually landed in its new day's own DOM list, not just moved
// server-side -- server state can drift from what's on screen if the
// re-rendered board fragment landed in the wrong cell after the swap.
report.domChipNowOnTargetDay = await page.evaluate(({ iso, id }) => {
  const list = document.querySelector(`.calendar-chip-list[data-date="${iso}"]`);
  return !!(list && list.querySelector(`.calendar-chip[data-item-id="${id}"]`));
}, { iso: targetIso, id: item.id });
report.domChipGoneFromSourceDay = await page.evaluate(({ iso, id }) => {
  const list = document.querySelector(`.calendar-chip-list[data-date="${iso}"]`);
  return !(list && list.querySelector(`.calendar-chip[data-item-id="${id}"]`));
}, { iso: dueIso, id: item.id });

await browser.close();
console.log(JSON.stringify(report));
