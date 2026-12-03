// Slice 15D -- typing around a URL in a note, exhaustively, in a real browser.
//
// the owner, after three releases of link complaints (v1.39 "can't edit a URL at
// the very bottom", v1.40 "a plain click on a link always navigates so the
// caret can never land inside it", and "it's sporadic, on multiple devices"):
// "please do a full ui/ux test on notes text entry around a url." This is
// that test, left behind as the permanent matrix so the next link complaint
// can be reproduced -- or ruled out -- by name rather than by guesswork.
//
// Twenty-one cases (BRIEF_15D_url_text_entry.md), each one driven with real
// keystrokes and real pointer events (page.keyboard / page.mouse, never
// locator.fill) on a real note built through POST /api/v1/notes, opened in
// the modal. After every case the DOM and the STORED markdown are both read
// back and a fixed set of invariants is checked (no empty <a>, no <a> in <a>,
// no href-less <a>, no `[]()` in the source, no `https://https://`, and the
// closed-vocabulary rule: serialize(render(stored)) === stored). One JSON
// report, one key per case, so a future failure names the case.
//
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_url_entry.mjs <base-url>");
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
const api = page.request;
const report = {};
const UNDO = process.platform === "darwin" ? "Meta+z" : "Control+z";

// ------------------------------------------------------------- plumbing

async function openNote(pg, title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await pg.goto(BASE + "/notes?note=" + note.id);
  await pg.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  // A lone-URL body renders as a link card that fetches its own preview and
  // swaps itself; nothing may be touched until that swap has settled.
  if (await pg.$("[data-note-modal-body] [data-link-url].is-loading")) {
    await pg.waitForSelector("[data-note-modal-body] [data-link-url]:not(.is-loading)",
      { timeout: 8000 }).catch(() => null);
  }
  return note;
}

async function closeNote(pg) {
  await pg.click("[data-note-modal-close]");
  await pg.waitForSelector("[data-note-modal]", { state: "detached", timeout: 5000 }).catch(() => null);
}

const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);

const md = (pg) => pg.evaluate(() =>
  window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));
const dom = (pg) => pg.evaluate(() =>
  document.querySelector("[data-note-modal-body]").innerHTML);
const stored = async (n) => (await (await api.get(BASE + `/api/v1/notes/${n.id}`)).json()).body;

// The data-save-state contract (tools/webkit/README.md): a write is pending
// until the server has confirmed it. A same-tab "conflict" (a burst of
// programmatic keystrokes outrunning collab's own base tracking) is resolved
// the way a person would -- Keep mine -- rather than waited out.
async function waitSaved(pg, timeout = 10000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const state = await pg.evaluate(() => {
      const mine = document.querySelector("[data-conflict-mine]");
      if (mine) { mine.click(); return "conflict"; }
      return document.querySelector(".note-modal-panel")?.dataset.saveState || "none";
    });
    if (state === "saved") return true;
    await pg.waitForTimeout(100);
  }
  return false;
}

// Nudge the debounce: autosave only schedules on a keystroke, and a case
// whose last action was a pointer event has nothing pending -- so a case
// that changed nothing reads "saved" straight away, which is right.
async function settle(pg) {
  await pg.waitForTimeout(150);
  return waitSaved(pg);
}

// Where the caret is, described in terms the assertions can read.
const caret = (pg) => pg.evaluate(() => {
  const sel = window.getSelection();
  if (!sel || !sel.rangeCount) return { none: true };
  const r = sel.getRangeAt(0);
  const node = r.startContainer;
  const el = node.nodeType === 3 ? node.parentElement : node;
  const body = document.querySelector("[data-note-modal-body]");
  const a = el && el.closest("[data-note-modal-body] a");
  const block = el && el.closest("p, li, h1, h2, h3, h4, blockquote, pre, td, th");
  return {
    inEditor: !!(el && body.contains(el)),
    inLink: !!a,
    linkHref: a ? a.getAttribute("href") : null,
    collapsed: sel.isCollapsed,
    blockIndex: block ? Array.prototype.indexOf.call(body.children, block) : -1,
    blockText: block ? block.textContent : null,
    offset: r.startOffset,
    containerIsText: node.nodeType === 3,
  };
});

