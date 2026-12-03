// Live co-editing, watched from two (then three) real browsers.
//
// check_sync.mjs is the model: real WebKit contexts against one server, no
// mocking of fetch or the DOM. This file is the same idea turned up to
// collab.js's own long-poll cadence: a pull PARKS at the server (see
// app/services/collab.py's handle_sync, `wait: true`) instead of waiting out
// a fixed timer, so a remote edit is expected to show up in roughly the time
// one round trip takes, not on the next tick of a poll. The disjoint case
// below (#2) is where that claim gets measured, not just waited past: it
// polls for convergence instead of sleeping a fixed amount, and reports how
// long it actually took.
//
// One note, seeded with three paragraphs ("alpha", "bravo", "charlie") so
// every case has more than one place to type into -- a single-paragraph note
// cannot tell "disjoint edit" apart from "the same line, contested".
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_collab.mjs <base-url>");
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

// Three contexts: A and B both edit the note; C only ever looks at the wall,
// for the presence-badge case at the end. Separate contexts, not separate
// pages in one context, for the same reason check_sync.mjs uses them --
// separate cookie jars, and here also separate localStorage, which is where
// collab.js's device id lives. Two different devices sharing one
// localStorage would be the one thing that could make this whole file lie.
const pageErrors = [];
function trackErrors(page, label) {
  page.on("pageerror", (err) => pageErrors.push(`${label}: ${err.message}`));
}

const ctxA = await browser.newContext();
const ctxB = await browser.newContext();
const ctxC = await browser.newContext();
const machineA = await ctxA.newPage();
const machineB = await ctxB.newPage();
const machineC = await ctxC.newPage();
trackErrors(machineA, "A");
trackErrors(machineB, "B");
trackErrors(machineC, "C");

const api = machineA.request;
const report = {};

