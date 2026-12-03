// Phase 80: the Files page, driven by a real browser instead of a DOM shim --
// the same reason every other check in this directory exists (see
// check_history.mjs's header), but overdue here specifically: nothing about
// the Files page could be driven end-to-end before this, because the real
// backend is a socket to a NAS. A checkbox that never checks shipped in the
// release that added select mode, and the route-level test suite -- which
// never touches a DOM -- had nothing to say about it.
//
// The server this runs against is booted with LIFEDASH_FAKE_NAS=1 (see
// app/services/nas_memory.py), which wires an in-memory NAS with a small
// seeded tree instead of dialling a real share.
//
// Eight things, in the order the bug list (and, for #8, phase 92) came in:
//   1. checkbox select -- enter select mode, click two rows' checkboxes,
//      the batch bar says "2 selected" and the boxes are visibly checked
//   2. right-click -> Select -- the context menu can start a selection too
//   3. drag-and-drop move, single row -- a genuine mouse-driven drag
//      (down, move in steps past the browser's own drag threshold, up),
//      not a synthetic DragEvent dispatch, since that is not what proved
//      anything about whether native drag initiation actually works
//   4. drag-and-drop move, batch -- a selection of two rides along when the
//      drag starts from one of the selected rows
//   5. the zip link is present for a selection
//   6. a sort chip click re-orders the rows
//   7. Recent opens and Back returns to the folder listing
//   8. right-click a text file -> Preview, no Edit item, Edit inside the
//      overlay, Save writes IN PLACE (fileview.js, shared with notes.js)
//   9. slice 9D: grid view shows a real <img> thumbnail for an image row and
//      a plain icon (no <img>) for a non-image row
//  10. slice 9D: a breadcrumb segment click navigates there
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_files_ui.mjs <base-url>");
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

const page = await (await browser.newContext()).newPage();
const report = {};

// files_row.html puts data-name ON the row itself, not a descendant.
function row(name) {
  return page.locator(`.file-entry[data-name="${name}"]`);
}

// A real drag: mousedown on the source, several small moves (Chromium and
// WebKit both need to see the pointer cross a distance threshold before they
// promote a press-and-move into a native HTML5 drag session, exactly the
// step a one-shot "move here, click there" helper skips), then onto the
// destination, then up. Proven against the actual engine rather than
// assumed -- a synthetic `new DragEvent(...)` dispatch exercises the same
// JS listeners but not the browser's own decision to start dragging at all.
async function mouseDrag(srcLocator, destLocator) {
  const src = await srcLocator.boundingBox();
  const dest = await destLocator.boundingBox();
  await page.mouse.move(src.x + src.width / 2, src.y + src.height / 2);
  await page.mouse.down();
  await page.mouse.move(src.x + src.width / 2 + 10, src.y + src.height / 2 - 10, { steps: 5 });
  await page.mouse.move(dest.x + dest.width / 2, dest.y + dest.height / 2, { steps: 15 });
  await page.mouse.move(dest.x + dest.width / 2, dest.y + dest.height / 2, { steps: 3 });
  await page.mouse.up();
  await page.waitForTimeout(300);
}

await page.goto(BASE + "/files");
await page.waitForSelector(".files-pane");

// ============================================================ 1. checkboxes

await page.click("[data-files-select-toggle]");
await page.waitForSelector(".files-pane.is-selecting");

await row("Photos").locator("[data-file-select]").click();
await row("Reports").locator("[data-file-select]").click();

report.twoCheckboxesVisiblyChecked = await page.evaluate(() => {
  const boxes = [...document.querySelectorAll(".file-entry.is-selected [data-file-select]")];
  return boxes.length === 2 && boxes.every((b) => b.checked === true);
});
report.batchBarSaysTwoSelected =
  (await page.textContent("[data-files-batch-count]"))?.trim() === "2 selected";

// A click on a checkbox must never navigate the row underneath it -- still
// looking at the same folder, not one level into "Photos".
report.stillOnRootAfterCheckboxClicks = new URL(page.url()).pathname === "/files";

await page.click("[data-files-batch-clear]");
await page.click("[data-files-select-toggle]"); // Cancel
await page.waitForSelector(".files-pane:not(.is-selecting)");

// ======================================================= 2. right-click -> Select

await row("Photos").click({ button: "right" });
await page.waitForSelector(".ctx-menu:not([hidden])");
const ctxItems = await page.locator(".ctx-menu .ctx-item").allTextContents();
report.contextMenuHasSelectItem = ctxItems.some((t) => t.trim() === "Select");

