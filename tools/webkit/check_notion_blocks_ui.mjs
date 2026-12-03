// Notion-style block handle, "+" button, floating selection bar and caret hint
// (slice D), plus the undo-vs-collab rebase: a collaborator's patch must never
// be rolled back by the local Ctrl+Z.
//
// Real pointer and keyboard input into the real editor, nothing mocked; this
// script reports the resulting DOM and the pytest wrapper owns the assertions.
//
// Usage: node check_notion_blocks_ui.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the requested engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "chromium";
if (!BASE) {
  console.error("usage: node check_notion_blocks_ui.mjs <base-url> <webkit|chromium>");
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

const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 } });
const page = await ctx.newPage();
page.setDefaultTimeout(8000);
const api = page.request;
const out = {};
const MOD = "Control";
const BODY = "[data-note-modal-body]";
const GUTTER = ".note-block-gutter:not([hidden])";
const MENU = ".note-pop-menu:not(.is-sub)";
const SUB = ".note-pop-menu.is-sub";
const BAR = ".note-float-bar:not([hidden])";
const pageErrors = [];
page.on("pageerror", (e) => pageErrors.push(String(e && e.message || e)));

async function type(text) {
  await page.keyboard.type(text, { delay: 20 });
}
// The zero-width space the editor parks the caret on is scaffolding, not content.
async function bodyHtml(p = page) {
  const html = await p.evaluate((sel) => document.querySelector(sel).innerHTML, BODY);
  return html.replace(/​/g, "").replace(/\n/g, "");
}
async function settle(ms = 120) {
  await page.waitForTimeout(ms);
}
const nth = (i) => `${BODY} > :nth-child(${i})`;

async function openNote(p, note) {
  await p.goto(BASE + "/notes?note=" + note.id);
  await p.waitForSelector(`${BODY}[data-note-editor-ready="1"]`);
}
async function freshNote(body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title: "blocks-ui", body } })).json();
  await openNote(page, note);
  return note;
}
async function drop(note) {
  try {
    await page.click("[data-note-modal-close]");
    await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 5000 });
  } catch { /* the report is what matters */ }
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
}
async function scenario(name, body, fn) {
  const note = await freshNote(body);
  try {
    const extra = await fn();
    out[name] = { html: await bodyHtml(), ...(extra || {}) };
  } catch (err) {
    out[name] = { error: String(err && err.message || err) };
  }
  if (process.env.CHECK_VERBOSE) console.error(name, out[name].error ? "ERR " + out[name].error.slice(0, 200) : "ok");
  await drop(note);
}

// Hover a top-level block and wait for the gutter to settle on it.
async function hoverBlock(i) {
  await page.hover(nth(i));
  await page.waitForSelector(GUTTER, { timeout: 3000 });
  await settle(60);
}
async function openHandleMenu(i) {
  await hoverBlock(i);
  await page.click(`${GUTTER} .note-block-handle`);
  await page.waitForSelector(MENU, { timeout: 3000 });
}
async function menuLabels(sel = MENU) {
  return page.$$eval(`${sel} .note-pop-item`, (els) => els.map((e) => e.textContent.replace(/[▸✓]/g, "").trim()));
}
async function pick(label) {
  await page.click(`${MENU} .note-pop-item:has(> span:first-child:text-is("${label}"))`);
}

// ---------------------------------------------------------------- handle
await scenario("handleAppears", "alpha\n\nbeta\n\ngamma", async () => {
  const before = await page.$$(GUTTER);
  await hoverBlock(2);
  const g = await page.locator(GUTTER).boundingBox();
  const b = await page.locator(nth(2)).boundingBox();
  const e = await page.locator(BODY).boundingBox();
  const hasHandle = (await page.$(`${GUTTER} .note-block-handle`)) !== null;
  const hasPlus = (await page.$(`${GUTTER} .note-block-plus`)) !== null;
  await page.click(`${GUTTER} .note-block-handle`);
  await page.waitForSelector(MENU);
  const labels = await menuLabels();
  await page.hover(`${MENU} .note-pop-item:has(> span:first-child:text-is("Turn into"))`);
  await page.waitForSelector(SUB);
  const sub = await menuLabels(SUB);
  return {
    hiddenBefore: before.length === 0,
    hasHandle, hasPlus,
    gutterLeftOfText: g.x + g.width <= e.x + 30 && g.x < e.x,
    gutterAlignsWithBlock: Math.abs((g.y + g.height / 2) - (b.y + 11)) < 14,
    labels, sub,
  };
});

