import assert from "node:assert/strict";
import { test } from "node:test";
import { createRequire } from "node:module";
import { publicationWindow, scanCoverage } from "../src/hearts2line_coverage.mjs";
import { historyPage } from "../src/hearts2line_history.mjs";
import { collectCoverageRound } from "../src/hearts2line_sync.mjs";

const at = day => Date.parse("2026-12-" + day + "T00:00:00+08:00");

test("daily check loads each selected list once per round, including repeat and comment-only checks", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const page = await browser.newPage({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
        const visits = [];
        let status = 200;
        await page.route("**/*", route => {
            const url = new URL(route.request().url());
            if (url.pathname !== "/hearts2hearts/profile/323e5fb7513e03f04089ed74409c5ba3") return route.abort();
            const comment = url.searchParams.has("tab");
            visits.push(comment ? "comment" : "post");
            const type = comment ? "profile-comment-item-_-wrap" : "profile-content-post-list-_-item";
            const date = comment ? "profile-comment-item-content-_-date" : "avatar-decorator-_-subtitle";
            return route.fulfill({ status, contentType: "text/html", body:
                '<main class="profile-member-id-_-tabpanel"><div class="' + type + '">' +
                '<span class="' + date + '">2026. 12. 05. 12:00</span></div>' +
                '<p>No more ' + (comment ? "comments" : "posts") + '</p></main>' });
        });
        const check = selected => collectCoverageRound(page, {
            cutoff: at("01"), until: at("07"), archive: {}, selected, reportProgress() {},
            ranges: { "ian:post": [[at("04"), at("06")]], "ian:comment": [[at("04"), at("06")]] },
        });
        for (const selected of [undefined, undefined, ["ian:comment"]]) {
            visits.length = 0;
            const start = performance.now();
            const report = await check(selected);
            console.log("Fixture lists", visits, "ms", Math.round(performance.now() - start));
            assert.deepEqual(visits, selected ? ["comment"] : ["post", "comment"]);
            assert.deepEqual(report.records, []);
            assert.equal(report.batches.length, visits.length);
            for (const batch of report.batches) {
                assert.equal(batch.metrics.lists, 1);
                assert.equal(batch.metrics.details, 0);
                assert.ok(batch.metrics.firstLoadMs <= batch.metrics.elapsedMs);
                assert.deepEqual(batch.skips, { covered_interval: 1 });
                assert.equal(batch.reason, "confirmed_end");
            }
        }
        status = 429;
        visits.length = 0;
        const blocked = await check();
        assert.deepEqual(visits, ["post"]);
        assert.deepEqual(blocked.rows.map(r => r.result), ["rate_limited", "not_checked"]);
    } finally {
        await browser.close();
    }
});
const post = (id, timestamp, options = {}) => ({
    record: { instant: new Date(timestamp).toISOString(), body: id }, identity: id, batchEnd: true, ...options,
});

async function scan(rows, cutoff, covered, until = at("07")) {
    const opened = [];
    const outcome = await scanCoverage({
        open: async () => ({}),
        async read(index, skip) {
            const row = rows[index];
            if (!row?.record) return row || { end: true };
            const window = row.window || publicationWindow(row.record);
            if (skip(window))
                return { window, covered: true, identity: row.identity, listKey: row.listKey,
                    pinned: row.pinned, batchEnd: row.batchEnd };
            opened.push(row.identity);
            return row;
        },
    }, { cutoff, until, covered });
    return { ...outcome, opened };
}

test("moving the cutoff back reads the two uncovered ends and skips covered details", async () => {
    const rows = [post("new", at("06")), post("middle-a", at("05")), post("middle-b", at("04")),
        post("lower", at("03")), post("older", at("02")), post("inclusive", at("01")),
        post("outside-a", at("01") - 1000), post("outside-b", at("01") - 2000, { batchEnd: false }),
        { skipped: "outside_type", batchEnd: true }, { boundary: "tail_unverified" }];
    const prior = [[at("03"), at("06")]];
    assert.deepEqual((await scan(rows, at("03"), prior)).opened, ["new"]);
    const expanded = await scan(rows, at("01"), prior);
    assert.deepEqual(expanded.opened, ["new", "older", "inclusive"]);
    assert.deepEqual(expanded.coverage, [[at("01"), at("07")]]);
    assert.equal(expanded.reason, "date_boundary");
});

test("a pause leaves the boundary time open; same-time cards and date-only overlaps are read", async () => {
    const pinned = post("pinned", at("01") - 1000, { pinned: true });
    const first = [pinned, post("new", at("06")), post("tie-a", at("05"))];
    const paused = await scan([...first, { issue: "rate_limited", stop: true }], at("01"), []);
    assert.deepEqual(paused.coverage, [[at("05") + 1, at("07")]]);
    const resumed = await scan([...first, post("tie-b", at("05")),
        post("approximate", at("04"), { window: [at("04"), at("06")] }), post("older", at("02"))],
        at("01"), paused.coverage);
    assert.deepEqual(resumed.opened, ["tie-a", "tie-b", "approximate", "older"]);
    assert.deepEqual(resumed.coverage, [[at("01"), at("07")]]);
});

