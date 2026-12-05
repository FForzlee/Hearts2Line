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
  // Independent read-only SQL. Return the event IDs selected by the same date and member filters.
  const script = [
    "import sqlite3, sys, json",
    "from datetime import datetime, time, timedelta, timezone",
    "from pathlib import Path",
    "with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True) as db:",
    "    cutoff = '2026-11-30T16:00:00.000000+00:00'",
    "    base = '''FROM events JOIN members USING(source, community, member_key)",
    "              WHERE source='weverse' AND community='hearts2hearts'",
    "              AND platform_event_id IS NOT NULL AND earliest_utc >= ?'''",
    "    def ids(where='', values=()):",
    "        return [row[0] for row in db.execute('SELECT events.id '+base+where+' ORDER BY earliest_utc DESC, events.id DESC', (cutoff, *values))]",
    "    extra = ' AND member_key=? AND kind=? AND earliest_utc < ? AND (latest_exclusive_utc IS NULL OR latest_exclusive_utc <= ?)'",
    "    date_end = '2026-12-01T16:00:00.000000+00:00'",
    "    filtered = ids(extra, ('ian','comment',date_end,date_end))",
    "    row = db.execute('SELECT member_key, kind, earliest_utc '+base+' ORDER BY events.id LIMIT 1', (cutoff,)).fetchone()",
    "    utc8 = timezone(timedelta(hours=8))",
    "    day = datetime.fromisoformat(row[2]).astimezone(utc8).date()",
    "    start = datetime.combine(day, time.min, utc8).astimezone(timezone.utc).isoformat(timespec='microseconds')",
    "    end = datetime.combine(day + timedelta(days=1), time.min, utc8).astimezone(timezone.utc).isoformat(timespec='microseconds')",
    "    day_ids = ids(extra + ' AND earliest_utc >= ?', (row[0],row[1],end,end,start))",
    "    print(json.dumps(dict(all=ids(), filtered=filtered,",
    "                          matched=dict(member=row[0], kind=row[1], day=day.isoformat(), ids=day_ids)), ensure_ascii=True))",
  ].join("\n");
  return JSON.parse(pythonOutput(["-c", script, database]));
}

try {
  let url = arguments_[1];
  if (fixture) {
    pythonOutput(["test_hearts2line_web.py", "--make-fixture", database]);
    process_ = spawn(python, ["-B", "hearts2line_web.py", "--database", database, "--port", "0", "--no-browser"],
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
  await context.route("**/*", (route) => {
    const requested = new URL(route.request().url());
    if (requested.origin !== origin) {
      external.push(requested.href);
      return route.abort("blockedbyclient");
    }
    return route.continue();
  });
  const page = await context.newPage();
  const ids = () => page.locator("[data-event-id]").evaluateAll(nodes =>
    nodes.map(node => Number(node.dataset.eventId)));
  const count = async () => Number(await page.locator("[data-total]").getAttribute("data-total"));
  const apply = async () => {
    await Promise.all([page.waitForURL(candidate => candidate.search !== ""), page.getByRole("button", { name: "筛选" }).click()]);
  };
  const compare = async (expected, limit = 10) => {
    assert.equal(await count(), expected.length);
    assert.deepEqual(await ids(), expected.slice(0, limit));
  };

  await page.goto(url);
  await compare(baseline.all);
  await page.reload();
  await compare(baseline.all);
  await page.locator('[name="size"]').selectOption("3");
  await apply();
  await compare(baseline.all, 3);
  assert.ok(baseline.all.length > 3, "需要足够的记录验证真实翻页");
  await page.getByRole("link", { name: "下一页" }).click();
  assert.deepEqual(await ids(), baseline.all.slice(3, 6));
  await page.getByRole("link", { name: "上一页" }).click();
  await compare(baseline.all, 3);

  await page.goto(url);
  await page.locator('[name="member"]').selectOption("ian");
  await page.locator('[name="kind"]').selectOption("comment");
  await page.locator('[name="start"]').fill("2026-12-01");
  await page.locator('[name="end"]').fill("2026-12-01");
  await apply();
  await compare(baseline.filtered);
  if (fixture) {
    await page.getByText("已存上文", { exact: true }).click();
    assert.equal(await page.getByText("已存虚构原帖", { exact: true }).isVisible(), true);
  }

  const legacyBookmark = new URL(page.url());
  legacyBookmark.searchParams.set("q", "旧书签原文条件");
  await page.goto(legacyBookmark.href);
  await compare(baseline.filtered);
  assert.equal(await page.locator('input[name="q"]').count(), 0);
  await page.goto(new URL("?size=3&q=legacy", url).href);
  await compare(baseline.all, 3);
  const nextPage = await page.getByRole("link", { name: "下一页" }).getAttribute("href");
  assert.equal(new URL(nextPage, url).searchParams.has("q"), false);

  await page.goto(url);
  if (fixture) {
    assert.equal(await page.locator("script, img, video").count(), 0);
    const missing = page.locator("details").filter({ hasText: "上文不可见" });
    await missing.locator("summary").click();
    assert.equal(await missing.getByText("上文不可见").isVisible(), true);
    await page.locator('[name="member"]').selectOption("stella");
    await page.locator('[name="kind"]').selectOption("comment");
    await apply();
    assert.equal(await count(), 0);
    assert.equal(await page.getByText("没有符合筛选条件的动态。").isVisible(), true);
  } else {
    await page.locator('[name="member"]').selectOption(baseline.matched.member);
    await page.locator('[name="kind"]').selectOption(baseline.matched.kind);
    await page.locator('[name="start"]').fill(baseline.matched.day);
    await page.locator('[name="end"]').fill(baseline.matched.day);
    await apply();
    await compare(baseline.matched.ids);
    assert.ok(baseline.matched.ids.length > 0);
  }

  const browsingExternal = external.length;
  assert.equal(browsingExternal, 0);
  let interceptedMediaClick = 0;
  if (fixture) {
    await page.goto(url);
    const media = page.getByRole("link", { name: "在 Weverse 查看照片和视频" });
    assert.equal(await media.getAttribute("href"), mediaURL);
    assert.equal(await media.getAttribute("target"), "_blank");
    const mediaAttempt = context.waitForEvent("request", { predicate: request => request.url() === mediaURL });
    await media.click();
    await mediaAttempt;
    for (let check = 0; check < 40 && external.length === 0; check++) {
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    assert.deepEqual(external, [mediaURL]);
    interceptedMediaClick = 1;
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
    fixture, total: baseline.all.length, pageOne: Math.min(3, baseline.all.length),
    pageTwo: baseline.all.slice(3, 6).length, filtered: baseline.filtered.length,
    legacyQueryIgnored: true, matchedFilter: fixture ? null : baseline.matched.ids.length,
    browsingExternal, interceptedMediaClick,
  }));
} finally {
  await browser?.close();
  if (process_ && process_.exitCode === null) {
    process_.kill();
    await once(process_, "exit");
  }
  if (temporary) rmSync(temporary, { recursive: true, force: true });
}

