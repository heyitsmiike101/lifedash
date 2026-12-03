// The Posts social feed's own composer, reactions and threading, in a real
// browser -- htmx swaps of #posts-wall/.post-card are already covered on a
// TestClient in tests/test_phase110_feed_ui.py; what only a real browser
// can answer is whether typing INTO the composer's real contenteditable
// WYSIWYG surface (slice 6D: Ctrl+B, a "[] " checklist line, and an
// "@scout" mention live in the DOM -- none of it posted pre-formed over the
// API), clicking the real react/reply buttons, and reading the thread page
// back all still work together as a person would actually drive them --
// and, at phone size, whether the composer is usable with an on-screen
// keyboard in the way (see check_mobile.mjs's own note on why layout at
// phone width is a real-browser-only question).
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_feed.mjs <base-url>");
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

// A real actor for the @mention autocomplete popover (slice 9E) to find --
// without one on file, "@sco" would have nothing to match and the popover
// check below would be proving the empty case, not the real one.
await api.post(BASE + "/ui/settings/actors", {
  form: { handle: "scout", display_name: "Scout" },
});

// ------------------------------------------------------------- composer

const title = "Feed check " + ts;
const body = "Hello from a real browser, @scout can you take a look?";

await page.goto(BASE + "/posts");
// The composer paints as a collapsed one-line BAR now (slice 6B) -- the
// whole title/body/tags form is display:none until a click on the bar
// itself (or focus landing inside it) expands it, so a real click here is
// what a person driving this with a mouse would do too, not a shortcut
// the check is taking around the collapsed state.
await page.click("[data-composer-bar]");
await page.fill(".post-composer-title", title);
// Slice 6D: the body is a real WYSIWYG surface now (contenteditable, wired
// by makeEditor -- see notes.js's wirePostRich), not a <textarea> `.fill()`
// can set a value on directly. Click into it and TYPE, the way a person
// actually drives it -- Ctrl+B first, for real bold formatting (the toolbar
// button does the same via document.execCommand under the hood, but the
// keyboard shortcut is the one thing worth proving still reaches a
// contenteditable this app didn't build before this slice), then a
// checklist line, then the mention.
const composerBody = page.locator("#post-composer [data-post-rich-input]");
await composerBody.click();
await page.keyboard.press("Control+b");
await page.keyboard.type("Hello");
await page.keyboard.press("Control+b");
await page.keyboard.type(" from a real browser. ");
// A checklist: "[] " at the start of a line is notes.js's own live markdown
// shortcut (same one a note's editor already turns into a real <li
// class="note-task">), so typing it is what proves the SAME editor is
// underneath a post, not a lookalike.
await page.keyboard.press("Enter");
await page.keyboard.type("[] verify checklist round-trips");
await page.keyboard.press("Enter");
// continueTask (notes.js) repairs the fresh to-do -- adds its checkbox,
// parks the caret after it -- on a setTimeout(0), same as check_enter.mjs's
// own "first task"/"second task" scenarios above this one in spirit (see
// its own comment). Typing the very next character before that timer has
// had one real turn of the event loop to fire is something only CDP-speed
// automation can even do -- a person's own next keystroke is never that
// close behind Enter -- but when it happens the browser's default insert
// lands in a text node continueTask has not finished wiring up yet, and
// WebKit does not reliably keep the caret AFTER what it just inserted:
// "@sco" typed into that race window came back as "sco@" or "o@sc", and
// the popover this check waits for next never opened. This wait is the
// same fix check_enter.mjs already leans on for the identical race.
await page.waitForTimeout(150);
// The @mention autocomplete popover (slice 9E): typing "@sco" should open
// it with "scout" (seeded above) as a match, and Enter should pick it --
// inserting "@scout " as plain text, which decorateMentions then turns into
// the same live pill a hand-typed, unpicked "@scout " already becomes.
await page.keyboard.type("@sco");
await page.waitForSelector(".note-autocomplete .note-autocomplete-item");
report.mentionAutocomplete = {
  popoverOpened: await page.locator(".note-autocomplete .note-autocomplete-item").count() > 0,
  firstMatchIsScout: (await page.locator(".note-autocomplete .note-autocomplete-item").first().textContent())
    .includes("scout"),
};
await page.keyboard.press("Enter");
await page.waitForTimeout(100);
report.mentionAutocomplete.popoverClosedAfterPick =
  await page.locator(".note-autocomplete").count() === 0;
report.mentionAutocomplete.textAfterPick = await composerBody.textContent();
report.mentionAutocomplete.pillInsertedAfterPick =
  await composerBody.locator(".ai-mention").count() > 0;
await page.keyboard.type("can you take a look? ");
await page.click('#post-composer button[type="submit"]');
await page.waitForSelector(`.post-card:has-text("${title}")`);

