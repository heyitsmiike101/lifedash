// Phase 76: click an inline image in the open note editor to view it large,
// and a quiet Duplicate button beside Delete.
//
// Three things only a real browser can answer: does the lightbox overlay
// actually sit above the note modal (which stays open behind it) rather than
// replacing it, does Escape close only the topmost thing open, and does
// clicking Duplicate really land on a new note whose title says so.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_lightbox.mjs <base-url>");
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

// A minimal valid 1x1 PNG -- real bytes, not a stub, so the upload route's
// own is_image() check (content-type, not filename) actually takes the image
// branch and hands back an ![alt](url) markdown image the same way a real
// photo would.
const PNG_1PX = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
  "base64",
);

async function uploadPng(name) {
  const up = await (await api.post(BASE + "/ui/notes/upload", {
    multipart: {
      file: { name, mimeType: "image/png", buffer: PNG_1PX },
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

// ------------------------------------------------------- 1: single image
{
  const up = await uploadPng("photo.png");
  const note = await openNote("Lightbox single check", up.markdown);

  await page.click('[data-note-modal-body] img');
  await page.waitForSelector(".lightbox-backdrop");

  const lbZ = await page.evaluate(() =>
    parseInt(getComputedStyle(document.querySelector(".lightbox-backdrop")).zIndex, 10));
  const modalZ = await page.evaluate(() =>
    parseInt(getComputedStyle(document.querySelector(".note-modal-backdrop")).zIndex, 10));
  report.lightboxAboveModal = lbZ > modalZ;
  report.modalStillOpenBehindLightbox = (await page.$("[data-note-modal]")) !== null;

  const src = await page.getAttribute(".lightbox-img", "src");
  report.lightboxImageSrcMatches = typeof src === "string" && src.includes("/media/");

  // One image: the chevrons stay off screen, nothing to step between.
  report.chevronsHiddenForOneImage =
    await page.locator(".lightbox-prev").isHidden() && await page.locator(".lightbox-next").isHidden();

  // Escape closes ONLY the lightbox -- the note modal underneath stays open.
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  report.lightboxGoneAfterEscape = (await page.$(".lightbox-backdrop")) === null;
  report.modalStillOpenAfterLightboxEscape = (await page.$("[data-note-modal]")) !== null;

  // Reopen, then dismiss by clicking the backdrop instead.
  await page.click('[data-note-modal-body] img');
  await page.waitForSelector(".lightbox-backdrop");
  await page.mouse.click(10, 10);
  await page.waitForTimeout(150);
  report.lightboxGoneAfterBackdropClick = (await page.$(".lightbox-backdrop")) === null;

  // And the close button.
  await page.click('[data-note-modal-body] img');
  await page.waitForSelector(".lightbox-backdrop");
  await page.click(".lightbox-close");
  await page.waitForTimeout(150);
  report.lightboxGoneAfterCloseButton = (await page.$(".lightbox-backdrop")) === null;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// ----------------------------------------------------- 2: several images
{
  const first = await uploadPng("first.png");
  const second = await uploadPng("second.png");
  const note = await openNote(
    "Lightbox multi check", `${first.markdown}\n\n${second.markdown}`,
  );

  const imgs = page.locator('[data-note-modal-body] img');
  await imgs.nth(0).click();
  await page.waitForSelector(".lightbox-backdrop");
  report.chevronsVisibleForTwoImages =
    await page.locator(".lightbox-prev").isVisible() && await page.locator(".lightbox-next").isVisible();

  const firstCaption = await page.textContent(".lightbox-caption");
  await page.click(".lightbox-next");
  await page.waitForTimeout(100);
  const secondCaption = await page.textContent(".lightbox-caption");
  report.nextChevronAdvancesToSecondImage = firstCaption !== secondCaption;

  // Arrow keys do the same job as the on-screen chevrons.
  await page.keyboard.press("ArrowLeft");
  await page.waitForTimeout(100);
  const backToFirst = await page.textContent(".lightbox-caption");
  report.arrowKeyStepsBackToFirstImage = backToFirst === firstCaption;

  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// -------------------------------------------------------------- 3: duplicate
{
  const note = await openNote("Duplicate source note", "the body worth copying");

  const before = await page.evaluate(() =>
    document.querySelector("[data-note-modal-duplicate]").disabled);
  report.duplicateButtonStartsEnabled = before === false;

  await page.click("[data-note-modal-duplicate]");
  // Navigation replaces the whole modal (a fresh /notes?note= page load), so
  // wait for a modal whose title says Copy rather than for any specific
  // element to detach.
  await page.waitForFunction(() => {
    const t = document.querySelector("[data-note-modal-title]");
    return t && t.value.startsWith("Copy of");
  }, { timeout: 15000 });

  report.duplicateLandsOnACopy =
    (await page.inputValue("[data-note-modal-title]")).startsWith("Copy of");
  report.duplicateKeptTheBody =
    (await page.textContent("[data-note-modal-body]")).includes("the body worth copying");

  const copyId = await page.evaluate(() =>
    document.querySelector(".note-modal-panel").dataset.noteId);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
  await drop({ id: copyId });
}

// ------------------------------------------ 4: a drag ending on the backdrop
//
// Phase 82: the same "text selection let go past the edge closes the whole
// thing" bug as the note modal's backdrop, on the lightbox's own backdrop.
// A gesture that starts on the image and ends on the backdrop must not
// close it; a plain click on the backdrop still does.
{
  const up = await uploadPng("drag-check.png");
  const note = await openNote("Lightbox drag check", up.markdown);

  await page.click('[data-note-modal-body] img');
  await page.waitForSelector(".lightbox-backdrop");
  // The frame, not the 1x1 test image itself -- a real photo has room to
  // press down on, but this PNG is a single pixel and its own bounding box
  // is too small to reliably start a drag from.
  const frame = await page.$(".lightbox-frame");
  const box = await frame.boundingBox();

  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(10, 10, { steps: 10 });   // off the image, onto the backdrop
  await page.mouse.up();
  await page.waitForTimeout(150);
  report.lightboxStaysOpenAfterDragToBackdrop = (await page.$(".lightbox-backdrop")) !== null;

  await page.mouse.click(10, 10);
  await page.waitForTimeout(150);
  report.lightboxClosesOnRealBackdropClick = (await page.$(".lightbox-backdrop")) === null;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
