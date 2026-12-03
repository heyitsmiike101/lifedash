// Real-WebKit checks for the note editor at phone size.
//
// Phone-SIZED rather than Playwright's isMobile device profile: the CSS
// breakpoint and the layout are identical either way, but WebKit refuses a
// wheel under isMobile, and a wheel resolves to the same scrolling element a
// finger would. What genuinely cannot be reproduced here is the software
// KEYBOARD -- no automation opens one -- so the visualViewport sizing this
// checks is checked structurally (the panel is sized from visualViewport at
// all) and confirmed on the actual phone.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
const IMAGE = process.argv[3];        // a real file, for the upload check
if (!BASE) {
  console.error("usage: node check_mobile.mjs <base-url> [image-path]");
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

const context = await browser.newContext({
  viewport: { width: 375, height: 812 }, hasTouch: true,
});
const page = await context.newPage();

const LONG = ["# A long note", ""]
  .concat(Array.from({ length: 30 }, (_, i) =>
    `Paragraph ${i + 1}, with enough words in it to take up real vertical space.\n`))
  .join("\n");

async function open(title, body, tags) {
  const note = await (await page.request.post(BASE + "/api/v1/notes",
    { data: { title, body, tags: tags || [] } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  return note;
}
const drop = (n) => page.request.delete(BASE + `/api/v1/notes/${n.id}`);

const report = {};

// 0 -- Phase 96: "isn't snapping to the sides... Close button is cut off and
// both sides are slightly scrollable." Root cause: .note-modal-titlebar's
// contents (id/status/colour dots/zip/history/expand/close, before slice
// 17A moved almost all of them into the "..." menu) summed wider
// than the panel at phone widths, and .note-modal-scroll had only
// overflow-y set -- CSS computes the unset overflow-x ("visible") up to
// "auto" whenever the other axis isn't "visible", so that overflow silently
// became its OWN horizontal scroller instead of being clipped by the
// panel's overflow: hidden (a child's scroll surface is not reached by an
// ancestor's overflow). Checked at 375 and 393 (portrait) -- the narrowest
// and a modern-default iPhone width -- in a throwaway context each, so it
// doesn't disturb the note this file reuses below.
async function overflowCheck(width, height) {
  const ctx = await browser.newContext({ viewport: { width, height }, hasTouch: true });
  const p = await ctx.newPage();
  const n = await (await p.request.post(BASE + "/api/v1/notes",
    { data: { title: `overflow check ${width}`, body: "hello", tags: [] } })).json();
  await p.goto(BASE + "/notes");
  await p.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), `overflow check ${width}`);
  await p.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  const result = await p.evaluate(() => {
    const vw = window.innerWidth;
    const panel = document.querySelector(".note-modal-panel").getBoundingClientRect();
    const backdrop = document.querySelector(".note-modal-backdrop").getBoundingClientRect();
    // Round 9: the header's own Close is now display: none at phone widths
    // (there is only one exit here, the toolbar's) -- its rect is checked
    // too, but only to confirm it is genuinely gone, not on-screen-but-tiny.
    // The toolbar Close is the one that actually has to sit inside the
    // viewport now.
    const headerCloseEl = document.querySelector(".note-modal-close");
    const headerClose = headerCloseEl.getBoundingClientRect();
    const toolbarCloseEl = document.querySelector(".note-toolbar-close");
    const toolbarClose = toolbarCloseEl.getBoundingClientRect();
    return {
      viewportWidth: vw,
      scrollWidth: document.documentElement.scrollWidth,
      panel: { left: panel.left, right: panel.right },
      backdrop: { left: backdrop.left, right: backdrop.right },
      close: {
        left: toolbarClose.left, top: toolbarClose.top,
        right: toolbarClose.right, bottom: toolbarClose.bottom,
      },
      headerCloseHidden: getComputedStyle(headerCloseEl).display === "none"
        && headerClose.width === 0 && headerClose.height === 0,
    };
  });
  await p.request.delete(BASE + `/api/v1/notes/${n.id}`);
  await ctx.close();
  return result;
}
report.overflow375 = await overflowCheck(375, 812);
report.overflow393 = await overflowCheck(393, 852);

// 1 -- one scroller, the page behind frozen, the panel sized to the viewport.
let note = await open("mobile scroll", LONG, ["alpha", "beta", "gamma"]);
report.structure = await page.evaluate(() => {
  const panel = document.querySelector(".note-modal-panel");
  const scroller = document.querySelector("[data-note-modal-scroll]");
  const body = document.querySelector(".note-modal-body");
  const room = (el) => el.scrollHeight - el.clientHeight;
  return {
    pageFrozen: document.body.style.position === "fixed",
    scrollingBoxes: [panel, scroller, body]
      .filter((el) => room(el) > 0).map((el) => el.className.split(" ")[0]),
    panelMatchesVisibleViewport:
      Math.abs(panel.getBoundingClientRect().height - window.visualViewport.height) < 2,
    // Phase 87: "it's not snapping left and right sides" -- a phone whose
    // panel left/right edges land off the viewport's own left/right edges
    // is the bug, however small the gap.
    panelLeft: panel.getBoundingClientRect().left,
    panelRight: panel.getBoundingClientRect().right,
    viewportWidth: window.innerWidth,
  };
});

// 1b -- phase 102: "let's make formatting on the phone one line and left
// right scrollable" plus a Close pinned to the toolbar's right end so it
// survives the header scrolling away below. One line: the toolbar's own
// height should be a single row, not the multi-row block flex-wrap used to
// give it. Scrollable: the button strip's scrollWidth has to exceed what is
// actually on screen, or "scrolls" would be a lie -- there is nothing to
// scroll. Close: on screen, inside the viewport's left/right edges (not
// riding off with the strip), and NOT inside the scrolling strip itself --
// scrolling the buttons must never carry it away.
report.toolbarScroll = await page.evaluate(() => {
  const bar = document.querySelector(".note-modal-panel .note-toolbar");
  const strip = document.querySelector(".note-modal-panel .note-toolbar-scroll");
  const close = document.querySelector(".note-modal-panel .note-toolbar-close");
  const barRect = bar.getBoundingClientRect();
  const closeRect = close.getBoundingClientRect();
  // A single row of these buttons is 44px (the phone target floor, v1.46.3)
  // plus the bar's padding and borders, ~56px; two rows would be 88px+. 72px
  // is comfortably between the two, so it catches a regression back to
  // flex-wrap without being sensitive to the exact button height.
  return {
    oneLine: barRect.height < 72,
    scrollWidth: strip.scrollWidth,
    clientWidth: strip.clientWidth,
    closeOnScreen: closeRect.width > 0 && closeRect.height > 0
      && closeRect.left >= -0.5 && closeRect.right <= window.innerWidth + 0.5,
    // strip.contains(close) would also be true if close merely rendered
    // inside the scroller's border box without being a DOM descendant of
    // it -- the actual containment check is the one that matters here.
    closeOutsideScroller: !strip.contains(close),
  };
});

// 2 -- the chrome SCROLLS away (it is inside the scrolling area, not hidden
//      by a script), stays away on a nudge back up, and is only there again
//      at the very top. The formatting toolbar never leaves, and neither
//      does the toolbar's own Close -- that is the whole point of pinning
//      it there instead of leaving it to ride off with .note-modal-titlebar.
const shown = () => page.evaluate(() => {
  // On screen, not merely in the document: the header scrolls out of view
  // rather than being display:none'd, so its height is never zero.
  const seen = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return false;
    const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.top < window.innerHeight;
  };
  const toolbarCloseClickable = (() => {
    const el = document.querySelector(".note-modal-panel .note-toolbar-close");
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return false;
    if (!(r.bottom > 0 && r.top < window.innerHeight)) return false;
    // elementFromPoint at its own centre has to find IT (or a descendant of
    // it, e.g. its text node's box) -- not some other element sitting on
    // top, which is what "visible but unreachable under something sticky"
    // would look like here.
    const hit = document.elementFromPoint(
      r.left + r.width / 2, Math.min(r.top + r.height / 2, window.innerHeight - 1)
    );
    return !!hit && (hit === el || el.contains(hit));
  })();
  return {
    head: seen(".note-modal-titlebar"),
    title: seen(".note-modal-title"),
    toolbar: seen(".note-modal-panel .note-toolbar"),
    toolbarClose: toolbarCloseClickable,
    wallScrollY: window.scrollY,
  };
});

await page.mouse.move(187, 500);
report.atTop = await shown();
await page.mouse.wheel(0, 300);
await page.waitForTimeout(400);
report.scrolledDown = await shown();
// A nudge back up must NOT bring it back -- that popping is what was wrong.
await page.mouse.wheel(0, -60);
await page.waitForTimeout(400);
report.nudgedUp = await shown();
// All the way to the top does.
await page.mouse.wheel(0, -3000);
await page.waitForTimeout(400);
report.scrolledBackUp = await shown();

// 3 -- past the end of the note, the wall behind must still not have moved.
for (let i = 0; i < 14; i++) { await page.mouse.wheel(0, 400); await page.waitForTimeout(50); }
await page.mouse.wheel(0, 900);
await page.waitForTimeout(300);
report.pastTheEnd = await shown();

// 4 -- the tags read as a row of their own above the one you type into.
report.tags = await page.evaluate(() => {
  const box = (sel) => document.querySelector(sel).getBoundingClientRect();
  const chips = box(".note-modal-foot .tag-chips");
  const input = box(".note-modal-foot .tag-input");
  const del = box(".note-modal-del");
  const foot = box(".note-modal-foot");
  return {
    count: document.querySelectorAll(".note-modal-foot .tag-chips > *").length,
    aboveTheInput: chips.bottom <= input.top + 1,
    fullWidth: Math.abs(chips.width - (foot.width - 28)) < 30,
    // Re-pinned in phase 81: the foot gained Duplicate and the reminder
    // chip in v1.18, and three controls beside a usable entry box is not an
    // honest 375px row. The input now takes a full row (app.css decides
    // this, not wrap luck) and every control sits together on the row
    // BELOW it, Delete included.
    inputOwnsItsRow: (() => {
      const dup = document.querySelector(".note-modal-dup").getBoundingClientRect();
      return del.top > input.bottom - 1 && dup.top > input.bottom - 1;
    })(),
    // Re-pinned again in phase 84: Save as template joined the row, and
    // "Save as template"/"Remove from templates" is long enough that four
    // controls plus Remind no longer fit one 375px line even with the entry
    // box off it. Rather than fight that, margin-left:auto on .note-modal-del
    // (unchanged since phase 81) now wraps Delete onto its OWN row below the
    // other three -- which the modal's own comment already wanted ("nowhere
    // near Close... shares a corner with nothing") and reads as more
    // separation from an irreversible action, not less. So the check is now
    // two-part: Remind/Duplicate/Template share the first row, and Delete is
    // confirmed to have actually wrapped rather than merely drifted a few
    // pixels off true alignment.
    controlsShareOneRow: (() => {
      const dup = document.querySelector(".note-modal-dup").getBoundingClientRect();
      const tmpl = document.querySelector(".note-modal-template").getBoundingClientRect();
      return Math.abs(dup.top - tmpl.top) < 24;
    })(),
    deleteWrapsToItsOwnRow: (() => {
      const dup = document.querySelector(".note-modal-dup").getBoundingClientRect();
      return del.top - dup.top > 24;
    })(),
  };
});
await drop(note);

// 4b -- the toolbar's own Close reaches the SAME close path the header's
// does: typed text is still pending on the 800ms autosave debounce, so a
// click that skipped flush() would lose it -- exactly what closing on a
// timer would have looked like before notes.js's flush-before-leave logic.
// Checked by reading the note back from the server after closing, not just
// by checking the modal is gone.
note = await open("toolbar close", "before edit");
await page.evaluate(() => {
  const ed = document.querySelector("[data-note-modal-body]");
  ed.focus();
  const r = document.createRange();
  r.selectNodeContents(ed);
  r.collapse(false);
  const s = window.getSelection();
  s.removeAllRanges();
  s.addRange(r);
});
await page.keyboard.type(" typed via toolbar close");
await page.waitForTimeout(200);   // inside the 800ms debounce -- nothing sent yet
await page.click(".note-modal-panel .note-toolbar-close");
await page.waitForTimeout(500);
const afterClose = await (await page.request.get(BASE + `/api/v1/notes/${note.id}`)).json();
report.toolbarClose = {
  modalGone: (await page.$(".note-modal-backdrop")) === null,
  savedBody: afterClose.body,
};
await drop(note);

// 5 -- strikethrough lights the button while it is ON, and only while.
note = await open("mobile strike", "alpha bravo charlie");
const rect = await page.locator(".note-modal-body p").first().boundingBox();
await page.mouse.dblclick(rect.x + 20, rect.y + rect.height / 2);
await page.waitForTimeout(150);
const lit = () => page.evaluate(() =>
  document.querySelector('.note-modal-panel [data-md="strike"]').classList.contains("is-on"));
const markdown = () => page.evaluate(() =>
  window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));
