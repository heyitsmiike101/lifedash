// Real-WebKit checks for the slash menu, run as a PHONE experiences it.
//
// The trick that makes this a real test: on iOS Safari a software-keyboard
// press reaches JS as keydown{key:"Unidentified", keyCode:229} while the
// engine still performs the real editing action. Playwright's iPhone device
// profile does not reproduce that -- it sends proper key events -- so it is
// installed here by patching the `key` getter. The app's listeners then see
// exactly what a phone sends, and the browser's own default is untouched.
//
// Without this, every check below passes on a desktop build while the menu
// is unusable on the phone, which is precisely how the bug shipped.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_slash.mjs <base-url>");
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
await context.addInitScript(() => {
  const key = Object.getOwnPropertyDescriptor(KeyboardEvent.prototype, "key");
  Object.defineProperty(KeyboardEvent.prototype, "key", {
    get() { return this.type === "keydown" ? "Unidentified" : key.get.call(this); },
    configurable: true,
  });
  const code = Object.getOwnPropertyDescriptor(KeyboardEvent.prototype, "keyCode");
  Object.defineProperty(KeyboardEvent.prototype, "keyCode", {
    get() { return this.type === "keydown" ? 229 : code.get.call(this); },
    configurable: true,
  });
});
const page = await context.newPage();

const MODAL = "[data-note-modal-body]";

async function openNote(title, body) {
  const note = await (await page.request.post(BASE + "/api/v1/notes",
    { data: { title, body } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => {
    const tile = [...document.querySelectorAll(".note-tile")]
      .find((x) => x.textContent.includes(t));
    tile.querySelector('[hx-post$="/editing"]').click();
  }, title);
  // The modal's DOM lands a settle-tick before its editor listeners do.
  await page.waitForSelector(`${MODAL}[data-note-editor-ready="1"]`);
  return note;
}

async function caretIn(match, where) {
  await page.evaluate(([m, w]) => {
    const ed = document.querySelector("[data-note-modal-body]");
    const walk = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
    let node = null;
    while (walk.nextNode()) {
      if (walk.currentNode.textContent.includes(m)) { node = walk.currentNode; break; }
    }
    const r = document.createRange();
    r.setStart(node, w === "start" ? 0 : node.textContent.length);
    r.collapse(true);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    ed.focus();
  }, [match, where]);
}

const menuUp = () => page.evaluate(() => !!document.querySelector(".note-slash"));
const markdown = () => page.evaluate(() =>
  window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));
// The API's DELETE, not the wall's delete button: that one ARCHIVES, which
// on a real instance leaves every scratch note this file made sitting in
// someone's archive for thirty days. These notes are seconds old and nobody
// wants them back.
const drop = (note) => page.request.delete(BASE + `/api/v1/notes/${note.id}`);

const report = {};

// 1 -- a heading on a new line: the menu must APPLY on Enter, not sit there
//      while the line splits and the "/h1" stays behind as text.
let note = await openNote("slash new line", "some data");
await caretIn("some data", "end");
await page.keyboard.press("Enter");
await page.waitForTimeout(150);
await page.keyboard.type("/h1");
await page.waitForTimeout(200);
report.menuOpensOnNewLine = await menuUp();
await page.keyboard.press("Enter");
await page.waitForTimeout(200);
await page.keyboard.type("My Header");
await page.waitForTimeout(200);
report.newLine = await markdown();
await drop(note);

// 2 -- "/" at the START of a line that already has words: giving a line you
//      already wrote a heading is the ordinary case, and it used to refuse.
note = await openNote("slash before text", "already written line");
await caretIn("already written line", "start");
await page.keyboard.type("/h1");
await page.waitForTimeout(200);
report.menuOpensBeforeText = await menuUp();
await page.keyboard.press("Enter");
await page.waitForTimeout(200);
report.beforeText = await markdown();
await drop(note);

// 3 -- guards: a URL's slashes and a fraction are not commands.
note = await openNote("slash guards", "seed");
await caretIn("seed", "end");
await page.keyboard.press("Enter");
await page.keyboard.type("http://example.com/x");
await page.waitForTimeout(200);
report.urlOpensMenu = await menuUp();
await page.keyboard.press("Enter");
await page.keyboard.type("about 1/2 of");
await page.waitForTimeout(200);
report.fractionOpensMenu = await menuUp();
await drop(note);

// 4 -- Round 9: "slash commands don't work in the middle of a line of
// text." "/" typed anywhere now opens the menu, provided the character
// right before it is a space (or the line's own start, case 2 above) -- so
// this checks BOTH halves: a mid-line "/" after a space DOES trigger, and
// one glued to a letter (no preceding space) still does not, matching
// "3/4"'s own guard from case 3.
note = await openNote("slash mid-line", "Buy milk and");
await caretIn("Buy milk and", "end");
await page.keyboard.type(" /task");
await page.waitForTimeout(200);
report.midLineOpensMenu = await menuUp();
// The menu is anchored AT THE CARET (placeAttachPopover), not at the top
// of the note -- far enough right, after "Buy milk and ", that a menu still
// pinned under the box (its old position) would visibly disagree.
report.midLineMenuPosition = await page.evaluate(() => {
  const menu = document.querySelector(".note-slash");
  const box = document.querySelector("[data-note-modal-body]");
  if (!menu || !box) return null;
  const menuRect = menu.getBoundingClientRect();
  const boxRect = box.getBoundingClientRect();
  return { menuLeft: menuRect.left, menuTop: menuRect.top, boxLeft: boxRect.left, boxTop: boxRect.top };
});
await page.keyboard.press("Enter");
await page.waitForTimeout(200);
// A block command chosen mid-line converts the CURRENT block (same as a
// toolbar click mid-line) rather than only acting on text after the caret.
report.midLineChosen = await markdown();
await drop(note);

// 5 -- glued to a letter, mid-line: "3/4" must still not open anything.
note = await openNote("slash mid-word guard", "seed");
await caretIn("seed", "end");
await page.keyboard.press("Enter");
await page.keyboard.type("price is 3/4 done");
await page.waitForTimeout(200);
report.midWordGuardHolds = await menuUp();
await drop(note);

// 6 -- the @mention autocomplete popover (slice 9E), under the same iOS
// keydown-lies patch as everything above: Enter reaches the app as
// keydown{key:"Unidentified"}, so ONLY the beforeinput branch can apply the
// highlighted match -- if acPick were reachable solely from the keydown
// handler (the way it also is for a hardware keyboard), picking a mention
// on a phone would silently do nothing, the exact bug class this whole file
// exists to catch for the "/" menu.
await page.request.post(BASE + "/ui/settings/actors", {
  form: { handle: "scout", display_name: "Scout" },
});
note = await openNote("slash mention autocomplete", "seed");
await caretIn("seed", "end");
await page.keyboard.press("Enter");
await page.keyboard.type("hey @sco");
await page.waitForTimeout(300);
report.mentionMenuOpensOnPhone = await page.evaluate(
  () => !!document.querySelector(".note-autocomplete .note-autocomplete-item"),
);
await page.keyboard.press("Enter");
await page.waitForTimeout(200);
report.mentionPickedOnPhone = await markdown();
report.mentionMenuClosedAfterPick = await page.evaluate(
  () => !document.querySelector(".note-autocomplete"),
);
await drop(note);

await browser.close();
console.log(JSON.stringify(report));
