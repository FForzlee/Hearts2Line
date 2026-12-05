// A real Chrome using only loopback and a deliberately simulated worker.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createRequire } from "node:module";
import { createInterface } from "node:readline";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
const python = process.env.HEARTS2LINE_PYTHON || "python";
const fixture = [
    "from pathlib import Path",
    "from tempfile import TemporaryDirectory",
    "from time import sleep",
    "import tests",
    "from hearts2line_web import ReadingServer",
    "from tests.test_hearts2line_web import make_fixture",
    "from tests.test_hearts2line_web_sync import rows_for, save_new",
    "calls = []",
    "def simulate(path):",
    "    calls.append(path)",
    "    sleep(2.5)",
    "    save_new(path)",
    "    return 'complete', rows_for()",
    "with TemporaryDirectory(prefix='hearts2line-web-3b-') as folder:",
    "    path = Path(folder, 'chosen.sqlite')",
    "    make_fixture(path)",
    "    with ReadingServer(path, 0, sync_runner=simulate) as server:",
    "        print('http://' + server.host + '/', flush=True)",
    "        server.serve_forever(poll_interval=.03)",
    "    assert calls == [path.resolve()]",
].join("\n");
const server = spawn(python, ["-B", "-c", fixture], { stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
const exit = once(server, "exit");
const lines = createInterface({ input: server.stdout });
let browser;

try {
    const [address] = await once(lines, "line", { signal: AbortSignal.timeout(12000) });
    const origin = new URL(address).origin;
    browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
    const context = await browser.newContext({ serviceWorkers: "block" });
    let external = 0;
    let submissions = 0;
    await context.route("**/*", route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== origin) {
            external++;
            return route.abort("blockedbyclient");
        }
        if (url.pathname === "/sync" && request.method() === "POST") submissions++;
        return route.continue();
    });
    const first = await context.newPage();
    await first.goto(address);
    await first.reload();
    await first.goto(new URL("?size=3", address).href);
    await first.getByRole("link", { name: "下一页" }).click();
    await first.goto(address);
    await first.locator(".more-filters summary").click();
    await first.locator('[name="member"]').selectOption("ian");
    await first.locator('[name="kind"]').selectOption("post");
    await first.getByRole("searchbox").fill("中文");
    await Promise.all([
        first.waitForURL(url => url.searchParams.get("member") === "ian"),
        first.getByRole("button", { name: "应用筛选" }).click(),
    ]);
    const selected = first.url();
    const second = await context.newPage();
    await second.goto(selected);
    assert.equal(submissions, 0);
    assert.equal(await first.locator("[data-total]").getAttribute("data-total"), "1");

    await Promise.all([first, second].map(page => page.getByRole("button", { name: "检查新动态" }).click()));
    await first.locator('[data-sync-state="running"]').waitFor();
    async function assertLayout(page, width) {
        await page.setViewportSize({ width, height: 900 });
        const layout = await page.locator("main").evaluate(main => {
            const rect = selector => main.querySelector(selector).getBoundingClientRect();
            const search = rect(".filters");
            const summary = rect(".sync-panel");
            return { searchLeft: search.left, searchRight: search.right, searchTop: search.top,
                summaryLeft: summary.left, summaryRight: summary.right, summaryBottom: summary.bottom,
                outer: document.documentElement.scrollWidth, width: window.innerWidth };
        });
        assert.ok(layout.outer <= layout.width);
        if (width >= 976) {
            assert.ok(layout.searchRight < layout.summaryLeft);
            assert.equal(layout.summaryRight - layout.summaryLeft, 280);
        } else {
            assert.ok(layout.summaryBottom <= layout.searchTop);
            assert.equal(layout.summaryLeft, layout.searchLeft);
            assert.equal(layout.summaryRight, layout.searchRight);
        }
    }
    await assertLayout(first, 1280);
    await assertLayout(second, 375);
    for (const page of [first, second]) {
        await page.locator('[data-sync-state="complete"]').waitFor();
        const search = new URL(page.url()).searchParams;
        assert.equal(search.get("member"), "ian");
        assert.equal(search.get("kind"), "post");
        assert.equal(search.get("q"), "中文");
        assert.equal(await page.locator("[data-total]").getAttribute("data-total"), "2");
        assert.equal(await page.getByRole("searchbox").inputValue(), "中文");
        assert.equal(await page.locator('[name="member"]').inputValue(), "ian");
        assert.equal(await page.locator('[data-check-outcome="complete"]').textContent(), "全部完成");
        const rows = page.locator("[data-sync-list]");
        assert.equal(await rows.first().isVisible(), page === first);
        if (page === second) await page.locator(".sync-details summary").click();
        assert.equal(await rows.count(), 4);
        assert.equal(await rows.last().isVisible(), true);
    }
    await assertLayout(first, 1280);
    await assertLayout(second, 375);
    assert.equal(submissions, 2);
    assert.equal(external, 0);
    await first.getByRole("button", { name: "退出服务" }).click();
    await first.getByText("本地服务已退出。你可以关闭这个标签页。").waitFor();
    const [exitCode] = await exit;
    assert.equal(exitCode, 0);
    console.log(JSON.stringify({ browsingSync: 0, submitted: submissions, runs: 1,
        searchBefore: 1, searchAfter: 2, desktopAndNarrow: true, external }));
} finally {
    lines.close();
    await browser?.close();
    if (server.exitCode === null) {
        server.kill();
        await exit;
    }
}
