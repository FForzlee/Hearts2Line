// Offline Chrome acceptance with real service-process restarts and fake results.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createRequire } from "node:module";
import { createInterface } from "node:readline";

const python = process.env.HEARTS2LINE_PYTHON || "python";
const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
const folder = await mkdtemp(join(tmpdir(), "hearts2line-last-check-browser-"));
const database = join(folder, "timeline.sqlite");
const log = join(folder, "calls.txt");
const childSource = [
    "from pathlib import Path",
    "import sys",
    "from time import sleep",
    "import tests",
    "from hearts2line_web import ReadingServer",
    "from tests.test_hearts2line_last_check import ZERO",
    "from tests.test_hearts2line_web_sync import rows_for",
    "mode, db, log = sys.argv[1:]",
    "def run(_):",
    "    with open(log, 'a', encoding='ascii') as stream:",
    "        stream.write(mode + '\\n')",
    "    if mode == 'pause':",
    "        return 'paused', rows_for('login_required')",
    "    if mode == 'partial':",
    "        return 'failed', (ZERO[0], *rows_for('local_write_failed')[:3])",
    "    if mode == 'interrupt':",
    "        sleep(60)",
    "    return 'complete', ZERO",
    "with ReadingServer(Path(db), 0, sync_runner=run) as server:",
    "    print('http://' + server.host + '/', flush=True)",
    "    server.serve_forever(poll_interval=.03)",
].join("\n");

let service, exit, browser, origin;
let browsingExternal = 0;
let submissions = 0;

async function start(mode) {
    service = spawn(python, ["-B", "-c", childSource, mode, database, log],
        { stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
    exit = once(service, "exit");
    const lines = createInterface({ input: service.stdout });
    try {
        const [address] = await once(lines, "line", { signal: AbortSignal.timeout(12000) });
        origin = new URL(address).origin;
        return address;
    } finally {
        lines.close();
    }
}

async function stop(page) {
    await page.getByRole("button", { name: "退出服务" }).click();
    await page.getByText("本地服务已退出。你可以关闭这个标签页。").waitFor();
    assert.equal((await exit)[0], 0);
}

try {
    const setup = spawnSync(python, ["-B", "-c",
        "from pathlib import Path; from tests.test_hearts2line_web import make_fixture; import sys; make_fixture(Path(sys.argv[1]))",
        database], { encoding: "utf8" });
    assert.equal(setup.status, 0, setup.stderr);
    browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 850, height: 860 } });
    await context.route("**/*", route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== origin) {
            browsingExternal++;
            return route.abort("blockedbyclient");
        }
        if (url.pathname === "/sync" && request.method() === "POST") submissions++;
        return route.continue();
    });
    const page = await context.newPage();
    const panel = page.getByRole("complementary", { name: "检查新动态" });
    const table = page.locator("[data-sync-list]");
    const time = panel.locator("time");
    const button = page.getByRole("button", { name: "检查新动态" });

    await page.goto(await start("complete"));
    assert.equal(await panel.getByText("上次检查").count(), 0);
    await button.click();
    await page.locator('[data-sync-state="complete"]').waitFor();
    assert.equal(await page.locator('[data-check-outcome="complete"]').textContent(), "全部完成");
    assert.match(await panel.innerText(), /共新增 0 条，编辑 0 条/);
    assert.equal(await table.count(), 4);
    const completedAt = await time.getAttribute("datetime");
    assert.match(completedAt, /\+08:00$/);
    await stop(page);

    await page.goto(await start("partial"));
    await page.reload();
    await page.locator('input[name="member"][value="ian"]').check();
    await page.getByRole("searchbox").fill("中文");
    await page.getByRole("button", { name: "搜索", exact: true }).click();
    await panel.getByText("上次检查").waitFor();
    assert.equal(await time.getAttribute("datetime"), completedAt);
    assert.equal(await table.getByText("已存且无变化").count(), 4);
    assert.equal(submissions, 1);
    await button.click();
    await page.locator('[data-check-outcome="partial"]').waitFor();
    assert.match(await panel.innerText(), /部分完成[\s\S]*已完成 1 \/ 4 个列表/);
    await panel.locator(".sync-details summary").click();
    await table.getByText("无法写入本地数据库", { exact: true }).waitFor();
    await stop(page);

    await page.goto(await start("pause"));
    await page.locator('[data-check-outcome="partial"]').waitFor();
    await button.click();
    await page.locator('[data-sync-state="paused"]').waitFor();
    assert.equal(await page.locator('[data-check-outcome="login-paused"]').textContent(), "登录暂停");
    assert.equal(await table.getByText("本轮未检查").count(), 3);
    const paused = await panel.innerText();
    const pausedRows = await table.allTextContents();
    await stop(page);

    await page.goto(await start("interrupt"));
    await button.click();
    await page.locator('[data-sync-state="running"]').waitFor();
    assert.deepEqual(await table.allTextContents(), pausedRows);
    for (let tick = 0; tick < 100; tick++) {
        if ((await readFile(log, "ascii")).split(/\r?\n/).includes("interrupt")) break;
        await new Promise(resolve => setTimeout(resolve, 25));
    }
    assert.match(await readFile(log, "ascii"), /interrupt\r?\n/);
    service.kill();
    await exit;

    await page.goto(await start("no-sync-expected"));
    await page.reload();
    assert.equal(await panel.innerText(), paused);
    assert.deepEqual(await table.allTextContents(), pausedRows);
    assert.equal(submissions, 4);
    assert.equal(browsingExternal, 0);
    await stop(page);
    assert.deepEqual((await readFile(log, "ascii")).trim().split(/\r?\n/), ["complete", "partial", "pause", "interrupt"]);
    console.log(JSON.stringify({ reopened: true, ordinaryBrowsingSync: 0, explicitRuns: 4, partialAndLoginPause: true,
        interruptedRunKeptPause: true, outsideRequests: 0 }));
} finally {
    await browser?.close();
    if (service?.exitCode === null && service.signalCode === null) {
        service.kill();
        await exit;
    }
    await rm(folder, { recursive: true, force: true });
}
