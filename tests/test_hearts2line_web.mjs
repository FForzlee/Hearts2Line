// Chrome acceptance for a fictional database or an already running local reader.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { once } from "node:events";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
const python = process.env.HEARTS2LINE_PYTHON || "python";
const arguments_ = process.argv.slice(2);
const fixture = arguments_.length === 0;
const screenshots = process.env.HEARTS2LINE_SCREENSHOTS;
const temporary = fixture ? mkdtempSync(join(tmpdir(), "hearts2line-chrome-")) : null;
const database = fixture ? join(temporary, "timeline.sqlite") : arguments_[0];
const mediaURL = "https://weverse.io/hearts2hearts/artist/0-100010";
const external = [];
let process_;
let browser;

function pythonOutput(args) {
  return execFileSync(python, ["-B", ...args], { encoding: "utf8", windowsHide: true });
}

function queryBaseline() {
  // Compare the rendered pages to an independent grouping of flat, sorted SQLite rows.
  const script = [
    "import sqlite3, sys, json",
    "from datetime import datetime, time, timedelta, timezone",
    "from pathlib import Path",
    "with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True) as db:",
    "    cutoff = '2026-11-30T16:00:00.000000+00:00'",
    "    base = '''FROM events JOIN members USING(source, community, member_key)",
    "              WHERE source='weverse' AND community='hearts2hearts' AND member_key='ian'",
    "              AND platform_event_id IS NOT NULL AND earliest_utc >= ?'''",
    "    def groups(where='', values=()):",
    "        result = {}",
    "        fields = 'SELECT events.id, kind, platform_event_id, root_post_ref, earliest_utc '",
    "        for eid, kind, eid_remote, root, instant in db.execute(fields+base+where+' ORDER BY earliest_utc DESC, events.id DESC', (cutoff, *values)):",
    "            ref = eid_remote if kind == 'post' else root",
    "            result.setdefault(ref if ref and ref.strip() else eid, []).append((kind != 'post', instant, eid))",
    "        return [[row[2] for row in sorted(thread)] for thread in result.values()]",
    "    extra = ' AND member_key=? AND kind=? AND earliest_utc < ? AND (latest_exclusive_utc IS NULL OR latest_exclusive_utc <= ?)'",
    "    date_end = '2026-12-01T16:00:00.000000+00:00'",
    "    filtered = groups(extra, ('ian','comment',date_end,date_end))",
    "    row = db.execute('SELECT member_key, kind, earliest_utc '+base+' ORDER BY events.id LIMIT 1', (cutoff,)).fetchone()",
    "    utc8 = timezone(timedelta(hours=8))",
    "    day = datetime.fromisoformat(row[2]).astimezone(utc8).date()",
    "    start = datetime.combine(day, time.min, utc8).astimezone(timezone.utc).isoformat(timespec='microseconds')",
    "    end = datetime.combine(day + timedelta(days=1), time.min, utc8).astimezone(timezone.utc).isoformat(timespec='microseconds')",
    "    day_ids = groups(extra + ' AND earliest_utc >= ?', (row[0],row[1],end,end,start))",
    "    print(json.dumps(dict(all=groups(), filtered=filtered,",
    "                          matched=dict(member=row[0], kind=row[1], day=day.isoformat(), ids=day_ids)), ensure_ascii=True))",
  ].join("\n");
  return JSON.parse(pythonOutput(["-c", script, database]));
}

