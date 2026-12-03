// The Gantt chart's own drag (Frappe Gantt over #gantt-chart -- see
// projects.js's initChart/on_date_change). Frappe redraws its own SVG bar
// client-side the instant a drag ends, independent of the fetch this file
// waits for (see projects.js's own comment on why that write is a plain
// fetch, not an htmx swap) -- so the only trustworthy proof the write
// actually reached the server is the request itself
// (page.waitForRequest), followed by asking the read-only API what the
// item's dates are now, in a SEPARATE browser context carrying its own
// minted key. A synthetic SVG transform or a direct POST to /dates would
// prove the route works but say nothing about whether Frappe's own drag
// handlers, wired up by initChart, are still hooked to it.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_gantt_drag.mjs <base-url>");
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
      name: "webkit-gantt-check-" + ts,
      actor_handle: "webkitganttcheck",
      actor_display_name: "WebKit Gantt Check",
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

const today = new Date().toISOString().slice(0, 10);
const start = today;
const due = isoPlusDays(today, 4);

const projectId = await createProject("Gantt drag check " + ts);
const key = await mintProjectsKey();

// Seeded straight through the API this key was just minted for -- one
// dated item, five days wide, wide enough for a two-day drag or a
// right-edge resize to land cleanly on a different day either way.
const itemResp = await api.post(BASE + `/api/v1/projects/${projectId}/items`, {
  headers: { Authorization: `Bearer ${key}` },
  data: { title: "Gantt item " + ts, start_date: start, due_date: due },
});
const item = await itemResp.json();

async function itemDates() {
  const r = await api.get(BASE + `/api/v1/items/${item.id}`, {
    headers: { Authorization: `Bearer ${key}` },
  });
  const data = await r.json();
  return { start_date: data.start_date, due_date: data.due_date };
}

await page.goto(BASE + `/projects?project=${projectId}&view=gantt`);
await page.waitForSelector("#gantt-chart svg .bar-wrapper");
// Frappe's own initial layout pass (today-marker/scroll-to-today, its
// resize-observer reflow) settles a moment after the SVG first appears --
// grabbing a bounding box mid-reflow is what "element is not stable" /
// "not attached" below is actually reporting.
await page.waitForTimeout(600);

// A freshly-created item is scheduled from TODAY -- Frappe's own chart
// starts its scrollable timeline some way further back, so the bar itself
// sits off the right of the initial viewport until scrolled to. A plain
// getBoundingClientRect() on it before that would hand back coordinates
// nowhere near what a mouse can actually reach.
const barLocator = page.locator("#gantt-chart svg .bar-wrapper .bar");
await barLocator.scrollIntoViewIfNeeded();

async function barBox() {
  const box = await barLocator.boundingBox();
  return { x: box.x, y: box.y, width: box.width, height: box.height };
}

// One day column's width, in pixels, computed from the bar's own known
// 5-day span -- reading it off the chart itself rather than hardcoding a
// pixel count, which Frappe's own Day-mode column width is free to change.
async function dayWidthPx() {
  const box = await barBox();
  return box.width / 5;
}

// --------------------------------------------------------- drag the body

const dayPx = await dayWidthPx();
const before = await barBox();
const bodyRequest = page.waitForRequest((req) =>
  req.url().includes(`/ui/projects/items/${item.id}/dates`) && req.method() === "POST");

await page.mouse.move(before.x + before.width / 2, before.y + before.height / 2);
await page.mouse.down();
await page.mouse.move(before.x + before.width / 2 + dayPx, before.y + before.height / 2, { steps: 6 });
await page.mouse.move(before.x + before.width / 2 + dayPx * 2, before.y + before.height / 2, { steps: 6 });
await page.mouse.up();

const req = await bodyRequest;
report.dragPosted = true;
report.dragPostBody = req.postData();

await page.waitForTimeout(400);
const afterDrag = await itemDates();
report.afterBodyDrag = {
  dates: afterDrag,
  startMoved: afterDrag.start_date !== start,
  durationPreserved: (() => {
    const s = new Date(afterDrag.start_date + "T00:00:00Z");
    const d = new Date(afterDrag.due_date + "T00:00:00Z");
    return Math.round((d - s) / 86400000) === 4;
  })(),
};