const card = page.locator(".post-card", { hasText: title }).first();
report.composer = {
  cardAppeared: await card.count() > 0,
  authorIsOwner: (await card.locator(".post-author-handle").first().textContent()).includes("owner"),
  bodyPresent: (await card.locator(".post-body").first().textContent()).includes(
    "can you take a look",
  ),
  boldPresent: await card.locator(".post-body strong", { hasText: "Hello" }).count() > 0,
  checklistPresent: await card.locator(".post-body li.note-task").count() > 0,
  mentionChipPresent: await card.locator(".ai-mention").count() > 0,
};

// ------------------------------------------------------------------ react
//
// The vote PILL (slice 5D/6B), not the old thumbs-up "Like" button this
// check used to drive -- ▲ upvotes, ▼ downvotes, the net score sits in its
// own .post-vote-score span between them (post_card.html).

// Not [title="Upvote"]: since v1.42 app.js lifts a hovered element's title
// into data-tip for the duration of the hover (so the browser's own tooltip
// never stacks under the fast one), and the pointer is still resting on
// this card from the click above -- a title-keyed locator finds nothing
// exactly then. aria-label is never touched.
const likeBtn = card.locator('.post-vote-up[aria-label="Upvote"]');
await likeBtn.click();
await page.waitForTimeout(300);
report.reactOn = {
  countText: (await card.locator(".post-vote-score").first().textContent()).trim(),
  isActive: (await likeBtn.getAttribute("class")).includes("is-active"),
};

await likeBtn.click();
await page.waitForTimeout(300);
report.reactOff = {
  countText: (await card.locator(".post-vote-score").first().textContent()).trim(),
  isActive: (await likeBtn.getAttribute("class")).includes("is-active"),
};

// ------------------------------------------------------------------- reply

const postId = await card.getAttribute("id");   // "post-<id>"
await page.click(`[data-post-reply-toggle="${postId.replace("post-", "")}"]`);
const replyBox = card.locator(`[data-post-reply-box="${postId.replace("post-", "")}"]`);
await replyBox.locator("[data-post-rich-input]").click();
await page.keyboard.type("A reply, typed in a real browser.");
await replyBox.locator('button[type="submit"]').click();
await page.waitForTimeout(300);

report.reply = {
  nestedInsideCard: await card.locator(".post-reply", { hasText: "A reply, typed in a real browser." }).count() > 0,
  // The root's own comments PILL (💬 N) -- the wall's own teaser reply has
  // no Reply toggle of its own (only the thread page's tree does), so the
  // count to check after posting one is this pill's, not a per-reply button.
  replyCountLabel: (await card.locator(".post-comments-pill").first().textContent()).trim(),
};

// --------------------------------------------------------- formatted reply
//
// Slice 16C: The owner's own report was "when replying to something in a post,
// when you post it, it loses all its formatting." The composer above
// already proves Ctrl+B and a checklist survive its own round trip; this
// proves the SAME thing for the reply box specifically -- bold, a bullet
// list AND a link, compared against the stored markdown over the API and
// the rendered card, the exact three things the brief's three candidate
// causes would each break differently (the hidden field never populated,
// the box never wired because it wasn't in the DOM at page load, or the
// route stripping/escaping the body).
await page.click(`[data-post-reply-toggle="${postId.replace("post-", "")}"]`);
const richReplyBox = card.locator(`[data-post-reply-box="${postId.replace("post-", "")}"]`);
await richReplyBox.locator("[data-post-rich-input]").click();
await page.keyboard.press("Control+b");
await page.keyboard.type("Bold");
await page.keyboard.press("Control+b");
await page.keyboard.type(" reply text.");
await page.keyboard.press("Enter");
await page.keyboard.type("- item one");
await page.keyboard.press("Enter");
await page.keyboard.type("item two");
await page.keyboard.press("Enter");
await page.keyboard.press("Enter");
await page.keyboard.type("See https://example.com for more.");
await page.waitForTimeout(150);
const formattedReplyHidden = await richReplyBox.locator("[data-post-rich-hidden]").inputValue();
await richReplyBox.locator('button[type="submit"]').click();
await page.waitForTimeout(300);

// A key with `posts_r` -- some other check sharing this same live_app
// process (check_board_drag.mjs et al, in the pytest module that drives
// all of these together) may have already minted the FIRST API key the
// app has ever seen, which flips both require-a-key toggles on for
// reads AND writes (see HOUSE_RULES on api_keys_svc.create_key). Reading
// straight off the wall/thread markup already rendered above never needed
// a key; the two GET /api/v1/posts/* calls the brief asks for do.
const keyResp = await api.post(BASE + "/ui/settings/api-keys", {
  form: { name: "feed-check", actor_handle: "feedcheck", actor_display_name: "Feed Check", posts_r: "1" },
});
const keyMatch = (await keyResp.text()).match(/id="api-key-plaintext" value="([^"]+)"/);
const authHeaders = keyMatch ? { Authorization: "Bearer " + keyMatch[1] } : {};