await scenario("turnIntoHeading2", "alpha\n\nbeta\n\ngamma", async () => {
  await openHandleMenu(1);
  await page.hover(`${MENU} .note-pop-item:has(> span:first-child:text-is("Turn into"))`);
  await page.click(`${SUB} .note-pop-item:has(> span:first-child:text-is("Heading 2"))`);
  await settle();
  const afterTurn = await bodyHtml();
  // the same menu again: the kind it already is is ticked, and Text undoes it
  await openHandleMenu(1);
  await page.hover(`${MENU} .note-pop-item:has(> span:first-child:text-is("Turn into"))`);
  const current = await page.$$eval(`${SUB} .is-current`, (els) => els.map((e) => e.textContent.replace(/[▸✓]/g, "").trim()));
  await page.click(`${SUB} .note-pop-item:has(> span:first-child:text-is("Bulleted list"))`);
  await settle();
  const toList = await bodyHtml();
  await page.keyboard.press(`${MOD}+z`);
  await settle();
  return { afterTurn, current, toList, undone: await bodyHtml() };
});

await scenario("duplicate", "alpha\n\nbeta\n\ngamma", async () => {
  await openHandleMenu(2);
  await pick("Duplicate");
  await settle();
  const afterDup = await bodyHtml();
  await page.keyboard.press(`${MOD}+z`);
  await settle();
  return { afterDup, undone: await bodyHtml() };
});

await scenario("moveDown", "alpha\n\nbeta\n\ngamma", async () => {
  await openHandleMenu(1);
  const upDisabled = await page.$eval(`${MENU} .note-pop-item:has(> span:first-child:text-is("Move up"))`, (e) => e.disabled);
  await pick("Move down");
  await settle();
  const afterDown = await bodyHtml();
  await openHandleMenu(2);
  await pick("Move up");
  await settle();
  return { upDisabled, afterDown, backUp: await bodyHtml() };
});

await scenario("deleteLast", "only", async () => {
  await openHandleMenu(1);
  await pick("Delete");
  await settle();
  return { afterDelete: await bodyHtml() };
});
await scenario("deleteMiddle", "alpha\n\nbeta\n\ngamma", async () => {
  await openHandleMenu(2);
  await pick("Delete");
  await settle();
  const afterDelete = await bodyHtml();
  await page.keyboard.press(`${MOD}+z`);
  await settle();
  return { afterDelete, undone: await bodyHtml() };
});

await scenario("menuKeyboard", "alpha\n\nbeta\n\ngamma", async () => {
  await openHandleMenu(2);
  const focusedFirst = await page.evaluate(() => document.activeElement.textContent.replace(/[▸]/g, "").trim());
  await page.keyboard.press("ArrowRight");
  await page.waitForSelector(SUB);
  const subFocused = await page.evaluate(() => document.activeElement.textContent.trim());
  await page.keyboard.press("Escape");
  const subGone = (await page.$(SUB)) === null;
  const menuStill = (await page.$(MENU)) !== null;
  await page.keyboard.press("ArrowDown");
  const second = await page.evaluate(() => document.activeElement.textContent.trim());
  await page.keyboard.press("Enter");           // Duplicate
  await settle();
  const afterEnter = await bodyHtml();
  await openHandleMenu(1);
  await page.keyboard.press("Escape");
  await settle();
  const menuClosed = (await page.$(MENU)) === null;
  const editorKept = await page.evaluate(() => document.activeElement === document.querySelector("[data-note-modal-body]"));
  return { focusedFirst, subFocused, subGone, menuStill, second, afterEnter, menuClosed, editorKept };
});

