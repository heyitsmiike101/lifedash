// The Kanban board's own drag (projects.js: two SortableJS instances,
// `delay: 120, delayOnTouchOnly: true` on the card lists) -- v1.32 shipped
// it, and the same release notes call out a bug where a pulse-triggered
// swap of #projects-body left the fresh board's cards undraggable (the
// Sortable instances from BEFORE the swap were destroyed along with the
// DOM they were attached to, and nothing re-wired the new one) until the
// next full navigation. Only a real browser, with a real (OS-trusted)
// mouse driving the actual drag-start/move/drop sequence, can tell the
// difference between "the listener never fired" and "the listener fired
// and moved nothing" -- a synthetic dragstart/drop dispatch would exercise
// neither SortableJS's own drag machinery nor this specific rewiring bug.
// See phoneDrag's own comment below for why the phone-size pass drives the
// same mouse sequence rather than a simulated touch gesture.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_board_drag.mjs <base-url>");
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

// -------------------------------------------------------------- seed helpers
//
// Every one of these hits a plain /ui/* route with no Authorization header
// (the same routes the dashboard's own buttons post to) -- the ONE route
// this file mints a real API key for is /api/v1/items/{id}, because that is
// the only reliable way from outside the browser to read done_at back
// (there is no UI surface that prints a raw timestamp).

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

async function mintProjectsKey(api) {
  const resp = await api.post(BASE + "/ui/settings/api-keys", {
    form: {
      name: "webkit-board-check-" + ts,
      actor_handle: "webkitboardcheck",
      actor_display_name: "WebKit Board Check",
      projects_r: "1",
    },
  });
  const html = await resp.text();
  const m = html.match(/id="api-key-plaintext" value="([^"]+)"/);
  return m ? m[1] : null;
}

async function bucketMap(page) {
  return page.evaluate(() => Object.fromEntries(
    [...document.querySelectorAll(".board-col")].map((c) =>
      [c.querySelector(".board-col-name").textContent.trim(), c.dataset.bucketId]),
  ));
}

function cardLocator(page, title) {
  return page.locator(".board-card", { hasText: title }).first();
}

function colListLocator(page, bucketName) {
  return page.locator(".board-col", { has: page.locator(".board-col-name", { hasText: bucketName }) })
    .locator(".board-list");
}

async function itemIdOf(page, title) {
  return page.evaluate((t) => {
    const card = [...document.querySelectorAll(".board-card")].find((c) => c.textContent.includes(t));
    return card ? card.dataset.itemId : null;
  }, title);
}

// -------------------------------------------------------- a paced pointer
//
// Every pointer move any drag in this file makes goes through `pacedMove`:
// one move, then a real pause, then the next. Slower on purpose, and the
// reason is not flakiness-by-superstition -- it is a specific, measured
// property of the SortableJS this board runs on.
//
// SortableJS 1.15.7 mutes `dragover` handling GLOBALLY for 30ms after any
// sibling-relative insert -- `_silent = true; setTimeout(_unsilent, 30)` at
// the end of its own `_onDragOver` (`Ot=!0,setTimeout(Wt,30)` in the
// vendored minified build), with `if (_silent) return;` as that same
// function's very first statement. The window exists so its own insert
// animation can settle, and a person never notices it: a hand-driven
// pointer emits `dragover`s tens of milliseconds apart, so at most one of
// them is ever swallowed.
//
// Playwright's `steps:` option is not a person. It dispatches every
// intermediate move back-to-back in one tick -- 15 steps inside ~10ms, no
// delay and no animation frames between them. Slice 12C made the board
// full-height, which lengthened this drag's path enough that the sweep now
// passes BELOW the source column's last card on its way down to a
// 630px-tall list's midpoint. That first `dragover` reorders the card
// within its OWN column, which arms the 30ms mute, and the entire rest of
// the gesture -- the whole journey into the destination column, and the
// drop -- lands inside it. Measured on the failing sweep: six `dragover`
// events reached the destination list between 8ms and 15ms after that
// reorder, and not one of them produced an `onMove`; the card never left
// Backlog, and the check read as "desktop drag is broken" when what was
// actually broken was this helper's idea of what a drag is.
//
// Pacing the moves is therefore the honest fix, not a workaround: it makes
// this helper reproduce a human gesture instead of one no pointer can
// perform. Loosening the assertion instead would have thrown away the only
// thing that catches a REAL board regression next time.
const STEP_MS = 45;          // comfortably past SortableJS's own 30ms mute
const SWEEP_STEPS = 12;

