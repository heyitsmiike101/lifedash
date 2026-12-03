// Slice 10A: a hand-written accessibility sweep across every page, at both a
// desktop and a phone width. This is not a spot-check like check_a11y.mjs
// (which only ever looked at the note modal's focus trap) -- it walks the
// whole app and reports every offender it finds, so the fix pass has a
// concrete list instead of a hunch. No axe, no new dependency: just the
// accessibility tree and computed styles Playwright already exposes.
//
// Checks, per page, per width:
//   (a) every button/a/[role=button]/input has an accessible name
//   (b) an element with onclick/hx-post/hx-get that isn't a real control
//       (div-as-button)
//   (c) Tab through the page (capped) and flag anything focused with no
//       visible focus ring
//   (d) contrast of .text-dim-styled text against --bg-card/--bg-raised
//   (e) images with no alt
//   (f) aria-live regions exist for toasts and pulse-updated counters
//   (g) heading order -- exactly one h1, no skipped levels
//
// Reports JSON on stdout (one entry per page+width) plus a markdown summary.
// Exit codes: 0 report produced (offenders or not -- the pytest wrapper owns
// the assertions); 2 environment missing (pytest skips).
//
// BRIEF_10I item 2: a third CLI arg, `--open-overlays`, additionally drives
// three overlay states open for real (note history detail, the templates
// library preview, the homepage search panel) and re-runs the (g)
// heading-order rule against each, at 1280px -- see auditOverlays() below.
// Off by default: it mutates data (creates and deletes its own scratch
// notes) and is slower, so ordinary runs of this script skip it.

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node audit_a11y.mjs <base-url> [--open-overlays]");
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

// Paths are resolved against a scratch DB seeded with one of everything
// (note, post, project) by the pytest fixture -- see test_phase138's own
// live_app, which extends test_phase38's seeding with a project.
const PATHS = [
  "/",
  "/posts",
  "/posts?post={post}",
  "/projects",
  "/projects?project={project}&view=board",
  "/projects?project={project}&view=list",
  "/projects?project={project}&view=gantt",
  "/projects?project={project}&view=calendar",
  "/notes",
  "/notes?note={note}",
  "/bookmarks",
  "/lists",
  "/lists?board={board}",
  "/files",
  "/weather",
  "/settings",
  "/guide",
];

const WIDTHS = [1280, 375];

function fill(path, ids) {
  return path
    .replace("{post}", ids.post)
    .replace("{project}", ids.project)
    .replace("{note}", ids.note)
    .replace("{board}", ids.board);
}