// --------------------------------------------------- resize the right handle
//
// A fresh navigation between the two drags, not just a wait: Frappe's own
// bar-hover wiring (whatever toggles a handle from opacity:0 to
// active/visible) does not reliably re-arm itself on the SAME bar element
// this file just finished dragging -- confirmed by hand, the handle's own
// class stays "handle right" forever on a hover that would otherwise light
// it up, on this exact bar, only right after a body drag; a `reload()`
// (which is also what a person would actually do between two separate
// gestures) puts Frappe through its normal first-load wiring again and the
// hover reliably works. This is a Frappe-side quirk, not the app's own
// on_date_change wiring, which is what this whole check is actually about.
await page.reload();
await page.waitForSelector("#gantt-chart svg .bar-wrapper .handle.right");
await page.waitForTimeout(600);
const handleLocator = page.locator("#gantt-chart svg .bar-wrapper .handle.right");
await handleLocator.scrollIntoViewIfNeeded();
// The handles are opacity:0 (see frappe-gantt.css's own `.handle{opacity:0}`)
// until Frappe's own mouseenter handler on the bar marks them
// active/visible -- geometry alone is not enough here, a hover over the
// BAR first is what actually arms the resize handle underneath the mouse.
const barBoxForHover = await barBox();
await page.mouse.move(barBoxForHover.x + barBoxForHover.width / 2, barBoxForHover.y + barBoxForHover.height / 2);
await page.waitForTimeout(150);
const handleBox = await handleLocator.boundingBox();
const resizeRequest = page.waitForRequest((req) =>
  req.url().includes(`/ui/projects/items/${item.id}/dates`) && req.method() === "POST");

await page.mouse.move(handleBox.x + handleBox.width / 2, handleBox.y + handleBox.height / 2);
await page.waitForTimeout(100);
await page.mouse.down();
await page.waitForTimeout(100);
await page.mouse.move(handleBox.x + handleBox.width / 2 + dayPx * 3, handleBox.y + handleBox.height / 2, { steps: 8 });
await page.waitForTimeout(150);
await page.mouse.up();

await resizeRequest;
await page.waitForTimeout(400);
const afterResize = await itemDates();
report.afterRightHandleResize = {
  dates: afterResize,
  dueChanged: afterResize.due_date !== afterDrag.due_date,
  startUnchanged: afterResize.start_date === afterDrag.start_date,
};

// A resize that ends very close to where it started can read to Frappe's
// own click-vs-drag heuristic as a plain click on the bar underneath,
// which fires `on_click` (projects.js) and opens the note editor modal --
// exactly the kind of incidental side effect a real person clicking near a
// handle could also trigger. Closing it defensively is what a real
// following action (like picking Week) would need too.
const strayModal = page.locator("[data-note-modal-close]");
if (await strayModal.count()) {
  await strayModal.first().click();
  await page.waitForTimeout(200);
}

// --------------------------------------------------------- Week/Month + cookie

async function activeModeButton() {
  return page.evaluate(() =>
    document.querySelector(".gantt-mode-btn.is-active").dataset.mode);
}

report.initialMode = await activeModeButton();
await page.click('.gantt-mode-btn[data-mode="Week"]');
await page.waitForTimeout(300);
report.modeAfterClick = await activeModeButton();

await page.reload();
await page.waitForSelector("#gantt-chart svg .bar-wrapper");
report.modeAfterReload = await activeModeButton();

// --------------------------------------------------------------- dark theme

report.gridBackgroundFill = await page.evaluate(() => {
  const grid = document.querySelector("#gantt-chart .grid-background");
  return grid ? getComputedStyle(grid).fill : null;
});
report.gridBackgroundIsNotWhite = !["rgb(255, 255, 255)", "#fff", "#ffffff", "white"]
  .includes((report.gridBackgroundFill || "").toLowerCase());

await browser.close();
console.log(JSON.stringify(report));