async function pacedMove(page, fromX, fromY, toX, toY, steps) {
  for (let i = 1; i <= steps; i++) {
    await page.mouse.move(fromX + (toX - fromX) * (i / steps),
                          fromY + (toY - fromY) * (i / steps));
    await page.waitForTimeout(STEP_MS);
  }
}

// A parked pointer emits nothing in this engine: under a real (native,
// `draggable="true"`) HTML5 drag, this build of WebKit only dispatches a
// fresh `dragover` when the coordinates actually CHANGE between calls (see
// the phone-autoscroll pass's own comment below, which found the same
// thing). So "hold still before letting go", which is what a person's hand
// does, has to be spelled as a one-pixel jitter -- each nudge is a
// genuinely new coordinate, so each one produces its own `dragover`, and
// the last of them is guaranteed to be evaluated rather than muted.
async function settleAt(page, x, y) {
  for (let i = 0; i < 3; i++) {
    await page.mouse.move(x + (i % 2), y);
    await page.waitForTimeout(STEP_MS + 15);
  }
}

// `aim`, when given, is `{ locator, yFraction }` -- the exact element the
// pointer should come to rest on rather than the destination list's own
// midpoint, which is how "drop ABOVE that card" and "drop BELOW that card"
// are told apart on a column that already has cards in it.
async function mouseDrag(page, srcLocator, destLocator, destYFraction, aim) {
  await srcLocator.scrollIntoViewIfNeeded();
  const src = await srcLocator.boundingBox();
  const startX = src.x + src.width / 2;
  const startY = src.y + src.height / 2;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await pacedMove(page, startX, startY, startX + 8, startY - 8, 4);

  // The board strip scrolls horizontally rather than wrapping -- at phone
  // width, two full columns rarely fit side by side, so a source and
  // destination column can each need the strip in a DIFFERENT scroll
  // position. Scrolling it mid-drag (a plain JS/DOM scroll, not a mouse
  // action) is what a real drag needs a person to do too; it does not
  // interrupt an in-progress native drag, which tracks the pointer's own
  // viewport coordinates on every move rather than caring what scrolled.
  await destLocator.scrollIntoViewIfNeeded();
  const dest = await destLocator.boundingBox();
  let destX = dest.x + dest.width / 2;
  let destY = dest.y + dest.height * (destYFraction === undefined ? 0.5 : destYFraction);
  const aimY = (box) => box.y + box.height * (aim.yFraction === undefined ? 0.5 : aim.yFraction);
  // Enter the column BELOW the card being aimed at, then walk up onto it.
  // SortableJS swaps the ghost past a card as the pointer crosses that
  // card, so where a drop lands depends on the direction it was approached
  // from -- exactly as it does under a real hand. Coming up from
  // underneath is what "put it above this one" means as a gesture, and it
  // is the only spelling of that gesture that is stable to reason about.
  if (aim) destY = aimY(await aim.locator.boundingBox()) + 70;
  await pacedMove(page, startX + 8, startY - 8, destX, destY, SWEEP_STEPS);
  if (aim) {
    // Arriving in the column INSERTS the dragged card into it, which moves
    // every card already there -- the box measured before the sweep is not
    // where that card is by the time the pointer gets near it. Re-measure
    // before the last few steps, which is exactly what a person does having
    // watched the column reflow under their own cursor.
    const box = await aim.locator.boundingBox();
    const x2 = box.x + box.width / 2;
    const y2 = aimY(box);
    await pacedMove(page, destX, destY, x2, y2, 3);
    destX = x2;
    destY = y2;
  }
  await settleAt(page, destX, destY);
  await page.mouse.up();
  await page.waitForTimeout(500);
}

