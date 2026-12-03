// Slice 16A (BRIEF_16A_note_window.md): two of the owner's five items needed a
// real, laid-out browser, not a template assertion.
//
// 1. Side-by-side was "messed up... overlaps the note and itself" with a
//    long note and its Linked panel open, and "it actually looks like
//    scrolling doesn't work". Traced to `.note-split-slot`'s own flex
//    default (`align-items: stretch`, app.css) forcing the PANEL's
//    reported height to the slot's own (i.e. the viewport's), not the
//    note's real content height -- which is also what collab.js's own
//    cursor-bar clamp reads (`panelBox.height`, see its own updated
//    comment), so every collaborator cursor below that point piled onto
//    the same spot. `align-items: flex-start` (matching the single-note
//    `.note-modal-backdrop` rule this whole thing was supposed to mirror)
//    is the fix. This script proves, in each pane: scrolling one never
//    moves the other, and the Linked panel's own bounding box never
//    intersects the other pane or its own note's body text.
// 2. The in-panel context menu used to trigger only over the header or the
//    foot (notes.js's own wirePanelContextMenu); the owner asked for it
//    anywhere on the panel except a text box. This script right-clicks the
//    title area (not the input), the foot, the tag strip and the Linked
//    header (all should open the menu) and the body text and the title
//    input itself (neither should -- the browser's own context menu, e.g.
//    spell-check, must show there instead).
//
// Reports JSON on stdout; tests/test_phase168_note_window.py owns the
// assertions. Exit codes: 0 report produced; 2 environment missing (pytest
// skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_note_window.mjs <base-url>");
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

const report = {};

async function createNote(api, title, body) {
  return (await (await api.post(BASE + "/api/v1/notes", { data: { title, body } })).json());
}

function openViaJs(page, noteId, side) {
  return page.evaluate(([id, s]) => window.lifedashNotes.openSplit(String(id), s), [noteId, side]);
}

async function waitForPanel(page, noteId) {
  await page.waitForFunction(
    (id) => {
      const b = document.querySelector('.note-modal-panel[data-note-id="' + id + '"] [data-note-modal-body]');
      return b && b.dataset.noteEditorReady === "1";
    },
    noteId,
    { timeout: 15000 },
  );
}

// ============================================================ 1. side by side

{
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  const api = page.request;

  const LONG = Array.from(
    { length: 80 }, (_, i) => `Paragraph ${i + 1} of a note deliberately long enough to scroll well past one screen.`,
  ).join("\n\n");
  const short = await createNote(api, "Note window check short " + Date.now(), "seed A");
  const long = await createNote(api, "Note window check long " + Date.now(), LONG);

  await page.goto(BASE + "/notes");
  await openViaJs(page, short.id, "left");
  await waitForPanel(page, short.id);
  await openViaJs(page, long.id, "right");
  await waitForPanel(page, long.id);

  await page.screenshot({ path: "before_16a_split_1280.png" });

  const panelLong = page.locator('.note-modal-panel[data-note-id="' + long.id + '"]');
  await panelLong.locator(".linked-panel-summary").click();
  await page.waitForTimeout(300);

  const leftSlot = page.locator('.note-split-slot[data-split-slot="left"]');
  const rightSlot = page.locator('.note-split-slot[data-split-slot="right"]');

  const leftBefore = await leftSlot.evaluate((el) => el.scrollTop);
  const rightBefore = await rightSlot.evaluate((el) => el.scrollTop);

  // Scroll the RIGHT (long) pane with a real wheel gesture, not a scrollTop
  // assignment -- this is exactly the gesture the owner used ("scrolling doesn't
  // work").
  const rightBox = await rightSlot.boundingBox();
  await page.mouse.move(rightBox.x + rightBox.width / 2, rightBox.y + rightBox.height / 2);
  await page.mouse.wheel(0, 1200);
  await page.waitForTimeout(300);

  const leftAfter = await leftSlot.evaluate((el) => el.scrollTop);
  const rightAfter = await rightSlot.evaluate((el) => el.scrollTop);

  report.rightPaneScrolledOnItsOwnWheel = rightAfter > rightBefore;
  report.leftPaneUnaffectedByRightScroll = leftAfter === leftBefore;

  await page.screenshot({ path: "after_16a_split_scrolled_1280.png" });

  // Now scroll the LEFT (short) pane -- proves independence the other way,
  // and that a short note's own slot is genuinely its own scroller too.
  const leftBox = await leftSlot.boundingBox();
  await page.mouse.move(leftBox.x + leftBox.width / 2, leftBox.y + leftBox.height / 2);
  await page.mouse.wheel(0, 400);
  await page.waitForTimeout(200);
  const rightAfterLeftScroll = await rightSlot.evaluate((el) => el.scrollTop);
  report.rightPaneUnaffectedByLeftScroll = rightAfterLeftScroll === rightAfter;

  // The Linked panel (on the long note, still open) must never intersect
  // the OTHER pane, nor its own note's body text -- regardless of scroll
  // position.
  function intersects(a, b) {
    if (!a || !b) return false;
    return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
  }
  const rects = await page.evaluate((longId) => {
    function r(el) { return el ? el.getBoundingClientRect() : null; }
    const panelShort = document.querySelector('.note-modal-panel:not([data-note-id="' + longId + '"])');
    const panelLong = document.querySelector('.note-modal-panel[data-note-id="' + longId + '"]');
    return {
      panelShort: r(panelShort),
      linkedLong: r(panelLong.querySelector(".linked-panel")),
      bodyLong: r(panelLong.querySelector(".note-modal-body")),
    };
  }, long.id);
  report.linkedPanelNeverOverlapsOtherPane = !intersects(rects.linkedLong, rects.panelShort);
  report.linkedPanelNeverOverlapsOwnBody = !intersects(rects.linkedLong, rects.bodyLong);

  // The panel's own reported height must track its CONTENT, not get
  // stretched to the slot's -- this is the mechanical proof of the fix
  // (see this file's own top comment): a note with 80 long paragraphs is
  // certainly taller than one 900px-tall viewport.
  const panelHeight = await panelLong.evaluate((el) => el.getBoundingClientRect().height);
  report.longNotePanelIsTallerThanViewport = panelHeight > 900;

  await api.delete(BASE + "/api/v1/notes/" + short.id);
  await api.delete(BASE + "/api/v1/notes/" + long.id);
  await ctx.close();
}

