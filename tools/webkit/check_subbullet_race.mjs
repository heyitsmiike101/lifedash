// Repro for the owner's report: "If you make a subbullet, it pops back up
// to the main bullet and remove the subbullet."
//
// The trigger is ordinary and common: press Enter at the end of a bullet,
// press Tab to indent the new (still empty) item into a subbullet, THEN
// start typing its text. If collab.js's join round trip (every note open
// fires one, unconditionally -- see collab.js's own comment at the bottom
// of wirePanel) lands in the gap between the Tab and the first keystroke,
// it used to evict the still-empty <li> the caret was sitting in and drop
// the caret back into the PARENT item by raw character offset -- so typing
// then landed there instead, and the subbullet was simply gone with no
// further edit of anyone's to blame it on.
//
// Root cause was two bugs stacked (both fixed, see the diff this file
// pins): notes_serialize.js's serializeList emitted a spurious blank line
// for a shape-B sibling sublist whose only item was still empty (the
// per-item nested[] path already filtered that; the sibling path did not),
// which made this device's own just-typed markdown differ by one trailing
// newline from what collab.py's merge3 settles on (splitlines() absorbs a
// single trailing newline) -- and collab.js's applyRemoteBody read that
// artificial mismatch as "the server changed something" and ran a real
// render-and-patch. applyRemoteBody now also short-circuits when the
// incoming canonical body is byte-identical to what this device already
// believes is canonical, which is what a join is supposed to look like
// when there was nothing to join.
//
// Usage: node check_subbullet_race.mjs <base-url> <webkit|chromium> [gapMs]
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "webkit";
const GAP = Number(process.argv[4] || 250);
if (!BASE) {
  console.error("usage: node check_subbullet_race.mjs <base-url> <webkit|chromium> [gapMs]");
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

async function openFreshNote(title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}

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

const note = await openFreshNote("Subbullet race check " + ENGINE, "- outer");

// End of "outer", Enter for a new (empty) item, Tab to indent it while it
// is still empty -- this is the exact "make a subbullet" gesture, done
// before typing the subbullet's own text.
await page.click("[data-note-modal-body] li");
await page.keyboard.press("End");
await page.keyboard.press("Enter");
await page.keyboard.press("Tab");

// The race window: give the join's own round trip (sync fetch, then a
// render fetch inside applyRemoteBody if it decides there is something to
// apply) time to land before anything is typed into the new subbullet.
await page.waitForTimeout(GAP);
await page.keyboard.type("inner");
// Settle past the autosave/collab debounce so the stored body is honest.
await page.waitForTimeout(1500);

const report = {
  engine: ENGINE,
  gapMs: GAP,
  domFinal: await domHtml(),
  serializeFinal: await liveSerialize(),
  storedFinal: await storedBody(note.id),
};

await api.delete(BASE + `/api/v1/notes/${note.id}`);
await browser.close();
console.log(JSON.stringify(report));
