// A remote edit must not disturb the block (or the caret inside it) that the
// local writer is typing in -- the "unrelated remote change replaces the
// block under the caret" bug.
//
// collab.js's patchBody used to decide which blocks to replace by comparing
// outerHTML of live blocks against freshly server-rendered ones; a live
// block carries editor-only artefacts (hl-* spans, data-hl-stamp, &nbsp;,
// <b>/<i>, ...) a rendered one never has, so an untouched block read as
// "changed" and was replaced under the caret. It now compares each block's
// serialized markdown. This check injects exactly such an artefact (a span
// plus a data attribute that do not change the markdown) into the block A is
// typing in, then has B edit a DIFFERENT block while A keeps typing:
//   case 1: B appends text to block 0 (same block count)
//   case 2: B adds a new paragraph after block 0 (block count differs)
// and asserts, in A: the caret block's DOM NODE is the same node as before,
// the caret is still at the end of what A typed, and B's change did appear.
//
// Usage: node check_collab_caret.mjs <base-url> <webkit|chromium>
// Reports JSON on stdout; exit 2 if the engine isn't installed.

const BASE = process.argv[2];
const ENGINE = process.argv[3] || "webkit";
if (!BASE) {
  console.error("usage: node check_collab_caret.mjs <base-url> <webkit|chromium>");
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

const pageErrors = [];
const ctxA = await browser.newContext();
const ctxB = await browser.newContext();
const A = await ctxA.newPage();
const B = await ctxB.newPage();
A.on("pageerror", (e) => pageErrors.push("A: " + e.message));
B.on("pageerror", (e) => pageErrors.push("B: " + e.message));
const api = A.request;

const TITLE = "Collab caret check " + ENGINE;
const note = await (await api.post(BASE + "/api/v1/notes", {
  data: { title: TITLE, body: "alpha\n\nbravo\n\ncharlie\n\ndelta" },
})).json();

async function openOn(page, name) {
  await page.goto(BASE + "/notes");
  await page.evaluate((n) => {
    const meta = document.querySelector('meta[name="device-name"]') || document.head.appendChild(
      Object.assign(document.createElement("meta"), { name: "device-name" }));
    meta.content = n;
  }, name);
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), TITLE);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
}

const BODY = "[data-note-modal-body]";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Caret in A as {block, text-of-block, offset}, measured with a Range from the
// block's start so it needs nothing from collab.js.
async function caretInfo(page) {
  return page.evaluate((sel) => {
    const body = document.querySelector(sel);
    const s = getSelection();
    if (!s.rangeCount || !body.contains(s.anchorNode)) return null;
    const r = s.getRangeAt(0);
    let blk = r.startContainer;
    while (blk && blk.parentNode !== body) blk = blk.parentNode;
    if (!blk) return null;
    const pre = document.createRange();
    pre.selectNodeContents(blk);
    pre.setEnd(r.startContainer, r.startOffset);
    return {
      block: [...body.children].indexOf(blk),
      text: blk.textContent,
      offset: pre.toString().length,
      sameNode: window.__blk === blk,
    };
  }, BODY);
}

async function waitFor(fn, ms) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (await fn()) return true;
    await sleep(100);
  }
  return false;
}

const report = { engine: ENGINE };

await openOn(A, "Alice");
await openOn(B, "Bob");
await sleep(600);

// Artefact in A's last block: changes outerHTML, not the markdown.
await A.evaluate((sel) => {
  const blk = document.querySelector(sel).children[3];
  blk.innerHTML = '<span class="hl-x" data-hl-stamp="1">delta</span>';
  window.__blk = blk;
}, BODY);
await A.click(`${BODY} > :nth-child(4)`);
await A.keyboard.press("End");

// ---- case 1: B edits block 0 while A types in block 3 ----
const typedA = "123456";
const bWork1 = (async () => {
  await sleep(250);
  await B.click(`${BODY} > :nth-child(1)`);
  await B.keyboard.press("End");
  await B.keyboard.type(" REMOTE", { delay: 20 });
})();
await A.keyboard.type(typedA, { delay: 150 });
await bWork1;
report.case1Converged = await waitFor(
  async () => (await A.evaluate((s) => document.querySelector(s).children[0].textContent, BODY)).includes("REMOTE"),
  10000);
await sleep(1800);   // past the typing-quiet window and any deferred retry
report.case1Caret = await caretInfo(A);
report.case1Texts = await A.evaluate((s) => [...document.querySelector(s).children].map((c) => c.textContent), BODY);

// ---- case 2: B inserts a paragraph after block 0 (block count changes) ----
const bWork2 = (async () => {
  await sleep(250);
  await B.click(`${BODY} > :nth-child(1)`);
  await B.keyboard.press("End");
  await B.keyboard.press("Enter");
  await B.keyboard.type("inserted", { delay: 20 });
})();
await A.keyboard.type("789", { delay: 150 });
await bWork2;
report.case2Converged = await waitFor(
  async () => (await A.evaluate((s) => [...document.querySelector(s).children].some((c) => c.textContent === "inserted"), BODY)),
  10000);
await sleep(1800);
report.case2Caret = await caretInfo(A);
report.case2Texts = await A.evaluate((s) => [...document.querySelector(s).children].map((c) => c.textContent), BODY);

await sleep(1500);
report.stored = (await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json()).body;
report.pageErrors = pageErrors;

await api.delete(BASE + `/api/v1/notes/${note.id}`);
await browser.close();
console.log(JSON.stringify(report));