// What a phone drag can actually prove here: SortableJS's own
// delayOnTouchOnly path only starts a drag from a browser-TRUSTED touch
// gesture, and neither WebKit nor Chromium will start a native HTML5 drag
// (this board list is draggable-attribute based, not forceFallback) from a
// script-dispatched event -- `element.dispatchEvent(new PointerEvent(...,
// pointerType: "touch"))` reaches SortableJS's own listener (confirmed: it
// sees pointerType "touch") but never becomes a real drag, and WebKit
// refuses to let script construct a real Touch/TouchEvent at all
// ("Illegal constructor"). Playwright's own `page.touchscreen` -- the one
// thing that IS OS-trusted on a touch-enabled context -- exposes nothing
// past a single tap (no move, no down/up pair), so there is no public,
// automatable way to drive a genuinely-trusted touch drag here at all. See
// check_mobile.mjs's own header comment for the same shape of gap ("no
// automation opens a real keyboard").
//
// So this drives the SAME drag with `page.mouse` (OS-trusted, like every
// other drag check in this harness) inside the phone-sized, hasTouch:true
// context -- proving the phone LAYOUT (column widths, card sizing) and the
// underlying move-item wiring hold up at that viewport, which is what the
// board actually needs to get right; the delayOnTouchOnly timing itself
// only a real phone can confirm.
async function phoneDrag(page, srcLocator, destLocator, destYFraction) {
  await mouseDrag(page, srcLocator, destLocator, destYFraction);
}

async function columnHasCard(page, bucketId, title) {
  return page.evaluate(({ bucketId, title }) => {
    const col = document.querySelector(`.board-col[data-bucket-id="${bucketId}"]`);
    return !!(col && [...col.querySelectorAll(".board-card")].some((c) => c.textContent.includes(title)));
  }, { bucketId, title });
}

// Splits the board fragment into one chunk per `.board-col` (NOT
// `.board-col-head`/`-count`/`-menu`/`-strip` -- those all share the
// "board-col" prefix too, so the boundary has to require the class to end
// right there, at a quote or a space, or every column's chunk swallows the
// rest of the board after its own head).
function serverColumns(html) {
  const re = /<div class="board-col(?:[" ][^>]*)?data-bucket-id="(\d+)"/g;
  const starts = [...html.matchAll(re)];
  return starts.map((m, i) => ({
    bucketId: m[1],
    chunk: html.slice(m.index, i + 1 < starts.length ? starts[i + 1].index : html.length),
  }));
}

async function serverColumnHasCard(api, projectId, bucketId, title) {
  const html = await (await api.get(BASE + `/ui/projects/${projectId}/body?view=board`, {
    headers: { "HX-Request": "true" },
  })).text();
  const col = serverColumns(html).find((c) => c.bucketId === String(bucketId));
  return !!col && col.chunk.includes(title);
}

// Card order inside one column, as `data-item-id` strings, DOM order --
// "it landed in the right column" and "it landed in the right PLACE in that
// column" are different questions, and only the second one can tell a drop
// above an existing card from a drop below it.
async function columnOrder(page, bucketId) {
  return page.evaluate((bid) => {
    const col = document.querySelector(`.board-col[data-bucket-id="${bid}"]`);
    return col ? [...col.querySelectorAll(".board-card")].map((c) => c.dataset.itemId) : [];
  }, bucketId);
}

async function serverColumnOrder(api, projectId, bucketId) {
  const html = await (await api.get(BASE + `/ui/projects/${projectId}/body?view=board`, {
    headers: { "HX-Request": "true" },
  })).text();
  const col = serverColumns(html).find((c) => c.bucketId === String(bucketId));
  if (!col) return [];
  return [...col.chunk.matchAll(/class="board-card"[^>]*data-item-id="(\d+)"/g)].map((m) => m[1]);
}

async function itemDoneAt(api, key, itemId) {
  const resp = await api.get(BASE + `/api/v1/items/${itemId}`, {
    headers: { Authorization: `Bearer ${key}` },
  });
  return (await resp.json()).done_at;
}

// ------------------------------------------------------------------ desktop

const desktopCtx = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
const desktop = await desktopCtx.newPage();
const api = desktop.request;

const key = await mintProjectsKey(api);

const p1 = await createProject(api, "Board drag desktop " + ts);
await desktop.goto(BASE + `/projects?project=${p1}&view=board`);
await desktop.waitForSelector(".board-col-strip");
const buckets1 = await bucketMap(desktop);

await startItem(api, p1, buckets1.Backlog, "Card A " + ts);
await startItem(api, p1, buckets1.Backlog, "Card B " + ts);
await desktop.reload();
await desktop.waitForSelector(".board-col-strip");

