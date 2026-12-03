// Slice 18D, item 1 (AUDIT_FINDINGS_round2_f.md's new phone-bar P3): the
// phone bar's own tabs got their 44px touch-target fix in slice 18A, but the
// "More" overflow menu's own links were never measured -- round 2's audit
// found them at 160x34px, under the 44px minimum and noticeably shorter than
// the 54x58px tabs one tap away.
//
// This unpins six of the seven optional sections (everything except
// "overview"/"settings", which can never be unpinned) so the More menu has
// to render its worst realistic case -- six rows, not the two or three a
// fresh install's default pin set leaves behind -- and confirms every one of
// those rows is >=44px tall, that opening the menu doesn't push it outside
// the viewport, and that it still opens upward from the bottom bar.
//
// Reports JSON on stdout; the pytest wrapper owns the assertions.
// Usage: node check_more_menu.mjs <base-url>
// Exit codes: 0 report produced; 2 environment missing (pytest skips).

const BASE = process.argv[2];
if (!BASE) {
  console.error("usage: node check_more_menu.mjs <base-url>");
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

const OPTIONAL_SLUGS = ["weather", "bookmarks", "lists", "projects", "posts", "notes"];
// "files" is left pinned -- section_page's own sidebar builder drops the
// Files row entirely until a NAS is configured (see test_phase176's own
// docstring), so unpinning it here would just be a no-op that shrinks the
// overflow count below the six rows this check wants to stress.

const setupCtx = await browser.newContext();
const setupPage = await setupCtx.newPage();
for (const slug of OPTIONAL_SLUGS) {
  await setupPage.request.post(BASE + `/ui/settings/menu/${slug}/phone`, {
    form: { pinned: "" },
  });
}
await setupCtx.close();

const report = {};
try {
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, hasTouch: true });
  const page = await context.newPage();
  await page.goto(BASE + "/");
  await page.waitForSelector(".nav-more");

  await page.click(".nav-more > summary");
  await page.waitForSelector(".nav-more-menu .nav-link");

  const rows = await page.$$eval(".nav-more-menu .nav-link", (els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      return { width: r.width, height: r.height, top: r.top, bottom: r.bottom };
    }),
  );
  report.rowCount = rows.length;
  report.rows = rows;
  report.allAtLeast44Tall = rows.length > 0 && rows.every((r) => r.height >= 44);

  const viewport = page.viewportSize();
  report.menuWithinViewport = rows.every(
    (r) => r.top >= 0 && r.bottom <= viewport.height,
  );

  // "Opens upward": every row's vertical center sits above the bottom bar's
  // own tabs, not below them (a menu that dropped DOWN from the summary
  // would render off the bottom of a 375x812 phone entirely).
  const barTop = await page.$eval(".nav-list", (el) => el.getBoundingClientRect().top);
  report.opensUpward = rows.every((r) => r.bottom <= barTop + 1);

  await context.close();
} finally {
  // Restore the default pin set so a later run (or a person's own dev
  // container) doesn't inherit this check's scratch state.
  const cleanupCtx = await browser.newContext();
  const cleanupPage = await cleanupCtx.newPage();
  for (const slug of OPTIONAL_SLUGS) {
    await cleanupPage.request.post(BASE + `/ui/settings/menu/${slug}/phone`, {
      form: { pinned: "1" },
    });
  }
  // "notes" defaults to unpinned (slice 18A) -- put it back to that, not to
  // pinned, so this check leaves the seed exactly as it found it.
  await cleanupPage.request.post(BASE + "/ui/settings/menu/notes/phone", {
    form: { pinned: "" },
  });
  await cleanupCtx.close();
  await browser.close();
}

console.log(JSON.stringify(report, null, 2));