async function auditPage(page, url) {
  const offenders = { unnamedControls: [], divAsButton: [], noFocusRing: [],
                       lowContrast: [], imagesNoAlt: [], headingIssues: [] };

  try {
    await page.goto(url, { waitUntil: "load", timeout: 20000 });
  } catch (err) {
    console.error("goto failed for " + url + ": " + err.message);
  }
  await page.waitForTimeout(300);

  // (a) accessible name for every button/a/[role=button]/input
  offenders.unnamedControls = await page.evaluate(() => {
    function accessibleName(el) {
      const aria = el.getAttribute("aria-label");
      if (aria && aria.trim()) return aria.trim();
      const labelledby = el.getAttribute("aria-labelledby");
      if (labelledby) {
        const text = labelledby.split(/\s+/)
          .map((id) => document.getElementById(id))
          .filter(Boolean).map((n) => n.textContent.trim()).join(" ");
        if (text.trim()) return text.trim();
      }
      if (el.tagName === "INPUT") {
        const id = el.getAttribute("id");
        if (id) {
          const label = document.querySelector(`label[for="${CSS.escape(id)}"]`);
          if (label && label.textContent.trim()) return label.textContent.trim();
        }
        if (el.closest("label")) return "wrapped-in-label";
        const placeholder = el.getAttribute("placeholder");
        if (placeholder && placeholder.trim()) return placeholder.trim();
        if (el.type === "submit" || el.type === "button") return el.value || "";
      }
      const text = el.textContent && el.textContent.trim();
      if (text) return text;
      const title = el.getAttribute("title");
      if (title && title.trim()) return title.trim();
      const alt = el.querySelector && el.querySelector("img[alt]");
      if (alt && alt.getAttribute("alt").trim()) return alt.getAttribute("alt").trim();
      return "";
    }
    const els = document.querySelectorAll('button, a, [role="button"], input');
    const bad = [];
    els.forEach((el) => {
      if (el.hidden || el.closest("[hidden]")) return;
      // Inert on purpose (a note preview's own checklist, say -- see
      // home_notes_card.html's own comment): neither a click nor a Tab can
      // ever land here, so an unnamed control inside one is not something
      // a keyboard or screen-reader user could ever actually reach.
      if (el.closest("[inert]")) return;
      const rects = el.getClientRects();
      if (!rects.length) return;
      if (el.tagName === "INPUT" && (el.type === "hidden")) return;
      if (!accessibleName(el)) {
        bad.push({
          tag: el.tagName.toLowerCase(),
          id: el.id || null,
          cls: el.className && el.className.toString().slice(0, 80),
        });
      }
    });
    return bad;
  });

  // (b) div-as-button: has onclick/hx-post/hx-get but isn't a real control.
  // <form> is excluded outright -- a form posting via hx-post/hx-get is
  // already a real, semantic, keyboard-operable element (Enter in any of
  // its fields submits it), not a div standing in for one. And an
  // hx-get/hx-post whose OWN hx-trigger names something other than "click"
  // (a poll on a timer, "load", "revealed", a change listener already
  // covered by an INPUT/SELECT) is not a click target at all -- only a
  // trigger that is click (or absent, which is htmx's own default for a
  // div) makes this a real "looks inert, secretly clickable" offender.
  offenders.divAsButton = await page.evaluate(() => {
    const REAL = new Set(["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA", "LABEL", "FORM"]);
    const els = document.querySelectorAll("[onclick], [hx-post], [hx-get], [hx-delete], [hx-put]");
    const bad = [];
    els.forEach((el) => {
      if (REAL.has(el.tagName)) return;
      if (el.getAttribute("role") === "button" || el.getAttribute("role") === "option"
          || el.getAttribute("role") === "tab") return;
      const trigger = el.getAttribute("hx-trigger");
      if (trigger && !/\bclick\b/.test(trigger)) return;   // a poll/load/change, not a click target
      if (el.closest("[inert]")) return;   // inert: not a click target either
      const rects = el.getClientRects();
      if (!rects.length) return;
      bad.push({ tag: el.tagName.toLowerCase(), id: el.id || null,
                  cls: el.className && el.className.toString().slice(0, 80) });
    });
    return bad;
  });

  // (c) Tab through the page, record focus with no visible ring. Capped at
  // 300 by the brief, but a real page's own tab order is a CYCLE -- once
  // Tab lands back on something already seen, every remaining press just
  // walks the same loop again, so this stops at the first repeat rather
  // than always spending all 300 presses (which, at one keyboard.press +
  // one evaluate round-trip each, is the difference between an audit that
  // finishes and one that doesn't across 15 pages x 2 widths).
  await page.evaluate(() => {
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  }).catch(() => {});
  const seen = new Set();
  let lastBad = [];
  for (let i = 0; i < 300; i++) {
    await page.keyboard.press("Tab");
    const info = await page.evaluate(() => {
      const el = document.activeElement;
      if (!el || el === document.body) return null;
      // The brief's own definition: no ring means BOTH outline-style:none
      // AND no box-shadow/border change from the blurred state -- a design
      // like the search boxes' own `outline: none; border-color: accent`
      // has no outline at all but still draws a real, visible ring via the
      // border, so the only way to tell "no indicator" from "an
      // outline-free one" is to compare focused vs blurred.
      //
      // The blurred baseline comes from a shallow CLONE, appended off-
      // screen and never focused, rather than actually blurring the real
      // element -- calling .blur()/.focus() here would fight the real Tab
      // press that put it in :focus-visible a moment ago (WebKit's own
      // heuristic for whether a re-focus via script counts as "keyboard"
      // is not guaranteed the same as the keypress that actually got us
      // here), which would silently make every ring disappear from THIS
      // check without one ever leaving the page.
      function snap(cs) {
        return cs.outlineStyle + "|" + cs.outlineWidth + "|" + cs.outlineColor + "|"
          + cs.boxShadow + "|" + cs.borderColor + "|" + cs.borderStyle;
      }
      const focused = snap(getComputedStyle(el));
      const clone = el.cloneNode(false);
      clone.removeAttribute("id");
      clone.style.position = "fixed";
      clone.style.left = "-9999px";
      clone.style.top = "-9999px";
      document.body.appendChild(clone);
      const blurred = snap(getComputedStyle(clone));
      clone.remove();
      const has = focused !== blurred;
      return {
        has,
        sig: (el.id || "") + "|" + el.tagName + "|" + (el.className || "").toString().slice(0, 40),
      };
    });
    if (!info) break;
    if (seen.has(info.sig)) break;   // back to the start of the cycle
    seen.add(info.sig);
    if (!info.has) lastBad.push(info.sig);
  }
  offenders.noFocusRing = lastBad;

  // (d) contrast of .text-dim colored text vs its background
  offenders.lowContrast = await page.evaluate(() => {
    function luminance([r, g, b]) {
      const chan = [r, g, b].map((c) => {
        c /= 255;
        return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
      });
      return 0.2126 * chan[0] + 0.7152 * chan[1] + 0.0722 * chan[2];
    }
    function parseColor(str) {
      const m = str.match(/rgba?\(([^)]+)\)/);
      if (!m) return null;
      const parts = m[1].split(",").map((s) => parseFloat(s.trim()));
      return parts.slice(0, 3);
    }
    function contrast(fg, bgEl) {
      const fgRgb = parseColor(fg);
      let bg = bgEl;
      let bgColor = getComputedStyle(bg).backgroundColor;
      while (bg && (!bgColor || bgColor === "rgba(0, 0, 0, 0)")) {
        bg = bg.parentElement;
        if (!bg) break;
        bgColor = getComputedStyle(bg).backgroundColor;
      }
      const bgRgb = parseColor(bgColor || "rgb(0,0,0)");
      if (!fgRgb || !bgRgb) return null;
      const l1 = luminance(fgRgb) + 0.05;
      const l2 = luminance(bgRgb) + 0.05;
      return l1 > l2 ? l1 / l2 : l2 / l1;
    }
    const bad = [];
    document.querySelectorAll("*").forEach((el) => {
      const cls = (el.className || "").toString();
      if (typeof cls !== "string" || !cls.split(/\s+/).includes("text-dim")) return;
      if (!el.textContent || !el.textContent.trim()) return;
      const rects = el.getClientRects();
      if (!rects.length) return;
      const fg = getComputedStyle(el).color;
      const ratio = contrast(fg, el);
      if (ratio !== null && ratio < 4.5) {
        bad.push({ tag: el.tagName.toLowerCase(), cls: cls.slice(0, 60), ratio: Math.round(ratio * 100) / 100 });
      }
    });
    return bad.slice(0, 20);
  });

  // (e) images without alt
  offenders.imagesNoAlt = await page.evaluate(() => {
    const bad = [];
    document.querySelectorAll("img").forEach((img) => {
      if (!img.hasAttribute("alt")) {
        bad.push({ src: (img.getAttribute("src") || "").slice(0, 80) });
      }
    });
    return bad;
  });

  // (f) aria-live present for toasts/pulse counters
  const liveRegions = await page.evaluate(() => ({
    toastRoot: !!document.querySelector("#toast-root[aria-live]"),
    anyLive: document.querySelectorAll("[aria-live]").length,
  }));

  // (g) heading order
  offenders.headingIssues = await headingIssuesOf(page);

  return { offenders, liveRegions };
}

