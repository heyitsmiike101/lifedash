// Phase 88: drag-and-drop reordering of the notes wall ("My order"), and the
// "Date" / "My order" sort toggle next to it.
//
// Only a real browser can answer whether a genuine mouse-driven HTML5 drag
// actually moves a tile (a synthetic DragEvent dispatch would exercise the
// same listeners without proving the browser's own drag initiation works --
// see check_files_ui.mjs's own mouseDrag for the same reasoning), whether the
// new order survives a reload (the whole point of persisting it server-side
// rather than reordering the DOM alone), and whether a pinned tile really
// cannot be dragged across the pinned/unpinned boundary in the browser's own
// no-drop UI, not just at the route level (route-level clamp coverage lives
// in tests/test_phase88_reorder.py, driven by calling reorder_note()/POSTing
// the route directly with an out-of-block before_id).
//
// Reports JSON on stdout; the pytest wrapper (test_phase88_reorder.py) owns
// the assertions. Exit codes: 0 report produced; 2 environment missing
// (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_reorder.mjs <base-url>");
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

async function createNote(api, title, body, pinned) {
  const data = { title, body };
  if (pinned) data.pinned = true;
  return (await (await api.post(BASE + "/api/v1/notes", { data })).json());
}

const ctx = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
const page = await ctx.newPage();
const api = page.request;

const ts = Date.now();
const noteA = await createNote(api, "Reorder check A " + ts, "a");
const noteB = await createNote(api, "Reorder check B " + ts, "b");
const noteC = await createNote(api, "Reorder check C " + ts, "c");
const noteP = await createNote(api, "Reorder check P " + ts, "p", true);

await page.goto(BASE + "/notes");
await page.waitForSelector(".note-tile");

function tile(title) {
  return page.locator(".note-tile", { hasText: title }).first();
}

function domIds() {
  return page.locator(".note-tile").evaluateAll((els) => els.map((el) => el.id));
}

async function mouseDrag(srcLocator, destLocator, destYFraction) {
  const src = await srcLocator.boundingBox();
  const dest = await destLocator.boundingBox();
  const destY = dest.y + dest.height * (destYFraction === undefined ? 0.5 : destYFraction);
  await page.mouse.move(src.x + src.width / 2, src.y + src.height / 2);
  await page.mouse.down();
  await page.mouse.move(src.x + src.width / 2 + 10, src.y + src.height / 2 - 10, { steps: 5 });
  await page.mouse.move(dest.x + dest.width / 2, destY, { steps: 15 });
  await page.mouse.move(dest.x + dest.width / 2, destY, { steps: 3 });
  await page.mouse.up();
  await page.waitForTimeout(400);
}

// ---------------------------------------------------------- switch to My order

await page.click('[data-note-order="custom"]');
await page.waitForSelector('.note-tile[draggable="true"]');
report.customOrderTilesAreDraggable =
  (await page.locator('.note-tile[draggable="true"]').count()) >= 4;

// -------------------------------------------------- drag A to before C

const idA = "note-" + noteA.id;
const idC = "note-" + noteC.id;

const beforeIds = await domIds();
report.cWasBeforeAInitially = beforeIds.indexOf(idC) < beforeIds.indexOf(idA);

await mouseDrag(tile("Reorder check A"), tile("Reorder check C"), 0.1);
const afterDragIds = await domIds();
report.dragChangedDomOrder = JSON.stringify(afterDragIds) !== JSON.stringify(beforeIds);
report.aNowBeforeCAfterDrag = afterDragIds.indexOf(idA) < afterDragIds.indexOf(idC);

await page.reload();
await page.waitForSelector(".note-tile");
const afterReloadIds = await domIds();
report.orderSurvivedReload = afterReloadIds.indexOf(idA) < afterReloadIds.indexOf(idC);

// -------------------------------------------- pinned tile can't cross the line

const idP = "note-" + noteP.id;
const beforePinnedDrag = await domIds();
const unpinnedIdxBefore = beforePinnedDrag.filter((id) => id !== idP);
const pWasBeforeAllUnpinned = unpinnedIdxBefore.every(
  (id) => beforePinnedDrag.indexOf(idP) < beforePinnedDrag.indexOf(id),
);

// Try to drop the pinned tile onto the BOTTOM half of an unpinned one -- past
// the pinned/unpinned boundary. The client's own dragover gating (notes.js)
// never calls preventDefault over a tile in the other block, so the browser
// shows its native no-drop cursor and drop never fires at all; the assertion
// is that nothing moved, not that a clamp visibly relocated anything.
await mouseDrag(tile("Reorder check P"), tile("Reorder check B"), 0.9);
const afterPinnedDrag = await domIds();
const pStillBeforeAllUnpinned = afterPinnedDrag
  .filter((id) => id !== idP)
  .every((id) => afterPinnedDrag.indexOf(idP) < afterPinnedDrag.indexOf(id));

report.pinnedTileStayedInPinnedBlock = pWasBeforeAllUnpinned && pStillBeforeAllUnpinned;
report.pinnedDragWasANoOp = JSON.stringify(afterPinnedDrag) === JSON.stringify(beforePinnedDrag);

// ---------------------------------------------------------- switch to Date

await page.click('[data-note-order="date"]');
await page.waitForTimeout(300);
report.dateOrderHasNoDraggableTiles =
  (await page.locator('.note-tile[draggable="true"]').count()) === 0;

// ------------------------------------------ Updated sort + direction toggle
//
// B is touched last (via a PATCH after A/C were already created and B was
// last dragged in the "My order" pass above), so its updated_at is
// materially the newest -- the ordering assertions below depend on that gap
// being real, not coincidental. The chip is found by its own text rather
// than by data-note-order, because that attribute names the NEXT click's
// target and therefore changes value once the chip goes active (see
// notes_body.html) -- the element itself is what stays put across both
// clicks below.

const idB = "note-" + noteB.id;
await api.patch(BASE + "/api/v1/notes/" + noteB.id, { data: { body: "b (touched)" } });
await page.waitForTimeout(50);

const updatedChip = page.locator(".note-orderpicker a", { hasText: "Updated" });
await updatedChip.click();
await page.waitForTimeout(300);
const updatedDescIds = await domIds();
report.updatedSortPutsRecentlyTouchedFirst =
  updatedDescIds.indexOf(idB) < updatedDescIds.indexOf(idA);

// Same chip, second click: flips to least-recently-updated first.
await updatedChip.click();
await page.waitForTimeout(300);
const updatedAscIds = await domIds();
report.updatedSortTogglesDirection =
  updatedAscIds.indexOf(idB) > updatedAscIds.indexOf(idA);

await page.reload();
await page.waitForSelector(".note-tile");
const afterReloadUpdatedIds = await domIds();
report.updatedSortPersistsViaCookie =
  JSON.stringify(afterReloadUpdatedIds) === JSON.stringify(updatedAscIds);

// ------------------------------------------------------------------- cleanup

await api.delete(BASE + "/api/v1/notes/" + noteA.id);
await api.delete(BASE + "/api/v1/notes/" + noteB.id);
await api.delete(BASE + "/api/v1/notes/" + noteC.id);
await api.delete(BASE + "/api/v1/notes/" + noteP.id);
await ctx.close();
await browser.close();
console.log(JSON.stringify(report));