test("a single old card, disorder and an uncertain tail cannot confirm the cutoff", async () => {
    const rows = [post("new", at("06")), post("old", at("01") - 1000)];
    const partial = await scan([...rows, { boundary: "tail_unverified" }], at("01"), []);
    assert.deepEqual(partial.coverage, [[at("06") + 1, at("07")]]);
    const disorder = await scan([...rows, post("later", at("04"))], at("01"), []);
    assert.deepEqual(disorder.coverage, []);
    assert.equal(disorder.reason, "incomplete");
});

test("an identity gap pauses at the cutoff instead of scanning the whole older list", async () => {
    const older = Array.from({ length: 1500 }, (_, i) => post(null, at("01") - (i + 1) * 1000,
        { listKey: "older-" + i }));
    const rows = [post("new", at("06")), { issue: "identity_unverified" }, ...older];
    let reads = 0;
    const result = await scanCoverage({
        open: async () => ({}),
        async read(index, skip) {
            reads++;
            const row = rows[index];
            const window = publicationWindow(row.record);
            return skip(window) ? { ...row, window, record: null, covered: true } : row;
        },
    }, { cutoff: at("01"), until: at("07"), covered: [] });
    assert.equal(reads, 4);
    assert.equal(result.reason, "incomplete");
    assert.equal(result.stop, "boundary_unverified");
    assert.deepEqual(result.coverage, [[at("06") + 1, at("07")]]);
    assert.equal(result.records.length, 1);
});

test("daily scanning can collect more than 120 details across more than 40 batches", async () => {
    const rows = Array.from({ length: 125 }, (_, index) =>
        post(String(index), at("06") - index * 1000));
    const result = await scan(rows, at("01"), []);
    assert.equal(result.records.length, 125);
    assert.equal(result.reason, "confirmed_end");
});

test("mock browser skips covered card details and reads both uncovered ends", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
        const page = await context.newPage();
        await page.clock.setFixedTime(at("07"));
        await context.route("**/*", route => route.fulfill({ contentType: "text/html", body:
            '<main class="profile-member-id-_-tabpanel">' + ["06", "05", "02"].map(day =>
                '<div class="profile-content-post-list-_-item"><a href="/hearts2hearts/artist/1-' + day + '">Post</a>' +
                (day === "05" ? "" : '<span class="secret_post">locked</span>') +
                '<span class="avatar-decorator-_-subtitle">2026. 12. ' + day + '. 12:00</span></div>').join("") +
            '<p>no more posts</p></main>',
        }));
        const io = historyPage(page, "fixture", { navigate: async (tab, url) => { await tab.goto(url); },
            gate: async () => null }, Infinity, "post", true);
        const outcome = await scanCoverage(io, { cutoff: at("01"), until: at("07"), covered: [[at("03"), at("06")]] });
        assert.deepEqual(outcome.records.map(row => row.day), ["2026-12-06", "2026-12-02"]);
        assert.deepEqual(outcome.skipReasons, { covered_interval: 1 });
        assert.equal(outcome.reason, "confirmed_end");
    } finally {
        await browser.close();
    }
});

test("mock browser follows more than forty lazy-load advances", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
        const page = await context.newPage();
        await page.clock.setFixedTime(at("07"));
        await context.route("**/*", route => route.fulfill({ contentType: "text/html", body: `
            <main class="profile-member-id-_-tabpanel"></main>
            <script>
                const list = document.querySelector('main');
                let number = 0;
                function append() {
                    if (number >= 126) return;
                    for (let i = 0; i < 3; i++) {
                        number++;
                        const minutes = 900 - number;
                        const label = Math.floor(minutes / 60) + ':' + String(minutes % 60).padStart(2, '0');
                        list.insertAdjacentHTML('beforeend',
                            '<div class="profile-content-post-list-_-item">' +
                            '<a href="/hearts2hearts/artist/1-' + number + '">Post</a>' +
                            '<span class="secret_post">locked</span>' +
                            '<span class="avatar-decorator-_-subtitle">2026. 12. 06. ' + label + '</span></div>');
                    }
                    if (number === 126) list.insertAdjacentHTML('beforeend', '<p>no more posts</p>');
                }
                Element.prototype.scrollIntoView = append;
                append();
            </script>`,
        }));
        const io = historyPage(page, "fixture", { navigate: async (tab, url) => { await tab.goto(url); },
            gate: async () => null }, Infinity, "post", true);
        const outcome = await scanCoverage(io, { cutoff: at("01"), until: at("07"), covered: [] });
        assert.equal(outcome.records.length, 126);
        assert.equal(io.rendering.advances.length, 41);
        assert.equal(outcome.reason, "confirmed_end");
    } finally {
        await browser.close();
    }
});