// The rendered rectangle of ONE character of a text run, so a click can be
// aimed at a caret position rather than at an element. `which` is a char
// index into the matched element's textContent; a click on the left half
// of a glyph lands the caret before it, on the right half after it.
async function charRect(pg, selector, which) {
  return pg.evaluate(([sel, i]) => {
    const el = document.querySelector(sel);
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node, seen = 0;
    while ((node = walker.nextNode())) {
      const len = node.textContent.length;
      if (i < seen + len) {
        const r = document.createRange();
        r.setStart(node, i - seen);
        r.setEnd(node, i - seen + 1);
        const b = r.getBoundingClientRect();
        return { x: b.x, y: b.y, w: b.width, h: b.height };
      }
      seen += len;
    }
    return null;
  }, [selector, which]);
}

async function clickBeforeChar(pg, selector, which) {
  const r = await charRect(pg, selector, which);
  await pg.mouse.click(r.x + Math.min(2, r.w / 4), r.y + r.h / 2);
  return r;
}

async function clickAfterChar(pg, selector, which) {
  const r = await charRect(pg, selector, which);
  await pg.mouse.click(r.x + r.w - Math.min(2, r.w / 4), r.y + r.h / 2);
  return r;
}

// The link-shaped facts about a note's DOM, kept small so a report stays
// readable: every <a> as [href, text].
const anchors = (pg) => pg.evaluate(() =>
  [...document.querySelectorAll("[data-note-modal-body] a")].map((a) => [a.getAttribute("href"), a.textContent]));

// ------------------------------------------------------------ invariants
//
// Checked after EVERY case. The DOM half looks for the shapes a broken link
// edit leaves behind; the markdown half looks for what those shapes would
// serialize to; the closed-vocabulary half proves that what got stored
// renders to something that serializes back to itself, i.e. the editor and
// the renderer agree about where every link starts and ends.
async function invariants(pg, note) {
  const domFacts = await pg.evaluate(() => {
    const body = document.querySelector("[data-note-modal-body]");
    const links = [...body.querySelectorAll("a")];
    return {
      emptyAnchor: links.some((a) => !a.textContent.length),
      nestedAnchor: links.some((a) => a.parentElement && a.parentElement.closest("a")),
      hrefless: links.some((a) => !a.getAttribute("href")),
      // A bare text node on the editor root is the shape that lost content in
      // v1.39 -- nothing in the serializer's vocabulary reads it.
      looseText: [...body.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()),
    };
  });
  const source = await stored(note);
  const live = await md(pg);
  const rerendered = await pg.evaluate(async (text) => {
    const r = await fetch("/ui/notes/render", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ markdown: text }),
    });
    const host = document.createElement("div");
    host.innerHTML = await r.text();
    return {
      out: window.lifedashSerialize.serialize(host),
      anchors: [...host.querySelectorAll("a")].map((a) => [a.getAttribute("href"), a.textContent]),
    };
  }, source);
  const liveAnchors = await anchors(pg);
  // A link whose syntax was torn: "](" opened on a line and never closed,
  // or a "[label" whose "](" never came. Escaped brackets are literal text.
  const tornLink = source.split("\n").some((line) => {
    const t = line.replace(/\\[\[\]()]/g, "");
    return /\]\([^)]*$/.test(t) || /\[[^\]]*\]\((?![^)]*\))/.test(t);
  });
  // The browser writes a trailing space inside a run as U+00A0 and the
  // serializer folds it back to U+0020 (notes_serialize.js escapeText), so
  // the two DOMs are compared on what they MEAN, not on that one byte.
  const norm = (list) => JSON.stringify(list.map(([h, t]) =>
    [h, t.replace(/\u00a0/g, " ").replace(/\u200b/g, "")]));
  return {
    ...domFacts,
    stored: source,
    liveMarkdownMatchesStored: live === source,
    emptyLinkInSource: /\[\s*\]\(|\]\(\)/.test(source),
    doubledScheme: /https?:\/\/https?:\/\//.test(source),
    tornLink,
    rerenderRoundTrips: rerendered.out === source,
    rerendered: rerendered.out,
    anchorsAgree: norm(rerendered.anchors) === norm(liveAnchors),
    liveAnchors,
    rerenderedAnchors: rerendered.anchors,
  };
}

// One case: build the note, run `act`, wait for the save, gather everything.
async function runCase(key, title, body, act, pg = page) {
  const note = await openNote(pg, title, body);
  const result = {};
  try {
    Object.assign(result, (await act(note, result)) || {});
    result.saved = await settle(pg);
    result.dom = await dom(pg);
    result.md = await md(pg);
    result.invariants = await invariants(pg, note);
  } catch (err) {
    result.error = String(err && err.stack || err);
  }
  try { await closeNote(pg); } catch { /* the report is what matters */ }
  await drop(note);
  report[key] = result;
  return result;
}

