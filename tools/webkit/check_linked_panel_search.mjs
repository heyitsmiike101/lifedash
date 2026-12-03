// The Linked panel's "+ Link to..." combobox, end to end, on all four
// surfaces it renders on: a note, a project item (same modal, a note whose
// kind is "item"), a post thread, and a project's own header.
//
// This is the check BRIEF_14C_linked_panel_search.md asked for: slice 12E
// wrote the whole combobox contract (role="combobox", arrow keys, Enter,
// Escape) and it was never actually exercised end to end, because the
// search box itself carried no `name` attribute -- htmx sent no `q`, the
// route always answered "no matches", and every prior test that touched
// this file only ever asserted the HTML shape, never a real keystroke
// producing a real row. See tests/test_phase160_linked_panel_search.py for
// the assertions this script's JSON report feeds.
//
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_linked_panel_search.mjs <base-url>");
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

async function apiPost(path, data) {
  const res = await api.post(BASE + path, { data });
  return res.json();
}

// One marker note per surface, so "already linked" exclusion on one surface
// never hides the row a different surface's assertion still needs to see.
async function markerNote(title) {
  return apiPost("/api/v1/notes", { title, body: "marker" });
}

// Drives one Linked panel through the whole combobox contract: quick-add
// opens it and focuses the box in one click, typing produces a real result
// row (the bug this slice fixes), arrow-down moves the highlight off the
// first row, Enter on the highlighted row both creates the link AND
// re-renders the panel showing it, and Escape clears the box without
// touching the rest of the page.
async function exerciseLinkedPanel(scopeSelector, markerTitle, resultKey) {
  const scope = page.locator(scopeSelector);
  const quickAdd = scope.locator("[data-linked-panel-quick-add]").first();
  await quickAdd.click();
  const input = scope.locator(".linked-panel-add-input").first();
  await input.waitFor({ state: "visible" });

  const focused = await input.evaluate((el) => el === document.activeElement);
  const detailsOpen = await scope.locator("details[data-linked-panel-kind]").first()
    .evaluate((el) => el.open);

  // The bug: with no `name`, htmx sends /ui/links/picker?src_kind=...&src_id=...
  // and no `q` at all -- the route sees an empty string and always answers
  // "nothing", so this wait would previously time out. Real keystrokes
  // (page.keyboard, not locator.fill) -- the same reasoning check_search.mjs
  // and check_links.mjs already follow, since htmx's own "input" trigger
  // has to actually fire.
  await page.keyboard.type(markerTitle.slice(0, 8));
  await page.waitForFunction(
    (sel) => document.querySelector(sel + " .linked-panel-pick") !== null,
    scopeSelector,
    { timeout: 4000 },
  );

  // aria-expanded and the default highlight are set by the htmx:afterSettle
  // handler, which runs a settle tick AFTER the rows themselves land -- so
  // reading them the instant a row exists is a race, not a measurement.
  await page.waitForTimeout(250);

  const picks = scope.locator(".linked-panel-pick");
  const pickCount = await picks.count();
  const ariaExpandedAfterResults = await input.getAttribute("aria-expanded");
  const firstIsActive = await picks.first().evaluate((el) => el.classList.contains("is-active"));

  // Arrow-down, if there's a second row to move to; otherwise this leg is a
  // no-op and the single row stays highlighted (still proves aria-activedescendant
  // tracks whichever row is active).
  await page.keyboard.press("ArrowDown");
  const activeAfterArrow = await scope.locator(".linked-panel-pick.is-active").first().textContent();
  const activeDescendantId = await input.getAttribute("aria-activedescendant");
  const activeElementId = await scope.locator(".linked-panel-pick.is-active").first().getAttribute("id");

  await page.keyboard.press("Enter");
  // Enter POSTs /ui/links and swaps the WHOLE panel (outerHTML) -- the old
  // input node is gone the instant that lands, so waiting on the panel's own
  // group text is the only thing that can't race the swap.
  await page.waitForFunction(
    (args) => {
      const [sel, needle] = args;
      const el = document.querySelector(sel);
      return !!el && el.textContent.includes(needle);
    },
    [scopeSelector, markerTitle],
    { timeout: 4000 },
  );
  const linkedAfterEnter = await page.locator(scopeSelector).evaluate(
    (el, needle) => el.textContent.includes(needle), markerTitle,
  );

  // A fresh search box after the swap: type again, then Escape clears it
  // without leaving the results list showing anything stale.
  const editorWasOpen = (await page.locator("[data-note-modal-body]").count()) > 0;
  const scope2 = page.locator(scopeSelector);
  const input2 = scope2.locator(".linked-panel-add-input").first();
  await input2.click();
  await page.keyboard.type("zz-no-such-thing-zz");
  await page.waitForTimeout(300);
  await page.keyboard.press("Escape");
  // Escape must dismiss the SUGGESTIONS, not the note editor the box lives
  // in. It used to do both: this handler ran in bubble phase, so notes.js's
  // own Escape listener closed the whole panel out from under it, and a
  // preventDefault cannot stop a second listener from running. Measured in
  // WebKit before the capture-phase fix: the modal was gone after Escape.
  // null on the post and project legs, which have no note editor to lose --
  // reporting `false` there would read as a failure of a thing that was
  // never true to begin with.
  const editorStillOpenAfterEscape = editorWasOpen
    ? (await page.locator("[data-note-modal-body]").count()) > 0
    : null;
  const valueAfterEscape = await input2.inputValue();
  const resultsAfterEscape = await scope2.locator(".linked-panel-results").first().innerHTML();

  report[resultKey] = {
    focusedOnQuickAdd: focused,
    detailsOpenOnQuickAdd: detailsOpen,
    pickCountAfterTyping: pickCount,
    ariaExpandedAfterResults,
    firstIsActiveByDefault: firstIsActive,
    activeAfterArrowText: activeAfterArrow,
    activeDescendantMatchesActiveElement: activeDescendantId === activeElementId,
    linkedAfterEnter,
    valueAfterEscape,
    editorStillOpenAfterEscape,
    resultsClearedAfterEscape: resultsAfterEscape.trim() === "",
  };
}

