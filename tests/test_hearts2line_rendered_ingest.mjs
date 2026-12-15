import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { test } from "node:test";
import { historyPage } from "../src/hearts2line_history.mjs";
import { scanCoverage } from "../src/hearts2line_coverage.mjs";
import { activityCards, activityUrl, discoverOne, readActivityCard } from "../src/hearts2line_rendered.mjs";
import { restrictMedia, visibleGate } from "../src/hearts2line_sync.mjs";

const origin = "https://weverse.io";
const profile = "/hearts2hearts/profile/fixture-member";
const postPath = id => "/hearts2hearts/artist/" + id;
const viewer = body => '<div class="community-artist-postId-_-wrap_weverse_viewer" style="min-height:20px">' + body + '</div>';
const timestamp = (label, instant) => '<time class="avatar-decorator-_-subtitle"' +
    (instant ? ' datetime="' + instant + '"' : '') + '>' + label + '</time>';
const date = "2026. 12. 04.";
const author = '<a class="post-header-_-container" href="' + profile + '">Fixture</a>';
const header = (label, instant) => '<div class="community-artist-postId-_-header">' + author +
    timestamp(label, instant) + '</div>';
const photo = '<figure><img width="120" height="80" src="/fixture-asset.jpg"></figure>';
const video = '<video width="120" height="80" controls preload="auto"><source src="/fixture-asset.mp4" type="video/mp4"></video>';
const posts = [
    ["1-1", "12. 05. 19:07", viewer("Fictional timed post"), "2026-12-05T19:07:21+08:00"],
    ["1-2", date, viewer("Fictional day-only post")],
    ["1-3", date, viewer(photo)],
    ["1-4", date, viewer(video)],
    ["1-5", "2026. 11. 30.", viewer("Outside the increment")],
    ["1-6", "2026. 11. 30.", viewer("Also outside the increment")],
];
const invalidPosts = [
    ["1-7", date, ""],
    ["1-8", date, viewer("")],
    ["1-9", date, photo],
    ["1-10", date, viewer('<div aria-busy="true">' + photo + "</div>")],
    ["1-11", "2026. 02. 29.", viewer(photo)],
];
const postCards = rows => rows.map(([id, label]) => '<div class="profile-content-post-list-_-item">' +
    timestamp(label) + (["1-5", "1-6"].includes(id) ? '<a href="' + postPath(id) + '">Outside ' + id + '</a>'
        + '<span class="line-clamp-node-view-_-container">Outside ' + id + '</span>' : '') +
    (id === "1-12" ? '<a href="' + postPath(id) + '"><span class="secret_post">Password</span></a>' : '') +
    '<div class="post-module-_-footer"><button onclick="location.href=\'' +
    postPath(id) + '\'">Comments</button></div></div>').join("");

test("a popup detail and a subsequent in-tab detail each use one click without stale listeners", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
        const page = await context.newPage();
        let details = 0;
        await context.route("**/*", route => {
            const path = new URL(route.request().url()).pathname;
            if (path === profile) return route.fulfill({ contentType: "text/html", body: postCards(posts.slice(1, 2)) });
            if (path !== postPath("1-2")) return route.abort();
            details++;
            return route.fulfill({ contentType: "text/html", body: header(date) + viewer("Fixture post") });
        });
        await page.goto(origin + profile);
        const events = ["popup", "framenavigated"];
        const listeners = () => events.map(event => page.listenerCount(event));
        const before = listeners();
        for (const popup of [true, false]) {
            await page.locator("button").evaluate((button, popup) => {
                button.onclick = () => window.open("/hearts2hearts/artist/1-2", popup ? "_blank" : "_self");
            }, popup);
            const metrics = { details: 0 };
            const result = await readActivityCard(page, activityCards(page, "post").first(),
                "post", "fixture-member", visibleGate, true, { metrics });
            assert.equal(result.record.body, "Fixture post");
            assert.equal(metrics.details, 1);
            assert.equal(context.pages().length, 1);
            assert.equal(page.url(), origin + (popup ? profile : postPath("1-2")));
            assert.deepEqual(listeners(), before);
        }
        assert.equal(details, 2);
    } finally {
        await browser.close();
    }
});