await page.click('.note-modal-panel [data-md="strike"]');
await page.waitForTimeout(250);
report.struck = { lit: await lit(), md: await markdown() };
await page.click('.note-modal-panel [data-md="strike"]');
await page.waitForTimeout(250);
report.unstruck = { lit: await lit(), md: await markdown() };
await drop(note);

// 6 -- a photo lands where the caret was, with room to write underneath.
if (IMAGE) {
  note = await open("mobile photo", "first line\n\nsecond line\n\nthird line");
  await page.evaluate(() => {
    const ed = document.querySelector("[data-note-modal-body]");
    const walk = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
    let n = null;
    while (walk.nextNode()) if (walk.currentNode.textContent.includes("second line")) { n = walk.currentNode; break; }
    const r = document.createRange(); r.setStart(n, n.textContent.length); r.collapse(true);
    const s = window.getSelection(); s.removeAllRanges(); s.addRange(r); ed.focus();
  });
  const chooser = page.waitForEvent("filechooser");
  await page.click('.note-modal-panel [data-md="image"]');
  await (await chooser).setFiles(IMAGE);
  await page.waitForTimeout(2500);
  const mid = await markdown();
  await page.keyboard.type("straight after");
  await page.waitForTimeout(300);
  report.photo = {
    landedMidNote: /second line\n\n!\[\]\([^)]+\)\n\nthird line/.test(mid),
    canTypeUnderIt: (await markdown()).includes("straight after"),
    markdown: mid,
  };
  await drop(note);
}