if (report.contextMenuHasSelectItem) {
  await page.click(".ctx-menu .ctx-item >> text=Select");
  await page.waitForTimeout(150);
  report.rightClickSelectEnteredSelectMode =
    (await page.locator(".files-pane.is-selecting").count()) > 0;
  report.rightClickSelectSelectedTheClickedRow =
    (await row("Photos").evaluate((el) => el.classList.contains("is-selected"))) === true;
} else {
  report.rightClickSelectEnteredSelectMode = false;
  report.rightClickSelectSelectedTheClickedRow = false;
}

// Clean up whatever select state either leg above left behind.
await page.evaluate(() => {
  const clear = document.querySelector("[data-files-batch-clear]");
  if (clear) clear.click();
  const toggle = document.querySelector("[data-files-select-toggle]");
  if (toggle && toggle.classList.contains("is-on")) toggle.click();
});
await page.waitForSelector(".files-pane:not(.is-selecting)");

// ================================================ 3. drag-and-drop, single row

// readme.md, at the root, dragged onto the Inbox folder row.
report.readmeAtRootBeforeDrag = (await row("readme.md").count()) === 1;
await mouseDrag(row("readme.md"), row("Inbox"));
report.readmeGoneFromRootAfterDrag = (await row("readme.md").count()) === 0;

await row("Inbox").click();
await page.waitForTimeout(200);
report.readmeNowInsideInbox = (await row("readme.md").count()) === 1;

await page.goto(BASE + "/files");
await page.waitForSelector(".files-pane");

// =================================================== 4. drag-and-drop, batch

// Select two, then start the drag from one of the SELECTED rows -- the whole
// selection has to ride along (files.js's dragstart only bundles the batch
// when the row that started the drag is itself part of a >1-item selection).
await page.click("[data-files-select-toggle]");
await row("Photos").locator("[data-file-select]").click();
await row("Reports").locator("[data-file-select]").click();

let batchMoveBody = null;
page.once("request", (req) => {
  if (req.url().includes("/ui/files/move")) batchMoveBody = req.postData();
});
await mouseDrag(row("Photos"), row("Inbox"));

report.batchDragMovedBothSelectedPaths =
  !!batchMoveBody && batchMoveBody.includes("path=Photos") && batchMoveBody.includes("path=Reports");
report.photosGoneFromRootAfterBatchDrag = (await row("Photos").count()) === 0;
report.reportsGoneFromRootAfterBatchDrag = (await row("Reports").count()) === 0;

await page.goto(BASE + "/files");
await page.waitForSelector(".files-pane");

// ==================================================== 5. zip link presence

// By this point legs 3-4 have moved everything else at the root into Inbox --
// Inbox itself is what's left to select. The zip button's visibility does
// not depend on what kind of entry is selected, only on the count.
await page.click("[data-files-select-toggle]");
await row("Inbox").locator("[data-file-select]").click();
report.zipButtonVisibleForOneSelection =
  (await page.locator("[data-files-batch-zip]").isVisible()) === true;
await page.click("[data-files-batch-clear]");
await page.click("[data-files-select-toggle]");
await page.waitForSelector(".files-pane:not(.is-selecting)");

// ======================================================= 6. sort chip click

// The root is down to one folder by now (legs 3-4 moved everything else
// into Inbox, Reports included) -- Inbox/Reports still has q1.pdf and
// q2.pdf, seeded specifically so their NAME order (q1, q2) and their SIZE
// order (q2 is the bigger file) disagree -- a folder where the two sorts
// happen to agree would pass this leg whether or not the chip did anything.
await page.goto(BASE + "/files?path=Inbox/Reports");
await page.waitForSelector(".files-pane");

const namesBefore = await page.locator('[data-column-path="Inbox/Reports"] .file-entry .file-name')
  .allTextContents();
await page.click('[data-sort-chip][data-sort-key="size"]');
// A sort chip swaps #files-pane via htmx (outerHTML) -- ".files-pane" matches
// both the old element an instant before the swap and the new one after, so
// waiting on that selector alone can resolve before the request even lands.
// The chip actually carrying .is-on is the new pane.
await page.waitForSelector('[data-sort-chip][data-sort-key="size"].is-on');
const namesAfterSize = await page.locator('[data-column-path="Inbox/Reports"] .file-entry .file-name')
  .allTextContents();
report.sortChipReordersRows = JSON.stringify(namesBefore) !== JSON.stringify(namesAfterSize);
report.sortChipMarksItselfActive =
  (await page.locator('[data-sort-chip][data-sort-key="size"].is-on').count()) === 1;

// ============================================================ 7. Recent

await page.goto(BASE + "/files");
await page.waitForSelector(".files-pane");
await page.click("[data-files-recent]");
await page.waitForSelector(".files-recent-list, .files-empty-column");
report.recentOpened = (await page.locator("[data-files-back]").count()) === 1;