async function checkNotebook(page) {
  const days = page.locator(".timeline-day");
  const dayHeads = days.locator(".day-heading");
  const cards = page.locator(".card");
  const reply = cards.filter({ hasText: "One page at a time" });
  const rootOnly = cards.filter({ hasText: "따뜻한 하루 보내요!" });
  const ian = cards.filter({ hasText: "See you in the next entry." });
  const quote = reply.locator(".context-quote").first();
  const root = reply.locator("..").locator(".thread-root");

  assert.deepEqual(await dayHeads.locator("time").evaluateAll(times => times.map(time => time.dateTime)),
    ["2026-12-05", "2026-12-03", "2026-12-02", "2026-12-01"]);
  const grouped = days.first().locator(".thread");
  assert.equal(await grouped.count(), 1);
  assert.deepEqual(await grouped.locator(".entry").evaluateAll(entries => entries.map(({ dataset }) => [dataset.member, dataset.kind])),
    [["ian", "post"], ["ian", "comment"], ["ian", "reply"], ["ian", "reply"]]);
  assert.deepEqual(await grouped.locator(".card").evaluateAll(cards => cards.map(card => [card.querySelector(".event-date")?.textContent, card.querySelector(".event-time").textContent].join(" · "))), [
    "2026-12-02 · 09:10", "2026-12-04 · 仅日期", "2026-12-04 · 20:22", "2026-12-05 · 09:14",
  ]);
  assert.deepEqual(await grouped.locator("blockquote").allTextContents(), [
    "手记是在哪里写的？", "Stella 也看到了这片云吗？",
  ]);
  assert.equal(await grouped.locator(".thread-root").count(), 0);
  assert.equal(await page.getByText("今早也给天空留了一页。", { exact: false }).count(), 1);
  assert.equal(await page.locator(".thread").filter({ hasText: "独立记录样本" }).count(), 2);
  assert.equal(await page.getByText("本地暂无可核对的原帖标识。", { exact: true }).count(), 2);
  assert.equal(await days.last().getByText("仅日期", { exact: true }).count(), 1);
  assert.equal(await days.last().getByText("仅日期", { exact: true }).locator("time").count(), 0);
  assert.equal(await reply.locator(".event-time time").textContent(), "19:42");
  assert.equal(await ian.locator(".event-time time").textContent(), "08:16");
  assert.equal(await cards.filter({ hasText: "窗口外样本" }).count(), 0);

  assert.deepEqual(await reply.evaluate(card => Array.from(card.children, child => child.className || child.tagName)),
    ["kind", "entry-head", "entry-stamp", "context-quote", "artist-copy", "official-links"]);
  assert.equal(await reply.getByRole("heading", { name: "Ian" }).isVisible(), true);
  assert.equal(await quote.getByRole("heading", { name: "被回复的原评论" }).isVisible(), true);
  assert.equal(await quote.getByText("仅存部分原文", { exact: true }).count(), 0);
  assert.equal(await quote.locator(".body-copy").textContent(), "어제 책은 어디서 읽었어요?\n是在窗边吗？ 🌿");
  assert.equal(await reply.locator(".artist-copy .body-copy").textContent(),
    "맞아요, 창가에 앉아서 읽었어요! 📖\n中文书签也夹进去了。\nOne page at a time ☁️");
  assert.equal(await quote.locator(".body-copy").evaluate(body => getComputedStyle(body).whiteSpace), "pre-wrap");
  assert.equal(await root.getByRole("heading", { name: "原帖上文", exact: true }).isVisible(), true);
  assert.equal(await root.locator(".context-time").textContent(), "2026-11-30 · 00:00");
  assert.equal(await root.locator(".body-copy").textContent(), "窗边的小手记。\n오늘의 사진을 여기에 남겨요. 🌙");
  assert.equal(await reply.getByText("어제 책은 어디서 읽었어요?", { exact: false }).count(), 1);
  assert.equal(await page.getByText("窗边的小手记。", { exact: false }).count(), 1);

  assert.equal(await rootOnly.getByText("本地暂无被回复的原评论。", { exact: true }).isVisible(), true);
  assert.equal(await rootOnly.getByRole("link", { name: "在 Weverse 查看被回复的原评论" }).getAttribute("href"),
    "https://weverse.io/hearts2hearts/fanpost/0-200013/comment/0-200014");
  assert.equal(await rootOnly.locator("blockquote").count(), 0);
  const onlyEarlier = rootOnly.locator("..").locator(".thread-root");
  assert.equal(await onlyEarlier.getByText("今天的虚构话题是喜欢的季节。", { exact: true }).isVisible(), true);

  assert.equal(await ian.getByRole("heading", { name: "Ian" }).isVisible(), true);
  assert.equal(await ian.locator(".context-quote, details").count(), 0);
  assert.equal(await ian.locator(".artist-copy .body-copy").textContent(),
    "좋은 아침! ☁️\n今天给自己留了一点时间散步。\nSee you in the next entry.");
  const textAndMedia = cards.filter({ hasText: "中文 한글" });
  assert.equal(await textAndMedia.locator(".artist-copy + .official-links .official").textContent(),
    "在 Weverse 查看照片和视频");
  const media = page.locator(".media-only .official");
  assert.deepEqual(await media.allTextContents(), ["在 Weverse 查看 2 张照片", "在 Weverse 查看视频", "在 Weverse 查看原页"]);
  assert.ok(await media.evaluateAll(links => links.every(link => link.target === "_blank")));
  assert.equal(await cards.filter({ has: page.locator(".media-only") }).locator(".artist-copy").count(), 0);

  for (const width of [1320, 390, 320]) {
    await page.setViewportSize({ width, height: 780 });
    const layout = await page.evaluate(() => ({
      width: document.documentElement.scrollWidth,
      clipped: [...document.querySelectorAll(".card")].some(card => card.scrollWidth > card.clientWidth),
      timeAtTopRight: [...document.querySelectorAll(".card:not([hidden])")].every(card => {
        const stamp = card.querySelector(":scope > .entry-stamp").getBoundingClientRect();
        const rect = card.getBoundingClientRect();
        const badge = card.querySelector(":scope > .kind");
        const label = badge.getBoundingClientRect();
        const quote = card.querySelector(":scope > .context-quote");
        const expected = { post: "帖子", comment: "评论", reply: "回复" };
        return stamp.height > 0 && Math.abs(stamp.right - rect.right) < 1
          && label.width > 0 && badge.textContent === expected[card.dataset.kind]
          && Math.abs(stamp.top - label.top) < 1 && label.right <= stamp.left
          && (!quote || quote.getBoundingClientRect().top >= Math.max(stamp.bottom, label.bottom));
      }),
      originalsAtRight: [...document.querySelectorAll(".official-originals")].every(group =>
        Math.abs(group.getBoundingClientRect().right - group.closest(".card").getBoundingClientRect().right) < 1),
      discussionLinksAtRight: [...document.querySelectorAll(
        '.card:is([data-kind="reply"], [data-kind="comment"]) > .official-links, .context-links'
      )].filter(group => group.getBoundingClientRect().width > 0).every(group => {
        const last = [...group.querySelectorAll("a.official")].at(-1);
        return Math.abs(last.getBoundingClientRect().right - group.getBoundingClientRect().right) < 1;
      }),
      readingScale: [
        ...[...document.querySelectorAll(".artist-copy .body-copy")].map(node => [node, "16px"]),
        ...[...document.querySelectorAll(".context-quote .body-copy")].map(node => [node, "14px"]),
        ...[...document.querySelectorAll(".card .kind, .event-time")].map(node => [node, "12px"]),
        ...[...document.querySelectorAll("a.official")].map(node => [node, "13px"]),
      ].every(([node, size]) => getComputedStyle(node).fontSize === size),
      roundedDayButtons: [...document.querySelectorAll(".day-controls button")].every(button =>
        getComputedStyle(button).borderTopLeftRadius === getComputedStyle(document.querySelector(".chip span")).borderTopLeftRadius
        && button.getBoundingClientRect().height >= 44),
      ian: getComputedStyle(document.querySelector('[data-member="ian"] h3')).color,
    }));
    assert.ok(layout.width <= width && !layout.clipped);
    assert.equal(layout.timeAtTopRight, true);
    assert.equal(layout.originalsAtRight, true);
    assert.equal(layout.discussionLinksAtRight, true);
    assert.equal(layout.readingScale, true);
    assert.equal(layout.roundedDayButtons, true);
    assert.equal(await page.locator('.entry:not([data-member="ian"])').count(), 0);
  }
  await page.setViewportSize({ width: 900, height: 710 });
  const sticky = await page.evaluate(() => {
    const groups = document.querySelectorAll(".timeline-day");
    const first = groups[0].querySelector(".day-heading");
    const next = groups[1].querySelector(".day-heading");
    const top = element => element.getBoundingClientRect().top;
    const firstTop = top(groups[0]) + scrollY;
    const nextTop = top(groups[1]) + scrollY;
    scrollTo(0, firstTop + 80);
    const pinned = top(first);
    scrollTo(0, nextTop - 12);
    const pushed = { firstBottom: first.getBoundingClientRect().bottom, nextTop: top(next) };
    scrollTo(0, nextTop + 45);
    return { pinned, pushed, handedOff: top(next), firstTop: top(first) };
  });
  assert.equal(sticky.pinned, 0);
  assert.ok(sticky.pushed.nextTop > 0 && sticky.pushed.firstBottom <= sticky.pushed.nextTop + 1);
  assert.equal(sticky.handedOff, 0);
  assert.ok(sticky.firstTop < 0);
}

