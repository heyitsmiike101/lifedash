// Slice 12A (BRIEF_12A_notes_editor_scroll.md): three things about an open
// note that only a real, laid-out browser can answer.
//
// 1. On a desktop the note has to scroll as ONE block -- header, title,
//    toolbar and writing together -- not a pinned bar floating over a body
//    scrolling inside its own 70vh box. Two nested scrollers and a sticky
//    header is exactly what the owner was looking at ("the top bar shows over
//    everything. this case should have the entire top scroll as one").
//    Measured, not read: wheel over the panel, then compare where the header
//    ended up against where the panel did.
// 2. The body must not be a scroll container of its own at desktop width.
// 3. A URL at the BOTTOM of a note has to be editable. wireLinkClicks
//    (notes.js) turns every plain click on an <a> inside the editor into
//    "open in a new tab" -- a deliberate phase-82 trade-off -- and in the
//    LAST block of a note there is nothing beside the link left to click
//    instead, so the URL text became unreachable. This drives the gesture
//    that has to work now (Alt+click, and double-click) and proves the edit
//    by reading the note's SAVED markdown back over the API, not the DOM.
//
// Reports JSON on stdout; the pytest wrapper (tests/test_phase149_notes_
// editor_scroll.py) owns the assertions.
// Usage: node check_note_scroll.mjs <base-url> [screenshot-dir]
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

import { mkdirSync } from "node:fs";

const BASE = process.argv[2];
const OUTDIR = process.argv[3] || ".";
if (!BASE) {
  console.error("usage: node check_note_scroll.mjs <base-url> [screenshot-dir]");
  process.exit(1);
}
mkdirSync(OUTDIR, { recursive: true });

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
const ts = Date.now();
const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
const page = await context.newPage();
const api = page.request;

// Every window.open the editor performs lands here -- a link click that
// still hijacks the caret is visible as a popup, not as a guess.
const popups = [];
context.on("page", (p) => popups.push(p.url()));

const URL_TEXT = "https://example.com/alex/last-line-url";
// Long enough that the panel is taller than an 800px window -- the whole
// point of leg 1 is what happens once there is something to scroll.
const LONG = Array.from({ length: 40 }, (_, i) => `Paragraph ${i + 1} of a note that is deliberately long.`).join("\n\n");