// ======================================================== 2. context menu

{
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  const api = page.request;

  const note = await createNote(api, "Context menu anywhere check " + Date.now(), "some body text #tag");
  await page.goto(BASE + "/notes?note=" + note.id);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');

  async function rightClickAt(x, y, label) {
    if (process.env.DEBUG_CHECK) {
      const info = await page.evaluate(([x, y]) => {
        const el = document.elementFromPoint(x, y);
        return el ? { tag: el.tagName, cls: el.className, ce: el.closest('[contenteditable="true"]') ? "yes" : "no" } : null;
      }, [x, y]);
      console.error(label, "elementAtPoint", info);
    }
    await page.mouse.click(x, y, { button: "right" });
    await page.waitForTimeout(150);
    // Specifically the panel-POSITION menu (Open on left/right/full) --
    // `.ctx-menu` is a shared component class (the editor's own format and
    // attachment menus use it too, e.g. over body text, which is legitimate
    // and must NOT be confused with this one).
    const visible = await page.locator(".ctx-menu:not([hidden])", { hasText: "Open on left" }).count();
    if (process.env.DEBUG_CHECK) console.error(label, { x, y, visible, panels: await page.locator(".note-modal-panel").count() });
    if (visible > 0) {
      // Close the menu before the next probe -- Escape ONLY when a menu is
      // actually open: pressing it when nothing opened would instead hit
      // the note editor's OWN Escape-to-close handler and tear down the
      // whole modal, which is exactly what a right-click on a text box is
      // supposed to leave alone.
      await page.keyboard.press("Escape");
      await page.waitForTimeout(100);
    } else {
      // The browser's own native context menu may still be showing (that
      // is the point, over a text box) -- dismiss it with a plain left
      // click on a harmless, non-interactive spot INSIDE the panel. Slice
      // 17A removed the old header's own background strip (its title-row
      // successor, .note-modal-titlebar, is now just the title input, the
      // "..." menu button and Close -- no empty background left to click),
      // so this uses the panel's own top padding instead, just above the
      // title row. Never Escape (would hit the editor's own close handler)
      // and never a point outside the panel (a click on the backdrop closes
      // the note -- item 3 of this same brief).
      const dismissPanelBox = await page.locator(".note-modal-panel").boundingBox();
      await page.mouse.click(dismissPanelBox.x + dismissPanelBox.width / 2, dismissPanelBox.y + 6);
      await page.waitForTimeout(100);
    }
    return visible > 0;
  }

  const panel = page.locator(".note-modal-panel");
  const panelBox = await panel.boundingBox();

  // Title AREA: inside the panel's own padding beside the title input, not
  // the input itself.
  const titleBox = await page.locator(".note-modal-title").boundingBox();
  report.rightClickTitleAreaOpensMenu = await rightClickAt(panelBox.x + panelBox.width - 5, titleBox.y + titleBox.height / 2, "titleArea");
  report.rightClickTitleInputDoesNotOpenMenu = !(await rightClickAt(titleBox.x + titleBox.width / 2, titleBox.y + titleBox.height / 2, "titleInput"));

  // Body text: never opens this menu (contenteditable keeps the native one).
  const bodyBox = await page.locator("[data-note-modal-body]").boundingBox();
  report.rightClickBodyTextDoesNotOpenMenu = !(await rightClickAt(bodyBox.x + 20, bodyBox.y + 20, "bodyText"));

  // Footer (Delete/Archive/etc. row) and the tag strip within it.
  const footBox = await page.locator(".note-modal-foot").boundingBox();
  report.rightClickFooterOpensMenu = await rightClickAt(footBox.x + footBox.width - 10, footBox.y + 5, "footer");
  const tagInputBox = await page.locator(".note-modal-foot .tag-input").boundingBox();
  report.rightClickTagStripOpensMenu = await rightClickAt(tagInputBox.x - 5, tagInputBox.y - 5, "tagStrip");

  // Linked panel header (the summary/toprow, not its search input).
  const linkedHeadBox = await page.locator(".linked-panel-summary").boundingBox();
  report.rightClickLinkedHeaderOpensMenu = await rightClickAt(linkedHeadBox.x + 5, linkedHeadBox.y + 5, "linkedHeader");

  // Linked panel's own search box: never opens this menu either.
  await page.locator(".linked-panel-summary").click();
  await page.waitForTimeout(200);
  const searchBox = await page.locator(".linked-panel-add-input").boundingBox();
  report.rightClickLinkedSearchBoxDoesNotOpenMenu = !(await rightClickAt(searchBox.x + searchBox.width / 2, searchBox.y + searchBox.height / 2, "linkedSearch"));

  await api.delete(BASE + "/api/v1/notes/" + note.id);
  await ctx.close();
}

await browser.close();
console.log(JSON.stringify(report));
