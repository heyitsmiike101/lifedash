// Phase 86: split view. Two notes open side by side, sharing one backdrop,
// each an independent instance of the same editor machinery a single full
// note already uses.
//
// Only a real browser can answer the questions that matter here: does the
// wall's own right-click menu actually show up (and stay gone on a phone),
// do two editors really lay out side by side rather than one covering the
// other, does typing into BOTH survive a reload, and -- the owner's whole
// point -- do Escape and a backdrop click truly do NOTHING while split is
// active, with only each panel's own Close button able to end it.
//
// The FIRST open (onto a fully visible wall) goes through a real right-click
// and a real menu-item click, proving the menu itself renders correctly and
// is desktop-gated. Once one note is open, its panel can cover part of the
// wall (masonry does not know or care about split state, and a tile that
// happens to land under the open panel is genuinely, correctly unreachable
// to a right-click -- that is not a bug this file needs to chase); the
// SECOND open and every re-open after it therefore call
// window.lifedashNotes.openSplit directly, which is the exact function the
// wall's own menu item calls, just without depending on where masonry put a
// tile this run.
//
// Reports JSON on stdout; the pytest wrapper (test_phase86_split_view.py)
// owns the assertions. Exit codes: 0 report produced; 2 environment missing
// (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_split.mjs <base-url>");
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

async function createNote(api, title, body) {
  return (await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json());
}

const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 } });
const page = await ctx.newPage();
const api = page.request;

const noteA = await createNote(api, "Split check A " + Date.now(), "seed A");
const noteB = await createNote(api, "Split check B " + Date.now(), "seed B");

await page.goto(BASE + "/notes");

const viewportMid = 1400 / 2;

async function waitForPanel(noteId) {
  await page.waitForFunction(
    (id) => {
      const b = document.querySelector('.note-modal-panel[data-note-id="' + id + '"] [data-note-modal-body]');
      return b && b.dataset.noteEditorReady === "1";
    },
    noteId,
    { timeout: 15000 },
  );
}

function openViaJs(noteId, side) {
  return page.evaluate(
    ([id, s]) => window.lifedashNotes.openSplit(String(id), s),
    [noteId, side],
  );
}

// -------------------------------------------- right-click shows the menu

const tileA = page.locator(".note-tile", { hasText: "Split check A" }).first();
const boxA = await tileA.boundingBox();
await page.mouse.click(boxA.x + 20, boxA.y + 20, { button: "right" });
await page.waitForSelector(".ctx-menu:not([hidden])", { timeout: 5000 });
const menuText = await page.locator(".ctx-menu:not([hidden])").innerText();
report.rightClickShowsOpenLeftRight =
  menuText.includes("Open") && menuText.includes("Open on left") && menuText.includes("Open on right");

// Actually use it: open A on the left, through the real menu.
await page.locator(".ctx-menu:not([hidden]) .ctx-item", { hasText: "Open on left" }).click();
await waitForPanel(noteA.id);

// ------------------------------------------------------------ browse mode
//
// Exactly one panel open (A, left): the wall should reflow into the free
// RIGHT half rather than sit dimmed and covered underneath it.
const wallBoxBrowsing = await page.locator("#notes-wall").boundingBox();
report.wallReflowsToFreeHalfInBrowseMode =
  !!wallBoxBrowsing && wallBoxBrowsing.x >= viewportMid - 4;

// The wall in the free half must actually SCROLL -- the page lock a split
// backdrop takes for the two-panel case froze the body in browse mode too
// (body position:fixed), which read as "notes aren't scrollable when one is
// open on the left." Browse mode now releases the lock; two panels re-take
// it, asserted below with the two-panel leg.
report.bodyNotLockedInBrowseMode =
  (await page.evaluate(() => document.body.style.position)) !== "fixed";

const tileB = page.locator(".note-tile", { hasText: "Split check B" }).first();
const tileBBox = await tileB.boundingBox();
report.browseTileVisibleInFreeHalf =
  !!tileBBox && tileBBox.x >= viewportMid - 4;

// A plain click on a tile while browsing opens it in the free slot, not
// full -- that is the whole point of browsing while one note is open. A
// real mouse click (not the .click() API, which skips hit-testing) also
// proves the tile is genuinely clickable there, not just visible under a
// pointer-events:none dimmer.
await page.mouse.click(tileBBox.x + tileBBox.width / 2, tileBBox.y + tileBBox.height / 2);
await waitForPanel(noteB.id);
report.plainClickInBrowseModeOpenedInFreeSlot =
  (await page.locator('.note-modal-panel[data-note-id="' + noteB.id + '"]').count()) === 1;

