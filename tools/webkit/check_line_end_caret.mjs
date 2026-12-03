// Slice 17B -- "I am having issues clicking at the end of some lines to type
// at the end of a line." Asked whether it's only lines ending in a
// link/#ref/@mention/attachment: "Plain text lines too." So more than one
// cause, and at least one is on ordinary text.
//
// Ten cases (BRIEF_17B_line_end_caret.md), each: click at a computed point
// just past where a line's rendered content ends, type a one-shot marker
// token, wait for data-save-state="saved", and read the stored markdown
// back over the API to see WHERE the marker actually landed. One JSON
// report, one key per case, so a diagnosis (run against unfixed main) and a
// fix can both be pinned to it by name.
//
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_line_end_caret.mjs <base-url>");
  process.exit(1);
}

let webkit, chromium;
try {
  ({ webkit, chromium } = await import("playwright"));
} catch {
  console.error("playwright not installed (cd tools/webkit && npm install)");
  process.exit(2);
}

const ENGINES = { webkit, chromium };
const report = {};

for (const [engineName, engine] of Object.entries(ENGINES)) {
  let browser;
  try {
    browser = await engine.launch();
  } catch (err) {
    console.error(`${engineName} not installed (npx playwright install ${engineName}): ${err.message}`);
    process.exit(2);
  }
  report[engineName] = await runAll(browser);
  await browser.close();
}

console.log(JSON.stringify(report));

// ==================================================================