async function checkSearch(page, home) {
  const input = page.getByRole("searchbox", { name: "搜索正文" });
  const search = page.getByRole("button", { name: "搜索", exact: true });
  const clear = page.getByRole("link", { name: "清空搜索" });
  const hits = page.locator("[data-total]");
  const original = new URL("?start=2026-12-01&size=3&page=3", home);
  await page.setViewportSize({ width: 390, height: 540 });
  await page.goto(original.href);
  const entry = page.locator(".card").filter({ hasText: "따뜻한 하루 보내요!" });
  await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
  const before = await entry.evaluate(node => ({
    id: node.dataset.eventId,
    top: node.getBoundingClientRect().top,
    scroll: window.scrollY,
  }));
  assert.ok(before.scroll > 0);
  await page.getByRole("button", { name: "搜索正文", exact: true }).click();
  assert.equal(await input.evaluate(node => node === document.activeElement), true);
  await input.fill("One page");
  await search.click();
  assert.equal(await hits.getAttribute("data-total"), "1");
  assert.equal(await page.locator(".artist-copy mark").textContent(), "One page");
  assert.equal(await page.locator(".context-quote mark").count(), 0);
  assert.equal(await page.locator(".hit-excerpt").count(), 0);
  assert.equal(new URL(page.url()).searchParams.get("start"), "2026-12-01");

  await input.fill(" ");
  await input.press("Enter");
  assert.ok(Number(await hits.getAttribute("data-total")) > 3);
  const next = page.getByRole("link", { name: "下一页" });
  assert.equal(new URL(await next.getAttribute("href"), home).searchParams.get("q"), " ");
  await next.click();
  assert.equal(await input.inputValue(), " ");
  assert.equal(new URL(page.url()).searchParams.get("page"), "2");
  await clear.click();
  assert.equal(page.url(), original.href);
  assert.equal(await input.inputValue(), "");
  await page.waitForFunction(({ id, top, scroll }) => {
    const entry = document.querySelector(`[data-event-id="${id}"]`);
    return entry && Math.abs(entry.getBoundingClientRect().top - top) <= 2 && Math.abs(scrollY - scroll) <= 2;
  }, before, { timeout: 4000 });

  await page.getByRole("button", { name: "搜索正文", exact: true }).click();
  await input.fill("虚构的未命中词");
  await input.press("Enter");
  assert.equal(await hits.getAttribute("data-total"), "0");
  assert.equal(await page.getByText("当前筛选范围内没有匹配的艺人正文。").isVisible(), true);
  await input.fill("");
  await input.press("Enter");
  assert.equal(page.url(), original.href);
  await page.waitForFunction(scroll => Math.abs(scrollY - scroll) <= 2, before.scroll, { timeout: 4000 });

  // A search opened directly has no earlier page to resume; clearing retains its filters.
  const term = "片段찾기 %_ 📖";
  const direct = new URL(home);
  direct.search = new URLSearchParams({ q: term, member: "ian", kind: "post" });
  await page.goto(direct.href);
  const excerpt = page.locator(".hit-excerpt");
  const full = page.locator(".search-full");
  assert.equal(await hits.getAttribute("data-total"), "1");
  assert.deepEqual(await excerpt.locator("mark").allTextContents(), [term, term]);
  assert.match(await excerpt.textContent(), /^…[\s\S]+…$/);
  assert.ok((await excerpt.textContent()).includes(`${term}\n第二次`));
  assert.equal(await full.getByText("长文开头", { exact: false }).isVisible(), false);
  await full.locator("summary").press("Enter");
  assert.ok((await full.locator(".body-copy").textContent()).startsWith("长文开头\n"));
  assert.ok((await full.locator(".body-copy").textContent()).endsWith("长文结尾"));
  assert.equal(await page.getByText("仅存部分原文", { exact: true }).count(), 0);
  assert.equal(await full.locator(".body-copy").evaluate(node => getComputedStyle(node).fontSize), "16px");
  await clear.click();
  assert.equal(new URL(page.url()).searchParams.has("q"), false);
  assert.equal(await page.locator('[name="member"]').count(), 0);
  assert.equal(await page.locator('[name="kind"]:checked').inputValue(), "post");

  const noHit = new URL(home);
  for (const onlyInContext of ["是在窗边吗", "窗边的小手记"]) {
    noHit.searchParams.set("q", onlyInContext);
    await page.goto(noHit.href);
    assert.equal(await hits.getAttribute("data-total"), "0");
  }
}

