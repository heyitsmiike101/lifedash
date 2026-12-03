// Accessibility pass (slice 1B): does Tab actually stay inside the open note
// modal, and does closing it hand focus back to whatever opened it. Both are
// real-browser questions -- app.js's focus trap (see its own comment there)
// reacts to DOM mutations and keyboard events neither jsdom nor a plain
// pytest assertion on the HTML can exercise.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_a11y.mjs <base-url>");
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

await page.goto(BASE + "/notes");

// The opener: "Start a note" is the first focusable thing on a fresh /notes
// page, and it is exactly the element the trap should hand focus back to.
await page.focus("[data-notes-start]");
await page.click("[data-notes-start]");
await page.waitForFunction(() => {
  const b = document.querySelector("[data-note-modal-body]");
  return b && b.dataset.noteEditorReady === "1";
}, { timeout: 15000 });

report.focusLandedInsideModalOnOpen = await page.evaluate(() => {
  const modal = document.querySelector("[data-focus-trap]");
  return !!modal && modal.contains(document.activeElement);
});

// Tab all the way around a real, finite loop: if the trap were absent, this
// many Tabs from inside a panel this size would walk focus out into the
// sidebar behind it. 40 is comfortably more than the toolbar + fields this
// modal has; if a future toolbar addition ever exceeds it, this loop just
// keeps proving the same thing on one more lap.
let leftTheModal = false;
for (let i = 0; i < 40; i++) {
  await page.keyboard.press("Tab");
  const inside = await page.evaluate(() => {
    const modal = document.querySelector("[data-focus-trap]");
    return !!modal && modal.contains(document.activeElement);
  });
  if (!inside) { leftTheModal = true; break; }
}
report.tabNeverLeftTheModal = !leftTheModal;

// Shift+Tab off the first focusable should wrap to the last one, not escape
// backwards either.
await page.evaluate(() => {
  const modal = document.querySelector("[data-focus-trap]");
  const items = modal.querySelectorAll(
    'a[href], button:not([disabled]), textarea:not([disabled]), ' +
    'input:not([disabled]):not([type="hidden"]), select:not([disabled]), ' +
    '[tabindex]:not([tabindex="-1"]), [contenteditable="true"]'
  );
  items[0].focus();
});
await page.keyboard.press("Shift+Tab");
report.shiftTabFromFirstWrappedToLast = await page.evaluate(() => {
  const modal = document.querySelector("[data-focus-trap]");
  return !!modal && modal.contains(document.activeElement);
});

// Close and check focus returned to the opener.
await page.click("[data-note-modal-close]");
await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 10000 });
report.focusReturnedToOpenerOnClose = await page.evaluate(
  () => document.activeElement === document.querySelector("[data-notes-start]")
);

await browser.close();
console.log(JSON.stringify(report));