const roundTrip = String.raw`
from contextlib import closing
import json
import sys
import tests
from hearts2line_archive import HOSTS, load_shards, memory_shards
from hearts2line_data import Store
from hearts2line_sync import MEMBERS, save
from hearts2line_web import render_timeline

MEMBERS["ian"] = ("Fixture", "fixture-member")
with closing(Store(":memory:", HOSTS)) as store, closing(Store(":memory:", HOSTS)) as restored:
    records = json.load(sys.stdin)
    assert [save(store, record, cloud=True)["inserted"] for record in records] == [1] * 5
    entries, shards = memory_shards(store)
    load_shards(entries, lambda name, size: shards[name], restored)
    for snapshot in (store, restored):
        assert [save(snapshot, record, cloud=True) for record in records] == [{"inserted": 0, "updated": 0}] * 5
        rows = {row["platform_event_id"]: row for row in snapshot.timeline()}
        assert set(rows) == {"1-1", "1-2", "1-3", "1-4", "1-20"}
        for id in ("1-2", "1-3", "1-4", "1-20"):
            row = rows[id]
            assert (row["date_precision"], row["published_at_utc"], row["observed_date"]) == ("day", None, "2026-12-04")
        assert rows["1-1"]["published_at_utc"] == "2026-12-05T11:07:21.000000+00:00"
        assert rows["1-20"]["kind"] == "comment"
        for id, kind in (("1-3", "photo"), ("1-4", "video")):
            row = rows[id]
            assert (row["body_status"], row["body_text"], row["visibility"]) == ("empty", "", "visible")
            media = snapshot.db.execute("SELECT kind, page_url, quantity FROM media_links WHERE event_id = ?", (row["id"],)).fetchall()
            assert list(map(tuple, media)) == [(kind, row["official_url"], None)]
    query = "start=2026-12-04&end=2026-12-05"
    rendered = render_timeline(store, query, cloud=True)
    assert rendered == render_timeline(restored, query, cloud=True)
    print(json.dumps(rendered))
`;

test("fictional day-only and media posts survive rendered collection, replay, archive and the reader", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
        const page = await context.newPage();
        await page.clock.setFixedTime(new Date("2026-12-06T12:00:00+08:00"));
        const commentPath = postPath("1-2") + "/comment/1-20";
        let postList = posts;
        let assetReached = false;
        await context.route("**/*", async route => {
            const url = new URL(route.request().url());
            if (url.origin !== origin) return route.abort();
            if (url.pathname.startsWith("/fixture-asset")) {
                assetReached = true;
                return route.abort();
            }
            let html;
            if (url.pathname === profile) {
                html = url.searchParams.has("tab")
                    ? '<div class="profile-info-description-v2-_-profile_name">Fixture</div>' +
                      '<div class="profile-member-id-_-tabpanel"><div class="profile-comment-item-_-wrap" onclick="location.href=\'' +
                      commentPath + '\'"><span class="profile-comment-item-content-_-name">Fixture</span>' +
                      '<span class="profile-comment-item-content-_-text">Fictional comment</span>' +
                      '<span class="profile-comment-item-content-_-date">' + date + '</span></div><p>No more comments</p></div>'
                    : postCards(postList);
            } else if (url.pathname === commentPath) {
                html = '<div class="sticky-reply-_-origin_comment"><a class="comment-item-header-profile-name-_-name" href="' +
                    profile + '">Fixture</a><span class="comment-item-header-_-time">2026-12-04</span>' +
                    '<div class="comment-item-content-_-comment">Fictional comment</div><div class="comment-1-20-more-action-slot"></div></div>';
            } else {
                const post = [...posts, ...invalidPosts].find(([id]) => url.pathname === postPath(id));
                if (!post) return route.abort();
                html = header(post[1], post[3]) + post[2];
            }
            return route.fulfill({ contentType: "text/html; charset=utf-8", body: html });
        });
        await restrictMedia(context);
        const navigate = async (tab, url) => { await tab.goto(url); return visibleGate(tab, true); };
        const collect = kind => scanCoverage(historyPage(page, "fixture-member", { navigate, gate: visibleGate },
            Infinity, kind, true), { cutoff: Date.parse("2026-12-01T00:00:00+08:00"),
            until: Date.parse("2026-12-06T12:00:00+08:00"), covered: [] });
        const postScan = await collect("post");
        assert.deepEqual(postScan.records.map(record => record.url), posts.slice(0, 4).map(([id]) => origin + postPath(id)));
        assert.equal(postScan.stop, "date_boundary", JSON.stringify(postScan.skipReasons));
        const commentScan = await collect("comment");
        assert.deepEqual(commentScan.records.map(record => record.independent_comment_id), ["1-20"]);
        assert.equal(commentScan.records[0].instant, undefined);

        postList = [posts[2]];
        const local = await discoverOne(page, "fixture-member", "post", navigate, visibleGate);
        assert.deepEqual(local.record.media_kinds, ["photo"]);
        postList = invalidPosts;
        for (const [index, [id]] of invalidPosts.entries()) {
            await page.goto(activityUrl("fixture-member", "post"));
            const result = await readActivityCard(page, activityCards(page, "post").nth(index),
                "post", "fixture-member", visibleGate, true);
            assert.equal(result.record, undefined, id);
            assert.equal(result.issue, id === "1-11" ? "date_unverified" : "body_not_found", id);
        }
        postList = [["1-12", date]];
        await page.goto(activityUrl("fixture-member", "post"));
        const locked = await readActivityCard(page, activityCards(page, "post").first(),
            "post", "fixture-member", visibleGate, true);
        assert.deepEqual(locked.record, { password_post: true, author_id: "fixture-member",
            day: "2026-12-04", offset_minutes: 480, url: origin + postPath("1-12") });
        assert.equal(assetReached, false);

        const records = [...postScan.records.map(record => ({ ...record, member: "ian", kind: "post" })),
            ...commentScan.records.map(record => ({ ...record, member: "ian", kind: "comment" }))];
        const bridge = spawnSync(process.env.HEARTS2LINE_PYTHON || "python", ["-B", "-c", roundTrip], {
            input: JSON.stringify(records), encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf-8" },
        });
        assert.equal(bridge.status, 0, bridge.error?.message || bridge.stderr);
        await page.goto("about:blank");
        await page.setContent(JSON.parse(bridge.stdout));
        assert.equal(await page.locator('[data-total="5"]').count(), 1);
        assert.equal(await page.locator('time[datetime="19:07"]').count(), 1);
        assert.equal(await page.locator('time[datetime="00:00"]').count(), 0);
        assert.equal(await page.getByText("仅日期", { exact: false }).count(), 4);
        for (const [id, label] of [["1-3", "照片"], ["1-4", "视频"]]) {
            const link = page.getByRole("link", { name: "在 Weverse 查看" + label, exact: true });
            assert.equal(await link.getAttribute("href"), origin + postPath(id));
            assert.equal(await link.locator("xpath=ancestor::article").locator(".body-copy").count(), 0);
        }
        assert.equal(await page.locator("img,video,iframe").count(), 0);
    } finally {
        await browser.close();
    }
});