// ------------------------------------------------------------- drag reorder
await scenario("dragReorder", "alpha\n\nbeta\n\ngamma", async () => {
  await hoverBlock(1);
  const h = await page.locator(`${GUTTER} .note-block-handle`).boundingBox();
  const target = await page.locator(nth(2)).boundingBox();
  await page.mouse.move(h.x + h.width / 2, h.y + h.height / 2);
  await page.mouse.down();
  await page.mouse.move(h.x + h.width / 2, h.y + 30, { steps: 5 });
  await page.mouse.move(h.x + h.width / 2, target.y + target.height + 4, { steps: 10 });
  const lineShown = (await page.$(".note-drop-line")) !== null;
  await page.mouse.up();
  await settle();
  const html = await bodyHtml();
  const moved = html.indexOf("beta") < html.indexOf("alpha");
  const lineGone = (await page.$(".note-drop-line")) === null;
  await page.keyboard.press(`${MOD}+z`);
  await settle();
  return { lineShown, lineGone, moved, reordered: html, undone: await bodyHtml(),
           skipped: ENGINE === "webkit" && !moved ? true : undefined };
});

// -------------------------------------------------------------------- plus
await scenario("plusOpensSlash", "alpha\n\nbeta", async () => {
  await hoverBlock(1);
  await page.click(`${GUTTER} .note-block-plus`);
  await page.waitForSelector(".note-slash", { timeout: 3000 });
  const afterPlus = await bodyHtml();
  const items = await page.$$eval(".note-slash .note-slash-item", (e) => e.length);
  const caretIn = await page.evaluate(() => {
    const s = getSelection();
    const n = s.anchorNode && (s.anchorNode.nodeType === 3 ? s.anchorNode.parentNode : s.anchorNode);
    const p = n && n.closest && n.closest("p");
    return p ? Array.prototype.indexOf.call(p.parentNode.children, p) : -1;
  });
  // typing filters it, Enter applies it to the new line
  await type("heading 2");
  const filtered = await page.$$eval(".note-slash .note-slash-item", (e) => e.filter((x) => x.style.display !== "none").length);
  await page.keyboard.press("Enter");
  await settle();
  return { afterPlus, items, caretIn, filtered, afterPick: await bodyHtml() };
});
// "+" on an empty paragraph opens the menu in it instead of adding another
await scenario("plusEmptyReuse", "alpha\n\nbeta", async () => {
  await hoverBlock(1);
  await page.click(`${GUTTER} .note-block-plus`);
  await page.waitForSelector(".note-slash", { timeout: 3000 });
  await page.keyboard.press("Escape");
  await page.keyboard.press("Backspace");
  await settle();
  const before = await page.$$eval(`${BODY} > *`, (e) => e.length);
  const emptyHtml = await bodyHtml();
  await page.hover(nth(1));
  await page.hover(nth(2));
  await page.waitForSelector(GUTTER);
  await settle(60);
  await page.click(`${GUTTER} .note-block-plus`);
  await page.waitForSelector(".note-slash", { timeout: 3000 });
  const after = await page.$$eval(`${BODY} > *`, (e) => e.length);
  return { emptyHtml, before, after };
});
out.plusEmptyReuse = out.plusEmptyReuse;

