// #47 note references, and the slash menu's "Link to…" picker, end to end.
//
// Three things only a real browser can answer: does typing "#47" and letting
// autosave fire actually store the literal digits (the editor never turns it
// into an element while you type -- only render() does, on the next open),
// does REOPENING that note then show the chip render() built from what got
// stored, and does the picker's own Escape close only itself and leave the
// note open, the same question check_search.mjs asks about the note-id chip
// and answers the same way: a real keystroke, not a source read.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_links.mjs <base-url>");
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

const page = await (await browser.newContext()).newPage();
const api = page.request;
const report = {};

async function openNote(title, body) {
  const note = await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const drop = (n) => api.delete(BASE + `/api/v1/notes/${n.id}`);
const md = () => page.evaluate(() =>
  window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));

// 1 -- round-trip through render()/serialize(): a note-ref beside an
// ordinary link, in one line, has to come back exactly as typed.
//
// An ESCAPED ref ("\#47") is deliberately not one of these cases. render()
// gets it right in isolation (see test_an_escaped_ref_stays_literal in the
// pytest wrapper's own module) -- but notes_serialize.js's INLINE_ESCAPE set
// has never included "#", so a literal "#word" written by hand already loses
// its escape on a resave through the WYSIWYG editor, turning into a live tag
// the next time the note is rendered. That gap predates this phase and is
// identical for #tag (confirmed: serialize(render("\\#tag")) already drops
// the backslash on main); #47 inherits it rather than introduces it, and
// widening INLINE_ESCAPE to close it is a bigger, riskier change than this
// phase's scope -- every literal "#" in ordinary prose ("room #4", "the #1
// pick") would start round-tripping through a backslash too.
{
  const CASES = [
    "#47 and [Weather](/weather)",
    "See #47 for details.",
  ];
  await page.goto(BASE + "/notes");
  report.roundTrip = [];
  for (const source of CASES) {
    const out = await page.evaluate(async (text) => {
      const r = await fetch("/ui/notes/render", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ markdown: text }),
      });
      const host = document.createElement("div");
      host.innerHTML = await r.text();
      return window.lifedashSerialize.serialize(host);
    }, source);
    report.roundTrip.push({ source, out, same: out === source });
  }
}

// 2 -- typing "#47" is plain text while the editor is open (render() only
// runs on the NEXT open, same as every other markdown trigger this editor
// doesn't rewrite live) -- so autosave has to store the literal digits, and
// reopening is what proves render() turned them into the chip.
{
  const note = await openNote("Note ref typing", "start here");
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.type(" and #47 too");
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.storedNoteRef = stored.body;

  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), "Note ref typing");
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  report.chipOnReopen = await page.evaluate(() =>
    !!document.querySelector('[data-note-modal-body] a.note-ref[href="/notes?note=47"]'));
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// 3 -- the slash picker: seed a note to find, open a DIFFERENT note, "/link"
// opens the panel (filtered to just "Link to…", the only BLOCKS entry
// matching the query), typing searches, Enter picks the top hit.
{
  const target = await (await api.post(BASE + "/api/v1/notes",
    { data: { title: "Pickable Target", body: "findme" } })).json();
  const note = await openNote("Link picker host", "start of host note");
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type("/link");
  await page.waitForSelector(".note-slash");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".note-link-picker");
  // Slice 13A: this is the exact fetch (kind=link, not kind=all) that used
  // to ride behind the NAS's own 4-second find_by_name budget on the owner's
  // live host -- see BRIEF_13A_search_nas_cost.md. Timed from the last
  // keystroke to the specific note's own row appearing, so a regression
  // that reintroduces that wait fails this assertion long before anyone's
  // live host would have to.
  const searchStarted = Date.now();
  await page.keyboard.type("Pickable");
  await page.waitForFunction(() =>
    [...document.querySelectorAll(".note-link-picker-item")]
      .some((b) => b.textContent.includes("Pickable Target")));
  report.searchElapsedMs = Date.now() - searchStarted;
  await page.keyboard.press("Enter");
  await page.waitForTimeout(300);
  report.pickedMarkdown = await md();

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.storedAfterPick = stored.body;
  await drop(note);
  await drop(target);
}

