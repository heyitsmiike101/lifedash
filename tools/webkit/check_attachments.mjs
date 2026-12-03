// Phase 67 (right-click a chip; a small removal popover) plus phase 92
// (editing moved INSIDE the preview overlay, in fileview.js -- shared with
// /files, see check_files_ui.mjs's own Preview/Edit/Save legs).
//
// Things only a real browser can answer: does the preview overlay actually
// sit ABOVE the note modal rather than instead of it, does Escape close only
// the topmost thing open (the overlay, then on a second press the popover,
// never both at once; and INSIDE the overlay, Edit-state Escape returns to
// the rendered view rather than closing), and does editing a file's text and
// saving it actually repoint the chip at a new URL whose bytes are the
// edited text.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_attachments.mjs <base-url>");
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
const api = page.request;
const report = {};

const ORIGINAL_TEXT = "first line\nsecond line\n";
const EDITED_TEXT = "first line\nsecond line\nedited on webkit\n";

async function uploadTxt(text) {
  const up = await (await api.post(BASE + "/ui/notes/upload", {
    multipart: {
      file: {
        name: "notes.txt",
        mimeType: "text/plain",
        buffer: Buffer.from(text, "utf-8"),
      },
    },
  })).json();
  return up; // {url, markdown, is_image, label, size}
}