async function checkGroupedFilters(page, home) {
  const group = page.locator(".thread").filter({ hasText: "今早也给天空留了一页。" });
  const members = () => group.locator(".entry").evaluateAll(entries => entries.map(entry => entry.dataset.member));
  for (const member of ["ian", "stella"]) {
    await page.goto(new URL(`?member=${member}&size=20`, home).href);
    assert.deepEqual(await members(), ["ian", "ian", "ian", "ian"]);
    assert.equal(await group.locator(".thread-root").count(), 0);
    assert.equal(await group.locator("../..").locator(".day-heading time").getAttribute("datetime"),
      "2026-12-05");
  }
  const match = new URL(home);
  match.search = new URLSearchParams({ q: "同一页", kind: "reply", start: "2026-12-05" });
  await page.goto(match.href);
  assert.deepEqual(await members(), ["ian"]);
  assert.equal(await group.locator(".thread-root .body-copy").textContent(), "오늘은 파란 하늘을 봤어요. ☁️\n今早也给天空留了一页。");
  assert.equal(await group.locator("blockquote").count(), 2);
  assert.equal(await page.locator(".artist-copy mark").textContent(), "同一页");
  assert.equal(await page.locator(".context-quote mark").count(), 0);
  await page.goto(new URL("?end=2026-12-04&size=20", home).href);
  assert.deepEqual(await members(), ["ian", "ian", "ian"]);
  assert.equal(await group.locator("../..").locator(".day-heading time").getAttribute("datetime"), "2026-12-04");
}

async function checkGroupedLayout(page, home) {
  const check = page.locator(".sync-panel");
  const details = check.locator("details");
  const heading = page.getByRole("heading", { name: "动态手记" });
  async function geometry(wide) {
    const layout = await page.evaluate(() => {
      const rect = selector => document.querySelector(selector).getBoundingClientRect().toJSON();
      return { header: rect(".top"), exit: rect(".exit-form"), body: document.body.clientWidth, panel: rect(".sync-panel"), reading: rect(".reading-column"),
        width: document.documentElement.clientWidth, scrollWidth: document.documentElement.scrollWidth };
    });
    assert.ok(layout.scrollWidth <= layout.width);
    assert.ok(layout.header.bottom <= layout.panel.top);
    assert.equal(await heading.count(), 1);
    assert.equal(await page.locator(".top h1").textContent(), "动态手记");
    assert.equal(await page.locator(".top").getByRole("button", { name: "退出服务" }).isVisible(), true);
    assert.equal(await page.locator(".top .identity p").textContent(), "Ian");
    assert.equal(await page.locator(".top .wordmark").textContent(), "Hearts2Line");
    assert.equal(await page.locator(".top .site-graphic ellipse").count(), 2);
    assert.equal(await page.locator(".top .site-graphic").isVisible(), true);
    if (wide) {
      assert.ok(layout.panel.right < layout.reading.left);
      assert.equal(layout.header.width, layout.panel.width);
      assert.equal(layout.reading.top, layout.header.top);
      assert.ok(Math.abs(layout.header.height - layout.header.width * 1.08) < 1);
      assert.ok(layout.exit.left < layout.header.left + 20 && layout.exit.bottom > layout.header.bottom - 20);
    } else {
      assert.ok(layout.panel.bottom <= layout.reading.top);
      assert.equal(layout.panel.left, layout.reading.left);
      assert.equal(layout.header.height, 130);
      assert.ok(layout.exit.top < layout.header.top + 10 && layout.exit.right > layout.header.right - 15);
      if (layout.width <= 640) assert.equal(layout.header.width, layout.body);
    }
    assert.equal(await details.evaluate(node => node.open), wide);
  }

  await page.setViewportSize({ width: 1320, height: 955 });
  await page.goto(home);
  await geometry(true);
  assert.deepEqual(await check.locator("[data-sync-list] > strong").allTextContents(),
    ["Ian 帖子", "Ian 评论"]);
  assert.equal(await check.locator('[data-check-outcome="partial"]').textContent(), "部分完成");
  if (screenshots) await page.screenshot({ path: join(screenshots, "hearts2line-grouped-desktop.png") });

  const theme = page.locator(".theme-switch");
  const scheme = () => page.evaluate(() => getComputedStyle(document.documentElement).colorScheme);
  await theme.focus();
  await page.keyboard.press("Enter");
  assert.equal(await scheme(), "light");
  await theme.click();
  assert.equal(await scheme(), "dark");
  await page.reload();
  assert.equal(await scheme(), "dark");
  assert.equal(await page.locator(".search-row .primary").evaluate(el => getComputedStyle(el).color), "rgb(255, 255, 255)");
  if (screenshots) await page.screenshot({ path: join(screenshots, "hearts2line-grouped-dark.png") });
  await theme.click();
  assert.equal(await theme.textContent(), "跟随系统");
  await page.emulateMedia({ colorScheme: "dark" });
  assert.equal(await page.locator(".thread").first().evaluate(el => getComputedStyle(el).backgroundColor),
    "rgb(23, 35, 56)");
  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 1320, height: 495 });
  await page.locator(".timeline-day").first().evaluate(day => scrollTo(0, scrollY + day.getBoundingClientRect().top + 90));
  assert.equal(await page.locator(".day-heading").first().evaluate(node => node.getBoundingClientRect().top), 0);

  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto(home);
  await geometry(false);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(home);
  await geometry(false);
  if (screenshots) await page.screenshot({ path: join(screenshots, "hearts2line-grouped-narrow.png") });
  await details.locator("summary").focus();
  await page.keyboard.press("Enter");
  assert.equal(await check.locator("[data-sync-list]").last().isVisible(), true);

  const cdp = await page.context().newCDPSession(page);
  for (const zoom of [1, 1.25, 1.5, 1.75, 2]) {
    const width = Math.floor(1320 / zoom);
    const height = Math.floor(960 / zoom);
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width, height, deviceScaleFactor: zoom, mobile: false,
    });
    await page.goto(home);
    assert.equal(await page.evaluate(() => devicePixelRatio), zoom);
    await geometry(width >= 976);
    // PNG IHDR dimensions are physical pixels, rounded at fractional scales.
    const { data } = await cdp.send("Page.captureScreenshot", { format: "png" });
    const png = Buffer.from(data, "base64");
    const pixels = [png.readUInt32BE(16), png.readUInt32BE(20)];
    assert.ok(Math.abs(pixels[0] - width * zoom) <= 1 && Math.abs(pixels[1] - height * zoom) <= 1,
      `Unexpected raster at ${zoom}x: ${pixels.join("x")}`);
  }
  await cdp.send("Emulation.clearDeviceMetricsOverride");
  await cdp.detach();
}