async function openNote(id) {
  await page.goto(BASE + "/notes?note=" + id);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

// Alt+click, held from the keyboard rather than passed as mouse.click's own
// `modifiers` option: this WebKit build drops that option's modifier for some
// clicks and delivers the event with altKey false, which reads as "the app
// ignored Alt" when it is the harness that never sent it. Pressing the key
// for real always arrives. (Verified both ways against the same page.)
async function altClick(x, y) {
  await page.keyboard.down("Alt");
  await page.mouse.click(x, y);
  await page.keyboard.up("Alt");
}

const savedState = () => page.waitForFunction(
  () => document.querySelector(".note-modal-panel")?.dataset.saveState === "saved",
  null,
  { timeout: 15000 },
);

// =========================================================== legs 1 and 2

const scrollNote = await (await api.post(BASE + "/api/v1/notes", {
  data: { title: "Scroll as one " + ts, body: LONG },
})).json();
await openNote(scrollNote.id);

report.desktop = await page.evaluate(() => {
  const body = document.querySelector(".note-modal-body");
  const head = document.querySelector(".note-modal-titlebar");
  const cs = getComputedStyle(body);
  return {
    bodyOverflowY: cs.overflowY,
    bodyMaxHeight: cs.maxHeight,
    // A real scroll container, not just one that is allowed to be: the
    // 70vh cap is what made a long note overflow inside its own box.
    bodyIsScroller: body.scrollHeight > body.clientHeight + 1,
    headPosition: getComputedStyle(head).position,
  };
});

const boxes = () => page.evaluate(() => {
  const panel = document.querySelector(".note-modal-panel");
  const head = document.querySelector(".note-modal-titlebar");
  return {
    panelTop: panel.getBoundingClientRect().top,
    headTop: head.getBoundingClientRect().top,
    // Where the header sits INSIDE the panel. A sticky header pulls away
    // from the panel's own top edge as the panel scrolls up; one that
    // travels with the note keeps its offset.
    headWithinPanel: head.getBoundingClientRect().top - panel.getBoundingClientRect().top,
  };
});

const before = await boxes();
// The real gesture, over the writing -- whichever container is actually the
// scroller under the pointer is the one that moves.
await page.mouse.move(640, 500);
await page.mouse.wheel(0, 900);
await page.waitForFunction(
  (t) => document.querySelector(".note-modal-panel").getBoundingClientRect().top < t - 50,
  before.panelTop,
  { timeout: 5000 },
).catch(() => {});
const after = await boxes();

report.desktop.before = before;
report.desktop.after = after;
report.desktop.panelScrolled = before.panelTop - after.panelTop;
// The two questions the owner's complaint reduces to: did the header leave the
// screen with the writing, and did it stay put inside the panel while it did.
report.desktop.headScrolledOffScreen = after.headTop < 0;
report.desktop.headTravelledWithPanel =
  Math.abs(after.headWithinPanel - before.headWithinPanel) < 2;

const shot1280 = `${OUTDIR}/after_12a_note_scrolled_1280.png`;
await page.screenshot({ path: shot1280 });
report.screenshot1280 = shot1280;

await page.click("[data-note-modal-close]");
await api.delete(BASE + `/api/v1/notes/${scrollNote.id}`);

// ================================================================== leg 3
//
// The note is long enough to scroll AND its last block ends in a bare URL,
// which render() autolinks -- the same <a> linkifyTyped builds while typing,
// arrived at by the other road. The typed road gets its own leg below.

const urlNote = await (await api.post(BASE + "/api/v1/notes", {
  data: { title: "URL at the bottom " + ts, body: LONG + "\n\nRead later " + URL_TEXT },
})).json();
await openNote(urlNote.id);

const anchorInfo = await page.evaluate(() => {
  const blocks = document.querySelectorAll(".note-modal-body > *");
  const last = blocks[blocks.length - 1];
  const a = last.querySelector("a");
  return a ? { text: a.textContent, inLastBlock: true } : { text: null, inLastBlock: false };
});
report.anchorInLastBlock = anchorInfo;

// Scroll the URL into view the way a person would, then aim at the middle of
// its text.
await page.evaluate(() => {
  const blocks = document.querySelectorAll(".note-modal-body > *");
  blocks[blocks.length - 1].scrollIntoView({ block: "center" });
});
const linkBox = await page.evaluate(() => {
  const blocks = document.querySelectorAll(".note-modal-body > *");
  const a = blocks[blocks.length - 1].querySelector("a");
  const r = a.getBoundingClientRect();
  return { x: r.x, y: r.y, width: r.width, height: r.height };
});
report.linkBox = linkBox;

// A plain click PLACES THE CARET inside the link and opens nothing -- the
// v1.40 decision (slice 14A: "the text box isn't selectable when a
// single link is added"), which reversed phase 82's "a plain click opens a
// tab". Following a link is the link bar, or a modifier-click. check_links.mjs
// leg 7 asserts the same rule; this leg used to assert the old one and was
// the one red host test nobody could see from Docker.
const popupsBeforePlainClick = popups.length;
await page.mouse.click(linkBox.x + linkBox.width / 2, linkBox.y + linkBox.height / 2);
await page.waitForTimeout(400);
report.plainClick = {
  openedPopup: popups.length > popupsBeforePlainClick,
  caretInsideAnchor: await page.evaluate(() => {
    const sel = window.getSelection();
    const node = sel && sel.anchorNode;
    return !!(node && (node.nodeType === 1 ? node : node.parentElement).closest("a"));
  }),
};

// Gesture one: DRAG across part of the URL. Selecting text is not asking to
// go anywhere, and this used to open a tab on mouseup for its trouble.
const popupsBeforeDrag = popups.length;
await page.mouse.move(linkBox.x + 30, linkBox.y + linkBox.height / 2);
await page.mouse.down();
await page.mouse.move(linkBox.x + 60, linkBox.y + linkBox.height / 2, { steps: 6 });
await page.mouse.move(linkBox.x + 95, linkBox.y + linkBox.height / 2, { steps: 6 });
await page.mouse.up();
await page.waitForTimeout(300);
report.dragSelect = {
  openedPopup: popups.length > popupsBeforeDrag,
  selection: await page.evaluate(() => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    const r = sel.getRangeAt(0);
    const el = r.startContainer.nodeType === 3 ? r.startContainer.parentElement : r.startContainer;
    return {
      insideAnchor: !!(el && el.closest("[data-note-modal-body] a")),
      text: sel.toString(),
      collapsed: sel.isCollapsed,
    };
  }),
};

// Gesture two: Alt+click, which places a caret at an exact spot INSIDE the
// link -- "anywhere in the URL", not just at one of its two ends.
const popupsBeforeAlt = popups.length;
await altClick(linkBox.x + Math.min(40, linkBox.width / 3), linkBox.y + linkBox.height / 2);
await page.waitForTimeout(300);
report.altClick = {
  openedPopup: popups.length > popupsBeforeAlt,
  caret: await page.evaluate(() => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    const range = sel.getRangeAt(0);
    const node = range.startContainer;
    const el = node.nodeType === 3 ? node.parentElement : node;
    const a = el && el.closest("[data-note-modal-body] a");
    return {
      insideAnchor: !!a,
      offset: range.startOffset,
      textLength: node.textContent ? node.textContent.length : 0,
      // Neither end of the URL: a caret that can only land at 0 or at the
      // last character is not "anywhere inside".
      interior: range.startOffset > 0 && range.startOffset < (node.textContent || "").length,
    };
  }),
};

