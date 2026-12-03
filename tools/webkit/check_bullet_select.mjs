// Repro harness for the owner's ask: "I'm having issues editing bulleted
// lists - particularly selecting a part of full line when it is a bullet."
// Vague by nature, so this drives every mouse/keyboard selection gesture a
// person would actually try against a real bullet list, in a real engine,
// and reports what the selection actually became after each one. The pytest
// wrapper (test_phase98_toolbar_state.py) owns no assertions about this file
// -- it is read for its JSON, and the FINDINGS are recorded in prose there
// and in the task's own report, per "if nothing reproduces, document what
// was tried and don't guess-fix."
//
// Engine is a CLI arg because the prior WebKit-only memory
// (webkit-flex-li-breaks-editing.md) is specifically about WebKit consulting
// LAYOUT for editing commands that Chromium does not -- so a selection bug
// could easily be WebKit-only, Chromium-only, or both, and only running one
// engine would not tell them apart.
//
// Usage: node check_bullet_select.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "webkit";
if (!BASE) {
  console.error("usage: node check_bullet_select.mjs <base-url> <webkit|chromium>");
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

function selectionInfo() {
  return page.evaluate(() => {
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0) return { text: "", collapsed: true, anchorTag: null, focusTag: null };
    const el = (n) => (n.nodeType === 3 ? n.parentElement : n);
    return {
      text: String(sel),
      collapsed: sel.isCollapsed,
      anchorTag: el(sel.anchorNode) ? el(sel.anchorNode).tagName : null,
      focusTag: el(sel.focusNode) ? el(sel.focusNode).tagName : null,
    };
  });
}

// The <li> itself is a block and spans the FULL editor width -- its own
// boundingBox() has nothing to do with where the visible text actually
// ends. A click computed as "35% of the li's width" lands in blank space
// past a short line's last character, not on a word, which is exactly the
// kind of self-inflicted bug this harness has to avoid to say anything
// true about the app. So clicks are placed by a Range around the li's
// first text node instead: point(li, charIndex) gives the on-screen (x, y)
// of that character, and point(li, "end") gives the last character's.
// `side` picks which edge of the character to report -- "center" (for a
// click/dblclick, which needs to land ON a glyph) or "left"/"right" (for a
// drag's start/end point, where landing on the ambiguous MIDDLE of a glyph
// left the resulting selection off by one character depending on which way
// the engine rounded that midpoint, an artifact of the harness rather than
// a real editing bug).
async function point(selector, index, nth, side) {
  return page.locator(selector).nth(nth || 0).evaluate((li, args) => {
    var idx = args[0], side = args[1];
    var walker = document.createTreeWalker(li, NodeFilter.SHOW_TEXT);
    var node = walker.nextNode();
    if (!node) return null;
    var text = node.textContent;
    var at = idx === "end" ? Math.max(text.length - 1, 0) : idx;
    var range = document.createRange();
    range.setStart(node, at);
    range.setEnd(node, Math.min(at + 1, text.length));
    var rect = range.getBoundingClientRect();
    var x = side === "left" ? rect.left + 1
      : side === "right" ? rect.right - 1
      : rect.left + rect.width / 2;
    return { x: x, y: rect.top + rect.height / 2, charAt: text[at] };
  }, [index, side || "center"]);
}

const report = { engine: ENGINE };

// A three-item bullet list, one item long enough to drag across.
const note = await openFreshNote(
  "Bullet select check " + ENGINE,
  "- alpha bravo charlie\n- delta echo foxtrot\n- golf hotel india",
);

const LI = "[data-note-modal-body] li";
// "alpha bravo charlie": a-l-p-h-a(0-4) SP(5) b-r-a-v-o(6-10) SP(11)
// c-h-a-r-l-i-e(12-18).
// "delta echo foxtrot":  d-e-l-t-a(0-4) SP(5) e-c-h-o(6-9) SP(10)
// f-o-x-t-r-o-t(11-17).

// 1. Double-click a word in the middle of a bullet line ("bravo", starting
// at index 6) -- should select just that word, not the whole item and not
// nothing.
{
  const p = await point(LI, 8, 0);          // inside "bravo"
  await page.mouse.dblclick(p.x, p.y);
  report.doubleClickWord = await selectionInfo();
  await page.keyboard.press("ArrowRight");   // collapse before the next scenario
}