// 4 -- Escape closes the picker and nothing more: the note it was opened
// inside stays open, the same guard the slash menu itself gets.
{
  const note = await openNote("Link picker escape", "start");
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type("/link");
  await page.waitForSelector(".note-slash");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".note-link-picker");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  report.pickerGoneAfterEscape = (await page.$(".note-link-picker")) === null;
  report.modalStillOpenAfterEscape = (await page.$("[data-note-modal]")) !== null;
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// 5 -- opening the Link card with the caret parked mid-paragraph (not at the
// very start, where a marker glued to (0,0) would look the same as one
// correctly placed) paints exactly one insertion marker, sitting to the
// right of the block's own left edge. Re-clicking the toolbar button closes
// the card the same way the button always has, and the marker goes with it.
{
  const note = await openNote("Link marker caret", "some prose to click into");
  const body = await page.$("[data-note-modal-body]");
  const box = await body.boundingBox();
  await page.mouse.click(box.x + 40, box.y + 10);   // well inside the text, not column 0
  await page.click('.note-modal-panel [data-md="link"]');
  await page.waitForSelector(".link-entry");
  const markers = await page.$$(".link-insert-marker");
  report.markerCountOnOpen = markers.length;
  const blockLeft = await page.evaluate(() =>
    document.querySelector("[data-note-modal-body] > *").getBoundingClientRect().left);
  const markerBox = markers.length ? await markers[0].boundingBox() : null;
  report.markerRightOfBlockEdge = !!markerBox && markerBox.x > blockLeft + 4;

  await page.click('.note-modal-panel [data-md="link"]');   // toggles the card closed
  await page.waitForTimeout(100);
  report.markerGoneAfterClose = (await page.$(".link-insert-marker")) === null;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// 6 -- Ctrl+Z after inserting a link with NO selection. Before this phase the
// no-selection path spliced the anchor in with Range.insertNode, which the
// browser's undo stack never saw; the fix routes it through
// execCommand("insertHTML", ...) instead, which the same stack does track.
// This leg is the regression proof: run against notes.js before the fix (git
// stash it) and anchorGoneAfterUndo comes back false.
{
  const note = await openNote("Link undo", "click here first, nothing selected");
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");   // caret in the editor; no selection
  await page.click('.note-modal-panel [data-md="link"]');
  await page.waitForSelector(".link-entry");
  const url = "https://example.com/undo-marker-xyz";
  await page.fill(".link-entry-url", url);
  await page.click("[data-link-add]");
  await page.waitForTimeout(200);
  report.anchorPresentBeforeUndo = await page.evaluate(
    (href) => !!document.querySelector(`[data-note-modal-body] a[href="${href}"]`), url);

  await page.click("[data-note-modal-body]");   // undo targets whichever surface has focus
  // WebKit on macOS binds the OS-level undo shortcut to Meta+z, not
  // Control+z -- sending both covers this harness on any platform it runs on
  // rather than silently no-op-ing on the one it was written on.
  const chord = process.platform === "darwin" ? "Meta+z" : "Control+z";
  await page.keyboard.press(chord);
  await page.waitForTimeout(200);
  report.anchorGoneAfterUndo = !(await page.evaluate(
    (href) => !!document.querySelector(`[data-note-modal-body] a[href="${href}"]`), url));
  report.serializedAfterUndo = await md();

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.storedAfterUndo = stored.body;
  await drop(note);
}

// 7 -- slice 14A round 12: "I'm having a lot of trouble clicking
// around links in notes... it's almost as if the text box isn't selectable
// when a single link is added. Current issue is on 'Real Estate Dated TODO'."
//
// Two different things were wrong and only a real browser tells them apart,
// which is why this leg is two notes.
//
// 7a -- an ORDINARY inline link. Phase 82 made a plain click open it in a new
// tab, which meant there was no gesture left that could put the caret inside
// a link's own text. A plain click now places the caret and pops the link
// bar; opening moved to Ctrl/Cmd-click and that bar's own button.
{
  const DOCS = "https://example.com/docs";
  const note = await openNote("Link caret inline", `read [the docs](${DOCS}) here`);
  const context = page.context();
  const link = await page.$(`[data-note-modal-body] a[href="${DOCS}"]`);
  const box = await link.boundingBox();
  const midX = box.x + box.width / 2;
  const midY = box.y + box.height / 2;

  // (a) the caret lands INSIDE the anchor, and no tab opens over it.
  let popupPromise = context.waitForEvent("page", { timeout: 1500 }).catch(() => null);
  await page.mouse.click(midX, midY);
  let popup = await popupPromise;
  report.plainClickOpenedPopup = !!popup;
  if (popup) await popup.close();
  report.caretInsideLinkAfterPlainClick = await page.evaluate(() => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return false;
    const node = sel.getRangeAt(0).startContainer;
    const el = node.nodeType === 3 ? node.parentElement : node;
    return !!(el && el.closest("[data-note-modal-body] a"));
  });
  report.mainPageStillOnNotes = page.url().includes("/notes") && !page.url().includes("example.com");

  // ...and typing there edits the link's own text, which is the whole of
  // "the text box isn't selectable".
  await page.keyboard.type("ZZ");
  report.typedInsideLinkText = await page.evaluate(() =>
    document.querySelector("[data-note-modal-body] a").textContent.includes("ZZ"));

  // (b) a drag that crosses the link selects across it rather than following
  // it -- how anyone retypes a URL.
  await page.mouse.move(box.x - 15, midY);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width + 10, midY, { steps: 12 });
  await page.mouse.up();
  report.selectionAcrossLink = await page.evaluate(() =>
    String(window.getSelection()).length > 5);

  // (c) following the link: one visible button, no keyboard, no devtools.
  // The arrow key first because the drag above left a live selection, and a
  // click that arrives with one is a selection being made -- collapsing with
  // a key rather than a second click keeps this a PLAIN click (two clicks in
  // one spot are a double-click, which selects a word and bails out too).
  await page.keyboard.press("ArrowRight");
  await page.mouse.click(midX, midY);
  await page.waitForSelector(".note-linkbar [data-linkbar-open]");
  report.linkBarShowsUrl = await page.$eval(".note-linkbar-url", (el) => el.textContent);
  popupPromise = context.waitForEvent("page", { timeout: 3000 }).catch(() => null);
  await page.click(".note-linkbar [data-linkbar-open]");
  popup = await popupPromise;
  report.linkBarOpenedPopup = !!popup;
  report.linkBarPopupUrl = popup ? popup.url() : null;
  if (popup) await popup.close();

  // Escape closes the bar and leaves the note open -- the same escape-hatch
  // rule the slash menu and the picker each get for themselves.
  await page.mouse.click(midX, midY);
  await page.waitForSelector(".note-linkbar");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  report.linkBarGoneAfterEscape = (await page.$(".note-linkbar")) === null;
  report.modalStillOpenAfterLinkBarEscape = (await page.$("[data-note-modal]")) !== null;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  await drop(note);
}

