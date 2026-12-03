// Slice 16E, the exact path the owner used: reply to a post, quote a line, build a
// nested bullet list INSIDE the quote, submit. Post #100 (see markdown.py
// and notes_serialize.js, and tests/test_phase172_blockquote_container.py)
// was reproduced by reading the live host, not by typing in a browser -- this
// is what typing it for real, in real WebKit, still has to prove: that a
// quote built by hand in the reply box's own contenteditable round-trips
// through the server as ONE blockquote containing a real <ul>, not one
// one-line blockquote per source line with the list markers left as text.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_blockquote.mjs <base-url>");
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
const ts = Date.now();
const ctx = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
const page = await ctx.newPage();
const api = page.request;

// A seed post to reply to. Posted over the API (as the owner, the default
// no-key actor) rather than through the composer -- the composer's own
// round trip is check_feed.mjs's job; this check is only about the REPLY
// box, which is the surface the owner's own bug report was about.
const title = "Blockquote check " + ts;
await api.post(BASE + "/api/v1/posts", {
  data: { title, body: "Seed post for the blockquote check." },
});

await page.goto(BASE + "/posts");
await page.waitForSelector(`.post-card:has-text("${title}")`);
const card = page.locator(".post-card", { hasText: title }).first();
const postId = (await card.getAttribute("id")).replace("post-", "");

await page.click(`[data-post-reply-toggle="${postId}"]`);
const replyBox = card.locator(`[data-post-reply-box="${postId}"]`);
const replyInput = replyBox.locator("[data-post-rich-input]");
await replyInput.click();

// A plain line first (not quoted), the same shape the owner's own reply opened
// with ("@claude-code I have some changes").
await page.keyboard.type("Some changes");
await page.keyboard.press("Enter");

// "> " on its own, empty line is the live markdown shortcut (AUTOFORMAT in
// notes.js) that wraps the current (now-cleared) block in a blockquote --
// slice 16E made this build ONE shared <blockquote>, not the browser's own
// formatBlock, which (given a selection spanning more than one block) wraps
// each one separately. See toggleQuote's own comment in notes.js.
await page.keyboard.type("> ");
await page.waitForTimeout(50);

// The top-level bullet, then Enter/Tab for a nested one, then Enter/Shift+Tab
// back out and a second top-level bullet -- the same shape (three levels of
// dedent back to zero) post #100's own body has, just two levels deep rather
// than four; the fix is the same regardless of depth (see markdown.py's own
// open_list, which nests on indentation, not a fixed count).
await page.keyboard.type("- Sidebar");
await page.keyboard.press("Enter");
await page.keyboard.press("Tab");
await page.keyboard.type("Theme options under settings");
await page.keyboard.press("Enter");
await page.keyboard.press("Shift+Tab");
await page.keyboard.type("Activity fails to load.");
await page.waitForTimeout(150);

const hiddenBeforeSubmit = await replyBox.locator("[data-post-rich-hidden]").inputValue();
report.editorDom = {
  // The DOM invariant the brief asks for: a real blockquote with a real
  // <ul> inside it, built by typing -- not asserted from the serialized
  // markdown alone.
  hasBlockquoteWithList: await replyInput.locator("blockquote ul li").count() >= 2,
  hiddenFieldHasQuoteMarker: hiddenBeforeSubmit.indexOf("> - Sidebar") !== -1,
};

await replyBox.locator('button[type="submit"]').click();
await page.waitForTimeout(300);

// A key to read the stored body back over the API, the same dance
// check_feed.mjs's own formatted-reply case does (some other check sharing
// this live_app process may already have minted the first API key, which
// flips the require-a-key toggle on for reads).
const keyResp = await api.post(BASE + "/ui/settings/api-keys", {
  form: { name: "blockquote-check", actor_handle: "bqcheck", actor_display_name: "Blockquote Check", posts_r: "1" },
});
const keyMatch = (await keyResp.text()).match(/id="api-key-plaintext" value="([^"]+)"/);
const authHeaders = keyMatch ? { Authorization: "Bearer " + keyMatch[1] } : {};

const thread = await api.get(BASE + `/api/v1/posts/${postId}/thread`, { headers: authHeaders });
const threadRows = await thread.json();
const rows = Array.isArray(threadRows) ? threadRows : [];
const reply = rows.find((p) => p.body && p.body.indexOf("Sidebar") !== -1);

report.stored = {
  found: !!reply,
  body: reply ? reply.body : null,
  // The round trip the whole slice is about: ONE quote (one leading "> "
  // block), not one per line, and the nested item still indented under it.
  // "Some changes" was typed as a PLAIN line on purpose (above), so it must
  // stay a plain paragraph -- the quote begins on the next block. One quote
  // block means: every line from "> - Sidebar" to the end starts with ">",
  // with no blank unquoted line splitting it in two.
  oneQuoteBlock: reply
    ? reply.body.startsWith("Some changes\n\n> - Sidebar")
      && reply.body.indexOf(">   - Theme options under settings") !== -1
      && reply.body.indexOf("> - Activity fails to load.") !== -1
      && reply.body.slice(reply.body.indexOf("> - Sidebar")).split("\n").every((l) => l.startsWith(">"))
    : false,
};

// The rendered card: exactly the shape post #100 was missing -- a real
// <blockquote> whose own child is a <ul>, not seventeen one-line quotes.
report.renderedCard = {
  blockquoteWithListCount: await card.locator(".post-reply-body blockquote > ul, .post-reply-body blockquote ul")
    .count(),
  onlyOneBlockquoteInReply: await card.locator(".post-reply-body", { hasText: "Sidebar" }).first()
    .locator("blockquote").count(),
};

console.log(JSON.stringify(report));
await browser.close();