await mouseDrag(desktop, cardLocator(desktop, "Card A " + ts), colListLocator(desktop, "Doing"), 0.5);
const itemAId = await itemIdOf(desktop, "Card A " + ts);
report.desktop = {
  domInDoing: await columnHasCard(desktop, buckets1.Doing, "Card A " + ts),
  serverInDoing: await serverColumnHasCard(api, p1, buckets1.Doing, "Card A " + ts),
  doneAtAfterDoing: key ? await itemDoneAt(api, key, itemAId) : null,
};

// Same card, Doing -> Done: done_at gets stamped the instant it lands in
// the column flagged is_done (see update_item()/move_item() in
// services/projects.py), not merely "some time after".
await mouseDrag(desktop, cardLocator(desktop, "Card A " + ts), colListLocator(desktop, "Done"), 0.5);
report.desktop.domInDone = await columnHasCard(desktop, buckets1.Done, "Card A " + ts);
report.desktop.serverInDone = await serverColumnHasCard(api, p1, buckets1.Done, "Card A " + ts);
report.desktop.doneAtAfterDone = key ? await itemDoneAt(api, key, itemAId) : null;

// -------------------------------------------------------------- phone-sized

const phoneCtx = await browser.newContext({
  viewport: { width: 390, height: 844 }, hasTouch: true,
});
const phone = await phoneCtx.newPage();

const p2 = await createProject(api, "Board drag phone " + ts);
await phone.goto(BASE + `/projects?project=${p2}&view=board`);
await phone.waitForSelector(".board-col-strip");
const buckets2 = await bucketMap(phone);

await startItem(api, p2, buckets2.Backlog, "Phone card A " + ts);
await startItem(api, p2, buckets2.Backlog, "Phone card B " + ts);
await phone.reload();
await phone.waitForSelector(".board-col-strip");

await phoneDrag(phone, cardLocator(phone, "Phone card A " + ts), colListLocator(phone, "Doing"), 0.5);
const phoneItemAId = await itemIdOf(phone, "Phone card A " + ts);
report.phone = {
  domInDoing: await columnHasCard(phone, buckets2.Doing, "Phone card A " + ts),
  serverInDoing: await serverColumnHasCard(api, p2, buckets2.Doing, "Phone card A " + ts),
};

await phoneDrag(phone, cardLocator(phone, "Phone card A " + ts), colListLocator(phone, "Done"), 0.5);
report.phone.domInDone = await columnHasCard(phone, buckets2.Done, "Phone card A " + ts);
report.phone.serverInDone = await serverColumnHasCard(api, p2, buckets2.Done, "Phone card A " + ts);
report.phone.doneAtAfterDone = key ? await itemDoneAt(api, key, phoneItemAId) : null;

// -------------------------------------------------------------------- WIP

const p3 = await createProject(api, "Board WIP " + ts);
await desktop.goto(BASE + `/projects?project=${p3}&view=board`);
await desktop.waitForSelector(".board-col-strip");
const buckets3 = await bucketMap(desktop);

await api.post(BASE + `/ui/projects/buckets/${buckets3.Doing}/wip`, { form: { view: "board", limit: "1" } });
await startItem(api, p3, buckets3.Backlog, "WIP card 1 " + ts);
await startItem(api, p3, buckets3.Backlog, "WIP card 2 " + ts);
await startItem(api, p3, buckets3.Doing, "WIP resident " + ts);   // fills the limit
await desktop.reload();
await desktop.waitForSelector(".board-col-strip");

await mouseDrag(desktop, cardLocator(desktop, "WIP card 1 " + ts), colListLocator(desktop, "Doing"), 0.5);
report.wip = {
  overWipClassPresent: await desktop.evaluate((bucketId) => {
    const col = document.querySelector(`.board-col[data-bucket-id="${bucketId}"]`);
    return !!col && col.classList.contains("is-over-wip");
  }, buckets3.Doing),
};