// 7b -- the owner's actual note. A body that is nothing but a URL is rendered by
// markdown.py as a LINK CARD: contenteditable="false", deliberately atomic.
// On a note that is only that card there was no editable position anywhere,
// so no click placed a caret and the first keystroke afterwards dropped a
// bare text node on the editor root -- a shape the serializer does not know,
// which is content the next autosave loses. The editor now guarantees a
// place to type beside a card, and a click on the card lands the caret in it.
{
  const note = await openNote("Link caret card", "https://example.com/only-a-link");
  // The card fetches its own preview and swaps itself; the guarantee has to
  // survive that swap, so wait for it to settle before touching anything.
  await page.waitForSelector("[data-note-modal-body] [data-link-url]:not(.is-loading)");
  report.cardIsUneditable = await page.evaluate(() =>
    document.querySelector("[data-note-modal-body] [data-link-url]")
      .getAttribute("contenteditable") === "false");
  report.cardNoteHasSomewhereToType = await page.evaluate(() => {
    const last = document.querySelector("[data-note-modal-body]").lastElementChild;
    return !!last && last.getAttribute("contenteditable") !== "false";
  });

  const link = await page.$("[data-note-modal-body] a");
  const box = await link.boundingBox();
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForSelector(".note-linkbar [data-linkbar-open]");
  report.cardClickOpenedTheBar = true;
  report.caretBesideCardAfterClick = await page.evaluate(() => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return false;
    const node = sel.getRangeAt(0).startContainer;
    const el = node.nodeType === 3 ? node.parentElement : node;
    const body = document.querySelector("[data-note-modal-body]");
    return !!(el && body.contains(el) && !el.closest('[contenteditable="false"]'));
  });

  await page.keyboard.type("a note about it");
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1800);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.storedBesideCard = stored.body;
  await drop(note);
}

