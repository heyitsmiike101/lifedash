// Tables, end to end.
//
// A table is the first thing this editor has that is two-dimensional, and it
// exists on three sides at once: markdown.render() builds the DOM, the editor
// edits it, notes_serialize.js walks it back to markdown. Those three are a
// contract -- a shape one of them does not recognise is a table that quietly
// disappears on the next autosave -- so the checks that matter are the ones
// that go all the way round.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_tables.mjs <base-url>");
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

// 1 -- round-trip. Every shape in, the same shape out.
{
  const CASES = [
    "| Name | Qty |\n| --- | --- |\n| Apples | 3 |",
    "| Name | Qty | Where |\n| :--- | ---: | :---: |\n| Apples | 3 | bin |\n| Pears | 12 | box |",
    "| a | b |\n| --- | --- |\n| **bold** | [link](https://example.com) |",
    "| pipe |\n| --- |\n| a \\| b |",
    "| a |\n| --- |\n| `code` |",
    "before\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n\nafter",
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

// 2 -- insert one from the slash menu, and it survives a save.
{
  const note = await openNote("Table insert", "start here");
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.type("/table");
  await page.waitForSelector(".note-slash");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(300);
  await page.keyboard.type("Item");
  report.inserted = await md();

  // Tab walks the cells in reading order.
  await page.keyboard.press("Tab");
  await page.keyboard.type("Cost");
  await page.keyboard.press("Tab");
  await page.keyboard.type("Note");
  await page.keyboard.press("Tab");
  await page.keyboard.type("Tea");
  report.tabbed = await md();

  // And it comes back the same after a real save and reopen.
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  report.storedAfterClose = stored.body;
  await drop(note);
}

// 3 -- Tab in the last cell adds a row rather than escaping the editor.
{
  const note = await openNote("Table tab end", "| a | b |\n| --- | --- |\n| 1 | 2 |");
  await page.click(".note-modal-body td:last-child");
  await page.keyboard.press("Tab");
  await page.keyboard.type("new");
  report.tabAtEnd = await md();
  await drop(note);
}

// 4 -- Enter inside a cell moves down instead of splitting the cell.
//
// Left to the browser this makes a <p> inside the <td>, which is markup no
// markdown describes: the serializer cannot read it back, so the table comes
// out of the next save rearranged.
{
  const note = await openNote("Table enter", "| a | b |\n| --- | --- |\n| 1 | 2 |");
  await page.click(".note-modal-body tbody td");
  await page.keyboard.press("Enter");
  await page.keyboard.type("below");
  report.enterInCell = await md();
  report.noParagraphInCell = await page.evaluate(() =>
    !document.querySelector(".note-modal-body td p, .note-modal-body td div"));
  await drop(note);
}

// 5 -- rows and columns, from the context menu.
{
  const note = await openNote("Table edit", "| a | b |\n| --- | --- |\n| 1 | 2 |");
  const cell = await page.$(".note-modal-body tbody td");
  await cell.click();
  await cell.click({ button: "right" });
  await page.waitForSelector(".ctx-menu:not([hidden])");
  report.menuItems = await page.evaluate(() =>
    [...document.querySelectorAll(".ctx-menu .ctx-item")].map((b) => b.textContent));
  await page.click('.ctx-menu .ctx-item:has-text("Insert row below")');
  await page.waitForTimeout(200);
  report.afterInsertRow = await md();

  const again = await page.$(".note-modal-body tbody td");
  await again.click();
  await again.click({ button: "right" });
  await page.waitForSelector(".ctx-menu:not([hidden])");
  await page.click('.ctx-menu .ctx-item:has-text("Insert column right")');
  await page.waitForTimeout(200);
  report.afterInsertColumn = await md();
  await drop(note);
}

// 6 -- the header row cannot be deleted out from under the table.
{
  const note = await openNote("Table header", "| a | b |\n| --- | --- |\n| 1 | 2 |");
  const th = await page.$(".note-modal-body th");
  await th.click();
  await th.click({ button: "right" });
  await page.waitForSelector(".ctx-menu:not([hidden])");
  await page.click('.ctx-menu .ctx-item:has-text("Delete row")');
  await page.waitForTimeout(200);
  report.headerSurvivedDelete = await md();
  await drop(note);
}

// 7 -- a wide table scrolls inside itself; the PAGE never scrolls sideways.
{
  // 26 columns, not 14: the editor grew to the wall's width (1336px) and the
  // old fixture -- fourteen columns at their 5.5em floor -- now FITS, which
  // made this check report "nothing scrolls" about a table with nothing to
  // scroll. The fixture has to out-grow whatever the panel is, or it is
  // testing the panel's width rather than the overflow behaviour.
  const wide = "| " + Array.from({ length: 26 }, (_, i) => `column ${i + 1}`).join(" | ") + " |\n"
    + "| " + Array.from({ length: 26 }, () => "---").join(" | ") + " |\n"
    + "| " + Array.from({ length: 26 }, (_, i) => `a fairly long value ${i}`).join(" | ") + " |";
  const note = await openNote("Table wide", wide);
  report.wide = await page.evaluate(() => {
    const table = document.querySelector(".note-modal-body .note-table");
    return {
      tableScrolls: table.scrollWidth > table.clientWidth,
      pageScrollsSideways: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    };
  });
  await drop(note);
}

await browser.close();
console.log(JSON.stringify(report));