// ------------------------------------------------------- pulse-swap rewire
//
// The v1.32 bug: #projects-body gets replaced by pulse.js's own apply() (a
// plain DOM replaceWith(), not an htmx-driven swap) and projects.js's
// Sortable instances have to notice via the htmx:afterSettle event that
// swap dispatches on the fresh element (see pulse.js's own comment on why)
// -- not wait for a SECOND, real htmx write to happen to re-wire itself.
// Reproduced here exactly the way pulse.js's apply() does it, without
// waiting out the real 10s poll interval.
const p4 = await createProject(api, "Board pulse rewire " + ts);
await desktop.goto(BASE + `/projects?project=${p4}&view=board`);
await desktop.waitForSelector(".board-col-strip");
const buckets4 = await bucketMap(desktop);
await startItem(api, p4, buckets4.Backlog, "Pulse card " + ts);
await desktop.reload();
await desktop.waitForSelector(".board-col-strip");

await desktop.evaluate(async (projectId) => {
  const resp = await fetch(`/ui/projects/${projectId}/body?view=board`, {
    cache: "no-store", headers: { "HX-Request": "true" },
  });
  const html = await resp.text();
  const tmp = document.createElement("div");
  tmp.innerHTML = html;
  const fresh = tmp.firstElementChild;
  const live = document.getElementById("projects-body");
  live.replaceWith(fresh);
  if (window.htmx) window.htmx.process(fresh);
  fresh.dispatchEvent(new CustomEvent("htmx:afterSettle", { bubbles: true }));
}, p4);
await desktop.waitForTimeout(200);

await mouseDrag(desktop, cardLocator(desktop, "Pulse card " + ts), colListLocator(desktop, "Doing"), 0.5);
report.afterPulseSwap = {
  domInDoing: await columnHasCard(desktop, buckets4.Doing, "Pulse card " + ts),
  serverInDoing: await serverColumnHasCard(api, p4, buckets4.Doing, "Pulse card " + ts),
};

// ------------------------------------------------------- phone autoscroll
//
// BRIEF_10H's own finding: snap scrolling (app.css) plus SortableJS's own
// autoscroll (default `scroll: true`, no config needed -- see projects.js's
// own comment) have to keep working TOGETHER at 375px, where a column is
// most of the viewport wide and the destination column starts almost
// entirely offscreen. Unlike `mouseDrag` above, this pass never calls
// `scrollIntoViewIfNeeded` on the destination -- it holds the pointer near
// the strip's own right edge and waits for SortableJS's autoscroll to move
// the strip on its own, which is the one thing a manual JS scroll can never
// prove.
//
// A SINGLE parked `mouse.move` is not enough to prove this in this engine:
// under a real (native, `draggable="true"`) HTML5 drag, this build of
// WebKit only dispatches a fresh `dragover` when the pointer's own
// coordinates actually CHANGE between calls -- unlike a spec-compliant
// browser, it does not keep firing `dragover` on a timer while the pointer
// sits still, and SortableJS's autoscroll only recomputes on `dragover`.
// So this nudges the pointer back and forth by a single pixel in a tight
// loop instead of moving once and waiting -- each nudge is a genuinely new
// coordinate, so each one produces its own `dragover`, so autoscroll's own
// interval gets started (and kept alive) the same way a person's own
// naturally-jittery finger would. `strip.scrollLeft` sampled every 10ms in
// the page (not just before/after the hold) is the evidence that autoscroll
// actually fired rather than the drop merely landing on whatever sliver of
// the next column happened to already be visible.
//
// This same investigation is ALSO how `overscroll-behavior-x: contain` came
// to be deliberately absent from `.board-col-strip` in app.css: with it
// present, this exact loop never once moves scrollLeft in this engine; with
// it absent (the default `auto`), it does. See that rule's own comment.
const phone375Ctx = await browser.newContext({
  viewport: { width: 375, height: 812 }, hasTouch: true,
});
const phone375 = await phone375Ctx.newPage();

const p5 = await createProject(api, "Board autoscroll " + ts);
await phone375.goto(BASE + `/projects?project=${p5}&view=board`);
await phone375.waitForSelector(".board-col-strip");
const buckets5 = await bucketMap(phone375);
await startItem(api, p5, buckets5.Backlog, "Autoscroll card " + ts);
await phone375.reload();
await phone375.waitForSelector(".board-col-strip");

await phone375.evaluate(() => {
  window.__scrollSamples = [];
  window.__scrollSampler = setInterval(() => {
    var strip = document.querySelector(".board-col-strip");
    if (strip) window.__scrollSamples.push(strip.scrollLeft);
  }, 10);
});

