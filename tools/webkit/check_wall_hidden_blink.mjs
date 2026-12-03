// Phase 97: "The preview window keeps blinking with hidden notes on a
// machine that hides certain tags."
//
// A MutationObserver watching #notes-wall from the moment the page loads,
// across a real pulse-triggered refresh cycle (the poller is a real 10s
// setInterval here, not mocked) -- so this catches a hidden note's title
// appearing and vanishing again just as surely as it would catch one that
// stayed. A plain "is it in the final HTML" check cannot tell a blink from a
// note that was never there; this can.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_wall_hidden_blink.mjs <base-url>");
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

const context = await browser.newContext();
const page = await context.newPage();
const api = page.request;

const MARKER = "SHOULD-NEVER-BE-SEEN-" + Date.now();
const report = { observedAppearance: false, finalHtmlHasIt: null, pageErrors: [] };
page.on("pageerror", (err) => report.pageErrors.push(err.toString()));

try {
  // This device hides #blinktest.
  const saved = await page.request.post(BASE + "/ui/settings/device", {
    form: { hidden_sections: [], hidden_note_tags: "blinktest" },
  });
  if (!saved.ok()) throw new Error("could not save device view: " + saved.status());

  // A control note (visible) so the wall is not empty and a real refresh
  // actually has something to redraw.
  await api.post(BASE + "/api/v1/notes", { data: { title: "control", body: "visible note" } });

  await page.goto(BASE + "/notes");

  // Watch from before the hidden note is even created: an observer wired up
  // after the fact could miss an appearance that happened between page load
  // and the observer attaching.
  await page.evaluate((marker) => {
    window.__seen = false;
    const wall = document.getElementById("notes-wall");
    const mo = new MutationObserver(() => {
      if (wall.textContent.indexOf(marker) !== -1) window.__seen = true;
    });
    mo.observe(wall, { childList: true, subtree: true, characterData: true });
    window.__mo = mo;
  }, MARKER);

  // Create the hidden note AFTER the observer is armed, then again partway
  // through so at least one real 10s pulse tick has something new to find on
  // both passes.
  await api.post(BASE + "/api/v1/notes", {
    data: { title: MARKER, body: "secret", tags: ["blinktest"] },
  });
  await page.waitForTimeout(6000);
  await api.post(BASE + "/api/v1/notes", {
    data: { title: MARKER + "-2", body: "secret again", tags: ["blinktest"] },
  });
  await page.waitForTimeout(7000);   // past a second poll tick

  report.observedAppearance = await page.evaluate(() => window.__seen);
  report.finalHtmlHasIt = (await page.content()).includes(MARKER);
} catch (err) {
  console.error("Error during test: " + err.message);
  process.exit(1);
} finally {
  await browser.close();
}

console.log(JSON.stringify(report));