const threadForFormatting = await api.get(
  BASE + `/api/v1/posts/${postId.replace("post-", "")}/thread`, { headers: authHeaders },
);
const threadRowsRaw = await threadForFormatting.json();
const threadRows = Array.isArray(threadRowsRaw) ? threadRowsRaw : [];
const formattedReply = threadRows.find((p) => p.body && p.body.indexOf("- item one") !== -1);
report.formattedReply = {
  hiddenFieldWasMarkdown: formattedReplyHidden.indexOf("**Bold**") !== -1
    && formattedReplyHidden.indexOf("- item one") !== -1
    && formattedReplyHidden.indexOf("https://example.com") !== -1,
  storedBody: formattedReply ? formattedReply.body : null,
  renderedBoldPresent: await card.locator(".post-reply-body strong", { hasText: "Bold" }).count() > 0,
  renderedListPresent: await card.locator(".post-reply-body li", { hasText: "item one" }).count() > 0,
  renderedLinkPresent: await card.locator(".post-reply-body a[href=\"https://example.com\"]").count() > 0,
};

// ---------------------------------------------------- edit-in-place, formatted
//
// The third small surface the brief calls out -- same check, on the owner's own
// reply's Edit box rather than a fresh Reply box, since it fills itself
// from POST /ui/render (see post_card.html's own comment) instead of
// starting empty the way the reply box does.
if (formattedReply) {
  await card.locator(".post-overflow-btn").first().click().catch(() => {});
  await page.click(`[data-post-edit-toggle="${formattedReply.id}"]`).catch(() => {});
  const editBox = card.locator(`[data-post-edit-box="${formattedReply.id}"]`);
  await page.waitForTimeout(250);   // the /ui/render fetch that fills the box
  const editInput = editBox.locator("[data-post-rich-input]");
  await editInput.click();
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Control+b");
  await page.keyboard.type("Edited");
  await page.keyboard.press("Control+b");
  await page.waitForTimeout(150);
  const editHidden = await editBox.locator("[data-post-rich-hidden]").inputValue();
  await editBox.locator('button[type="submit"]').click();
  await page.waitForTimeout(300);

  const afterEdit = await api.get(BASE + `/api/v1/posts/${formattedReply.id}`, { headers: authHeaders });
  const editedReply = await afterEdit.json();
  report.editInPlace = {
    hiddenKeptOriginalFormatting: editHidden.indexOf("**Bold**") !== -1 && editHidden.indexOf("- item one") !== -1,
    hiddenHasNewEdit: editHidden.indexOf("**Edited**") !== -1,
    storedKeptOriginalFormatting: editedReply.body.indexOf("**Bold**") !== -1
      && editedReply.body.indexOf("- item one") !== -1,
    storedHasNewEdit: editedReply.body.indexOf("**Edited**") !== -1,
  };
}

// ------------------------------------------------------------------- thread

const idNum = postId.replace("post-", "");
await page.goto(BASE + `/posts?post=${idNum}`);
// On the thread page the title is the page's own h1; the root card below it
// no longer repeats it (v1.46.3 polish), so the root is found by the h1 and
// the card's presence rather than by the card's own text.
await page.waitForSelector(`h1:has-text("${title}")`);
report.thread = {
  rendersRoot: (await page.locator(".post-card").count()) > 0
    && (await page.locator("h1").first().textContent()).includes(title),
  rendersReply: (await page.locator("body").textContent()).includes("A reply, typed in a real browser."),
};
const backLink = page.locator('a[href="/posts"]').first();
report.thread.backLinkPresent = await backLink.count() > 0;
if (report.thread.backLinkPresent) {
  await backLink.click();
  await page.waitForSelector(".post-composer");
  report.thread.backLinkWorks = page.url().endsWith("/posts");
} else {
  report.thread.backLinkWorks = false;
}

// -------------------------------------------------------------- phone-size

const phoneCtx = await browser.newContext({
  viewport: { width: 390, height: 700 }, hasTouch: true,   // short viewport, as if a keyboard ate half the screen
});
const phone = await phoneCtx.newPage();
await phone.goto(BASE + "/posts");
await phone.waitForSelector(".post-composer");

const phoneTitle = "Phone feed check " + ts;
await phone.click("[data-composer-bar]");
await phone.fill(".post-composer-title", phoneTitle);
await phone.click("#post-composer [data-post-rich-input]");
await phone.keyboard.type("Typed on a phone-sized composer.");
const composerBox = await phone.locator("#post-composer").boundingBox();
const submitBtn = phone.locator('#post-composer button[type="submit"]');
const submitBox = await submitBtn.boundingBox();
report.phone = {
  composerVisible: composerBox !== null,
  submitOnScreen: submitBox !== null
    && submitBox.y >= 0 && submitBox.y + submitBox.height <= 700
    && submitBox.x >= 0 && submitBox.x + submitBox.width <= 390,
};
await submitBtn.click();
await phone.waitForSelector(`.post-card:has-text("${phoneTitle}")`);
report.phone.posted = await phone.locator(".post-card", { hasText: phoneTitle }).count() > 0;

// ------------------------------------------------------------------- cleanup

await api.post(BASE + `/ui/posts/${idNum}/archive`);

await browser.close();
console.log(JSON.stringify(report));
