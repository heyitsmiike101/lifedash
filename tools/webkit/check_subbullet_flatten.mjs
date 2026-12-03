// Repro for the owner's report: "When I delete a primary bullet below a
// subbullet it moves the cursor to the closest upward primary bullet. then
// when I try to make a new subbullet it makes all the subbullets a primary
// bullet."
//
// Steps, exactly as reported: list = [A (with sub a1, a2), B]; delete B
// (backspace it empty, then again -- the second press is what removes the
// now-empty item, see removeEmptyListItem in notes.js); the caret lands at
// the end of A's own text (correct: that IS the boundary right before A's
// nested a1/a2 sublist, which is where a caret belongs when an item HAS a
// nested sublist). Press Enter, then Tab to make a new subbullet.
//
// Root cause, confirmed live in both engines by this exact script before the
// fix: Enter at that boundary was never owned by this editor the way the
// checklist/table/code-block/slash-menu cases are (see the "beforeinput"
// handler in notes.js) -- it fell through to WebKit's OWN paragraph split,
// which treats everything from that boundary on, the nested sublist
// included, as "the rest of the line" and hands it to the brand-new item
// instead of leaving it nested under A. Tab's indent, run on THAT item
// (which already contains a whole sublist of its own), then folds the two
// together instead of nesting one level deeper -- a1/a2 come out flattened
// to primaries. Fixed by atOwnContentEnd/splitAtOwnContentEnd in notes.js:
// Enter at this exact boundary now always produces a genuinely empty new
// sibling item, never hands the sublist away.
//
// Usage: node check_subbullet_flatten.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "webkit";
if (!BASE) {
  console.error("usage: node check_subbullet_flatten.mjs <base-url> <webkit|chromium>");
  process.exit(1);
}

let playwright;
try {
  playwright = await import("playwright");
} catch {
  console.error("playwright not installed (cd tools/webkit && npm install)");
  process.exit(2);
}
const launcher = playwright[ENGINE];
if (!launcher) {
  console.error(`unknown engine "${ENGINE}" (want webkit or chromium)`);
  process.exit(1);
}

let browser;
try {
  browser = await launcher.launch();
} catch (err) {
  console.error(`${ENGINE} not installed (npx playwright install ${ENGINE}): ${err.message}`);
  process.exit(2);
}

const page = await browser.newPage();
const api = page.request;

async function domHtml() {
  return page.evaluate(() => document.querySelector("[data-note-modal-body]").innerHTML);
}
async function liveSerialize() {
  return page.evaluate(() =>
    window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));
}
async function storedBody(id) {
  return (await (await api.get(BASE + `/api/v1/notes/${id}`)).json()).body;
}

const note = await (await api.post(BASE + "/api/v1/notes", {
  data: { title: "Subbullet flatten check " + ENGINE, body: "- A\n  - a1\n  - a2\n- B" },
})).json();
await page.goto(BASE + "/notes");
await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
  .find((x) => x.textContent.includes(t))
  .querySelector('[hx-post$="/editing"]').click(), "Subbullet flatten check " + ENGINE);
await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');

// Caret at the end of "B"'s own text.
await page.evaluate(() => {
  const items = [...document.querySelectorAll("[data-note-modal-body] li")];
  const bLi = items.find((li) => li.textContent.trim() === "B");
  const r = document.createRange();
  r.selectNodeContents(bLi);
  r.collapse(false);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(r);
});

// "delete B (backspace it empty then again)" -- one press empties the
// single-character item, the second removes it (removeEmptyListItem).
await page.keyboard.press("Backspace");
await page.waitForTimeout(80);
await page.keyboard.press("Backspace");
await page.waitForTimeout(120);
const afterDeleteB = await domHtml();

// "press Enter then Tab (make a new subbullet)"
await page.keyboard.press("Enter");
await page.waitForTimeout(80);
const afterEnter = await domHtml();
await page.keyboard.press("Tab");
await page.waitForTimeout(80);
const afterTab = await domHtml();
await page.keyboard.type("inner");
// Autosave debounces at AUTOSAVE_DELAY (notes.js), 800ms, restarted on every
// keystroke, THEN makes its own network round trip to /edit -- a fixed sleep
// here (400ms, then 1000ms after 5E widened it once already) is a guess at
// both added together, and guesses are exactly what a slow save (this host
// under load, a busy CI runner) blows through: storedBody() below would then
// read back whatever the LAST *completed* write had produced -- in practice
// nothing since the note was opened -- not what typing "inner" just did.
// Flaky by construction, not a notes.js bug: the DOM/serialize checks
// alongside this (afterEnter/afterTab/domFinal/serializeFinal) were never the
// ones that failed, only this timing guess before reading the server's own
// copy back. notes.js now stamps `.note-modal-panel`'s own
// `data-save-state="pending"` the instant a keystroke schedules a write and
// flips it to "saved" only once that write has actually landed on the
// server (wirePanel's `schedule`/`flush`) -- waiting on that instead of a
// clock turns this from "probably long enough" into "provably done".
//
// One more wrinkle this same wait uncovered: the backspace/backspace/
// Enter/Tab/type sequence above lands five separate edits close enough
// together (80-120ms apart -- far faster than any real keystroke gap) that
// collab.js's own base-version tracking can occasionally fall behind and
// answer "lost_base" -- collab.py's ring buffer of recent bases is a fixed
// size, and this device's OWN pushes are dense enough to run it out from
// under its OWN prior push before that push's answer comes back. That is
// exactly what a genuine two-device conflict looks like to this file (see
// showConflict() in notes.js), so it opens the SAME conflict bar and stops
// autosaving until told what to do -- correctly, but nothing this device
// typed a moment ago is actually a conflict with anyone, so the honest
// resolution is the one a person would click without a second thought:
// Keep mine. Waiting on saveState alone would otherwise hang past even a
// generous timeout for a "conflict" that only this same tab caused.
async function waitUntilSaved(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const state = await page.evaluate(() => ({
      saveState: document.querySelector(".note-modal-panel")?.dataset.saveState,
      hasConflict: !!document.querySelector("[data-conflict-mine]"),
    }));
    if (state.saveState === "saved") return;
    if (state.hasConflict) await page.click("[data-conflict-mine]");
    await page.waitForTimeout(100);
  }
  throw new Error("save never completed within " + timeoutMs + "ms");
}
await waitUntilSaved(8000);

const report = {
  engine: ENGINE,
  afterDeleteB,
  afterEnter,
  afterTab,
  domFinal: await domHtml(),
  serializeFinal: await liveSerialize(),
  storedFinal: await storedBody(note.id),
};

await api.delete(BASE + `/api/v1/notes/${note.id}`);
await browser.close();
console.log(JSON.stringify(report));