// ======================================================== typing a URL
//
// POST /api/v1/notes refuses an empty body, so "an empty line" is a fresh
// line below one word of seed text -- reached with real keys, as a person
// would.
const SEED = "start";
async function freshLine(pg) {
  await pg.click("[data-note-modal-body]");
  await pg.keyboard.press("Control+End");
  await pg.keyboard.press("End");
  await pg.keyboard.press("Enter");
}

// 1 -- a bare URL on an empty line, then a space. The live autolink
// (notes.js linkifyTyped) fires on the SPACE; before that the text is plain.
await runCase("c1_typeUrlThenSpace", "15D c1", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("https://example.com/path");
  const beforeSpace = await anchors(page);
  await page.keyboard.type(" ");
  const afterSpace = await anchors(page);
  const c = await caret(page);
  return { beforeSpace, afterSpace, caretAfterSpace: c };
});

// 1b -- the same URL finished with ENTER instead of a space, then more
// typing. On main this put the new paragraph ABOVE the link and the next
// words in front of the URL, on the same line: the live autolink's wrap
// rebuilt the text node WebKit had already taken its split position from,
// and the default split resolved that stale position to the line's start.
// Inside a to-do as well, where the same stale split moved the URL into
// the NEXT item.
await runCase("c1_typeUrlThenEnter", "15D c1b", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("https://example.com/path");
  await page.keyboard.press("Enter");
  const caretAfterEnter = await caret(page);
  await page.keyboard.type("next line");
  return { caretAfterEnter, anchors: await anchors(page), caretAfterTyping: await caret(page) };
});
await runCase("c1_typeUrlThenEnterInTask", "15D c1c", "- [ ] first", async () => {
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.type(" https://example.com/t");
  await page.keyboard.press("Enter");
  await page.keyboard.type("second");
  return { anchors: await anchors(page), caretAfterTyping: await caret(page) };
});

// 2 -- URL then prose on the same line: the link must end at the space.
await runCase("c2_urlThenProse", "15D c2", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("https://example.com/path and then some words");
  return { anchors: await anchors(page) };
});

// 3 -- trailing punctuation. Where does the link end?
{
  const forms = {
    period: "see https://example.com. next",
    parens: "see (https://example.com) next",
    comma: "see https://example.com, next",
    question: "is it https://example.com? maybe",
    parensWithPath: "see (https://example.com/a_(b)) next",
    // "](https://…" is link syntax, not a parenthesised citation: neither
    // side autolinks a URL sitting in a link's own parentheses (the space
    // before ")" keeps case 4's hand-typed-link road from firing, so this
    // is purely the bare-URL rule under test).
    linkSyntax: "see [x](https://example.com ) next",
  };
  for (const [name, text] of Object.entries(forms)) {
    await runCase("c3_punct_" + name, "15D c3 " + name, SEED, async () => {
      await freshLine(page);
      await page.keyboard.type(text);
      return { typed: text, anchors: await anchors(page) };
    });
  }
}

// 4 -- markdown link syntax typed by hand.
await runCase("c4_typedMarkdownLink", "15D c4", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("[label](https://example.com) after");
  const liveAnchors = await anchors(page);
  return { liveAnchors };
});
// ...and one finished with Enter straight after the ")", where the caret is
// on the scaffolding the conversion left, then more typing on the new line.
await runCase("c4_typedMarkdownLinkThenEnter", "15D c4b", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("[label](https://example.com)");
  await page.keyboard.press("Enter");
  await page.keyboard.type("next");
  return { anchors: await anchors(page), caretAfterTyping: await caret(page) };
});

// 5 -- query string and fragment, ampersand and all.
await runCase("c5_queryAndFragment", "15D c5", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("https://example.com/p?a=1&b=2#frag ");
  return { anchors: await anchors(page), dom: await dom(page) };
});

// 6 -- the relative deep link the "Link to..." picker inserts, typed bare.
await runCase("c6_relativeDeepLink", "15D c6", SEED, async () => {
  await freshLine(page);
  await page.keyboard.type("go to /notes?note=5 now");
  return { anchors: await anchors(page) };
});