async function runAll(browser) {
  // A narrow viewport: .note-modal-panel is min(1336px, 100%) wide, so at a
  // default desktop viewport width a 40-word line never actually wraps --
  // it just runs to one very long line inside a modal nearly as wide as the
  // window, and a click computed past its "first line" lands off both the
  // text AND the modal, in the backdrop. Narrow enough that a few dozen
  // words reliably wrap to 3+ visual lines within the modal's own bounds.
  const context = await browser.newContext({ viewport: { width: 480, height: 900 } });
  const page = await context.newPage();
  const api = page.request;
  const out = {};

  async function openNote(body, title) {
    const note = await (await api.post(BASE + "/api/v1/notes",
      { data: { title: title || "17B", body } })).json();
    await page.goto(BASE + "/notes?note=" + note.id);
    await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
    return note;
  }
  async function closeNote() {
    await page.click("[data-note-modal-close]");
    await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 5000 }).catch(() => null);
  }
  const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);
  const stored = async (n) => (await (await api.get(BASE + `/api/v1/notes/${n.id}`)).json()).body;

  // Same data-save-state contract every other check in this directory uses
  // (tools/webkit/README.md): a write is pending until the server confirms
  // it, and a same-tab "conflict" from a burst of programmatic keystrokes is
  // resolved the way a person would -- Keep mine.
  async function waitSaved(timeout = 10000) {
    const started = Date.now();
    while (Date.now() - started < timeout) {
      const state = await page.evaluate(() => {
        const mine = document.querySelector("[data-conflict-mine]");
        if (mine) { mine.click(); return "conflict"; }
        return document.querySelector(".note-modal-panel")?.dataset.saveState || "none";
      });
      if (state === "saved") return true;
      await page.waitForTimeout(100);
    }
    return false;
  }
  async function settle() {
    await page.waitForTimeout(150);
    return waitSaved();
  }

  const caret = () => page.evaluate(() => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return { none: true };
    const r = sel.getRangeAt(0);
    const node = r.startContainer;
    const el = node.nodeType === 3 ? node.parentElement : node;
    const body = document.querySelector("[data-note-modal-body]");
    const block = el && el.closest("p, li, h1, h2, h3, h4, blockquote, pre, td, th");
    return {
      inEditor: !!(el && body.contains(el)),
      collapsed: sel.isCollapsed,
      blockText: block ? block.textContent : null,
      containerIsText: node.nodeType === 3,
      offset: r.startOffset,
    };
  });

  // The client rects of a Range over `selector`'s own rendered contents --
  // one rect per visual LINE (not per DOM node), which is what lets a case
  // pick out "the end of the clicked line" rather than "the end of the
  // block". Used both for finding a wrap point and for the plain-line
  // controls (a short line's own rect stops well short of the block's).
  async function lineRects(selector) {
    return page.evaluate((sel) => {
      const el = document.querySelector(sel);
      const r = document.createRange();
      r.selectNodeContents(el);
      return [...r.getClientRects()].map((x) => (
        { top: x.top, bottom: x.bottom, left: x.left, right: x.right, height: x.height }
      ));
    }, selector);
  }

  async function elementRect(selector) {
    return page.evaluate((sel) => {
      const el = document.querySelector(sel);
      const b = el.getBoundingClientRect();
      return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, height: b.height, width: b.width };
    }, selector);
  }

  function midY(r) { return r.top + r.height / 2; }

  // One case: open a note, click at (x, y), type `marker`, wait for save,
  // read everything back. `clickStyle` lets one case compare a real
  // mousedown/mouseup pair against a synthetic MouseEvent("click") -- the
  // brief's own suspicion that the two might disagree.
  async function runCase(key, body, locate, marker, opts = {}) {
    const note = await openNote(body, key);
    const result = { typedBody: body };
    try {
      const point = await locate(note);
      result.point = point;
      if (opts.clickStyle === "synthetic") {
        await page.evaluate(([x, y]) => {
          const el = document.elementFromPoint(x, y);
          el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, clientX: x, clientY: y, detail: 1 }));
        }, [point.x, point.y]);
      } else {
        await page.mouse.click(point.x, point.y);
      }
      result.caretAfterClick = await caret();
      await page.keyboard.type(marker);
      result.caretAfterType = await caret();
      result.saved = await settle();
      result.after = await stored(note);
    } catch (err) {
      result.error = String(err && err.stack || err);
    }
    try { await closeNote(); } catch { /* report is what matters */ }
    await drop(note);
    out[key] = result;
    return result;
  }

  // -------------------------------------------------------------- case 1/2
  // A paragraph long enough to wrap to (at least) 3 visual lines.
  const WRAP_WORDS = Array.from({ length: 40 }, (_, i) => "wrap" + i).join(" ");
  await runCase("c1_wrappedLine1End", WRAP_WORDS, async () => {
    const rects = await lineRects("[data-note-modal-body] p");
    return { x: rects[0].right + 4, y: midY(rects[0]), lineCount: rects.length };
  }, "MARK1");

  // Same gesture via a synthetic dispatched click instead of a real mouse
  // gesture, to see whether the two disagree (brief's own suspicion).
  await runCase("c1_wrappedLine1End_synthetic", WRAP_WORDS, async () => {
    const rects = await lineRects("[data-note-modal-body] p");
    return { x: rects[0].right + 4, y: midY(rects[0]), lineCount: rects.length };
  }, "MARK1S", { clickStyle: "synthetic" });

  await runCase("c2_wrappedLastLineEnd_control", WRAP_WORDS, async () => {
    const rects = await lineRects("[data-note-modal-body] p");
    const last = rects[rects.length - 1];
    return { x: last.right + 4, y: midY(last), lineCount: rects.length };
  }, "MARK2");

  // -------------------------------------------------------------- case 3
  // A short plain line; click well into the empty margin to its right.
  await runCase("c3_shortLineMargin_control", "short", async () => {
    const box = await elementRect("[data-note-modal-body] p");
    return { x: box.right - 8, y: midY(box), boxRight: box.right };
  }, "MARK3");

  // -------------------------------------------------------------- case 4
  await runCase("c4_plainAutolinkEnd", "line ending https://example.com/x", async () => {
    const box = await elementRect("[data-note-modal-body] a");
    return { x: box.right + 4, y: midY(box) };
  }, "MARK4");

  // -------------------------------------------------------------- case 5
  await runCase("c5_markdownLinkEnd", "line ending in [text](https://example.com/y)", async () => {
    const box = await elementRect("[data-note-modal-body] a");
    return { x: box.right + 4, y: midY(box) };
  }, "MARK5");

  // -------------------------------------------------------------- case 6
  await runCase("c6_noteRefChipEnd", "see #99999", async () => {
    const box = await elementRect("[data-note-modal-body] a.note-ref");
    return { x: box.right + 4, y: midY(box) };
  }, "MARK6");

  // -------------------------------------------------------------- case 7
  await runCase("c7_mentionPillEnd", "ping @owner", async () => {
    const box = await elementRect("[data-note-modal-body] .ai-mention");
    return { x: box.right + 4, y: midY(box) };
  }, "MARK7");

  // -------------------------------------------------------------- case 8
  // An attachment chip. [label](/media/...) renders as one whether or not
  // the file was really uploaded (markdown.py's `_a` keys off the /media/
  // prefix and a non-image extension); the DOM/click behaviour under test
  // does not depend on the bytes actually existing.
  await runCase("c8_attachmentChipEnd", "get [report.pdf](/media/fake123abc.pdf)", async () => {
    const box = await elementRect("[data-note-modal-body] a.note-attachment");
    return { x: box.right + 4, y: midY(box) };
  }, "MARK8");

  // -------------------------------------------------------------- case 9
  // A list item long enough to wrap; click past visual line 1.
  const LI_WRAP = "- " + Array.from({ length: 40 }, (_, i) => "item" + i).join(" ");
  await runCase("c9_listItemWrappedLine1End", LI_WRAP, async () => {
    const rects = await lineRects("[data-note-modal-body] li");
    return { x: rects[0].right + 4, y: midY(rects[0]), lineCount: rects.length };
  }, "MARK9");

  // -------------------------------------------------------------- case 10
  // A line inside a blockquote (container since v1.42): click past its end.
  await runCase("c10_blockquoteLineEnd", "> quoted", async () => {
    const box = await elementRect("[data-note-modal-body] blockquote p");
    return { x: box.right - 8, y: midY(box), boxRight: box.right };
  }, "MARK10");

  await context.close();
  return out;
}