async function openNote(title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

// -------------------------------------------------------- 1: the popover
//
// Feature 2: removing a chip opens a small anchored popover, not the old
// full-width bar across the bottom of the panel.
{
  const up = await uploadTxt("popover check");
  const note = await openNote("Popover check", `see ${up.markdown}`);

  const chip = page.locator('[data-note-modal-body] a.note-attachment');
  const box = await chip.boundingBox();
  // The last ~22px of the chip is the remove zone (see REMOVE_ZONE_PX);
  // click well inside it, not the body, which would just navigate.
  await page.mouse.click(box.x + box.width - 6, box.y + box.height / 2);
  await page.waitForSelector(".attach-pop");
  report.popoverIsNotTheOldBar = (await page.$(".attach-confirm")) === null;

  const popBox = await page.locator(".attach-pop").boundingBox();
  const modalBox = await page.locator(".note-modal-panel").boundingBox();
  // "anchored at the chip" -- the popover starts at or after the chip's own
  // top, not glued to the bottom of the whole panel.
  report.popoverNearChipNotPanelBottom =
    popBox.y < modalBox.y + modalBox.height - 20;

  // Escape closes the popover, and only the popover.
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  report.popoverGoneAfterEscape = (await page.$(".attach-pop")) === null;
  report.modalStillOpenAfterPopoverEscape = (await page.$("[data-note-modal]")) !== null;

  // Reopen it and dismiss by clicking outside instead.
  await page.mouse.click(box.x + box.width - 6, box.y + box.height / 2);
  await page.waitForSelector(".attach-pop");
  await page.mouse.click(modalBox.x + 10, modalBox.y + 10);
  await page.waitForTimeout(150);
  report.popoverGoneAfterOutsideClick = (await page.$(".attach-pop")) === null;

  // And the real removal path: reopen, click Remove file, chip is gone.
  await page.mouse.click(box.x + box.width - 6, box.y + box.height / 2);
  await page.waitForSelector(".attach-pop");
  await page.click(".attach-pop [data-attach-remove]");
  await page.waitForTimeout(150);
  report.chipGoneAfterRemove =
    (await page.$('[data-note-modal-body] a.note-attachment')) === null;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// ------------------------------------------------------ 2: preview overlay
{
  const up = await uploadTxt(ORIGINAL_TEXT);
  const note = await openNote("Preview overlay check", `notes: ${up.markdown}`);

  await page.click('[data-note-modal-body] a.note-attachment', { button: "right" });
  await page.waitForSelector(".ctx-menu");
  report.menuOffersPreviewDownload = await page.evaluate(() =>
    [...document.querySelectorAll(".ctx-menu .ctx-item")].map((b) => b.textContent));
  await page.click(".ctx-menu .ctx-item >> text=Preview");
  await page.waitForSelector(".file-viewer-backdrop");

  const viewerZ = await page.evaluate(() =>
    parseInt(getComputedStyle(document.querySelector(".file-viewer-backdrop")).zIndex, 10));
  const modalZ = await page.evaluate(() =>
    parseInt(getComputedStyle(document.querySelector(".note-modal-backdrop")).zIndex, 10));
  report.viewerAboveModal = viewerZ > modalZ;
  // The body starts as "Loading…" (buildShell) and only gets the real
  // markup once GET /ui/media/{filename}/preview resolves (fileview.js's
  // showView) -- the same async gap check_files_ui.mjs waits out with its
  // own waitForFunction before reading .file-viewer-view. Reading
  // .file-viewer-body right after waitForSelector(".file-viewer-backdrop")
  // (which resolves the instant buildShell inserts the backdrop, well
  // before that fetch settles) raced the fetch: on a host slow enough to
  // still be on "Loading…" when this line ran, viewerShowsFileContent came
  // back false with no error at all -- this waits the race out instead.
  await page.waitForFunction(() =>
    document.querySelector(".file-viewer-body").textContent.includes("second line"));
  report.viewerShowsFileContent = (await page.textContent(".file-viewer-body")).includes("second line");
  report.viewerShowsOriginalName = (await page.textContent(".file-viewer-name")).includes("notes.txt");

  // Escape closes ONLY the overlay -- the note modal underneath stays open.
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  report.viewerGoneAfterEscape = (await page.$(".file-viewer-backdrop")) === null;
  report.modalStillOpenAfterViewerEscape = (await page.$("[data-note-modal]")) !== null;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// ----------------------------------------------------------- 3: edit + save
//
// Phase 92: Edit is no longer a context-menu item -- it's a button inside
// the preview overlay's own header, swapping the SAME overlay from the
// rendered view to a highlighted, editable one in place.
{
  const up = await uploadTxt(ORIGINAL_TEXT);
  const note = await openNote("Edit overlay check", `notes: ${up.markdown}`);

  await page.click('[data-note-modal-body] a.note-attachment', { button: "right" });
  await page.waitForSelector(".ctx-menu");
  await page.click(".ctx-menu .ctx-item >> text=Preview");
  await page.waitForSelector(".file-viewer-backdrop");
  await page.waitForFunction(() =>
    document.querySelector(".file-viewer-view").textContent.includes("second line"));

  await page.click("[data-file-edit]");
  await page.waitForSelector(".file-viewer-editwrap:not([hidden])");
  await page.waitForFunction(() =>
    document.querySelector(".file-viewer-edit-overlay").value.includes("second line"));

  report.textareaLoadedRealBytes =
    (await page.inputValue(".file-viewer-edit-overlay")) === ORIGINAL_TEXT;

  // Escape while editing returns to the rendered view -- it does NOT close
  // the overlay (that's what a view-state Escape does, proven in section 2).
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  report.escapeFromEditReturnsToView =
    (await page.$(".file-viewer-backdrop")) !== null &&
    (await page.isHidden(".file-viewer-editwrap"));

  await page.click("[data-file-edit]");
  await page.waitForSelector(".file-viewer-editwrap:not([hidden])");
  await page.waitForFunction(() =>
    document.querySelector(".file-viewer-edit-overlay").value.length > 0);

  await page.fill(".file-viewer-edit-overlay", EDITED_TEXT);
  const oldHref = await page.getAttribute('[data-note-modal-body] a.note-attachment', "href");
  await page.click("[data-file-save]");
  // Save returns to the (now up to date) rendered view rather than closing.
  await page.waitForSelector(".file-viewer-editwrap[hidden]", { state: "attached" });
  await page.waitForTimeout(300);

  const newHref = await page.getAttribute('[data-note-modal-body] a.note-attachment', "href");
  report.hrefChangedAfterSave = newHref !== oldHref;

  const fetched = await (await api.get(BASE + newHref)).text();
  report.newUrlServesEditedText = fetched === EDITED_TEXT;
  report.oldUrlStillServesOriginal = (await (await api.get(BASE + oldHref)).text()) === ORIGINAL_TEXT;

  await page.click(".file-viewer-close");
  await page.waitForTimeout(150);

  // Autosave picked up the repointed href.
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.storedBodyHasNewHref = stored.body.includes(newHref);

  await drop(note);
}

// ------------------------------------------------ 4: download-all-as-zip
{
  const up = await uploadTxt("one file for zipping");
  const note = await openNote("Zip button check", "nothing attached yet");
  // Since v1.43 (slice 17A) the zip control is an item inside the title
  // row's menu, so "visible" means: open the menu, then look. The no-
  // attachment case is pinned on the item's own `hidden` attribute, which
  // notes.js flips on every edit -- a closed menu would read as hidden too
  // and prove nothing.
  await page.click("[data-note-modal-menu-btn]");
  await page.waitForTimeout(150);
  report.zipButtonHiddenWithNoAttachment = await page.locator("[data-note-files-zip]").evaluate((el) => el.hidden);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);

  // Attach for real through the same endpoint the read-only tile's own drop
  // target uses, then reopen -- render() turns stored markdown into a chip
  // the moment a note is opened, which is also what every chip in the
  // sections above relies on, so this section is only proving notes.js's own
  // show/hide wiring and the button's target, not attachment rendering.
  await api.post(BASE + `/ui/notes/${note.id}/attach`, { form: { markdown: up.markdown } });
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), "Zip button check");
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  await page.waitForSelector('[data-note-modal-body] a.note-attachment');
  await page.click("[data-note-modal-menu-btn]");
  await page.waitForTimeout(150);
  report.zipButtonVisibleWithAttachment = await page.locator("[data-note-files-zip]").isVisible();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);

  const zipResp = await api.get(BASE + `/ui/notes/${note.id}/files.zip`);
  report.zipRouteOk = zipResp.ok();
  report.zipContentType = zipResp.headers()["content-type"];

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