// ================================ caret and editing inside/around a link

const DOCS = "https://example.com/docs";
const MID = `read [the docs](${DOCS}) here`;
const END = `read [the docs](${DOCS})`;

// 7 -- click INSIDE the link text and type.
await runCase("c7_typeInsideLink", "15D c7", MID, async () => {
  let popup = context.waitForEvent("page", { timeout: 1200 }).catch(() => null);
  await clickBeforeChar(page, "[data-note-modal-body] a", 4);   // before "docs"
  const opened = !!(await popup);
  const before = await caret(page);
  await page.keyboard.type("Z");
  return { popupOpened: opened, caretBefore: before, anchors: await anchors(page), caretAfter: await caret(page) };
});

// 8 -- click at the very END of the link text and type. Mid-line and at
// end of line.
for (const [name, body] of [["midLine", MID], ["endLine", END]]) {
  await runCase("c8_typeAtLinkEnd_" + name, "15D c8 " + name, body, async () => {
    const text = await page.$eval("[data-note-modal-body] a", (a) => a.textContent);
    await clickAfterChar(page, "[data-note-modal-body] a", text.length - 1);
    const before = await caret(page);
    await page.keyboard.type("XY");
    return { caretBefore: before, anchors: await anchors(page), caretAfter: await caret(page) };
  });
}

// 9 -- click at the very START of the link and type.
await runCase("c9_typeAtLinkStart", "15D c9", MID, async () => {
  await clickBeforeChar(page, "[data-note-modal-body] a", 0);
  const before = await caret(page);
  await page.keyboard.type("Q");
  return { caretBefore: before, anchors: await anchors(page), caretAfter: await caret(page) };
});

// 10 -- caret after the link, Backspace repeatedly: through the whole label
// and one press past it, then type, so the report shows what an anchor
// that has lost every letter turns into and where the next letter lands.
await runCase("c10_backspaceThroughLink", "15D c10", END, async () => {
  const text = await page.$eval("[data-note-modal-body] a", (a) => a.textContent);
  await clickAfterChar(page, "[data-note-modal-body] a", text.length - 1);
  const steps = [];
  for (let i = 0; i < text.length + 1; i++) {
    await page.keyboard.press("Backspace");
    steps.push({ anchors: await anchors(page), md: await md(page) });
  }
  await page.keyboard.type("x");
  return { steps, afterTyping: { anchors: await anchors(page), md: await md(page), caret: await caret(page) } };
});

// 11 -- select the whole link text and type over it.
await runCase("c11_typeOverSelectedLink", "15D c11", MID, async () => {
  await page.evaluate(() => {
    const a = document.querySelector("[data-note-modal-body] a");
    const r = document.createRange();
    r.selectNodeContents(a);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
  });
  const selected = await page.evaluate(() => String(window.getSelection()));
  await page.keyboard.type("new");
  return { selected, anchors: await anchors(page), caretAfter: await caret(page) };
});
// The same with a real DRAG across exactly the label, whose boundary points
// land in text nodes rather than on the anchor itself -- the shape a mouse
// actually produces -- and with Backspace instead of typing, the other
// keystroke that replaces a selection.
await runCase("c11_dragWholeLabelAndType", "15D c11 drag", MID, async () => {
  const first = await charRect(page, "[data-note-modal-body] a", 0);
  const last = await charRect(page, "[data-note-modal-body] a", 7);
  await page.mouse.move(first.x + 1, first.y + first.h / 2);
  await page.mouse.down();
  await page.mouse.move(last.x + last.w - 1, last.y + last.h / 2, { steps: 12 });
  await page.mouse.up();
  const selected = await page.evaluate(() => String(window.getSelection()));
  await page.keyboard.type("new");
  return { selected, anchors: await anchors(page), caretAfter: await caret(page) };
});
await runCase("c11_backspaceSelectedLink", "15D c11 backspace", MID, async () => {
  await page.evaluate(() => {
    const a = document.querySelector("[data-note-modal-body] a");
    const r = document.createRange();
    r.selectNodeContents(a);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
  });
  await page.keyboard.press("Backspace");
  const afterDelete = { anchors: await anchors(page), md: await md(page) };
  await page.keyboard.type("gone");
  return { afterDelete, anchors: await anchors(page) };
});