const ingestPostReads = String.raw`
from contextlib import closing
import json
import sys
import tests
from hearts2line_archive import HOSTS
from hearts2line_data import Store
from hearts2line_sync import MEMBERS, save

MEMBERS["ian"] = ("Fixture", "fixture-member")
with closing(Store(":memory:", HOSTS)) as store:
    inserted = [save(store, dict(record, member="ian", kind="post"), cloud=True)["inserted"]
                for record in json.load(sys.stdin)]
    rows = [(row["official_url"], row["body_status"], store.media_entries(row["id"]))
            for row in store.timeline()]
    print(json.dumps(dict(inserted=inserted, rows=rows)))
`;

for (const delayed of [true, false]) {
    test(delayed ? "a delayed video post is saved once with its official post link"
        : "an always-empty post reaches the content deadline and saves nothing", {
        skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
    }, async t => {
        const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
        const browser = await chromium.launch({ channel: "chrome", headless: true,
            args: ["--disable-background-networking", "--disable-sync"] });
        try {
            const context = await browser.newContext({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
            const page = await context.newPage();
            await page.clock.setFixedTime(new Date("2026-12-06T12:00:00+08:00"));
            const path = postPath("1-13");
            const url = origin + path;
            let detailStarted = 0, assetReached = false;
            await context.route("**/*", route => {
                const address = new URL(route.request().url());
                if (address.origin !== origin) return route.abort();
                let body;
                if (address.pathname === profile) {
                    body = postCards([["1-13", date]]);
                } else if (address.pathname === path) {
                    detailStarted = performance.now();
                    body = header(date) + viewer("");
                    if (delayed) body += '<script>const container = document.currentScript.previousElementSibling;' +
                        'setTimeout(() => container.insertAdjacentHTML("beforeend", ' + JSON.stringify(video) + '), 800);</script>';
                } else {
                    if (address.pathname === "/fixture-asset.mp4") assetReached = true;
                    return route.abort();
                }
                return route.fulfill({ contentType: "text/html; charset=utf-8", body });
            });
            await restrictMedia(context);
            const navigate = async (tab, address) => { await tab.goto(address); return visibleGate(tab, true); };
            const read = () => discoverOne(page, "fixture-member", "post", navigate, visibleGate);
            const first = await read();
            const elapsed = performance.now() - detailStarted;
            assert.ok(detailStarted > 0);
            t.diagnostic(`First detail read ended after ${Math.round(elapsed)} ms`);
            const records = [];
            if (delayed) {
                assert.deepEqual(first.record?.media_kinds, ["video"], JSON.stringify(first));
                records.push(first.record, (await read()).record);
            } else {
                assert.equal(first.issue, "body_not_found");
                assert.equal(first.record, undefined);
                // Include the fixture's detail navigation and a small scheduling allowance.
                assert.ok(elapsed >= 5000 && elapsed < 6500, `Empty detail ended after ${Math.round(elapsed)} ms`);
            }
            assert.equal(assetReached, false);
            const bridge = spawnSync(process.env.HEARTS2LINE_PYTHON || "python", ["-B", "-c", ingestPostReads], {
                input: JSON.stringify(records), encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf-8" },
            });
            assert.equal(bridge.status, 0, bridge.error?.message || bridge.stderr);
            assert.deepEqual(JSON.parse(bridge.stdout), delayed
                ? { inserted: [1, 0], rows: [[url, "empty", [["在 Weverse 查看视频", url]]]] }
                : { inserted: [], rows: [] });
        } finally {
            await browser.close();
        }
    });
}