async function checkReplyReading(browser) {
  const server = spawn(python, ["-B", "-m", "tests.test_hearts2line_web", "--serve-reading-fixture",
    join(temporary, "reply-reading.sqlite")], { stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
  const context = await browser.newContext({ viewport: { width: 320, height: 750 } });
  try {
    const lines = createInterface({ input: server.stdout });
    let urls;
    try {
      const [line] = await once(lines, "line", { signal: AbortSignal.timeout(12000) });
      urls = line.split(" ");
    } finally {
      lines.close();
    }
    assert.equal(urls.length, 2);
    const origins = urls.map(url => new URL(url).origin);
    const external = [];
    await context.route("**/*", route => {
      const origin = new URL(route.request().url()).origin;
      if (origins.includes(origin)) return route.continue();
      external.push(origin);
      return route.abort();
    });
    const page = await context.newPage();
    const errors = [];
    const requests = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => requests.push(request.url()));

    for (const [index, url] of urls.entries()) {
      const cloud = index === 1;
      await page.goto(url, { waitUntil: "networkidle" });
      const day = date => page.locator(".timeline-day").filter({ has: page.locator(`.day-heading time[datetime="${date}"]`) });
      const mixed = day("2026-12-06");
      const solo = day("2026-12-05");
      const buttons = date => date.locator(".day-controls button");
      const button = (date, name) => date.getByRole("button", { name, exact: true });
      const card = text => mixed.locator(".card").filter({ has: page.locator(".artist-copy").filter({ hasText: text }) });
      const longReply = card("Ian 回复旧评论");
      const ian = card("Ian 回复 Stella");
      const fan = card("粉丝独立评论");
      const unknown = card("Ian 回复部分存档").locator(".context-quote");
      const longQuote = longReply.locator(".context-quote");
      const color = element => element.evaluate(node => getComputedStyle(node).backgroundColor);
      const ianBlue = "rgb(238, 243, 252)";
      const gray = "rgb(242, 245, 250)";
      assert.deepEqual(await buttons(mixed).allTextContents(), ["收起当天"]);
      assert.deepEqual(await buttons(solo).allTextContents(), ["收起当天"]);
      assert.deepEqual(await longReply.evaluate(node => [...node.children].map(child => child.tagName)),
        ["SPAN", "HEADER", "DIV", "SECTION", "DIV", "DIV"]);
      assert.equal(await longQuote.getByRole("heading", { name: "被回复的原评论" }).isVisible(), true);
      assert.equal(await longQuote.locator(".context-meta").textContent(), "Ian 2026-12-05 · 09:00");
      assert.ok((await longQuote.locator(".body-copy").textContent()).startsWith("长文开头\n"));
      assert.ok((await longQuote.locator(".body-copy").textContent()).endsWith("长文结尾"));
      assert.equal(await longQuote.locator(".body-copy").evaluate(node => getComputedStyle(node).whiteSpace), "pre-wrap");
      const clamp = longQuote.getByRole("button", { name: "展开", exact: true });
      await clamp.waitFor();
      const closedHeight = (await longQuote.boundingBox()).height;
      await clamp.click();
      assert.ok((await longQuote.boundingBox()).height > closedHeight);
      await longQuote.getByRole("button", { name: "收起", exact: true }).click();
      assert.equal((await longQuote.boundingBox()).height, closedHeight);
      const original = "https://weverse.io/hearts2hearts/fanpost/0-510/comment/0-511";
      assert.equal(await longReply.getByRole("link", { name: "在 Weverse 查看被回复的原评论" }).getAttribute("href"), original);
      assert.equal(await longReply.getByRole("link", { name: "在 Weverse 查看回复" }).getAttribute("href"), original + "?anchor=0-516");
      const rail = entry => entry.evaluate(node => {
        const stripe = getComputedStyle(node, "::before");
        assertRailGeometry(stripe);
        return stripe.backgroundColor;

        function assertRailGeometry(style) {
          if (style.inlineSize !== "3px" || style.insetBlockStart !== "2px" || style.insetBlockEnd !== "2px") {
            throw new Error("Expected a 3px strip inset 2px at each end");
          }
        }
      });
      assert.equal(await rail(longReply), "rgb(47, 95, 191)");
      assert.equal(await color(longQuote), ianBlue);
      assert.equal(await rail(ian), "rgb(47, 95, 191)");
      assert.equal(await color(ian.locator(".context-quote")), gray);
      assert.equal(await ian.locator(".context-author").textContent(), "Stella");
      assert.equal(await fan.count(), 0);
      const fanQuote = card("Ian 回复粉丝").locator(".context-quote");
      assert.equal(await color(fanQuote), gray);
      assert.equal(await fanQuote.locator(".context-author").textContent(), "虚构粉丝");
      assert.equal(await color(unknown), gray);
      assert.equal(await unknown.locator(".context-meta").count(), 0);
      assert.equal(await unknown.locator(".body-copy").textContent(), "仅存开头\n仅存结尾");
      const undated = card("Ian 单独回复").locator(".context-quote");
      assert.equal(await undated.locator(".context-meta").textContent(), "Stella");
      assert.equal(await undated.locator(".body-copy").textContent(), "Stella 未存时间的评论");

      const root = longReply.locator("..").locator(".thread-root");
      const otherRoots = [
        [card("Ian 单独回复"), "Stella", gray],
        [card("Ian 回复部分存档"), "虚构粉丝", gray],
        [card("Ian 评论未知作者原帖"), "作者未知", gray],
      ];
      for (const [entry, author, background] of [[longReply, "Ian", ianBlue], ...otherRoots]) {
        const threadRoot = entry.locator("..").locator(".thread-root");
        const quote = threadRoot.locator(".context-quote");
        const summary = threadRoot.locator("summary");
        if (cloud) {
          assert.equal(await quote.isVisible(), false);
          await summary.click();
          assert.equal(await color(summary.locator("..")), background);
        } else {
          assert.equal(await summary.count(), 0);
        }
        assert.equal(await quote.isVisible(), true);
        assert.equal(await quote.locator(".context-author").textContent(), author);
        assert.equal(await color(quote), background);
        if (cloud) {
          await summary.click();
          assert.equal(await quote.isVisible(), false);
          assert.equal(await summary.isVisible(), true);
        }
      }
      const layout = await mixed.locator(".day-heading").evaluate(node => ({
        date: node.querySelector("h2").getBoundingClientRect().right,
        controls: node.querySelector(".day-controls").getBoundingClientRect().left,
        width: document.documentElement.scrollWidth,
      }));
      assert.ok(layout.controls >= layout.date && layout.width <= 320);

      const ianOnlyGroup = card("Ian 单独回复").locator("..");
      const partialGroup = unknown.locator("../..");
      const requestCount = requests.length;
      const ianButton = button(mixed, "收起当天");
      assert.equal(await ianButton.getAttribute("aria-expanded"), "true");
      await ianButton.focus();
      await page.keyboard.press("Enter");
      assert.equal(await button(mixed, "展开当天").getAttribute("aria-expanded"), "false");
      assert.equal(await ian.isVisible(), false);
      assert.equal(await ianOnlyGroup.isVisible(), false);
      assert.equal(await longQuote.isVisible(), false);
      assert.equal(await solo.locator(".card").isVisible(), true);

      assert.equal(await longReply.isVisible(), false);
      assert.equal(await partialGroup.isVisible(), false);
      assert.equal(await root.isVisible(), false);
      assert.equal(await fan.isVisible(), false);
      assert.deepEqual(await buttons(mixed).allTextContents(), ["展开当天"]);
      await button(mixed, "展开当天").focus();
      await page.keyboard.press("Space");
      assert.equal(await button(mixed, "收起当天").getAttribute("aria-expanded"), "true");
      assert.equal(await ian.isVisible(), true);
      assert.equal(await ianOnlyGroup.isVisible(), true);
      assert.equal(await ian.locator(".context-quote").isVisible(), true);
      assert.equal(await longReply.isVisible(), true);
      await button(solo, "收起当天").click();
      assert.equal(await solo.locator(".thread").isVisible(), false);
      assert.equal(await button(solo, "展开当天").isVisible(), true);
      assert.equal(await solo.getByRole("heading").isVisible(), true);
      assert.equal(await ian.isVisible(), true);
      assert.equal(requests.length, requestCount);

      await page.reload({ waitUntil: "networkidle" });
      assert.deepEqual(await buttons(mixed).allTextContents(), ["收起当天"]);
      assert.deepEqual(await buttons(solo).allTextContents(), ["收起当天"]);
      assert.equal(await longReply.isVisible(), true);
      assert.equal(await solo.locator(".card").isVisible(), true);

      await page.getByRole("searchbox").fill("片段찾기 %_ 📖");
      await page.getByRole("button", { name: "搜索", exact: true }).click();
      await button(mixed, "收起当天").waitFor();
      assert.deepEqual(await buttons(mixed).allTextContents(), ["收起当天"]);
      assert.equal(await solo.count(), 0);
      assert.equal(await longQuote.locator("details").count(), 0);
      assert.ok((await longQuote.locator(".body-copy").textContent()).endsWith("长文结尾"));
      assert.equal(await longQuote.locator("mark").count(), 2);
      assert.equal(await longReply.getByRole("link", { name: "在 Weverse 查看被回复的原评论" }).getAttribute("href"), original);
      await button(mixed, "收起当天").click();
      assert.equal(await longReply.locator("..").isVisible(), false);
      assert.equal(await button(mixed, "展开当天").isVisible(), true);
    }
    const noScript = await browser.newContext({ javaScriptEnabled: false });
    try {
      const html = await noScript.newPage();
      await html.goto(urls[1]);
      const quote = html.locator(".card .context-quote .body-copy").filter({ hasText: "长文开头" });
      assert.equal(await quote.evaluate(node => node.scrollHeight <= node.clientHeight + 1), true);
      await html.getByRole("button", { name: "搜索", exact: true }).click();
      assert.equal(new URL(html.url()).searchParams.get("member"), null);
      assert.ok(await html.locator(".card").count());
    } finally {
      await noScript.close();
    }

    await page.setViewportSize({ width: 390, height: 400 });
    for (const reducedMotion of ["no-preference", "reduce"]) {
      await page.emulateMedia({ reducedMotion });
      await page.goto(urls[1]);
      const day = page.locator(".timeline-day").first();
      const anchor = page.locator(".timeline-day").nth(1).locator(".card").first();
      const button = day.getByRole("button", { name: /^(收起|展开)当天$/ });
      const top = () => anchor.evaluate(card => card.getBoundingClientRect().top);
      await anchor.evaluate(card => scrollTo(0, scrollY + card.getBoundingClientRect().top - 60));
      const before = await top();
      const requestsBefore = requests.length;
      await button.evaluate(node => node.click());
      assert.ok(Math.abs(await top() - before) <= 2);
      if (reducedMotion === "reduce") {
        assert.equal(await page.locator(".card").evaluateAll(cards => cards.some(card => card.getAnimations().length)), false);
      }
      await button.evaluate(node => node.click());
      assert.ok(Math.abs(await top() - before) <= 2);
      assert.equal(await page.locator(".card[style]").count(), 0);
      assert.equal(requests.length, requestsBefore);
    }

    await page.goto(urls[1]);
    await page.evaluate(() => scrollTo(0, 600));
    const shortcut = page.getByRole("button", { name: "搜索正文" });
    await shortcut.waitFor();
    const saved = await page.evaluate(() => scrollY);
    await shortcut.click();
    await page.getByRole("searchbox").fill("Stella");
    await page.getByRole("searchbox").press("Enter");
    await page.getByRole("link", { name: "清空搜索" }).click();
    await page.waitForFunction(top => Math.abs(scrollY - top) <= 2, saved);
    assert.equal(page.url(), urls[1]);
    await page.evaluate(() => scrollTo(0, 0));
    await shortcut.waitFor({ state: "hidden" });
    for (const snapshot of [false, true]) {
      const home = urls[1] + "?size=20";
      const statusUrl = new URL(snapshot ? "/__health" : "/check-progress", home).href;
      let pageLoads = 0;
      let ready = false;
      await page.route(home, async route => {
        if (++pageLoads !== 1) return route.continue();
        const response = await route.fetch();
        const html = await response.text();
        const running = snapshot
          ? html.replace("<body data-cloud>", "<body data-cloud data-snapshot-loading>")
          : html.replace("</head>", '<script defer src="/sync-status.js"></script></head>')
              .replace("</body>", '<p id="check-progress" role="status">虚构检查</p></body>');
        await route.fulfill({ response, body: running });
      });
      await page.route(statusUrl, route => route.fulfill({
        json: snapshot ? { loading: !ready } : { running: !ready, text: "虚构检查" },
      }));
      await page.goto(home);
      await page.evaluate(() => scrollTo(0, 600));
      const top = await page.evaluate(() => scrollY);
      assert.ok(top > 0);
      ready = true;
      await page.waitForEvent("load");
      await page.waitForFunction(savedTop => Math.abs(scrollY - savedTop) <= 2, top);
      assert.equal(pageLoads, 2);
      await page.unroute(home);
      await page.unroute(statusUrl);
    }

    assert.deepEqual(errors, []);
    assert.deepEqual(external, []);
  } finally {
    await context.close();
    if (server.exitCode === null) {
      const exited = once(server, "exit");
      server.kill();
      await exited;
    }
  }
}

try {
  let url = arguments_[1];
  if (fixture) {
    pythonOutput(["-m", "tests.test_hearts2line_web", "--make-notebook-fixture", database]);
    process_ = spawn(python, ["-B", "src/hearts2line_web.py", "--database", database, "--port", "0", "--no-browser"],
      { stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
    const lineReader = createInterface({ input: process_.stdout });
    try {
      const [line] = await once(lineReader, "line", { signal: AbortSignal.timeout(12000) });
      url = line.match(/http:\/\/127\.0\.0\.1:\d+\//)?.[0];
    } finally {
      lineReader.close();
    }
  }
  const origin = new URL(url).origin;
  assert.equal(new URL(origin).hostname, "127.0.0.1");
  const baseline = queryBaseline();

  browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
  const context = await browser.newContext({ serviceWorkers: "block" });
  let syncPosts = 0;
  await context.route("**/*", (route) => {
    const requested = new URL(route.request().url());
    if (requested.origin !== origin) {
      external.push(requested.href);
      return route.abort("blockedbyclient");
    }
    if (fixture && requested.pathname === "/sync" && route.request().method() === "POST") {
      syncPosts++;
      return route.abort("blockedbyclient");
    }
    return route.continue();
  });
  const page = await context.newPage();
  const groupsOnPage = () => page.locator(".thread").evaluateAll(nodes => nodes.map(node =>
    [...node.querySelectorAll("[data-event-id]")].map(entry => Number(entry.dataset.eventId))));
  const count = async () => Number(await page.locator("[data-total]").getAttribute("data-total"));
  const openFilters = async () => {
    const details = page.locator(".more-filters");
    assert.equal(await details.evaluate(node => node.open), false);
    await details.locator("summary").click();
  };
  const apply = async () => {
    await Promise.all([page.waitForURL(candidate => candidate.search !== ""), page.getByRole("button", { name: "应用筛选" }).click()]);
  };
  const compare = async (expected, limit = 10) => {
    assert.equal(await count(), expected.flat().length);
    assert.deepEqual(await groupsOnPage(), expected.slice(0, limit));
  };

  await page.goto(url);
  await compare(baseline.all);
  await page.reload();
  await compare(baseline.all);
  await openFilters();
  await page.locator('[name="size"]').selectOption("3");
  await apply();
  await compare(baseline.all, 3);
  assert.ok(baseline.all.length > 3, "需要足够的记录验证真实翻页");
  for (let offset = 3; offset < baseline.all.length; offset += 3) {
    await page.getByRole("link", { name: "下一页" }).click();
    assert.deepEqual(await groupsOnPage(), baseline.all.slice(offset, offset + 3));
  }
  assert.equal(await page.getByRole("link", { name: "下一页" }).count(), 0);
  await page.getByRole("link", { name: "上一页" }).click();
  await page.goto(new URL("?size=3", url).href);
  await compare(baseline.all, 3);

  await page.goto(url);
  await openFilters();
  await page.locator('input[name="kind"][value="comment"]').check();
  await page.locator('[name="start"]').fill("2026-12-01");
  await page.locator('[name="end"]').fill("2026-12-01");
  await apply();
  await compare(baseline.filtered);
  if (fixture) {
    assert.equal(await page.getByText("已存虚构原帖", { exact: true }).isVisible(), true);
    assert.equal(await page.getByRole("link", { name: "在 Weverse 查看原帖" }).isVisible(), true);
    assert.equal(await page.locator(".card details").count(), 0);
  }

  await page.goto(url);
  if (fixture) {
    assert.deepEqual(await page.locator("script").evaluateAll(nodes => nodes.map(node => node.getAttribute("src"))), ["/reading.js"]);
    assert.equal(await page.locator("img, video").count(), 0);
    await page.goto(new URL("?size=20", url).href);
    const missing = page.locator(".card").filter({ hasText: "本地暂无正文" });
    assert.equal(await missing.getByText("本地暂无被回复的原评论。").isVisible(), true);
    await checkNotebook(page);
    await checkGroupedFilters(page, url);
    await checkGroupedLayout(page, url);
    await checkSearch(page, url);
    await checkReplyReading(browser);
    await page.goto(url);
    await openFilters();
    await page.locator('input[name="kind"][value="comment"]').check();
    await page.locator('[name="start"]').fill("2026-12-06");
    await apply();
    assert.equal(await count(), 0);
    assert.equal(await page.getByText("没有符合筛选条件的动态。").isVisible(), true);
  } else {
    await openFilters();
    await page.locator(`input[name="kind"][value="${baseline.matched.kind}"]`).check();
    await page.locator('[name="start"]').fill(baseline.matched.day);
    await page.locator('[name="end"]').fill(baseline.matched.day);
    await apply();
    await compare(baseline.matched.ids);
    assert.ok(baseline.matched.ids.length > 0);
  }

  const browsingExternal = external.length;
  assert.equal(browsingExternal, 0);
  assert.equal(syncPosts, 0);
  if (fixture) {
    await page.goto(new URL("?size=20", url).href);
    const media = page.getByRole("link", { name: "在 Weverse 查看照片和视频" });
    assert.equal(await media.getAttribute("href"), mediaURL);
    assert.equal(await media.getAttribute("target"), "_blank");
    assert.equal(await media.getAttribute("rel"), "noopener noreferrer");
  }
  if (fixture || arguments_[2] === "--exit") {
    const [exit] = await Promise.all([
      page.waitForResponse(response => new URL(response.url()).pathname === "/quit"),
      page.getByRole("button", { name: "退出服务" }).click(),
    ]);
    assert.equal(exit.status(), 200, "退出表单响应");
    await page.getByText("本地服务已退出。你可以关闭这个标签页。").waitFor({ state: "visible" });
    if (process_ && process_.exitCode === null) await once(process_, "exit");
  }
  console.log(JSON.stringify({
    fixture, activities: baseline.all.flat().length, groups: baseline.all.length, pageOne: Math.min(3, baseline.all.length),
    pageTwo: baseline.all.slice(3, 6).length, filtered: baseline.filtered.length,
    searchAndReadingPosition: fixture, matchedFilter: fixture ? null : baseline.matched.ids.length,
    browsingExternal, syncPosts, groupLayoutAndZoom: fixture, localAndCloudReplyReading: fixture,
  }));
} finally {
  await browser?.close();
  if (process_ && process_.exitCode === null) {
    process_.kill();
    await once(process_, "exit");
  }
  if (temporary) rmSync(temporary, { recursive: true, force: true });
}