const src = await cardLocator(phone375, "Autoscroll card " + ts).boundingBox();
const stripBox = await phone375.locator(".board-col-strip").boundingBox();
const doingList = colListLocator(phone375, "Doing");
await phone375.mouse.move(src.x + src.width / 2, src.y + src.height / 2);
await phone375.mouse.down();
await pacedMove(phone375, src.x + src.width / 2, src.y + src.height / 2,
                src.x + src.width / 2 + 8, src.y + src.height / 2 - 8, 4);
await phone375.waitForTimeout(150);
// Well within SortableJS's own default scrollSensitivity (30px) of the
// strip's right edge -- not a click on anything, just a hovering pointer,
// alternating by one pixel each cycle to keep producing fresh `dragover`s.
// Stops the instant Doing is far enough into view to drop onto -- held any
// longer, the same autoscroll happily keeps going and overshoots Doing
// entirely (this loop originally ran a fixed count and landed the card in
// Done instead, which is what "the strip scrolled but the wrong column
// caught the drop" would look like without this check).
const edgeX = stripBox.x + stripBox.width - 10;
const edgeY = stripBox.y + stripBox.height / 2;
let doingBox = null;
for (let i = 0; i < 60; i++) {
  await phone375.mouse.move(edgeX - (i % 2), edgeY, { steps: 1 });
  await phone375.waitForTimeout(60);
  doingBox = await doingList.boundingBox();
  if (doingBox && doingBox.x >= stripBox.x && doingBox.x + doingBox.width <= stripBox.x + stripBox.width) break;
}

const scrollSamples = await phone375.evaluate(() => {
  clearInterval(window.__scrollSampler);
  return window.__scrollSamples;
});

doingBox = doingBox || await doingList.boundingBox();
// Out of autoscroll's own sensitivity band in ONE move, before anything
// paced: every millisecond the pointer stays near that edge is another
// autoscroll tick, and a paced approach FROM the edge simply carries Doing
// back off-screen while it walks. Once the strip has stopped moving the
// column is re-measured (it is not where it was when the loop broke) and
// the last short hop in is paced like every other drop in this file.
await phone375.mouse.move(doingBox.x + doingBox.width / 2, doingBox.y + doingBox.height / 2);
await phone375.waitForTimeout(150);
doingBox = await doingList.boundingBox();
const dropX = doingBox.x + doingBox.width / 2;
const dropY = doingBox.y + doingBox.height / 2;
await settleAt(phone375, dropX, dropY);
await phone375.mouse.up();
await phone375.waitForTimeout(500);

report.phoneAutoscroll = {
  scrollAdvanced: Math.max(...scrollSamples, 0) > 0,
  domInDoing: await columnHasCard(phone375, buckets5.Doing, "Autoscroll card " + ts),
  serverInDoing: await serverColumnHasCard(api, p5, buckets5.Doing, "Autoscroll card " + ts),
};

// ------------------------------------------- 1280: placement within a column
//
// Everything above drops onto an EMPTY column's midpoint, which is the one
// case where "did it land" and "did it land in the right place" are the
// same question. A column that already holds cards asks the second one on
// its own: SortableJS decides before-or-after from which half of the
// card under the pointer it is on, and `aim` is how this file says which
// half it meant. 1280 rather than 1400 on purpose -- it is the other width
// the board's own flex sizing (`max-width: calc(25% - 9px)` per column)
// resolves differently at, and slice 12C's full-height columns changed the
// drop geometry at both.
const narrowCtx = await browser.newContext({ viewport: { width: 1280, height: 950 } });
const narrow = await narrowCtx.newPage();

const p6 = await createProject(api, "Board placement " + ts);
await narrow.goto(BASE + `/projects?project=${p6}&view=board`);
await narrow.waitForSelector(".board-col-strip");
const buckets6 = await bucketMap(narrow);
await startItem(api, p6, buckets6.Backlog, "Place 1 " + ts);
await startItem(api, p6, buckets6.Backlog, "Place 2 " + ts);
await startItem(api, p6, buckets6.Doing, "Res 1 " + ts);
await startItem(api, p6, buckets6.Doing, "Res 2 " + ts);
await narrow.reload();
await narrow.waitForSelector(".board-col-strip");

const place1 = await itemIdOf(narrow, "Place 1 " + ts);
const place2 = await itemIdOf(narrow, "Place 2 " + ts);
const res1 = await itemIdOf(narrow, "Res 1 " + ts);
const res2 = await itemIdOf(narrow, "Res 2 " + ts);

