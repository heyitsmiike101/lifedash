// End-to-end test of the hidden tag feature through the UI.
//
// This script seeds two notes (one to hide, one as a control), opens /settings,
// clicks a suggested tag chip to hide it, saves, and verifies the note vanishes
// from all surfaces (wall, homepage, search) while remaining accessible via the
// direct tag or note id links.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_hidden_tags.mjs <base-url>");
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

const report = {
  initiallyBothVisible: false,
  hiddenNoteOnWall: null,
  visibleNoteOnWall: null,
  hiddenNoteOnHome: null,
  visibleNoteOnHome: null,
  hiddenNoteInSearch: null,
  hiddenNoteViaTag: null,
  backAfterUnhide: null,
  pageErrors: [],
};

page.on("pageerror", (err) => {
  report.pageErrors.push(err.toString());
});

try {
  // Create two notes: one to hide, one visible
  const hidden = await (await page.request.post(BASE + "/api/v1/notes",
    { data: { title: "Hide me", body: "secret stuff", tags: ["hidemedemo"] } })).json();
  const visible = await (await page.request.post(BASE + "/api/v1/notes",
    { data: { title: "Keep me", body: "visible content", tags: ["work"] } })).json();

  // Verify both are visible initially
  await page.goto(BASE + "/notes");
  let html = await page.content();
  report.initiallyBothVisible = html.includes("Hide me") && html.includes("Keep me");

  // Go to settings
  await page.goto(BASE + "/settings");
  await page.waitForLoadState("networkidle");

  // The tag field moved into the "This device" tab (Settings now has Global
  // and This device across the top -- see settings.html's own note on the
  // split). It's hidden by default until the tab is clicked, so a suggestion
  // chip inside it is not yet visible to Playwright.
  await page.click('[data-tab-btn="device"]');

  // Find and click the hidemedemo chip in the suggest row
  // The macro renders [data-tag-suggestion="hidemedemo"] on the button
  const chip = await page.$('[data-tag-suggestion="hidemedemo"]');
  if (!chip) {
    throw new Error("Suggestion chip not found for hidemedemo tag");
  }
  await chip.click();

  // Wait a moment for the tag widget to process the click
  await page.waitForTimeout(200);

  // Submit the form
  await page.click('form:has([data-tag-input]) button[type=submit]');

  // Wait for the response and navigation
  try {
    await page.waitForNavigation({ waitUntil: "networkidle" });
  } catch (e) {
    // Navigation might not happen if htmx doesn't redirect, just wait a bit
    await page.waitForTimeout(500);
  }

  // Verify: go to /notes wall and check visibility
  await page.goto(BASE + "/notes");
  html = await page.content();
  report.hiddenNoteOnWall = !html.includes("Hide me");
  report.visibleNoteOnWall = html.includes("Keep me");

  // Verify: go to homepage and check the recent notes
  await page.goto(BASE + "/");
  html = await page.content();
  report.hiddenNoteOnHome = !html.includes("Hide me");
  report.visibleNoteOnHome = html.includes("Keep me");

  // Verify: search for the hidden note's content
  await page.goto(BASE + "/ui/search?q=secret");
  html = await page.content();
  report.hiddenNoteInSearch = !html.includes("Hide me") && !html.includes("secret stuff");

  // Verify: open the note by tag (the escape hatch)
  await page.goto(BASE + "/notes?tag=hidemedemo");
  html = await page.content();
  report.hiddenNoteViaTag = html.includes("Hide me");

  // And back again: hiding must be as reversible as it was easy. The applied
  // tag renders as an ACTIVE chip in the same field; clicking it toggles it
  // off, saving puts the note back on the wall.
  await page.goto(BASE + "/settings");
  await page.waitForLoadState("networkidle");
  await page.click('[data-tab-btn="device"]');
  // The submit selectors above and below are scoped to the form that OWNS
  // the tag field (form:has([data-tag-input])), not the first .settings-form
  // on the page -- the weather-basins form (v1.26) legitimately joined the
  // page ahead of this one, and the unscoped selector quietly saved BASINS
  // while the hidden-tags edit was thrown away. The app was fine; this check
  // was clicking the wrong Save.
  const active = await page.$('[data-tag-chips] .tag-chip.is-active');
  if (!active) throw new Error("no active chip to unhide with");
  await active.click();
  await page.waitForTimeout(200);
  await page.click('form:has([data-tag-input]) button[type=submit]');
  try {
    await page.waitForNavigation({ waitUntil: "networkidle" });
  } catch (e) {
    await page.waitForTimeout(500);
  }
  await page.goto(BASE + "/notes");
  html = await page.content();
  report.backAfterUnhide = html.includes("Hide me");

} catch (err) {
  console.error("Error during test: " + err.message);
  process.exit(1);
} finally {
  await browser.close();
}

console.log(JSON.stringify(report));