// ...and the edit itself. The proof is the note's SAVED markdown, read back
// over the API once data-save-state says the write actually landed.
const storedBefore = (await (await api.get(BASE + `/api/v1/notes/${urlNote.id}`)).json()).body;
await page.keyboard.type("EDITED");
await savedState().catch(() => {});
const storedAfter = (await (await api.get(BASE + `/api/v1/notes/${urlNote.id}`)).json()).body;
report.edit = {
  storedBefore: storedBefore.slice(-140),
  storedAfter: storedAfter.slice(-140),
  changed: storedBefore !== storedAfter,
  // Typed INTO the URL's own text, with the href it came from untouched --
  // the link's text is what was edited, which is what the owner could not do.
  editedInsideTheUrl:
    /\[[^\]]*EDITED[^\]]*\]\(https:\/\/example\.com\/alex\/last-line-url\)/.test(storedAfter),
};
await page.click("[data-note-modal-close]");
await api.delete(BASE + `/api/v1/notes/${urlNote.id}`);

// ------------------------------------------- the typed road into the same <a>
//
// linkifyTyped (notes.js), not render(): type a line ending in a bare URL,
// press Enter, and the anchor is built client-side. Same question asked of
// that DOM.

const typedNote = await (await api.post(BASE + "/api/v1/notes", {
  data: { title: "Typed URL " + ts, body: LONG },
})).json();
await openNote(typedNote.id);
await page.evaluate(() => {
  const body = document.querySelector(".note-modal-body");
  body.focus();
  const range = document.createRange();
  range.selectNodeContents(body);
  range.collapse(false);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
});
await page.keyboard.press("Enter");
await page.keyboard.type("Read later " + URL_TEXT);
await page.keyboard.press("Enter");
report.linkifiedByTyping = await page.evaluate(() =>
  !!document.querySelector("[data-note-modal-body] a[href*='last-line-url']"));

const typedBox = await page.evaluate(() => {
  const a = document.querySelector("[data-note-modal-body] a[href*='last-line-url']");
  a.scrollIntoView({ block: "center" });
  const r = a.getBoundingClientRect();
  return { x: r.x, y: r.y, width: r.width, height: r.height };
});
const popupsBeforeTyped = popups.length;
await altClick(typedBox.x + Math.min(40, typedBox.width / 3), typedBox.y + typedBox.height / 2);
await page.waitForTimeout(500);
const popupsAfterTypedAltClick = popups.length;
await page.keyboard.type("TYPED");
await savedState().catch(() => {});
const typedStored = (await (await api.get(BASE + `/api/v1/notes/${typedNote.id}`)).json()).body;
report.typedEdit = {
  openedPopup: popupsAfterTypedAltClick > popupsBeforeTyped,
  popupsDuringTyping: popups.length - popupsAfterTypedAltClick,
  tail: typedStored.slice(-140),
  editedInsideTheUrl:
    /\[[^\]]*TYPED[^\]]*\]\(https:\/\/example\.com\/alex\/last-line-url\)/.test(typedStored),
};
await page.click("[data-note-modal-close]");
await api.delete(BASE + `/api/v1/notes/${typedNote.id}`);

// ============================================================ phone shape
//
// Nothing about this slice may change a 375px screen: there the panel is the
// whole window, .note-modal-scroll is the single scroller and a sticky header
// is correct. Asserted here so "desktop only" is a measured claim.

const phoneCtx = await browser.newContext({ viewport: { width: 375, height: 812 }, hasTouch: true });
const phone = await phoneCtx.newPage();
const phoneNote = await (await phone.request.post(BASE + "/api/v1/notes", {
  data: { title: "Phone scroll " + ts, body: LONG },
})).json();
await phone.goto(BASE + "/notes?note=" + phoneNote.id);
await phone.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
report.phone = await phone.evaluate(() => {
  const scroll = document.querySelector(".note-modal-scroll");
  const body = document.querySelector(".note-modal-body");
  return {
    scrollOverflowY: getComputedStyle(scroll).overflowY,
    scrollIsScroller: scroll.scrollHeight > scroll.clientHeight + 1,
    bodyOverflowY: getComputedStyle(body).overflowY,
    overscroll: getComputedStyle(scroll).overscrollBehaviorY,
  };
});
const shot375 = `${OUTDIR}/after_12a_note_phone_375.png`;
await phone.screenshot({ path: shot375 });
report.screenshot375 = shot375;
await phone.request.delete(BASE + `/api/v1/notes/${phoneNote.id}`);

report.popups = popups;
await browser.close();
console.log(JSON.stringify(report, null, 2));