// (g) extracted so BRIEF_10I's overlay pass below can re-run exactly this
// check against a page state a plain goto() can never reach -- a modal
// opened over the wall, its own history/library overlay opened above THAT.
// Same rule either way: exactly one visible h1, and no visible heading skips
// a level from the one before it.
function headingIssuesOf(page) {
  return page.evaluate(() => {
    const heads = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")]
      .filter((h) => h.getClientRects().length > 0)
      .map((h) => parseInt(h.tagName[1], 10));
    const issues = [];
    const h1Count = heads.filter((h) => h === 1).length;
    if (h1Count !== 1) issues.push(`h1 count = ${h1Count}`);
    let prev = 0;
    heads.forEach((h) => {
      if (prev && h > prev + 1) issues.push(`skipped from h${prev} to h${h}`);
      prev = h;
    });
    return issues;
  });
}

// BRIEF_10I item 2: the three overlay states that carry a heading fixed in
// this slice (note-history-title, note-library-preview-title, the search
// panel's four group headings) only exist once something opens them --
// none of PATHS above ever does, so the plain per-page sweep never actually
// rendered the fragments this slice's fix touched. `--open-overlays` (a
// third CLI arg, wired from the pytest wrapper as its own opt-in check
// rather than every ordinary run of this script) drives each overlay open
// for real and re-runs the same heading-order rule against it, at 1280px
// only -- these are desktop-triggered interactions, not a phone-layout
// concern, so there is no 375px pass to duplicate here.
function emptyOffendersWith(headingIssues) {
  return { unnamedControls: [], divAsButton: [], noFocusRing: [], lowContrast: [], imagesNoAlt: [], headingIssues };
}