// An empty column, at this width: Done is untouched so far.
await mouseDrag(narrow, cardLocator(narrow, "Place 1 " + ts), colListLocator(narrow, "Done"), 0.5);
report.placement = {
  intoEmpty: await columnHasCard(narrow, buckets6.Done, "Place 1 " + ts),
};

// ABOVE an existing card. The pointer comes to rest on the lower half of
// the column's top card, which is what a person aiming "put it above this
// one" actually does: SortableJS swaps the ghost past a card as the
// pointer crosses that card, so resting ON the resident card -- having
// entered the column below it -- is what leaves the dragged card in front
// of it. (Resting on its TOP half instead settles one place further down,
// which is the same rule seen from the other side, not a bug.)
await mouseDrag(narrow, cardLocator(narrow, "Place 2 " + ts), colListLocator(narrow, "Doing"), 0.5,
                { locator: cardLocator(narrow, "Res 1 " + ts), yFraction: 0.9 });
report.placement.afterAbove = await columnOrder(narrow, buckets6.Doing);
report.placement.serverAfterAbove = await serverColumnOrder(api, p6, buckets6.Doing);
report.placement.expectedAbove = [place2, res1, res2];

// BELOW every existing card: the ordinary drop onto the column's own
// midpoint, which on a full-height column (slice 12C) is a long way below
// the last card rather than a few pixels under it.
await mouseDrag(narrow, cardLocator(narrow, "Place 1 " + ts), colListLocator(narrow, "Doing"), 0.5);
report.placement.afterBelow = await columnOrder(narrow, buckets6.Doing);
report.placement.serverAfterBelow = await serverColumnOrder(api, p6, buckets6.Doing);
report.placement.expectedBelow = [place2, res1, res2, place1];

// ---------------------------------------------------------------- swimlanes
//
// Group by priority reshapes the board into one `.board-col-strip` PER lane
// (see partials/projects_board.html's own macro comment). A card dragged
// between columns INSIDE its own lane must still move columns and must not
// change lanes -- projects.js only posts the lane's own field when the
// drag actually crossed lanes, and a regression there would show up as a
// card that lands in the right column and then jumps lanes on the next
// render.
const p7 = await createProject(api, "Board swimlanes " + ts);
await narrow.goto(BASE + `/projects?project=${p7}&view=board`);
await narrow.waitForSelector(".board-col-strip");
const buckets7 = await bucketMap(narrow);
await startItem(api, p7, buckets7.Backlog, "Lane high " + ts);
await startItem(api, p7, buckets7.Backlog, "Lane low " + ts);
await narrow.reload();
await narrow.waitForSelector(".board-col-strip");
const laneHighItem = await itemIdOf(narrow, "Lane high " + ts);
const laneLowItem = await itemIdOf(narrow, "Lane low " + ts);
await api.post(BASE + `/ui/projects/items/${laneHighItem}/field`, { form: { field: "priority", value: "high" } });
await api.post(BASE + `/ui/projects/items/${laneLowItem}/field`, { form: { field: "priority", value: "low" } });

await narrow.goto(BASE + `/projects?project=${p7}&view=board&group=priority`);
await narrow.waitForSelector(".board-lane");
const highLane = narrow.locator('.board-lane[data-lane-key="high"]');
const laneDoing = highLane.locator(".board-col", { has: narrow.locator(".board-col-name", { hasText: "Doing" }) })
  .locator(".board-list");
await mouseDrag(narrow, highLane.locator(".board-card").first(), laneDoing, 0.5);

report.swimlanes = {
  domInDoing: await narrow.evaluate(({ itemId }) => {
    const card = document.querySelector(`.board-card[data-item-id="${itemId}"]`);
    const lane = card && card.closest(".board-lane");
    const col = card && card.closest(".board-col");
    return !!(card && col && lane && lane.dataset.laneKey === "high"
              && col.querySelector(".board-col-name").textContent.trim() === "Doing");
  }, { itemId: laneHighItem }),
  serverInDoing: await serverColumnHasCard(api, p7, buckets7.Doing, "Lane high " + ts),
  otherLaneUndisturbed: await serverColumnHasCard(api, p7, buckets7.Backlog, "Lane low " + ts),
};

await browser.close();
console.log(JSON.stringify(report));