// 8 -- an attachment chip's own click handler (download/remove) is not
// shadowed by the new link-click behaviour -- wireAttachmentRemoval runs
// first and wireLinkClicks bails out on a.note-attachment explicitly.
{
  const up = await (await api.post(BASE + "/ui/notes/upload", {
    multipart: {
      file: { name: "click-check.txt", mimeType: "text/plain", buffer: Buffer.from("hi", "utf-8") },
    },
  })).json();
  const note = await openNote("Attachment click still works", `see ${up.markdown}`);

  const context2 = page.context();
  let sawPopup = false;
  context2.on("page", () => { sawPopup = true; });

  const chip = page.locator("[data-note-modal-body] a.note-attachment");
  const box = await chip.boundingBox();
  const [download] = await Promise.all([
    page.waitForEvent("download", { timeout: 3000 }).catch(() => null),
    page.mouse.click(box.x + 5, box.y + box.height / 2),   // body, not the remove zone
  ]);
  report.attachmentClickDownloaded = !!download;
  report.attachmentClickDidNotOpenPopup = !sawPopup;
  report.attachmentStillInDom = (await chip.count()) === 1;

  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

// 9 -- phase 95: the "Link to…" picker opens at the CARET, not pinned under
// the toolbar the way it used to (a plain in-flow card there regardless of
// where "/link" was typed). A note with several paragraphs puts real
// distance between the toolbar and a caret parked on the LAST one, so the
// two positions can't coincidentally look the same. This is the leg to
// stash-verify red against old code: `git stash`, rerun, and the panel's own
// top comes back pinned near the toolbar (small distance to toolbarTop,
// large distance to the caret line) regardless of where the caret was.
{
  const note = await openNote(
    "Link to position",
    "line one\n\nline two\n\nline three\n\nline four\n\nline five",
  );
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");   // caret in the last paragraph
  await page.keyboard.press("Enter");  // a new empty line below it to type into
  await page.keyboard.type("/link");
  await page.waitForSelector(".note-slash");
  await page.keyboard.press("Enter");  // choose "Link to…"
  await page.waitForSelector(".note-link-picker");

  const caretLineBox = await page.evaluate(() => {
    const body = document.querySelector("[data-note-modal-body]");
    const r = body.lastElementChild.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom };
  });
  const panelTop = await page.$eval(".note-link-picker", (el) => el.getBoundingClientRect().top);
  const toolbarTop = await page.$eval(".note-toolbar", (el) => el.getBoundingClientRect().top);

  report.linkToPanelNearCaretLine = Math.abs(panelTop - caretLineBox.bottom) < 80;
  report.linkToPanelNotAtToolbarTop = Math.abs(panelTop - toolbarTop) > 80;

  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(300);
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