async function auditOverlays(page, base) {
  const api = page.context().request;
  const out = [];

  async function createNote(title, body) {
    return (await (await api.post(base + "/api/v1/notes", { data: { title, body } })).json());
  }
  const dropNote = (n) => api.delete(base + `/api/v1/notes/${n.id}`);

  await page.setViewportSize({ width: 1280, height: 900 });

  // ---- note history detail view (note_history_view.html)
  const histNote = await createNote("Overlay audit history", "seed body");
  await page.goto(base + "/notes?note=" + histNote.id, { waitUntil: "load", timeout: 20000 });
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]', { timeout: 15000 });
  // One edit past the autosave debounce is enough for update_note's snapshot
  // rule to record the seed body as a revision -- see check_history.mjs's
  // own comment for why the FIRST edit is the one that matters here.
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.type(" edited");
  await page.waitForTimeout(1200);
  // Slice 17A: Revisions lives in the note's own "..." menu now.
  await page.click("[data-note-modal-menu-btn]");
  await page.click("[data-note-modal-history]");
  await page.waitForSelector(".note-history-row", { timeout: 10000 });
  await page.click(".note-history-row");
  await page.waitForSelector(".note-history-rendered", { timeout: 10000 });
  out.push({ path: "/notes?note={note} (history detail overlay)", width: 1280, offenders: emptyOffendersWith(await headingIssuesOf(page)) });
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await dropNote(histNote);

  // ---- templates library preview (notes_template_preview.html)
  const tplNote = await createNote("Overlay audit template", "the agenda");
  await page.goto(base + "/notes?note=" + tplNote.id, { waitUntil: "load", timeout: 20000 });
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]', { timeout: 15000 });
  await page.click("[data-note-modal-template]");
  await page.waitForSelector("[data-note-modal]", { state: "detached", timeout: 10000 });
  await page.click("[data-notes-templates-open]");
  await page.waitForSelector("[data-library-open]", { timeout: 10000 });
  await page.locator("[data-library-open]", { hasText: "Overlay audit template" }).click();
  await page.waitForSelector("[data-library-use]", { timeout: 10000 });
  out.push({ path: "/notes (templates library preview overlay)", width: 1280, offenders: emptyOffendersWith(await headingIssuesOf(page)) });
  // The template card is itself a note (kind stays "notes", just hidden from
  // the wall) -- find its id the same way the library UI does, off the
  // preview's own delete button, so cleanup does not leave it behind.
  const tplId = await page.getAttribute("[data-library-delete]", "data-library-delete");
  await page.keyboard.press("Escape");
  if (tplId) await api.delete(base + `/api/v1/notes/${tplId}`);

  // ---- homepage search panel (search_results.html)
  // A hit is required, not just an empty panel -- the four <h2> group
  // headings this slice fixed only render for a GROUP THAT HAS RESULTS
  // (see search_results.html's own `{% if notes %}` etc.), so a query with
  // nothing to find would exercise the "no results" branch and never touch
  // the fragment this check exists to open.
  const searchNote = await createNote("Overlay audit search hit", "findable body");
  await page.goto(base + "/", { waitUntil: "load", timeout: 20000 });
  await page.fill('[hx-get="/ui/search"]', "Overlay audit search hit");
  await page.waitForTimeout(400);   // clears htmx's own 250ms debounce
  await page.waitForSelector("#global-search-results .gs-group", { timeout: 10000 });
  out.push({ path: "/ (search panel overlay)", width: 1280, offenders: emptyOffendersWith(await headingIssuesOf(page)) });
  await dropNote(searchNote);

  return out;
}