// 12 -- select across the link boundary (prose + half the link) and delete.
await runCase("c12_deleteAcrossBoundary", "15D c12", MID, async () => {
  const a = await charRect(page, "[data-note-modal-body] a", 3);
  const p = await charRect(page, "[data-note-modal-body] p", 2);   // inside "read"
  await page.mouse.move(p.x, p.y + p.h / 2);
  await page.mouse.down();
  await page.mouse.move(a.x + a.w, a.y + a.h / 2, { steps: 10 });
  await page.mouse.up();
  const selected = await page.evaluate(() => String(window.getSelection()));
  await page.keyboard.press("Backspace");
  return { selected, anchors: await anchors(page) };
});

// 13 -- Enter in the middle of a link.
await runCase("c13_enterInsideLink", "15D c13", MID, async () => {
  await clickBeforeChar(page, "[data-note-modal-body] a", 4);
  await page.keyboard.press("Enter");
  const blocks = await page.evaluate(() =>
    [...document.querySelector("[data-note-modal-body]").children].map((b) => b.outerHTML));
  const caretAfterEnter = await caret(page);
  // ...and what the next keystroke on the new line does: it sits at the
  // very start of the second half of the link, and where it lands is the
  // difference between "the link split" and "everything I type is blue".
  await page.keyboard.type("W");
  return { blocks, anchors: await anchors(page), caretAfterEnter, caretAfterTyping: await caret(page) };
});

// 14 -- Enter immediately after a link at end of line, then type.
await runCase("c14_enterAfterLinkAtEol", "15D c14", END, async () => {
  const text = await page.$eval("[data-note-modal-body] a", (a) => a.textContent);
  await clickAfterChar(page, "[data-note-modal-body] a", text.length - 1);
  await page.keyboard.press("Enter");
  const caretOnNewLine = await caret(page);
  await page.keyboard.type("plain");
  return { caretOnNewLine, anchors: await anchors(page), caretAfter: await caret(page) };
});

// 15 -- Ctrl+Z after each of 7-14 restores exactly.
{
  const undoCases = {
    c7: [MID, async () => { await clickBeforeChar(page, "[data-note-modal-body] a", 4); await page.keyboard.type("Z"); }],
    c8: [END, async () => { await clickAfterChar(page, "[data-note-modal-body] a", 7); await page.keyboard.type("XY"); }],
    c9: [MID, async () => { await clickBeforeChar(page, "[data-note-modal-body] a", 0); await page.keyboard.type("Q"); }],
    c10: [END, async () => { await clickAfterChar(page, "[data-note-modal-body] a", 7); await page.keyboard.press("Backspace"); }],
    c11: [MID, async () => {
      await page.evaluate(() => {
        const a = document.querySelector("[data-note-modal-body] a");
        const r = document.createRange(); r.selectNodeContents(a);
        const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      });
      await page.keyboard.type("new");
    }],
    c12: [MID, async () => {
      const a = await charRect(page, "[data-note-modal-body] a", 3);
      const p = await charRect(page, "[data-note-modal-body] p", 2);
      await page.mouse.move(p.x, p.y + p.h / 2); await page.mouse.down();
      await page.mouse.move(a.x + a.w, a.y + a.h / 2, { steps: 10 }); await page.mouse.up();
      await page.keyboard.press("Backspace");
    }],
    c13: [MID, async () => { await clickBeforeChar(page, "[data-note-modal-body] a", 4); await page.keyboard.press("Enter"); }],
    c14: [END, async () => { await clickAfterChar(page, "[data-note-modal-body] a", 7); await page.keyboard.press("Enter"); await page.keyboard.type("plain"); }],
  };
  for (const [name, [body, act]] of Object.entries(undoCases)) {
    await runCase("c15_undo_" + name, "15D c15 " + name, body, async () => {
      const before = await md(page);
      await act();
      const after = await md(page);
      // Every keystroke above is one undo step in WebKit except a typed word,
      // which coalesces; press until the source stops changing or five tries.
      let restored = false;
      for (let i = 0; i < 6; i++) {
        await page.keyboard.press(UNDO);
        await page.waitForTimeout(60);
        if ((await md(page)) === before) { restored = true; break; }
      }
      return { before, after, restored, mdAfterUndo: await md(page) };
    });
  }
}

// ============================================================== pasting

async function pasteInto(pg, plain, html) {
  await pg.evaluate(([t, h]) => {
    const dt = new DataTransfer();
    dt.setData("text/plain", t);
    if (h) dt.setData("text/html", h);
    const ev = new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true });
    document.querySelector("[data-note-modal-body]").dispatchEvent(ev);
  }, [plain, html || ""]);
}