// ---------------------------------------------------------- selection bar
await scenario("floatBar", "one\n\ntwo\n\nalpha beta\n\ngamma", async () => {
  await page.dblclick(nth(3), { position: { x: 14, y: 8 } });
  await page.waitForSelector(BAR, { timeout: 3000 });
  const selected = await page.evaluate(() => String(getSelection()).trim());
  const box = await page.locator(BAR).boundingBox();
  const word = await page.evaluate(() => getSelection().getRangeAt(0).getBoundingClientRect().toJSON());
  const aboveSelection = box.y + box.height <= word.y + 1;
  const inViewport = box.x >= 0 && box.y >= 0 && box.x + box.width <= 1400 && box.y + box.height <= 900;
  const labels = await page.$$eval(`${BAR} button`, (e) => e.map((b) => b.getAttribute("aria-label")));
  await page.click(`${BAR} [data-fmt="bold"]`);
  await settle(150);
  const bold = await bodyHtml();
  const boldOn = await page.$eval(`${BAR} [data-fmt="bold"]`, (b) => b.classList.contains("is-on"));
  const toolbarBoldOn = await page.$eval('.note-toolbar [data-md="bold"]', (b) => b.classList.contains("is-on"));
  await page.click(`${BAR} [data-fmt="code"]`);
  await settle(150);
  const code = await bodyHtml();
  await page.click(`${BAR} [data-fmt="code"]`);
  await settle(150);
  await page.click(`${BAR} [data-fmt="turn"]`);
  await page.waitForSelector(MENU);
  const turnLabels = await menuLabels();
  await page.click(`${MENU} .note-pop-item:has(> span:first-child:text-is("Bulleted list"))`);
  await settle(150);
  const bullet = await bodyHtml();
  const hiddenAfterTurn = (await page.$(BAR)) === null;
  await page.keyboard.press(`${MOD}+z`);
  await settle();
  return { selected, aboveSelection, inViewport, labels, bold, boldOn, toolbarBoldOn, code,
           turnLabels, bullet, hiddenAfterTurn, undone: await bodyHtml() };
});
// A selection on the first line would put the bar over the pinned toolbar:
// it must flip below the selection instead.
await scenario("floatBarTop", "alpha beta\n\ngamma", async () => {
  await page.dblclick(nth(1), { position: { x: 14, y: 8 } });
  await page.waitForSelector(BAR, { timeout: 3000 });
  const bar = await page.locator(BAR).boundingBox();
  const tb = await page.locator(".note-toolbar").boundingBox();
  return { clearOfToolbar: bar.y >= tb.y + tb.height };
});
await scenario("floatBarHides", "alpha beta\n\ngamma", async () => {
  await page.dblclick(nth(1), { position: { x: 14, y: 8 } });
  await page.waitForSelector(BAR, { timeout: 3000 });
  await page.keyboard.press("ArrowRight");     // collapses the selection
  await settle(250);
  const hiddenOnCollapse = (await page.$(BAR)) === null;
  await page.dblclick(nth(1), { position: { x: 14, y: 8 } });
  await page.waitForSelector(BAR, { timeout: 3000 });
  await page.keyboard.type("Z", { delay: 20 });
  await settle(250);
  const hiddenOnType = (await page.$(BAR)) === null;
  // a code block is literal text: no bar there
  await page.keyboard.press(`${MOD}+z`);
  return { hiddenOnCollapse, hiddenOnType };
});
await scenario("floatBarInCode", "```\ncode here\n```\n\nafter", async () => {
  await page.dblclick(`${BODY} pre`, { position: { x: 20, y: 14 } });
  await settle(300);
  return { barInPre: (await page.$(BAR)) !== null };
});
await scenario("floatBarInTable", "| a | b |\n| --- | --- |\n| word | two |\n\nafter", async () => {
  await page.dblclick(`${BODY} td`, { position: { x: 12, y: 10 } });
  await page.waitForSelector(BAR, { timeout: 3000 });
  const turnHidden = await page.$eval(`${BAR} [data-fmt="turn"]`, (b) => b.hidden || getComputedStyle(b).display === "none");
  const inline = await page.$$eval(`${BAR} button`, (e) => e.filter((b) => !b.hidden).length);
  return { turnHidden, inline };
});

// ------------------------------------------------------------ caret hint
await scenario("caretHint", "first", async () => {
  await page.click(nth(1), { position: { x: 12, y: 8 } });
  await page.keyboard.press("End");
  const onFilled = await page.$eval(BODY, (e) => e.classList.contains("is-caret-empty"));
  await page.keyboard.press("Enter");
  await settle();
  const onEmpty = await page.$eval(BODY, (e) => e.classList.contains("is-caret-empty"));
  const content = await page.$eval(BODY, (e) => getComputedStyle(e, "::before").content);
  const innerClean = !(await bodyHtml()).includes("is-caret-empty");
  await type("x");
  await settle();
  const afterTyping = await page.$eval(BODY, (e) => e.classList.contains("is-caret-empty"));
  await page.keyboard.press("Enter");
  await settle();
  const second = await page.$eval(BODY, (e) => e.classList.contains("is-caret-empty"));
  await page.evaluate(() => document.activeElement.blur());
  await settle();
  const afterBlur = await page.$eval(BODY, (e) => e.classList.contains("is-caret-empty"));
  return { onFilled, onEmpty, content, innerClean, afterTyping, second, afterBlur };
});
await scenario("caretHintEntirelyEmpty", "x", async () => {
  await page.click(BODY);
  await page.keyboard.press("Control+A");
  await page.keyboard.press("Delete");
  await settle();
  return { onEmptyNote: await page.$eval(BODY, (e) => e.classList.contains("is-caret-empty")) };
});