// 2. Triple-click -- should select the whole line's text (browsers vary on
// whether that includes a trailing newline-ish boundary; what matters here
// is whether it grabbed ONE line, not the whole list).
{
  const p = await point(LI, 8, 1);          // inside "echo", item 1
  await page.mouse.click(p.x, p.y, { clickCount: 3 });
  report.tripleClickLine = await selectionInfo();
  await page.keyboard.press("ArrowRight");
}

// 3. Drag-select from mid-line to the line's end ("hotel india" out of
// "golf hotel india", item 2).
{
  const start = await point(LI, 5, 2, "left");   // start of "hotel"
  const end = await point(LI, "end", 2, "right"); // past the last character
  await page.mouse.move(start.x, start.y);
  await page.mouse.down();
  await page.mouse.move(end.x, end.y, { steps: 8 });
  await page.mouse.up();
  report.dragMidToEnd = await selectionInfo();
  await page.keyboard.press("ArrowRight");
}

// 4. Click to place the caret mid-line, then Shift+End / Shift+Home.
{
  const p = await point(LI, 8, 0);
  await page.mouse.click(p.x, p.y);
  await page.keyboard.press("Shift+End");
  report.shiftEnd = await selectionInfo();
  await page.keyboard.press("Shift+Home");
  report.shiftHome = await selectionInfo();
  await page.keyboard.press("ArrowRight");
}

// 5. A drag that STARTS right at the FIRST character of a line (as close as
// text gets to the marker's gutter -- the ~1.55em padding to its left holds
// no text a Range can anchor to) to the middle of the line -- the padding
// area eating the mousedown, or the selection jumping to include the whole
// item, is the failure mode named in the task.
{
  const start = await point(LI, 0, 1, "left");   // before the first character, item 1
  const end = await point(LI, 8, 1, "right");    // after the char inside "echo"
  await page.mouse.move(start.x, start.y);
  await page.mouse.down();
  await page.mouse.move(end.x, end.y, { steps: 8 });
  await page.mouse.up();
  report.dragFromMarkerGutter = await selectionInfo();
  await page.keyboard.press("ArrowRight");
}

// 6. Drag across two list items (mid item 0 to mid item 1) -- a normal
// multi-line selection, to see if it collapses or jumps oddly at the item
// boundary.
{
  const start = await point(LI, 8, 0, "left");
  const end = await point(LI, 8, 1, "right");
  await page.mouse.move(start.x, start.y);
  await page.mouse.down();
  await page.mouse.move(end.x, end.y, { steps: 10 });
  await page.mouse.up();
  report.dragAcrossItems = await selectionInfo();
  await page.keyboard.press("ArrowRight");
}

// 7. The same double-click as (1), on a TASK item (checkbox present) -- the
// checkbox is an atomic contenteditable=false island absolutely positioned
// into the gutter; a drag or double-click near it is the other place
// "eating the mousedown" would show up.
{
  const note2 = await openFreshNote(
    "Task select check " + ENGINE,
    "- [ ] first task item here\n- [ ] second task item here",
  );
  const p = await point("[data-note-modal-body] li.note-task", 6, 0); // inside "task"
  await page.mouse.dblclick(p.x, p.y);
  report.doubleClickTaskWord = await selectionInfo();
  await api.delete(BASE + `/api/v1/notes/${note2.id}`);
}

// 8. The SAME Shift+End probe as (4), on plain paragraphs instead of list
// items -- isolates whether "Shift+End ran past the current line" is a
// list-specific defect (CSS on li, or the list's own layout) or a plain
// contenteditable behavior this app would see on any block.
{
  const note3 = await openFreshNote(
    "Paragraph select check " + ENGINE,
    "alpha bravo charlie\n\ndelta echo foxtrot\n\ngolf hotel india",
  );
  const p = await point("[data-note-modal-body] p", 8, 0);
  await page.mouse.click(p.x, p.y);
  await page.keyboard.press("Shift+End");
  report.paragraphShiftEnd = await selectionInfo();
  await api.delete(BASE + `/api/v1/notes/${note3.id}`);
}

await api.delete(BASE + `/api/v1/notes/${note.id}`);
await browser.close();
console.log(JSON.stringify(report));
