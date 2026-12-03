// Does an "@claude" marker survive a real WebKit editing session?
//
// markdown.py renders "@claude" as a <span class="ai-mention"
// contenteditable="false">, and notes_serialize.js's generic "unknown
// wrapper, serialize its children" fallback is what is supposed to hand it
// back out unchanged -- proven on a DOM shim by test_phase89's own
// roundtrip-harness cases, but a shim is not a browser. WebKit is the engine
// that has broken this kind of atomic inline chip before (see
// check_enter.mjs's own history with task <li>s), so this presses real keys
// around a real mention and asks the server what actually got stored.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_mentions.mjs <base-url>");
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

async function makeNote(title, body) {
  return (await page.request.post(BASE + "/api/v1/notes",
    { data: { title, body } })).json();
}

async function openNote(title) {
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

async function storedBody(id) {
  const notes = await (await page.request.get(BASE + "/api/v1/notes")).json();
  const note = notes.find((n) => n.id === id);
  return note ? note.body : null;
}

const drop = (n) => page.request.delete(BASE + `/api/v1/notes/${n.id}`);
const report = {};

// 1 -- open a note carrying an open mention, type elsewhere in the same
// paragraph, let autosave fire, and check the marker itself is untouched.
{
  const source = "Ping @claude about the migration.";
  const note = await makeNote("Mention check open", source);
  await openNote("Mention check open");
  // Click at the very end of the paragraph and type one more word -- far
  // enough from the chip that a caret bug around it would still show up in
  // what got serialized, without this keystroke landing ON the chip (it is
  // contenteditable="false", and typing "into" it is not what this proves).
  await page.click(".note-modal-body");
  await page.keyboard.press("End");
  await page.keyboard.type(" Thanks.");
  await page.waitForTimeout(1200);
  report.openMentionSurvived = await storedBody(note.id);
  await drop(note);
}

// 2 -- same, but the note already carries the RESOLVED form ("@claude ✓"),
// which is two tokens (the word and the checkmark) rather than one -- the
// shape most likely to come apart under a caret placed nearby.
{
  const source = "Resolved already: @claude ✓ nothing further.";
  const note = await makeNote("Mention check resolved", source);
  await openNote("Mention check resolved");
  await page.click(".note-modal-body");
  await page.keyboard.press("End");
  await page.keyboard.type(" Confirmed.");
  await page.waitForTimeout(1200);
  report.resolvedMentionSurvived = await storedBody(note.id);
  await drop(note);
}

// 3 -- Round 9: "mentioning Claude doesn't format it until it closes, and
// some point later." Typing "@claude" then a space has to show the pill
// LIVE -- no close/reopen, no reload -- with the caret still usable right
// after it, and the saved body has to come back byte-identical to what
// render() would have produced from the same source on a fresh open.
{
  // No trailing space in the seed body -- render() trims it on the initial
  // load (markdown.py's inline pass collapses/trims whitespace), so a space
  // baked into the SOURCE would silently vanish before this ever typed a
  // key, which is not what this case means to prove. The space between
  // "before." and "@claude" is typed here, live.
  const note = await makeNote("Mention check live", "Notes before.");
  await openNote("Mention check live");
  await page.click(".note-modal-body");
  await page.keyboard.press("End");
  await page.keyboard.type(" @claude");
  const beforeSpace = await page.evaluate(() =>
    !!document.querySelector(".note-modal-body .ai-mention"));
  await page.keyboard.type(" ");
  await page.waitForTimeout(150);
  const afterSpace = await page.evaluate(() =>
    !!document.querySelector(".note-modal-body .ai-mention"));
  // Caret has to have landed OUTSIDE the new contenteditable=false island --
  // typing right after the space must land as plain text beside it, not be
  // swallowed or thrown to the wrong end of the note.
  await page.keyboard.type("more text");
  await page.waitForTimeout(1200);
  report.liveMention = {
    pillBeforeSpace: beforeSpace,     // must be false -- still mid-word
    pillAfterSpace: afterSpace,       // must be true -- the live decoration
    savedBody: await storedBody(note.id),
  };
  await drop(note);
}

// 4 -- the same live decoration also has to fire when the caret merely
// LEAVES the word without a trailing space -- Escape, a click elsewhere, an
// Enter. Enter is checked here: it is also the literal "closes" in the
// owner's own report if read as "closes the line", not just "closes the
// note".
{
  const note = await makeNote("Mention check enter", "Ping");
  await openNote("Mention check enter");
  await page.click(".note-modal-body");
  await page.keyboard.press("End");
  await page.keyboard.type(" @claude");
  await page.keyboard.press("Enter");
  await page.keyboard.type("next line");
  await page.waitForTimeout(400);
  report.mentionOnEnter = {
    pillShown: await page.evaluate(() =>
      !!document.querySelector(".note-modal-body .ai-mention")),
  };
  await page.waitForTimeout(1000);
  report.mentionOnEnter.savedBody = await storedBody(note.id);
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