// Two panels now: today's fully-covered behaviour, wall no longer reflowed.
const mainClassesTwoPanels = await page.evaluate(() => document.querySelector(".main").className);
report.wallHidesWithTwoPanelsOpen =
  !mainClassesTwoPanels.includes("is-notes-browse-left")
  && !mainClassesTwoPanels.includes("is-notes-browse-right");
report.bodyLockedWithTwoPanels =
  (await page.evaluate(() => document.body.style.position)) === "fixed";

// ------------------------------------------------------ side by side

const panelA = page.locator('.note-modal-panel[data-note-id="' + noteA.id + '"]');
const panelB = page.locator('.note-modal-panel[data-note-id="' + noteB.id + '"]');
const rectA = await panelA.boundingBox();
const rectB = await panelB.boundingBox();
report.bothPanelsSideBySide = !!(
  rectA && rectB
  && rectA.x + rectA.width <= viewportMid + 4
  && rectB.x >= viewportMid - 4
);

// ------------------------------------------------------- type into both

const TEXT_A = "typed into the left panel";
const TEXT_B = "typed into the right panel";
await panelA.locator("[data-note-modal-body]").click();
await page.keyboard.type(TEXT_A);
await panelB.locator("[data-note-modal-body]").click();
await page.keyboard.type(TEXT_B);
// Autosave debounces at 800ms, then makes its own round trip to /edit -- a
// flat sleep here is a guess at both together, and "autosave really landed"
// below reads the API back, so a slow save on a loaded host can outrun the
// guess exactly the way it did in test_phase105_editor_round9.py before this
// same fix. notes.js stamps each panel's own `data-save-state` "pending"
// while a write is scheduled or in flight and "saved" only once it has
// actually landed -- waiting on BOTH panels for that is provable, not timed.
//
// A dense-enough burst of local edits can also run collab.js's own
// base-version tracking out ahead of a prior push's answer (see
// check_subbullet_flatten.mjs's own long comment on "lost_base") -- one
// typed word per panel here is nowhere near as dense as that check's five
// edits in under 300ms, but clicking through a same-tab "conflict" is the
// same honest, cheap recovery either way, so both wait the same way.
async function waitUntilSaved(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const state = await page.evaluate(() => ({
      allSaved: [...document.querySelectorAll(".note-modal-panel")]
        .every((p) => p.dataset.saveState === "saved"),
      conflictButtons: document.querySelectorAll("[data-conflict-mine]").length,
    }));
    if (state.allSaved) return;
    if (state.conflictButtons) {
      for (const btn of await page.locator("[data-conflict-mine]").all()) await btn.click();
    }
    await page.waitForTimeout(100);
  }
  throw new Error("save never completed within " + timeoutMs + "ms");
}
await waitUntilSaved(8000);

// --------------------------------------- Escape and backdrop close nothing

await page.keyboard.press("Escape");
await page.waitForTimeout(300);
const stillBothAfterEscape =
  (await panelA.count()) === 1 && (await panelB.count()) === 1;

// A click on the gap between the two slots -- backdrop, not either panel.
await page.mouse.click(viewportMid, 5);
await page.waitForTimeout(300);
const stillBothAfterBackdrop =
  (await panelA.count()) === 1 && (await panelB.count()) === 1;

report.escapeClosedNothing = stillBothAfterEscape;
report.backdropClickClosedNothing = stillBothAfterBackdrop;

// ------------------------------------------------- autosave really landed

await page.reload();
const afterReloadA = await (await api.get(BASE + "/api/v1/notes/" + noteA.id)).json();
const afterReloadB = await (await api.get(BASE + "/api/v1/notes/" + noteB.id)).json();
report.bothAutosavesPersisted =
  afterReloadA.body.includes(TEXT_A) && afterReloadB.body.includes(TEXT_B);

// ------------------------------------------------- reopen split for the rest

await openViaJs(noteA.id, "left");
await waitForPanel(noteA.id);
await openViaJs(noteB.id, "right");
await waitForPanel(noteB.id);

// ---------------------------------------- each Close closes only its own

await page.locator('.note-modal-panel[data-note-id="' + noteA.id + '"] [data-note-modal-close]').click();
await page.waitForTimeout(500);
report.closeButtonClosedOnlyItsOwnPanel =
  (await page.locator('.note-modal-panel[data-note-id="' + noteA.id + '"]').count()) === 0
  && (await page.locator('.note-modal-panel[data-note-id="' + noteB.id + '"]').count()) === 1;