// 7 -- a long post is capped, says so, and opens; a short one carries no
//      control at all.
const long = await (await page.request.post(BASE + "/api/v1/posts", { data: {
  title: "A long briefing",
  body: Array.from({ length: 60 }, (_, i) => `Paragraph ${i + 1} of a briefing.`).join("\n\n"),
} })).json();
const short = await (await page.request.post(BASE + "/api/v1/posts", { data: {
  title: "A short one", body: "One line.",
} })).json();
await page.goto(BASE + "/posts");
await page.waitForTimeout(700);
const cards = () => page.evaluate(() => [...document.querySelectorAll(".post-card")].map((c) => ({
  title: (c.querySelector(".post-title") || {}).textContent,
  clipped: c.querySelector(".post-body").classList.contains("is-clipped"),
  button: c.querySelector("[data-post-more]").hidden ? null
    : c.querySelector("[data-post-more]").textContent,
  height: Math.round(c.querySelector(".post-body").getBoundingClientRect().height),
})));
report.postsClipped = await cards();
await page.click('.post-card:has-text("A long briefing") [data-post-more]');
await page.waitForTimeout(400);
report.postsOpened = await cards();
// Archived, not deleted: a post has no hard delete on purpose (see
// post_card.html). Archiving is what the feed's own control does, and it
// keeps a scratch post out of the wall it was never meant to be in.
await page.request.post(BASE + `/ui/posts/${long.id}/archive`);
await page.request.post(BASE + `/ui/posts/${short.id}/archive`);