async function makeNote(title, body) {
  return (await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json());
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

// Same device-name trick every case below needs: collab.js reads the
// device-name meta tag LIVE, at the top of every tick's payload build (see
// deviceName() in collab.js) rather than once at load -- so patching the tag
// any time before the note opens is enough, there is no race to win against
// a value collab already cached.
async function setDeviceName(page, name) {
  await page.evaluate((n) => {
    let meta = document.querySelector('meta[name="device-name"]');
    if (!meta) {
      meta = document.createElement("meta");
      meta.name = "device-name";
      document.head.appendChild(meta);
    }
    meta.content = n;
  }, name);
}

// Same shape as check_sync.mjs's openOn -- the data-note-editor-ready marker
// is what says the editor has actually mounted, not just that the modal's
// outer shell arrived. The device name is patched in HERE, after the goto
// and before the click, not by a separate call made before openOn runs --
// goto() is a real navigation and throws away anything evaluate() patched
// into a PREVIOUS document, meta tag included. Patching it on the page
// collab.js is actually about to read from is what makes "lazily, at join
// time" (see collab.js's deviceName()) an honest thing to rely on here.
async function openOn(page, title, deviceName) {
  await page.goto(BASE + "/notes");
  await setDeviceName(page, deviceName);
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

async function bodyText(page) {
  return page.evaluate(() => {
    const el = document.querySelector("[data-note-modal-body]");
    return el ? el.textContent : null;
  });
}

async function storedBody(noteId) {
  return (await (await api.get(BASE + `/api/v1/notes/${noteId}`)).json()).body;
}

// Poll `fn` (an async predicate) every `intervalMs` until it returns
// truthy or `timeoutMs` elapses. Returns the elapsed ms on success, -1 on
// timeout -- -1 rather than throwing, because the disjoint case below wants
// to report a real "it never happened" number to the pytest wrapper rather
// than a stack trace that says the same thing less usefully.
async function pollUntil(fn, timeoutMs, intervalMs) {
  const start = Date.now();
  for (;;) {
    if (await fn()) return Date.now() - start;
    if (Date.now() - start >= timeoutMs) return -1;
    await new Promise((r) => setTimeout(r, intervalMs || 100));
  }
}

// Collab's long-poll design is expected to converge in roughly one round
// trip, not one poller cadence -- these are generous CI margins over that,
// not the target latency itself (the disjoint case reports the actual
// measured number rather than trusting a flat sleep to have been "enough").
const SETTLE = 2000;
// The same-paragraph contest below is the one case that can genuinely ping-
// pong: A's push can rebase B's already-accepted write and vice versa
// before either side's OWN next pull notices and pulls the other's win in.
// Give it extra room over the plain-disjoint SETTLE above.
const CONTEST_SETTLE = 4000;

const note = await makeNote("Collab check", "alpha\n\nbravo\n\ncharlie");

// 1 -- A and B both open the note, each under its own device name.
await openOn(machineA, "Collab check", "Machine A");
await openOn(machineB, "Collab check", "Machine B");

// 2 -- disjoint edits, one paragraph apart, both survive everywhere, and
// FAST: this is the case the whole long-poll redesign is about, so this is
// where latency gets MEASURED (poll every 100ms, capped at 2.5s) rather than
// just waited past with a flat sleep. notes.js's own autosave debounce
// (schedule/flush, 800ms, untouched by this redesign -- see its own
// AUTOSAVE_DELAY) sits in front of collab.js entirely, so the number this
// reports is "keystroke to remote DOM" end to end, not collab.js's own
// budget in isolation.
await machineA.click("[data-note-modal-body] > p:nth-child(1)");
await machineA.keyboard.type("AAA ");
await machineB.click("[data-note-modal-body] > p:nth-child(3)");
await machineB.keyboard.type("BBB ");

const disjointLatencyMs = await pollUntil(async () => {
  const bodyA = await bodyText(machineA);
  const bodyB = await bodyText(machineB);
  return bodyA.includes("AAA") && bodyA.includes("BBB")
    && bodyB.includes("AAA") && bodyB.includes("BBB");
}, 2500, 100);

{
  const bodyA = await bodyText(machineA);
  const bodyB = await bodyText(machineB);
  const stored = await storedBody(note.id);
  report.disjoint = {
    bodyHasBoth: bodyA.includes("AAA") && bodyA.includes("BBB"),
    bodyBHasBoth: bodyB.includes("AAA") && bodyB.includes("BBB"),
    storedHasBoth: stored.includes("AAA") && stored.includes("BBB"),
    latencyMs: disjointLatencyMs,
  };
}

// 3 -- each sees the OTHER one's cursor, labelled with the other's device
// name. Neither should see its own -- the server already excludes self (see
// handle_sync's cursors comprehension), which is what this also proves end
// to end rather than just at the API layer.
{
  const aSeesB = await machineA.evaluate(() =>
    [...document.querySelectorAll(".collab-cursor-name")].some((el) => el.textContent.includes("Machine B")));
  const bSeesA = await machineB.evaluate(() =>
    [...document.querySelectorAll(".collab-cursor-name")].some((el) => el.textContent.includes("Machine A")));
  const aSeesSelf = await machineA.evaluate(() =>
    [...document.querySelectorAll(".collab-cursor-name")].some((el) => el.textContent.includes("Machine A")));
  report.cursors = { aSeesB, bSeesA, aSeesSelf };
}

// 3b -- the bug this whole file was extended for: a remote cursor has to
// show WHERE in a block someone is typing, not just WHICH block, or a
// one-block note reads as "their cursor is always at the beginning of the
// note" no matter how far in they actually are. Machine A moves to the end
// of paragraph 1 (which case 2 already prefixed with "AAA ") and types a
// long single line there, landing A's own caret well past the paragraph's
// left edge. Machine B is the one that has to prove the position -- collab.js
// never paints a device's own cursor, only everyone else's -- by reading
// A's bar's geometry against the block's own bounding box: painted at the
// block level (the pre-fix behaviour) the bar sits at the block's left edge
// no matter what; painted at the character level (the fix) it sits well to
// the right, after a long run of typed text, and is caret-thin rather than
// as tall as the whole paragraph.
await machineA.click("[data-note-modal-body] > p:nth-child(1)");
await machineA.keyboard.press(process.platform === "darwin" ? "Meta+ArrowRight" : "End");
const longTail = " one long unbroken line of freshly typed text meant to push this " +
  "device's caret well past the start of the paragraph so a cursor drawn at " +
  "the BLOCK level and one drawn at the CHARACTER level visibly disagree";
await machineA.keyboard.type(longTail);

let cursorGeometry = null;
const cursorPositionLatencyMs = await pollUntil(async () => {
  const g = await machineB.evaluate(() => {
    const bar = document.querySelector(".collab-cursor-bar");
    const block = document.querySelector("[data-note-modal-body] > p:nth-child(1)");
    if (!bar || !block) return null;
    const barBox = bar.getBoundingClientRect();
    const blockBox = block.getBoundingClientRect();
    return {
      barX: barBox.x, barY: barBox.y, barHeight: barBox.height,
      blockX: blockBox.x, blockHeight: blockBox.height,
    };
  });
  if (!g) return false;
  cursorGeometry = g;
  return g.barX > g.blockX + 100;
}, SETTLE, 100);

report.cursorPosition = {
  latencyMs: cursorPositionLatencyMs,
  geometry: cursorGeometry,
  // Would FAIL against the old block-level paintCursors, which always drew
  // the bar at blockBox.left/blockBox.top/blockBox.height regardless of
  // offset -- barX would equal blockX (not > blockX + 100) and barHeight
  // would equal the whole paragraph's height (not caret-thin). Verified by
  // stashing the collab.js fix and re-running this file: see this repo's
  // commit/PR notes for that before/after run.
  farRight: !!cursorGeometry && cursorGeometry.barX > cursorGeometry.blockX + 100,
  caretThin: !!cursorGeometry && cursorGeometry.barHeight < 40,
};

// 4 -- same paragraph, both typing at once. The one case merge3 does NOT try
// to reconcile on its own -- an overlapping change to the same base lines --
// so the only promise here is CONVERGENCE: both devices land on the same
// body in the end (whichever side's write the server's ring buffer happened
// to see as "mine" last), not that either one's exact words survive. See
// merge3's own docstring on "both changed differently" for the policy this
// is exercising.
// No trailing space on either word: markdown.py's inline text pass collapses
// and trims whitespace (see its `re.sub(r"\s+", " ", text).strip()`), so
// whichever side ends up seeing the OTHER's win by way of a render()+patch
// round trip (see applyRemoteBody in collab.js) would have it trimmed off
// while the side that typed it keeps its own raw, un-round-tripped DOM --
// a real difference in bytes that says nothing about whether the two sides
// agree on what was WRITTEN. Leaving the trailing space in was exactly that
// false positive the first time this case was run.
await machineA.click("[data-note-modal-body] > p:nth-child(2)");
await machineB.click("[data-note-modal-body] > p:nth-child(2)");
await machineA.keyboard.type("FROM-A");
await machineB.keyboard.type("FROM-B");
await machineA.waitForTimeout(CONTEST_SETTLE);

{
  // Compared as serialized MARKDOWN, not raw textContent: patchBody now
  // leaves a block whose markdown already matches untouched, so a side that
  // typed a trailing space keeps its editor-only &nbsp; while the other side
  // has none -- same document, different bytes in the DOM.
  const md = (page) => page.evaluate(() =>
    window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));
  const bodyA = await md(machineA);
  const bodyB = await md(machineB);
  report.contest = { bodyA, bodyB, converged: bodyA === bodyB };
}

// 5 -- an external write (an agent's PATCH, collab knows nothing about it
// until it folds it in) reaches both open editors.
{
  const current = await storedBody(note.id);
  await api.patch(BASE + `/api/v1/notes/${note.id}`, {
    data: { body: current + "\nEXTERNAL-LINE" },
  });
  await machineA.waitForTimeout(SETTLE);
  const bodyA = await bodyText(machineA);
  const bodyB = await bodyText(machineB);
  const stored = await storedBody(note.id);
  report.external = {
    bodyA: bodyA.includes("EXTERNAL-LINE"),
    bodyB: bodyB.includes("EXTERNAL-LINE"),
    stored: stored.includes("EXTERNAL-LINE"),
  };
}

// 6 -- A leaves. A's closing sync pops its cursor and notifies (see
// collab.py's handle_sync) so B's parked pull should see it clear almost at
// once now, not wait out CURSOR_TTL_S (8s) the way a poller would have to --
// polled for, with that 8s kept only as the outer cap in case the notify
// path regresses to the old TTL-only behaviour. B's own editor also has to
// still work -- closing A's tab must not have wedged B's session.
//
// C is brought in here rather than at the very end, and left on /notes
// (never opening the note) for the rest of this file: the owner's complaint
// was specifically about the WALL's "being edited" badge lagging after a
// close, and that needs a device already watching the wall -- with its own
// notes_sync.js poller already primed on this note -- before the close
// happens, or there is nothing to measure a LATENCY against.
await machineC.goto(BASE + "/notes");
await pollUntil(async () => {
  const badge = await machineC.evaluate((id) => {
    const tile = document.getElementById("note-" + id);
    const el = tile ? tile.querySelector(".note-live") : null;
    return el ? el.textContent : null;
  }, note.id);
  return !!(badge && badge.includes("Machine A") && badge.includes("Machine B"));
}, 12000, 200);

await machineA.click("[data-note-modal-close]");
await pollUntil(async () => {
  const n = await machineB.evaluate(() => document.querySelectorAll(".collab-cursor-name").length);
  return n === 0;
}, 9000, 100);
const cursorCount = await machineB.evaluate(() =>
  document.querySelectorAll(".collab-cursor-name").length);
{
  await machineB.click("[data-note-modal-body] > p:nth-child(1)");
  await machineB.keyboard.type(" STILL-WORKS");
  await machineB.waitForTimeout(SETTLE);
  const stored = await storedBody(note.id);
  report.afterClose = {
    cursorCountOnB: cursorCount,
    stillWorks: stored.includes("STILL-WORKS"),
  };
}

// The lag itself. A is still sitting on /notes (openOn never navigated it
// away) with its OWN wall behind the modal it just closed -- collab.js's
// leaveSession now calls notes_sync.js's pulseNow() the moment the closing
// sync resolves (see both files' own comments on why), so A's own tile
// should drop "Machine A" from the badge in roughly one round trip, not
// wait out notes_sync.js's own 10s tick. Polled tightly (50ms) with a 3s cap
// -- generous over a round trip, nowhere near the 10s tick it is meant to
// prove this is NOT waiting out.
const selfClearMs = await pollUntil(async () => {
  const badge = await machineA.evaluate((id) => {
    const tile = document.getElementById("note-" + id);
    const el = tile ? tile.querySelector(".note-live") : null;
    return el ? el.textContent : null;
  }, note.id);
  return !badge || !badge.includes("Machine A");
}, 3000, 50);

// C never had a note open at all -- it only ever watches the wall -- so its
// own picture of A leaving can only ever come from ITS next pulse tick, up
// to notes_sync.js's own POLL_MS (10s) later. This is the number the fix
// does NOT target (the owner's ask was the closing device's own view; see
// this file's header comment and collab.js's own comment on leaveSession),
// reported honestly rather than asserted tight.
const crossDeviceClearMs = await pollUntil(async () => {
  const badge = await machineC.evaluate((id) => {
    const tile = document.getElementById("note-" + id);
    const el = tile ? tile.querySelector(".note-live") : null;
    return el ? el.textContent : null;
  }, note.id);
  return !badge || !badge.includes("Machine A");
}, 11000, 200);

report.presenceClear = { selfClearMs, crossDeviceClearMs };

// 7 -- the wall badge. C still shows Machine B editing -- closing A's tab
// must not have taken B's own presence down with it.
{
  const badge = await machineC.evaluate((id) => {
    const tile = document.getElementById("note-" + id);
    const el = tile ? tile.querySelector(".note-live") : null;
    return el ? el.textContent : null;
  }, note.id);
  report.wallBadge = { text: badge, hasB: !!(badge && badge.includes("Machine B")) };
}

// 8 -- Round 9: "the editing line with the colours floats above the notes
// sometimes." .collab-cursors deliberately covers the whole PANEL rather
// than just the editable body (a name label near the top of a long note has
// to be able to draw above the body's own scrolling clip -- see its own CSS
// comment), and nothing clips it, on purpose, for that same reason. That is
// exactly what let an unclamped bar escape the PANEL entirely: point a
// remote cursor at a paragraph, then scroll that paragraph out of view --
// before the fix, the bar's top/left were computed straight from
// getBoundingClientRect() differences with no floor or ceiling, so a block
// scrolled far above the visible area produced a large NEGATIVE top,
// drawing the bar over the backdrop (or the wall behind it) instead of
// somewhere honest inside the panel that is scrolled to look empty there.
//
// A fresh long note and two fresh devices, kept separate from the shared
// three-paragraph note above: this needs a note tall enough to scroll
// INSIDE the panel, which the earlier cases have no reason to want.
{
  const ctxD = await browser.newContext();
  const ctxE = await browser.newContext();
  const machineD = await ctxD.newPage();
  const machineE = await ctxE.newPage();
  trackErrors(machineD, "D");
  trackErrors(machineE, "E");

  const longBody = Array.from({ length: 40 }, (_, i) => `Paragraph ${i + 1}.`).join("\n\n");
  const longNote = await makeNote("Collab overlay bounds check", longBody);

  await openOn(machineD, "Collab overlay bounds check", "Machine D");
  await openOn(machineE, "Collab overlay bounds check", "Machine E");

  // D's cursor goes to the LAST paragraph -- far below the panel's own
  // visible height in a 40-paragraph note. E stays scrolled to the TOP
  // (where it opened), so D's own block sits well OUTSIDE E's visible
  // area -- exactly the shape that produced an unclamped top before the
  // fix (the block's real bounding rect is hundreds of pixels below the
  // panel, computed relative to a panel that never moves).
  await machineD.click("[data-note-modal-body] > p:nth-last-child(1)");

  await pollUntil(async () => machineE.evaluate(() =>
    !!document.querySelector(".collab-cursor-bar")), SETTLE, 100);
  // A beat for paintCursors's own repaint of this tick's cursor list.
  await machineE.waitForTimeout(300);

  const geometry = await machineE.evaluate(() => {
    const bar = document.querySelector(".collab-cursor-bar");
    const panel = document.querySelector(".note-modal-panel");
    if (!bar || !panel) return null;
    const barBox = bar.getBoundingClientRect();
    const panelBox = panel.getBoundingClientRect();
    return {
      barTop: barBox.top, barBottom: barBox.bottom,
      barLeft: barBox.left, barRight: barBox.right,
      panelTop: panelBox.top, panelBottom: panelBox.bottom,
      panelLeft: panelBox.left, panelRight: panelBox.right,
      display: getComputedStyle(bar).display,
    };
  });

  function withinPanel(g) {
    return !g || g.display === "none" || (
      g.barTop >= g.panelTop - 1 && g.barBottom <= g.panelBottom + 1 &&
      g.barLeft >= g.panelLeft - 1 && g.barRight <= g.panelRight + 1
    );
  }

  report.overlayBounds = geometry && {
    // A generous 1px allowance for sub-pixel rounding, not for a real
    // escape -- the clamp in collab.js's paintCursors is meant to be exact.
    withinPanelVertically: geometry.display === "none" ||
      (geometry.barTop >= geometry.panelTop - 1 && geometry.barBottom <= geometry.panelBottom + 1),
    withinPanelHorizontally: geometry.display === "none" ||
      (geometry.barLeft >= geometry.panelLeft - 1 && geometry.barRight <= geometry.panelRight + 1),
    geometry,
  };

  // "browse-mode/scroll repositioning can't fling bars beyond panel bounds"
  // -- scroll E's own body aggressively (bottom, top, bottom, a jump to the
  // middle) and re-measure after each jump. repositionCursors replays the
  // same last-known cursor list against fresh DOM geometry on every one of
  // these, which is exactly the code path the clamp lives in.
  const scrollGeometries = [];
  for (const frac of [1, 0, 0.5, 1, 0]) {
    await machineE.evaluate((f) => {
      const scroller = document.querySelector("[data-note-modal-scroll]");
      const el = (scroller && getComputedStyle(scroller).display !== "contents")
        ? scroller : document.querySelector(".note-modal-body");
      el.scrollTop = Math.round(el.scrollHeight * f);
    }, frac);
    await machineE.waitForTimeout(120);
    scrollGeometries.push(await machineE.evaluate(() => {
      const bar = document.querySelector(".collab-cursor-bar");
      const panel = document.querySelector(".note-modal-panel");
      if (!bar || !panel) return null;
      const barBox = bar.getBoundingClientRect();
      const panelBox = panel.getBoundingClientRect();
      return {
        barTop: barBox.top, barBottom: barBox.bottom,
        barLeft: barBox.left, barRight: barBox.right,
        panelTop: panelBox.top, panelBottom: panelBox.bottom,
        panelLeft: panelBox.left, panelRight: panelBox.right,
        display: getComputedStyle(bar).display,
      };
    }));
  }
  report.overlayBoundsUnderScroll = {
    allWithinPanel: scrollGeometries.every(withinPanel),
    geometries: scrollGeometries,
  };

  // "close/switch panels" -- closing E's own panel must take the overlay
  // with it (collab.js's leaveSession removes cursorsEl on
  // lifedash:modal-gone), not leave a bar an emptied panel can no longer
  // account for sitting loose in the document.
  await machineE.click("[data-note-modal-close]");
  await machineE.waitForTimeout(200);
  report.overlayGoneAfterClose = await machineE.evaluate(() =>
    document.querySelectorAll(".collab-cursor-bar").length === 0);

  await drop(longNote);
  await ctxD.close();
  await ctxE.close();
}

report.pageErrors = pageErrors;

await drop(note);
await browser.close();
console.log(JSON.stringify(report));