const context = await browser.newContext();
const page = await context.newPage();

// Seed one of everything, same as test_phase38's live_app but plus a project
// -- see test_phase138_a11y_audit.py's own live_app fixture for how ids get
// threaded through the actual query string.
const ids = {
  note: process.env.AUDIT_NOTE_ID || "1",
  post: process.env.AUDIT_POST_ID || "1",
  project: process.env.AUDIT_PROJECT_ID || "1",
  board: process.env.AUDIT_BOARD_ID || "1",
};

const results = [];
for (const rawPath of PATHS) {
  const path = fill(rawPath, ids);
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: width < 500 ? 812 : 900 });
    const url = BASE + path;
    process.stderr.write(`auditing ${url} @ ${width}px...\n`);
    const { offenders, liveRegions } = await auditPage(page, url);
    results.push({ path, width, offenders, liveRegions });
  }
}

if (process.argv[3] === "--open-overlays") {
  process.stderr.write("auditing overlays (history detail, template preview, search panel)...\n");
  try {
    results.push(...(await auditOverlays(page, BASE)));
  } catch (err) {
    console.error("overlay audit failed: " + err.message);
    throw err;
  }
}

await browser.close();

// ---- markdown summary ----
let md = "# a11y audit\n\n";
let totalOffenders = 0;
for (const r of results) {
  const counts = {
    unnamed: r.offenders.unnamedControls.length,
    divAsButton: r.offenders.divAsButton.length,
    noFocusRing: r.offenders.noFocusRing.length,
    lowContrast: r.offenders.lowContrast.length,
    imagesNoAlt: r.offenders.imagesNoAlt.length,
    headingIssues: r.offenders.headingIssues.length,
  };
  const sum = Object.values(counts).reduce((a, b) => a + b, 0);
  totalOffenders += sum;
  md += `## ${r.path} @ ${r.width}px${sum ? "" : " -- clean"}\n`;
  if (sum) {
    md += "```\n" + JSON.stringify(counts) + "\n";
    if (counts.unnamed) md += "unnamed: " + JSON.stringify(r.offenders.unnamedControls.slice(0, 10)) + "\n";
    if (counts.divAsButton) md += "divAsButton: " + JSON.stringify(r.offenders.divAsButton.slice(0, 10)) + "\n";
    if (counts.noFocusRing) md += "noFocusRing: " + JSON.stringify(r.offenders.noFocusRing.slice(0, 10)) + "\n";
    if (counts.lowContrast) md += "lowContrast: " + JSON.stringify(r.offenders.lowContrast.slice(0, 10)) + "\n";
    if (counts.imagesNoAlt) md += "imagesNoAlt: " + JSON.stringify(r.offenders.imagesNoAlt.slice(0, 10)) + "\n";
    if (counts.headingIssues) md += "headingIssues: " + JSON.stringify(r.offenders.headingIssues) + "\n";
    md += "```\n";
  }
}
md += `\nTotal offenders across all pages/widths: ${totalOffenders}\n`;

console.error(md);   // human summary on stderr
console.log(JSON.stringify(results));   // machine report on stdout
