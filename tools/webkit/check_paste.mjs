// Pasting from Word, Excel and a web page.
//
// The clipboard HTML below is the real thing, not a tidy approximation: Word
// writes <span style="font-weight:700"> rather than <strong>, wraps everything
// in mso-* styles, ships a stylesheet the size of the document, and marks its
// list items with a class and a bullet character rather than a <ul>. A walker
// tested only against handwritten HTML passes and then eats a real document.
//
// Two things are being checked at once: that the shape survives, and that
// nothing from the clipboard reaches the DOM except through render(). The
// second is why the last cases are the nasty ones.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_paste.mjs <base-url>");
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

// Straight from a .docx pasted into a browser, trimmed of the 400 lines of
// mso- declarations but otherwise as Word writes it.
const WORD = `
<html xmlns:o="urn:schemas-microsoft-com:office:office"
      xmlns:w="urn:schemas-microsoft-com:office:word">
<head><style><!-- p.MsoNormal {mso-style-parent:""; font-size:11.0pt;} --></style></head>
<body lang=EN-US>
<p class=MsoNormal><span style='font-size:16.0pt;font-weight:700'>Quarterly Notes</span><o:p></o:p></p>
<p class=MsoNormal>The <span style='font-weight:bold'>headline</span> number was
<span style='font-style:italic'>up</span>, mostly on <span style='mso-spacerun:yes'> </span>volume.<o:p></o:p></p>
<p class=MsoListParagraph style='mso-list:l0 level1 lfo1'><span style='mso-list:Ignore'>-<span
style='font:7.0pt "Times New Roman"'>&nbsp;&nbsp; </span></span>first point<o:p></o:p></p>
<table class=MsoTableGrid border=1 cellspacing=0 cellpadding=0>
 <tr><td><p class=MsoNormal><b>Region</b></p></td><td><p class=MsoNormal><b>Total</b></p></td></tr>
 <tr><td><p class=MsoNormal>North</p></td><td><p class=MsoNormal>1,204</p></td></tr>
 <tr><td><p class=MsoNormal>South</p></td><td><p class=MsoNormal>987</p></td></tr>
</table>
<p class=MsoNormal>See <a href="https://example.com/report">the full report</a>.<o:p></o:p></p>
</body></html>`;

// Excel puts a bare table on the clipboard, styled to death.
const EXCEL = `
<table border=0 cellpadding=0 cellspacing=0 width=240 style='border-collapse:collapse'>
 <tr height=20><td style='height:20.0pt;width:80pt'>Item</td><td>Cost</td></tr>
 <tr height=20><td>Tea</td><td align=right>3.50</td></tr>
 <tr height=20><td>Coffee</td><td align=right>4.25</td></tr>
</table>`;

// An ordinary web page: real semantic tags, nested lists, a code block.
const WEBPAGE = `
<article>
  <h2>How it works</h2>
  <p>Run <code>deploy.sh</code> first, then:</p>
  <ul>
    <li>check the logs
      <ul><li>errors only</li><li>then everything</li></ul>
    </li>
    <li>restart it</li>
  </ul>
  <blockquote>Nothing here is load-bearing.</blockquote>
  <pre><code>docker ps -a</code></pre>
  <ol><li>one</li><li>two</li></ol>
</article>`;

// The ones that must not work.
const NASTY = `
<div>
  <script>window.__pwned = 1;</script>
  <img src="x" onerror="window.__pwned = 2">
  <a href="javascript:window.__pwned = 3">click me</a>
  <a href="/settings">a relative link</a>
  <style>body { display: none }</style>
  <p>the only words that should survive</p>
  <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==" alt="a picture">
</div>`;

const DEEP = "<div>".repeat(200) + "deeply buried" + "</div>".repeat(200);

const report = {};

// The walker on its own, which is where the shape is decided.
await page.goto(BASE + "/notes");
report.markdown = await page.evaluate((sources) => {
  const out = {};
  for (const [name, html] of Object.entries(sources)) {
    out[name] = window.lifedashPasteMarkdown.htmlToMarkdown(html);
  }
  return out;
}, { WORD, EXCEL, WEBPAGE, NASTY, DEEP });

report.pwned = await page.evaluate(() => window.__pwned || null);

// And the whole path: paste into a real editor, let it save, read back what
// the server stored.
async function pasteInto(title, html, text) {
  const note = await (await api.post(BASE + "/api/v1/notes",
    { data: { title, body: "start" } })).json();
  await page.goto(BASE + "/notes");
  await page.evaluate((t) => [...document.querySelectorAll(".note-tile")]
    .find((x) => x.textContent.includes(t))
    .querySelector('[hx-post$="/editing"]').click(), title);
  await page.waitForSelector('[data-note-modal-body][data-note-editor-ready="1"]');
  await page.click("[data-note-modal-body]");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");

  // A real paste event carrying both flavours, which is what a clipboard has.
  await page.evaluate(({ h, t }) => {
    const dt = new DataTransfer();
    dt.setData("text/html", h);
    dt.setData("text/plain", t);
    document.querySelector("[data-note-modal-body]")
      .dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  }, { h: html, t: text });

  await page.waitForTimeout(1200);
  const md = await page.evaluate(() =>
    window.lifedashSerialize.serialize(document.querySelector("[data-note-modal-body]")));
  await page.click("[data-note-modal-close]");
  await page.waitForTimeout(1500);
  const stored = await (await api.get(BASE + `/api/v1/notes/${note.id}`)).json();
  await api.delete(BASE + `/api/v1/notes/${note.id}`);
  return { serialized: md, stored: stored.body };
}

report.wordPasted = await pasteInto("Paste word", WORD, "Quarterly Notes\nThe headline number was up");
report.excelPasted = await pasteInto("Paste excel", EXCEL, "Item\tCost\nTea\t3.50");
report.nastyPasted = await pasteInto("Paste nasty", NASTY, "the only words that should survive");
report.pwnedAfterPaste = await page.evaluate(() => window.__pwned || null);

// No HTML on the clipboard at all: the old plain-text path, untouched.
report.plainOnly = await pasteInto("Paste plain", "", "one\ntwo\nthree");

await browser.close();
console.log(JSON.stringify(report));