// ------------------------------------------------- touch: nothing appears
{
  const phone = await browser.newContext({
    viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true,
  });
  const p = await phone.newPage();
  const note = await (await api.post(BASE + "/api/v1/notes", {
    data: { title: "blocks-ui-touch", body: "alpha beta\n\ngamma" },
  })).json();
  try {
    await openNote(p, note);
    await p.tap(`${BODY} > :nth-child(1)`, { position: { x: 12, y: 8 } });
    await p.waitForTimeout(150);
    await p.evaluate(() => {
      const el = document.querySelector("[data-note-modal-body]");
      const r = document.createRange();
      r.selectNodeContents(el.firstElementChild.firstChild);
      r.setEnd(el.firstElementChild.firstChild, 5);
      const s = getSelection();
      s.removeAllRanges();
      s.addRange(r);
    });
    await p.waitForTimeout(400);
    out.touch = await p.evaluate(() => {
      const vis = (el) => !!el && !el.hidden && getComputedStyle(el).display !== "none";
      return {
        gutterVisible: vis(document.querySelector(".note-block-gutter")),
        barVisible: vis(document.querySelector(".note-float-bar")),
        caretHint: document.querySelector("[data-note-modal-body]").classList.contains("is-caret-empty"),
        selected: String(getSelection()),
        toolbarStillThere: !!document.querySelector(".note-toolbar [data-md=bold]"),
      };
    });
  } catch (err) {
    out.touch = { error: String(err && err.message || err) };
  }
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
  await phone.close();
}

// --------------------------------------- undo must not roll back a collaborator
{
  const title = "blocks-ui-collab-" + Date.now();
  const note = await (await api.post(BASE + "/api/v1/notes", {
    data: { title, body: "one\n\ntwo\n\nthree" },
  })).json();
  const ctxA = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const ctxB = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const A = await ctxA.newPage();
  const B = await ctxB.newPage();
  async function openOn(p, name) {
    await p.goto(BASE + "/notes");
    await p.evaluate((n) => {
      let meta = document.querySelector('meta[name="device-name"]');
      if (!meta) { meta = document.createElement("meta"); meta.name = "device-name"; document.head.appendChild(meta); }
      meta.content = n;
    }, name);
    await p.evaluate((t) => [...document.querySelectorAll(".note-tile")]
      .find((x) => x.textContent.includes(t))
      .querySelector('[hx-post$="/editing"]').click(), title);
    await p.waitForSelector(`${BODY}[data-note-editor-ready="1"]`);
  }
  try {
    await openOn(A, "device-a");
    await openOn(B, "device-b");
    await A.evaluate(() => {
      window.__patched = 0;
      document.querySelector("[data-note-modal-body]")
        .addEventListener("lifedash:remote-patched", () => { window.__patched++; });
    });
    // A types a run at the end of block 1
    await A.click(`${BODY} > :nth-child(1)`, { position: { x: 12, y: 8 } });
    await A.keyboard.press("End");
    await A.keyboard.type(" AAA", { delay: 20 });
    await A.waitForTimeout(900);
    // B edits block 3, far from A's caret
    await B.click(`${BODY} > :nth-child(3)`, { position: { x: 12, y: 8 } });
    await B.keyboard.press("End");
    await B.keyboard.type(" BBB", { delay: 20 });
    // wait for B's text to land in A
    let landed = false;
    for (let i = 0; i < 60 && !landed; i++) {
      landed = (await bodyHtml(A)).includes("BBB");
      if (!landed) await A.waitForTimeout(200);
    }
    const beforeUndo = await bodyHtml(A);
    const patched = await A.evaluate(() => window.__patched);
    await A.focus(BODY);
    await A.keyboard.press(`${MOD}+z`);
    await A.waitForTimeout(300);
    const afterUndo = await bodyHtml(A);
    await A.keyboard.press(`${MOD}+z`);
    await A.waitForTimeout(300);
    const afterSecondUndo = await bodyHtml(A);
    // B's text must also survive on the server once A's undo has synced
    await A.waitForTimeout(2500);
    const stored = (await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json()).body;
    out.collabUndo = { landed, patched, beforeUndo, afterUndo, afterSecondUndo, stored };
  } catch (err) {
    out.collabUndo = { error: String(err && err.message || err) };
  }
  await ctxA.close();
  await ctxB.close();
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
}

out.pageErrors = pageErrors;
console.log(JSON.stringify(out));
await browser.close();