// 8 -- slice 9G: the composer's toolbar used to render the modal's Close
// button and inherit the modal's one-line-with-Close phone shape, which
// truncated its real buttons after the paragraph mark at 375px (the bug
// this slice fixes -- see BRIEF_9G's own screenshot). Every button B/I/S ·
// H1-3 · paragraph · lists · quote/code/link/img/attach has to actually be
// on screen with no horizontal page scroll, wrapped onto a second row
// rather than scrolled to reach.
await page.goto(BASE + "/posts");
await page.click("[data-composer-bar]");
await page.waitForSelector(".post-composer.is-expanded [data-post-rich]");
report.composerToolbar = await page.evaluate(() => {
  const buttons = [...document.querySelectorAll(
    ".post-composer [data-post-rich] .note-toolbar button[data-md]"
  )];
  const vw = window.innerWidth;
  return {
    buttonCount: buttons.length,
    noCloseButton: !document.querySelector(
      ".post-composer [data-post-rich] .note-toolbar-close"
    ),
    allWithinViewport: buttons.every((b) => {
      const r = b.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.left >= -0.5 && r.right <= vw + 0.5;
    }),
    pageDoesNotScrollSideways: document.documentElement.scrollWidth <= vw + 1,
    wrapsToMoreThanOneRow: (() => {
      const tops = new Set(buttons.map((b) => Math.round(b.getBoundingClientRect().top)));
      return tops.size > 1;
    })(),
  };
});

await browser.close();
console.log(JSON.stringify(report));
