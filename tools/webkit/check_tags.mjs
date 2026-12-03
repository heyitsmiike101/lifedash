// Does a tag added to an open note actually get saved?
//
// The reported symptom was "it does not save the tag consistently", and
// "consistently" was the clue: the modal's autosave listened to the title and
// the body, and the tag widget is a hidden input that script writes to. Adding
// a tag changed neither of the two things being watched, so nothing was
// scheduled -- and Close only flushes when a save is already pending. The tag
// survived if and only if you happened to type something else afterwards.
//
// That is not something a source assertion can prove. It needs a real widget,
// a real click, a real Close, and then a look at what the server actually
// stored. Each case below closes the note the way a person does and then asks
// the API, which is the only opinion that counts.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_tags.mjs <base-url>");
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

async function makeNote(title, body, tags) {
  return (await page.request.post(BASE + "/api/v1/notes",
    { data: { title, body, tags: tags || [] } })).json();
}

async function openNote(title) {
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

// What the SERVER has, which is the only thing that settles any of this.
async function storedTags(id) {
  const notes = await (await page.request.get(BASE + "/api/v1/notes")).json();
  const note = notes.find((n) => n.id === id);
  return note ? note.tags.slice().sort() : null;
}

const drop = (n) => page.request.delete(BASE + `/api/v1/notes/${n.id}`);
const report = {};

// 1 -- type a tag, press Enter, close immediately.
//
// The commonest way to tag a note, and the one that lost the tag outright:
// Enter commits it into the hidden input, nothing schedules a save, and Close
// sees no pending timer.
{
  const note = await makeNote("Tag check typed", "a body", []);
  await openNote("Tag check typed");
  await page.fill(".note-modal-foot .tag-input-entry", "alpha");
  await page.press(".note-modal-foot .tag-input-entry", "Enter");
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1200);
  report.typedThenClosed = await storedTags(note.id);
  await drop(note);
}

// 2 -- type a tag and close WITHOUT pressing Enter.
//
// Blur commits a half-typed tag, but the Close click races that commit, and
// which one won decided whether the tag existed. Every way out now asks for
// the commit before deciding whether to flush.
{
  const note = await makeNote("Tag check uncommitted", "a body", []);
  await openNote("Tag check uncommitted");
  await page.fill(".note-modal-foot .tag-input-entry", "bravo");
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1200);
  report.uncommittedThenClosed = await storedTags(note.id);
  await drop(note);
}

// 3 -- remove an existing tag by clicking its x, then close.
//
// The mirror image: taking a tag off has to stick just as much as putting one
// on, and it went through exactly the same silent hidden input.
{
  const note = await makeNote("Tag check removal", "a body", ["keepme", "removeme"]);
  await openNote("Tag check removal");
  await page.evaluate(() => [...document.querySelectorAll(".note-modal-foot .tag-chip")]
    .find((c) => c.textContent.includes("removeme")).click());
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1200);
  report.removedThenClosed = await storedTags(note.id);
  await drop(note);
}

// 4 -- Escape, rather than the Close button.
{
  const note = await makeNote("Tag check escape", "a body", []);
  await openNote("Tag check escape");
  await page.fill(".note-modal-foot .tag-input-entry", "charlie");
  await page.press(".note-modal-foot .tag-input-entry", "Enter");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(1200);
  report.escaped = await storedTags(note.id);
  await drop(note);
}

// 5 -- the tag must reach the TILE too, not just the database. A note whose
// tags are right in the API and stale on the wall is still a bug, and it is
// the one the "preview doesn't update" report is about.
{
  const note = await makeNote("Tag check tile", "a body", []);
  await openNote("Tag check tile");
  await page.fill(".note-modal-foot .tag-input-entry", "delta");
  await page.press(".note-modal-foot .tag-input-entry", "Enter");
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  report.onTheTile = await page.evaluate(() => {
    const tile = [...document.querySelectorAll(".note-tile")]
      .find((x) => x.textContent.includes("Tag check tile"));
    return tile ? /#?delta/.test(tile.textContent) : null;
  });
  await drop(note);
}

// 6 -- opening a note and closing it without touching anything must NOT write.
// The debounce exists so a glance is not a POST, and the fix must not turn
// every open-and-close into one.
{
  const note = await makeNote("Tag check untouched", "a body", ["original"]);
  const before = (await (await page.request.get(BASE + "/api/v1/notes")).json())
    .find((n) => n.id === note.id).updated_at;
  await openNote("Tag check untouched");
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1200);
  const after = (await (await page.request.get(BASE + "/api/v1/notes")).json())
    .find((n) => n.id === note.id).updated_at;
  report.untouchedWroteNothing = before === after;
  report.untouchedTags = await storedTags(note.id);
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