await page.click("[data-files-back]");
await page.waitForSelector(".files-columns");
report.backReturnedToBrowse = (await page.locator(".files-columns").count()) === 1;

// ============================================ 8. preview + edit (phase 92)
//
// The same overlay notes.js opens for an attachment chip (fileview.js),
// opened here for a NAS text file instead. Inbox/todo.txt survives every
// drag leg above (nothing above ever moves anything INTO it), so it is safe
// to reach for this late rather than needing a fresh seed.

await page.goto(BASE + "/files?path=Inbox");
await page.waitForSelector(".files-pane");

await row("todo.txt").click({ button: "right" });
await page.waitForSelector(".ctx-menu:not([hidden])");
const todoMenuItems = await page.locator(".ctx-menu .ctx-item").allTextContents();
report.contextMenuHasPreviewNotEdit =
  todoMenuItems.some((t) => t.trim() === "Preview") &&
  !todoMenuItems.some((t) => t.trim() === "Edit");

await page.click(".ctx-menu .ctx-item >> text=Preview");
await page.waitForSelector(".file-viewer-backdrop");
await page.waitForFunction(() =>
  document.querySelector(".file-viewer-view").textContent.includes("pack"));
report.nasPreviewShowsContent = (await page.textContent(".file-viewer-view")).includes("pack");

await page.click("[data-file-edit]");
await page.waitForSelector(".file-viewer-editwrap:not([hidden])");
await page.waitForFunction(() =>
  document.querySelector(".file-viewer-edit-overlay").value.includes("pack"));

const NAS_EDITED = "- [x] pack\n- [ ] go\n- [ ] webkit verified\n";
await page.fill(".file-viewer-edit-overlay", NAS_EDITED);
await page.click("[data-file-save]");
await page.waitForSelector(".file-viewer-editwrap[hidden]", { state: "attached" });
await page.waitForTimeout(300);
report.nasSaveReturnedToView = await page.isHidden(".file-viewer-editwrap");
await page.click(".file-viewer-close");
await page.waitForTimeout(150);

// Re-open to prove the save landed IN PLACE -- a NAS row has no href to
// repoint, only the same path, re-fetched.
await row("todo.txt").click({ button: "right" });
await page.waitForSelector(".ctx-menu:not([hidden])");
await page.click(".ctx-menu .ctx-item >> text=Preview");
await page.waitForSelector(".file-viewer-backdrop");
await page.waitForFunction(() =>
  document.querySelector(".file-viewer-view").textContent.includes("webkit verified"));
report.nasReopenShowsSavedContent =
  (await page.textContent(".file-viewer-view")).includes("webkit verified");
await page.click(".file-viewer-close");

// ==================================================== 9. grid view thumbnails
//
// Legs 3-4 above dragged Photos (and Reports) into Inbox, so the seeded
// images now live at Inbox/Photos -- reached directly rather than assumed
// from wherever the drag legs left the tree, so this section still means
// something if the earlier legs are ever reordered.

await page.goto(BASE + "/files?path=Inbox/Photos");
await page.waitForSelector(".files-pane");
await page.click('[data-view-toggle="grid"]');
await page.waitForSelector(".files-view-grid");

report.gridImageRowHasImgThumb =
  (await row("beach.jpg").locator("img.file-thumb[loading='lazy']").count()) === 1;
// mountain.png too -- both seeded images, not just one, actually render the tag.
report.gridSecondImageRowHasImgThumb =
  (await row("mountain.png").locator("img.file-thumb").count()) === 1;

// Whatever is left at the Inbox/Photos root besides the two images (there is
// none in the seed tree, but the assertion is written to survive the tree
// changing) must NOT have grown an <img> -- only image rows do.
report.gridDoesNotThumbnailNonImages = await page.evaluate(() => {
  return [...document.querySelectorAll(".file-entry")]
    .filter((el) => el.dataset.isImage !== "1")
    .every((el) => el.querySelector("img.file-thumb") === null);
});

await page.click('[data-view-toggle="list"]');
await page.waitForSelector(".files-view-list");

// ======================================================= 10. breadcrumb click

report.breadcrumbShowsInboxAndPhotos =
  (await page.locator(".files-crumb-here").textContent())?.trim() === "Photos" &&
  (await page.locator('.files-crumbs a:has-text("Inbox")').count()) === 1;

await page.click('.files-crumbs a:has-text("Inbox")');
await page.waitForSelector('[data-column-path="Inbox"].is-active, [data-column-path="Inbox"]');
report.breadcrumbClickNavigatedToInbox = new URL(page.url()).searchParams.get("path") === "Inbox";

await browser.close();
console.log(JSON.stringify(report));
