// A note open in two places.
//
// Two real browser contexts against one server, which is as close to "the
// laptop and the phone" as a test gets. Everything here is about the moment
// they disagree:
//
//   * the wall on machine B picks up what machine A wrote, on its own
//   * an idle open note on B follows A's edit
//   * a note being TYPED IN on B is never overwritten -- it is told, and asked
//   * nothing at all is pulled out from under somebody mid-gesture
//
// The last one is why the poller is not simply "swap the wall every 10s".
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_sync.mjs <base-url>");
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

// Two contexts, not two pages: separate cookie jars, so the per-device view
// settings of one cannot reach into the other.
const machineA = await (await browser.newContext()).newPage();
const machineB = await (await browser.newContext()).newPage();

const api = machineA.request;
const report = {};

async function makeNote(title, body) {
  return (await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json());
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

async function openOn(page, title) {
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

// The poller runs on a 10s interval. Everything below waits it out once.
const TICK = 13000;
// The poller takes its baseline on load. Give it a moment to land before
// changing anything, so each case below is testing the poll and not the race
// between the baseline and the write.
const SETTLE = 1500;

// 1 -- the wall follows. B is looking at the list; A writes a new note.
{
  await machineB.goto(BASE + "/notes");
  await machineB.waitForTimeout(SETTLE);
  const seenBefore = await machineB.evaluate(() =>
    document.body.textContent.includes("Written on the other machine"));
  const note = await makeNote("Written on the other machine", "hello from A");
  await machineB.waitForTimeout(TICK);
  report.wallFollowed = {
    before: seenBefore,
    after: await machineB.evaluate(() =>
      document.body.textContent.includes("Written on the other machine")),
  };
  await drop(note);
}

// 2 -- an archived note disappears from B's wall.
//
// This is the case a timestamp alone cannot see: max(updated_at) goes
// BACKWARDS when the most recently touched note is the one that just left, so
// a client watching only for "is this different" reads a deletion as nothing.
// The count in the stamp is what makes it visible.
{
  const note = await makeNote("Doomed note", "about to go");
  await machineB.goto(BASE + "/notes");
  await machineB.waitForTimeout(SETTLE);
  await drop(note);
  await machineB.waitForTimeout(TICK);
  report.deletionFollowed = !(await machineB.evaluate(() =>
    document.body.textContent.includes("Doomed note")));
}

// 3 -- an idle open note follows the other machine.
//
// This case predates collab.js and still passes under it, but the mechanism
// underneath changed. It used to be notes.js's onRemoteChange noticing the
// pulse's stamp moved and, finding nothing to lose, calling reopen() to
// re-fetch the whole modal. Once a note's panel has joined collab
// (panel.dataset.collab === "1"), onRemoteChange stands down on its own
// first line -- see the comment there -- and it is collab's own ~1.2s tick
// that notices the external write (via _fold_external_write on the server)
// and patches the new body in. Slower path, same visible outcome, so the
// assertions below are unchanged; only this comment is new.
{
  const note = await makeNote("Idle open note", "original body");
  await openOn(machineB, "Idle open note");
  await machineB.waitForTimeout(SETTLE);
  // Not focused, nothing typed: B has no work to lose, so it should just show
  // what A wrote rather than asking a question about nothing.
  await machineB.evaluate(() => document.activeElement.blur());
  await api.patch(BASE + `/api/v1/notes/${note.id}`, { data: { body: "rewritten by A" } });
  await machineB.waitForTimeout(TICK + 2000);
  report.idleNoteFollowed = await machineB.evaluate(() => {
    const body = document.querySelector("[data-note-modal-body]");
    return body ? body.textContent.includes("rewritten by A") : null;
  });
  report.idleNoteAskedAnyway = await machineB.evaluate(() =>
    !!document.querySelector("[data-note-conflict]"));
  await drop(note);
}

// 4 -- a note being typed in, and an unrelated external write, both survive.
//
// This case used to be "asked, never overwritten": a single-paragraph note,
// B typed into it, an API PATCH replaced the whole body, and the assertion
// was that B got a conflict bar rather than losing the words to a silent
// overwrite. Collab changes what happens here on purpose -- see collab.py's
// own module docstring on why a line-level three-way merge, guided by
// visible cursors, replaces "ask" for the disjoint case and only falls back
// to asking (lost_base) for the case a merge cannot honestly resolve. A
// single line touched by two different, unrelated rewrites is exactly the
// case merge3 does NOT try to reconcile on its own -- see its own docstring
// on "an overlapping CHANGE to base lines" -- so this case is rebuilt around
// a genuinely DISJOINT edit instead: B types into one paragraph, the API
// write changes a different one it never touched. That is the ordinary shape
// of two people editing the same note, and the bar staying down for it is
// the improvement, not a gap. test_phase60_collab_server.py's lost_base
// tests are where the "still has to ask sometimes" half of this lives now.
{
  const note = await makeNote("Contested note", "line one\n\nline two\n\nline three");
  await openOn(machineB, "Contested note");
  await machineB.waitForTimeout(SETTLE);
  await machineB.click("[data-note-modal-body] > p:first-child");
  await machineB.keyboard.type("EDITED-BY-B ");
  // Collab's own cadence (~1.2s, see collab.js's TICK_MS) rather than the old
  // poller's ten seconds -- long enough for a couple of ticks to land B's
  // edit before anything external happens, so what follows is unambiguously
  // "A wrote after B did" and not a race between the two.
  await machineB.waitForTimeout(3000);

  // An external write shaped the way a reasonable API caller actually
  // behaves: read the current body, change the one line it means to change,
  // write the whole thing back. Line three is a paragraph B's edit never
  // touched, so collab's fold-in of this write (_fold_external_write) sees
  // one hunk on B's side of the note and one on A's, sharing no base line --
  // disjoint, so both survive. Building the patch from a STALE body (the one
  // makeNote returned) instead would make A's write silently revert B's
  // paragraph back to its un-edited text, which is not a bug in collab, it
  // is what "two unrelated edits" stops meaning the moment one of them is
  // computed from data that predates the other.
  const current = (await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json()).body;
  await api.patch(BASE + `/api/v1/notes/${note.id}`, {
    data: { body: current.replace("line three", "line three EDITED-BY-A") },
  });
  await machineB.waitForTimeout(4000);

  report.contested = await machineB.evaluate(() => {
    const body = document.querySelector("[data-note-modal-body]");
    return {
      asked: !!document.querySelector("[data-note-conflict]"),
      keptMyWords: body ? body.textContent.includes("EDITED-BY-B") : null,
      tookTheirs: body ? body.textContent.includes("EDITED-BY-A") : null,
    };
  });
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.contestedStoredHasBoth =
    stored.body.includes("EDITED-BY-B") && stored.body.includes("EDITED-BY-A");
  // "Keep mine" only ever means something once a bar is up. Nothing was
  // asked here -- that is the point of this case now -- so there is nothing
  // to override.
  report.keptMineWon = null;
  await drop(note);
}

// 5 -- nothing moves while the page is being used.
//
// A selection on the wall is the honest version of "mid-gesture": swapping the
// DOM under one loses it, and there is no way to put it back.
{
  const note = await makeNote("Selection guard", "some text to select");
  await machineB.goto(BASE + "/notes");
  await machineB.waitForTimeout(SETTLE);
  await machineB.evaluate(() => {
    const tile = [...document.querySelectorAll(".note-tile")]
      .find((x) => x.textContent.includes("Selection guard"));
    const range = document.createRange();
    range.selectNodeContents(tile);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  });
  const other = await makeNote("Arrived during a selection", "x");
  await machineB.waitForTimeout(TICK);
  report.heldWhileSelecting = !(await machineB.evaluate(() =>
    document.body.textContent.includes("Arrived during a selection")));

  // ...and applied the moment the selection is dropped.
  await machineB.evaluate(() => window.getSelection().removeAllRanges());
  await machineB.mouse.click(5, 5);
  await machineB.waitForTimeout(2500);
  report.appliedAfterSelection = await machineB.evaluate(() =>
    document.body.textContent.includes("Arrived during a selection"));
  await drop(note);
  await drop(other);
}

// 6 -- a hidden tab polls nothing. On a phone this is the difference between a
// dashboard and something that eats the battery in a pocket.
{
  await machineB.goto(BASE + "/notes");
  await machineB.evaluate(() => {
    window.__pulses = 0;
    const real = window.fetch;
    window.fetch = function (url) {
      if (String(url).indexOf("/ui/notes/pulse") !== -1) window.__pulses += 1;
      return real.apply(this, arguments);
    };
    Object.defineProperty(document, "hidden", { value: true, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await machineB.waitForTimeout(TICK + 5000);
  report.pollsWhileHidden = await machineB.evaluate(() => window.__pulses);
}

await browser.close();
console.log(JSON.stringify(report));