// 16 -- paste a bare URL.
await runCase("c16_pasteBareUrl", "15D c16", "before", async () => {
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.type(" ");   // the API trims a trailing space off a seed
  await pasteInto(page, "https://example.com/pasted");
  await page.waitForTimeout(300);
  const beforeSpace = await anchors(page);
  await page.keyboard.type(" ");
  return { beforeSpace, afterSpace: await anchors(page) };
});

// 17 -- paste a URL over a selection of plain text.
await runCase("c17_pasteUrlOverSelection", "15D c17", "click the docs now", async () => {
  await page.evaluate(() => {
    const p = document.querySelector("[data-note-modal-body] p");
    const t = p.firstChild;
    const r = document.createRange();
    r.setStart(t, 10); r.setEnd(t, 14);   // "docs"
    const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
  });
  const selected = await page.evaluate(() => String(window.getSelection()));
  await pasteInto(page, "https://example.com/over");
  await page.waitForTimeout(300);
  const linked = await anchors(page);
  // createLink leaves the label selected; the next letter must land AFTER
  // the link, not replace the label it just made.
  await page.keyboard.type("X");
  return { selected, anchors: linked, caretAfterTyping: await caret(page), anchorsAfterTyping: await anchors(page) };
});

// 18 -- paste rich HTML with an <a>.
await runCase("c18_pasteHtmlAnchor", "15D c18", "start", async () => {
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.type(" ");
  await pasteInto(page, "the docs",
    '<meta charset="utf-8"><a href="https://example.com/rich">the docs</a>');
  await page.waitForFunction(() =>
    document.querySelectorAll("[data-note-modal-body] a").length > 0, null, { timeout: 5000 })
    .catch(() => null);
  return { anchors: await anchors(page) };
});

// ============================================= the last and only block

// 19 -- a note whose ENTIRE body is one URL. markdown.py renders that as a
// link card (contenteditable="false", atomic), so "inside the link" here
// means the editable line the editor guarantees beside the card.
const ONLY = "https://example.com/only-a-link";
{
  const cardSel = "[data-note-modal-body] [data-link-url]";
  const clickCard = async () => {
    const a = await page.$(cardSel + " a");
    const box = await a.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  };
  await runCase("c19_only_clickAndType", "15D c19 a", ONLY, async () => {
    let popup = context.waitForEvent("page", { timeout: 1200 }).catch(() => null);
    await clickCard();
    const opened = !!(await popup);
    const before = await caret(page);
    await page.keyboard.type("typed beside");
    return { popupOpened: opened, caretBefore: before, anchors: await anchors(page) };
  });
  await runCase("c19_only_backspace", "15D c19 b", ONLY, async () => {
    await clickCard();
    await page.keyboard.press("Backspace");
    const after1 = { anchors: await anchors(page), md: await md(page) };
    await page.keyboard.press("Backspace");
    return { after1, after2: { anchors: await anchors(page), md: await md(page) } };
  });
  await runCase("c19_only_enterThenType", "15D c19 c", ONLY, async () => {
    await clickCard();
    await page.keyboard.press("Enter");
    const c = await caret(page);
    await page.keyboard.type("below");
    return { caretAfterEnter: c, anchors: await anchors(page) };
  });
  await runCase("c19_only_selectAllTypeOver", "15D c19 d", ONLY, async () => {
    await clickCard();
    await page.keyboard.press("Control+a");
    await page.keyboard.type("replaced");
    return { anchors: await anchors(page) };
  });
  await runCase("c19_only_undo", "15D c19 e", ONLY, async () => {
    await clickCard();
    const before = await md(page);
    await page.keyboard.press("Backspace");
    const after = await md(page);
    await page.keyboard.press(UNDO);
    await page.waitForTimeout(100);
    return { before, after, restored: (await md(page)) === before, mdAfterUndo: await md(page) };
  });
}