// -------------------------------------------------------------- 1. a note
{
  const marker = await markerNote("Zephyr Note Marker");
  const host = await markerNote("Linked panel host note");
  await page.goto(BASE + `/notes?note=${host.id}`);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  // .note-modal-linked is only the LOADING wrapper: its own hx-get (load,
  // hx-target="this", hx-swap="outerHTML") replaces itself with the real
  // .linked-panel the instant the fetch lands, so anything scoped to the
  // wrapper's own class stops matching anything the moment it's needed.
  await page.waitForSelector("#note-modal .linked-panel");
  await exerciseLinkedPanel("#note-modal .linked-panel", "Zephyr Note Marker", "note");
  await api.delete(BASE + `/api/v1/notes/${marker.id}`);
  await api.delete(BASE + `/api/v1/notes/${host.id}`);
}

// ------------------------------------------------------- 2. a project item
{
  const marker = await markerNote("Zephyr Item Marker");
  const project = await apiPost("/api/v1/projects", { name: "Linked Panel Check Board" });
  const item = await apiPost(`/api/v1/projects/${project.id}/items`, { title: "Host item" });
  // `?item=` on /projects is the underlying NOTE's id, not ProjectItem.id
  // (ui.py::_projects_context does `session.get(Note, item_id)`) -- the same
  // note<->item id distinction links_svc.normalise() draws.
  await page.goto(BASE + `/projects?project=${project.id}&item=${item.note_id}`);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  // Two panels exist here -- the project page has one of its own and the
  // open item editor adds another -- and a bare ".linked-panel" resolves to
  // the page's, which sits behind the modal backdrop and cannot be clicked.
  await page.waitForSelector("#note-modal .linked-panel");
  await exerciseLinkedPanel("#note-modal .linked-panel", "Zephyr Item Marker", "item");
  await api.delete(BASE + `/api/v1/notes/${marker.id}`);
  await api.delete(BASE + `/api/v1/projects/${project.id}?hard=1`);
}

// -------------------------------------------------------------- 3. a post
{
  const marker = await markerNote("Zephyr Post Marker");
  const post = await apiPost("/api/v1/posts", { body: "linked panel host post" });
  await page.goto(BASE + `/posts?post=${post.id}`);
  await page.waitForSelector(".linked-panel");
  await exerciseLinkedPanel(".linked-panel", "Zephyr Post Marker", "post");
  await api.delete(BASE + `/api/v1/notes/${marker.id}`);
  // No API delete for a root post (Posts are archivable, not hard-deletable
  // over the wire -- see ui.py::ui_delete_post's own docstring); this
  // script runs on a throwaway scratch DB anyway, same as the fixture that
  // spins it up for every module that imports it.
}

// ----------------------------------------------------------- 4. a project
{
  const marker = await markerNote("Zephyr Project Marker");
  const project = await apiPost("/api/v1/projects", { name: "Linked Panel Project Check" });
  await page.goto(BASE + `/projects?project=${project.id}`);
  await page.waitForSelector(".linked-panel");
  await exerciseLinkedPanel(".linked-panel", "Zephyr Project Marker", "project");
  await api.delete(BASE + `/api/v1/notes/${marker.id}`);
  await api.delete(BASE + `/api/v1/projects/${project.id}?hard=1`);
}

await browser.close();
console.log(JSON.stringify(report));