// -------------------------------------- browse mode returns when one closes
//
// Only B remains, on the right -- the free half is now the LEFT one, next
// to the fixed sidebar (see app.css's own comment on why that half doesn't
// start at the viewport edge).
const mainClassesBRemains = await page.evaluate(() => document.querySelector(".main").className);
const wallBoxOneLeft = await page.locator("#notes-wall").boundingBox();
report.browseModeReturnsWhenOnePanelCloses =
  mainClassesBRemains.includes("is-notes-browse-left")
  && !!wallBoxOneLeft
  && wallBoxOneLeft.x + wallBoxOneLeft.width <= viewportMid + 4;

// Close the last one too -- full-width wall, no browse classes at all.
await page.locator('.note-modal-panel[data-note-id="' + noteB.id + '"] [data-note-modal-close]').click();
await page.waitForTimeout(500);
const mainClassesNone = await page.evaluate(() => document.querySelector(".main").className);
const wallBoxFull = await page.locator("#notes-wall").boundingBox();
report.wallReturnsToFullWidthWhenLastPanelCloses =
  !mainClassesNone.includes("is-notes-browse-left")
  && !mainClassesNone.includes("is-notes-browse-right")
  && !!wallBoxFull
  && wallBoxFull.width > 1000;

// ------------------------------------------------------- "Open full"

// Put A back on the left, real right-click on ITS OWN HEADER this time --
// the in-panel menu, not the wall's.
await openViaJs(noteA.id, "left");
await waitForPanel(noteA.id);

// Slice 17A folded the old standalone header into the title row
// (.note-modal-titlebar): title input, the "..." menu button and Close,
// with nothing else. The panel's own context menu is excluded over the
// title input (an editable field, same rule as the note body), so this
// clicks the small gap between the title input and the menu button rather
// than the row's own centre, which the title input's full-width flex now
// covers.
const titleA = page.locator('.note-modal-panel[data-note-id="' + noteA.id + '"] .note-modal-title');
const titleBoxA = await titleA.boundingBox();
await page.mouse.click(titleBoxA.x + titleBoxA.width + 5, titleBoxA.y + titleBoxA.height / 2, { button: "right" });
await page.waitForSelector(".ctx-menu:not([hidden])");
const panelMenuText = await page.locator(".ctx-menu:not([hidden])").innerText();
report.panelMenuOffersLeftRightFull =
  panelMenuText.includes("Open on left")
  && panelMenuText.includes("Open on right")
  && panelMenuText.includes("Open full");
await page.locator(".ctx-menu:not([hidden]) .ctx-item", { hasText: "Open full" }).click();
await page.waitForTimeout(500);

report.openFullClosedTheOther =
  (await page.locator('.note-modal-panel[data-note-id="' + noteA.id + '"]').count()) === 1
  && (await page.locator('.note-modal-panel[data-note-id="' + noteB.id + '"]').count()) === 0
  && (await page.locator(".note-modal-backdrop.is-split").count()) === 0;

// Escape closes the (now full, not split) note normally, cleaning up.
await page.keyboard.press("Escape");
await page.waitForSelector(".note-modal-panel", { state: "detached", timeout: 10000 }).catch(() => {});

// ------------------------------------------------------------------- cleanup

await api.delete(BASE + "/api/v1/notes/" + noteA.id);
await api.delete(BASE + "/api/v1/notes/" + noteB.id);
await ctx.close();

// ----------------------------------------------------- no menu on a phone

const phoneCtx = await browser.newContext({ viewport: { width: 375, height: 812 } });
const phonePage = await phoneCtx.newPage();
const phoneApi = phonePage.request;
const notePhone = await createNote(phoneApi, "Split check phone " + Date.now(), "seed phone");
await phonePage.goto(BASE + "/notes");
const phoneTile = phonePage.locator(".note-tile", { hasText: "Split check phone" }).first();
const phoneBox = await phoneTile.boundingBox();
await phonePage.mouse.click(phoneBox.x + 20, phoneBox.y + 20, { button: "right" });
await phonePage.waitForTimeout(300);
report.noMenuOnPhone = (await phonePage.locator(".ctx-menu:not([hidden])").count()) === 0;
await phoneApi.delete(BASE + "/api/v1/notes/" + notePhone.id);
await phoneCtx.close();

await browser.close();
console.log(JSON.stringify(report));