// 20 -- a URL as the LAST line of a long note, modal scrolled to it.
{
  const long = Array.from({ length: 40 }, (_, i) => `line ${i + 1} of filler prose`).join("\n\n")
    + `\n\nfinally [the docs](${DOCS})`;
  // Whatever actually scrolls -- at desktop width that is the backdrop the
  // panel sits in, not the panel's own [data-note-modal-scroll] -- found by
  // asking rather than assumed, plus the window, so a jump on any surface
  // is caught; the link has to start BELOW the fold or "did not jump"
  // would prove nothing.
  const scrollState = () => page.evaluate(() => {
    let panel = 0;
    for (const el of document.querySelectorAll("*")) if (el.scrollTop > panel) panel = el.scrollTop;
    return {
      panel,
      window: window.scrollY,
      linkTop: document.querySelector("[data-note-modal-body] a").getBoundingClientRect().top,
      viewport: window.innerHeight,
    };
  });
  await runCase("c20_lastLineScrolled", "15D c20", long, async () => {
    const unscrolled = await scrollState();
    const link = await page.$("[data-note-modal-body] a");
    await link.scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    const before = await scrollState();
    const text = await page.$eval("[data-note-modal-body] a", (a) => a.textContent);
    await clickAfterChar(page, "[data-note-modal-body] a", text.length - 1);
    await page.keyboard.type(" tail");
    await page.waitForTimeout(150);
    const after = await scrollState();
    const linkVisible = after.linkTop >= 0 && after.linkTop <= after.viewport;
    return {
      linkStartedBelowFold: unscrolled.linkTop > unscrolled.viewport,
      before, after,
      jumped: Math.abs(after.panel - before.panel) > 40 || Math.abs(after.window - before.window) > 40,
      linkVisible,
      anchors: await anchors(page),
    };
  });
}

// ================================================================ touch

// 21 -- the phone preset: a TAP inside a link places the caret and does not
// navigate. Two taps in a row a wobble apart stand in for the finger that
// moves a little under a real tap (the 3px drag threshold in
// wireLinkClicks). A long press is a pointer held 600ms: Playwright's
// WebKit has no touch long-press of its own (Touch is not constructible
// there), so this is the closest a headless build can get -- on a real
// phone the callout menu that gesture opens belongs to the browser, not
// the app, and nothing here could intercept it anyway.
{
  const phone = await browser.newContext({
    viewport: { width: 375, height: 812 }, hasTouch: true, isMobile: true,
  });
  const ppage = await phone.newPage();
  const papi = ppage.request;
  const note = await (await papi.post(BASE + "/api/v1/notes",
    { data: { title: "15D c21", body: MID } })).json();
  const result = {};
  try {
    await ppage.goto(BASE + "/notes?note=" + note.id);
    await ppage.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
    let popup = phone.waitForEvent("page", { timeout: 1200 }).catch(() => null);
    const r = await charRect(ppage, "[data-note-modal-body] a", 4);
    await ppage.touchscreen.tap(r.x + 1, r.y + r.h / 2);
    result.tapOpenedPopup = !!(await popup);
    result.stillOnNotes = ppage.url().includes("/notes");
    result.caretAfterTap = await caret(ppage);
    result.linkBarAfterTap = !!(await ppage.$(".note-linkbar"));
    await ppage.keyboard.type("T");
    result.anchorsAfterTapType = await anchors(ppage);

    // A second tap that lands 2px off the first -- under the drag threshold,
    // so it is still a tap: caret placed, bar shown, nothing opened.
    await ppage.keyboard.press("ArrowRight");   // collapse; a tap with a live selection is a selection
    popup = phone.waitForEvent("page", { timeout: 1200 }).catch(() => null);
    const r2 = await charRect(ppage, "[data-note-modal-body] a", 6);
    await ppage.touchscreen.tap(r2.x + 1, r2.y + r2.h / 2);
    await ppage.touchscreen.tap(r2.x + 3, r2.y + r2.h / 2 + 1);
    result.wobbleTapOpenedPopup = !!(await popup);
    result.caretAfterWobbleTap = await caret(ppage);

    // Tap-and-hold.
    popup = phone.waitForEvent("page", { timeout: 1200 }).catch(() => null);
    await ppage.mouse.move(r.x + 1, r.y + r.h / 2);
    await ppage.mouse.down();
    await ppage.waitForTimeout(600);
    await ppage.mouse.up();
    result.holdOpenedPopup = !!(await popup);
    result.stillOnNotesAfterHold = ppage.url().includes("/notes");
    result.caretAfterHold = await caret(ppage);
    result.saved = await settle(ppage);
    result.md = await md(ppage);
    result.invariants = await invariants(ppage, note);
  } catch (err) {
    result.error = String(err && err.stack || err);
  }
  report.c21_touch = result;
  await phone.close();
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
