import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { createRequire } from "node:module";
import { mkdtemp, rm } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { persistent, sessionPage, closeSession, blockedResource, ensureSession, restrictMedia, resolveBrowserSettings, runRound, sameOfficialPage, statusPause, visibleGate } from "../src/hearts2line_sync.mjs";

test("sync routing rejects images, videos and CDN media but leaves normal documents", async () => {
    assert.equal(blockedResource("image", "https://weverse.io/a"), true);
    assert.equal(blockedResource("media", "https://weverse.io/player"), true);
    assert.equal(blockedResource("fetch", "https://weverse.io/a.mp4?key=fixture"), true);
    assert.equal(blockedResource("fetch", "https://phinf.wevpstatic.net/no-extension"), true);
    assert.equal(blockedResource("document", "https://weverse.io/hearts2hearts/artist/1-2"), false);
    let handler;
    await restrictMedia({ route: async (_, callback) => { handler = callback; } });
    let blocked = 0;
    let continued = 0;
    for (const [type, path] of [["image", "/photo"], ["fetch", "/clip.m3u8"], ["document", "/story"]]) {
        await handler({
            request: () => ({ resourceType: () => type, url: () => "https://fixture.test" + path }),
            abort: async () => { blocked++; }, fallback: async () => { continued++; },
        });
    }
    assert.deepEqual([blocked, continued], [2, 1]);
    assert.deepEqual([200, 401, 403, 429, 503].map(statusPause),
        [null, "login_required", "access_restricted", "rate_limited", "unavailable"]);
});

test("a real Chromium profile retains local fixture state on close and reopen", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const require = createRequire(import.meta.url);
    const { chromium } = require(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const folder = await mkdtemp(join(tmpdir(), "hearts2line-browser-test-"));
    async function open() {
        const context = await chromium.launchPersistentContext(folder, {
            channel: process.env.HEARTS2LINE_BROWSER || "chrome",
            headless: true, serviceWorkers: "block",
        });
        let assetReached = false;
        await context.route("https://fixture.test/**", (route) => {
            if (new URL(route.request().url()).pathname === "/photo") assetReached = true;
            return route.fulfill({ contentType: "text/html",
                body: '<main>Fictional browser test</main><img src="/photo">' });
        });
        await restrictMedia(context);
        const page = context.pages()[0];
        try {
            const blocked = page.waitForEvent("requestfailed", {
                predicate: (request) => request.url().endsWith("/photo"),
                timeout: 5000,
            });
            await Promise.all([page.goto("https://fixture.test/"), blocked]);
            assert.equal(assetReached, false);
            return { context, page };
        } catch (error) {
            await context.close();
            throw error;
        }
    }
    try {
        let opened = await open();
        try {
            await opened.page.evaluate(() => localStorage.setItem("fixture", "alive"));
        } finally {
            await opened.context.close();
        }
        opened = await open();
        try {
            assert.equal(await opened.page.evaluate(() => localStorage.getItem("fixture")), "alive");
        } finally {
            await opened.context.close();
        }
    } finally {
        await rm(folder, { recursive: true, force: true });
    }
});


test("native Chrome session survives visible login and repeated background checks", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const folder = await mkdtemp(join(tmpdir(), "hearts2line-native-session-"));
    const server = createServer((request, response) => {
        if (request.url === "/login") response.setHeader("Set-Cookie", "fixture=ok; HttpOnly; SameSite=Lax; Path=/");
        if (request.url === "/logout") response.setHeader("Set-Cookie", "fixture=; Max-Age=0; Path=/");
        response.setHeader("Content-Type", "text/html");
        const member = request.headers.cookie?.split("; ").includes("fixture=ok");
        response.end("<main>" + (member ? "member" : "guest") + "</main>");
    });
    try {
        server.listen(0, "127.0.0.1");
        await once(server, "listening");
        const site = "http://127.0.0.1:" + server.address().port;
        for (let opening = 0; opening < 4; opening++) {
            const context = await persistent(folder, opening === 0 ? "login" : "background");
            let page;
            try {
                page = await sessionPage(context);
                assert.equal(context.pages().length, 1);
                if (opening === 0) {
                    await page.goto(site + "/login");
                    await page.evaluate(() => sessionStorage.setItem("fixture-marker", "original-tab"));
                }
                await page.goto(site + "/activity");
                assert.equal(await page.locator("main").innerText(), opening < 3 ? "member" : "guest");
                assert.equal(await page.evaluate(() => sessionStorage.getItem("fixture-marker")), "original-tab");
                if (opening === 2) await page.goto(site + "/logout");
            } finally {
                await closeSession(context, page);
            }
        }
    } finally {
        await new Promise(resolve => server.close(resolve));
        await rm(folder, { recursive: true, force: true, maxRetries: 3 });
    }
});

test("sync stops at the first login or verification gate without prompting", async () => {
    for (const reason of ["login_required", "account_verification", "rate_limited"]) {
        let visits = 0;
        assert.equal(await ensureSession({}, { question: () => assert.fail("unexpected prompt") },
            async () => { visits++; return reason; }), reason);
        assert.equal(visits, 1);
    }
});
test("official page identity allows only a locale query on its exact route", () => {
    const page = "https://weverse.io/hearts2hearts/artist/4-5/comment/2-3";
    assert.equal(sameOfficialPage(page + "?hl=zh-cn", page), true);
    assert.equal(sameOfficialPage(page + "?anchor=2-4", page), false);
    assert.equal(sameOfficialPage(page + "?hl=ko&anchor=2-4", page), false);
    assert.equal(sameOfficialPage(page.replace("2-3", "2-4"), page), false);
    assert.equal(sameOfficialPage(page.replace("weverse.io", "other.test"), page), false);
});
test("rendered login layer is reported as a login gate even with HTTP 200", async () => {
    const page = {
        url: () => "https://weverse.io/hearts2hearts/profile/fixture",
        locator: (selector) => ({
            allTextContents: async () => [],
            count: async () => selector.includes("LoginRequiredLayerView") ? 1 : 0,
        }),
    };
    assert.equal(await visibleGate(page), "login_required");
});
import { activityUrl, discoverOne, officialActivityUrl, profileCardRecord, renderedDate, sameComment } from "../src/hearts2line_rendered.mjs";

test("time evidence preserves Singapore day without making up seconds", () => {
    const sample = { label: "12. 04. 19:00", nowYear: 2026, currentDay: "2026-12-05",
        zone: "Asia/Singapore", offsetMinutes: 480 };
    assert.deepEqual(renderedDate(sample), { day: "2026-12-04", offset_minutes: 480 });
    assert.equal(renderedDate({ ...sample, label: "12. 6. 10:00" }), null);
    assert.equal(renderedDate({ ...sample, label: "11. 31. 10:00" }), null);
    assert.equal(renderedDate({ ...sample, offsetMinutes: 0 }), null);
    const dayOnly = { ...sample, label: "2026. 12. 04.", datetime: "2026-12-04T00:00:00+08:00" };
    assert.deepEqual(renderedDate(dayOnly), { day: "2026-12-04", offset_minutes: 480 });
    assert.equal(renderedDate({ ...dayOnly, label: "2026. 12. 06." }), null);
    assert.equal(renderedDate({ ...dayOnly, label: "2026. 02. 29." }), null);
    const card = profileCardRecord("fixture", { body: "Fictional reply", rootText: "Fictional context" }, dayOnly);
    assert.equal(card.instant, undefined);
    assert.equal(card.list_minute, null);
    assert.match(card.card_key, /^[a-f0-9]{64}$/);
});

test("shared thread links cannot substitute for an independently verified first-level comment", () => {
    const path = "https://weverse.io/hearts2hearts/fanpost/7-842/comment/8-776";
    assert.equal(officialActivityUrl(path, "comment").id, "8-776");
    assert.equal(officialActivityUrl(path + "?anchor=1-2", "comment"), null);
    assert.equal(sameComment({ body: "shared line", time: "12. 03. 01:04" },
        { body: "shared line", time: "12. 03. 01:05" }), false);
    assert.equal(sameComment({ body: "shared line", time: "12. 03. 01:04" },
        { body: "other line", time: "12. 03. 01:04" }), false);
});

test("rendered automation discovers new routes and distinguishes specific failure outcomes", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore", serviceWorkers: "block" });
        const id = "fixture-profile";
        const prefix = "/hearts2hearts";
        const post = prefix + "/artist/7-842";
        const comment = post + "/comment/8-776";
        const author = prefix + "/profile/" + id;
        const day = "2026. 11. 19. 08:15";
        const heading = '<h2 class="profile-info-description-v2-_-profile_name">Fixture</h2>';
        const article = '<div class="community-artist-postId-_-header"><a class="post-header-_-container" href="'
            + author + '"><span class="avatar-decorator-_-subtitle">' + day + '</span></a></div>'
            + '<div class="community-artist-postId-_-wrap_weverse_viewer">Fixture post</div>';
        const drawer = '<div class="sticky-reply-_-origin_comment"><a class="comment-item-header-profile-name-_-name">'
            + 'Fixture<span class="comment-item-header-_-inline-badge"></span></a>'
            + '<span class="comment-item-header-_-time">' + day + '</span>'
            + '<div class="comment-item-content-_-comment">Fixture comment</div>'
            + '<div class="comment-8-776-more-action-slot"></div></div>';
        const postList = heading + '<li class="profile-content-post-list-_-item">'
            + '<div class="post-module-_-footer"><button onclick="location.href=\'' + post
            + '\'">comment</button></div></li>';
        const commentList = heading + '<div class="profile-comment-item-_-wrap" style="height:30px" '
            + 'onclick="location.href=\'' + comment + '\'">'
            + '<span class="profile-comment-item-content-_-name">Fixture</span>'
            + '<span class="profile-comment-item-content-_-date">' + day + '</span>'
            + '<span class="profile-comment-item-content-_-text">Fixture comment</span></div>';
        let scenario = "normal";
        await context.route("**/*", (route) => {
            const url = new URL(route.request().url());
            let body = url.pathname === author ? (url.search ? commentList : postList)
                : url.pathname === post ? article : article + drawer;
            if (scenario === "reply" || scenario === "shared") {
                if (url.pathname === author) body = scenario === "reply"
                    ? commentList.replace(comment, comment + "?anchor=7-555") : commentList;
                else {
                    const reply = drawer.replace('class="sticky-reply-_-origin_comment"', 'class="child"')
                        .replace('class="comment-item-header-profile-name-_-name"', 'class="comment-item-header-profile-name-_-name" href="' + author + '"')
                        .replace("comment-8-776-", "comment-7-555-");
                    body = '<dialog open>' + drawer.replace("Fixture comment", "Fan parent") + reply + '</dialog>';
                }
            }
            if (scenario === "empty") body = heading + '<main class="profile-member-id-_-tabpanel"><div class="empty">No posts</div></main>';
            if (scenario === "body" && url.pathname === post) body = article.replace("Fixture post", "");
            if (scenario === "restricted" && url.pathname === post) body = '<h2>Post password</h2>';
            if (scenario === "missing-detail" && url.pathname === comment) body = article;
            return route.fulfill({ contentType: "text/html;charset=UTF-8", body });
        });
        const page = await context.newPage();
        const navigate = async (page, path) => { await page.goto(path); return visibleGate(page, true); };
        const output = await discoverOne(page, id, "post", navigate, visibleGate);
        assert.equal(output.record.url, "https://weverse.io" + post);
        const second = await discoverOne(page, id, "comment", navigate, visibleGate);
        assert.equal(second.record.independent_comment_id, "8-776");
        assert.equal(activityUrl(id, "comment"), "https://weverse.io" + author + "?tab=comment");
        for (scenario of ["reply", "shared"]) {
            const child = await discoverOne(page, id, "comment", navigate, visibleGate);
            assert.equal(child.record.independent_reply_id, "7-555");
            assert.equal(child.record.parent_text, "Fan parent");
        }
        // Route all browser traffic to fixtures. A direct anchor must require no detail navigation.
        const {readActivityCard, activityCards} = await import("../src/hearts2line_rendered.mjs");
        await page.goto(activityUrl(id, "comment"));
        const cards = activityCards(page, "comment");
        await cards.first().evaluate((card, path) => {
            card.innerHTML += '<a href="' + path + '?anchor=7-555">thread</a>'
                + '<span class="profile-comment-item-parent-_-text">Fan preview</span>';
        }, comment);
        const fromCard = await readActivityCard(page, cards.first(), "comment", id, visibleGate, true);
        assert.equal(fromCard.record.independent_reply_id, "7-555");
        assert.equal(fromCard.record.parent_text, "Fan preview");
        assert.equal(fromCard.record.body, "Fixture comment");
        assert.equal(page.url(), activityUrl(id, "comment"));
        await cards.first().evaluate(card => {
            card.querySelector("a").remove();
            card.onclick = () => {};
        });
        const fallback = await readActivityCard(page, cards.first(), "comment", id, visibleGate, true);
        assert.equal(fallback.record.body, "Fixture comment");
        assert.match(fallback.record.card_key, /^[a-f0-9]{64}$/);
        scenario = "missing-detail";
        await page.goto(activityUrl(id, "comment"));
        const unresolved = await readActivityCard(page, cards.first(), "comment", id, visibleGate, true);
        assert.equal(unresolved.record.card_preview, true);
        assert.equal(unresolved.record.independent_comment_id, undefined);
        scenario = "normal";
        await page.goto(activityUrl(id, "comment"));
        const confirmed = await readActivityCard(page, cards.first(), "comment", id, visibleGate, true);
        assert.equal(confirmed.record.independent_comment_id, "8-776");
        assert.equal(confirmed.record.card_key, unresolved.record.card_key);
        assert.equal(confirmed.record.card_preview, undefined);
        scenario = "body";
        assert.equal((await discoverOne(page, id, "post", navigate, visibleGate)).issue, "body_not_found");
        scenario = "restricted";
        assert.equal((await discoverOne(page, id, "post", navigate, visibleGate)).issue, "post_password");
        scenario = "empty";
        assert.equal((await discoverOne(page, id, "post", navigate, visibleGate)).empty, true);
    } finally {
        await browser.close();
    }
});



function sessionFixture({ status = 200, address, heading = "", layer = false, busyness = false,
    cards = false, timeout = false } = {}) {
    let current;
    const context = {};
    return {
        context: () => context,
        url: () => current,
        goto: async (url) => {
            current = address || url;
            if (timeout) throw Object.assign(new Error("fixture timeout"), { name: "TimeoutError" });
            return { status: () => status };
        },
        waitForSelector: async () => {},
        locator: (selector) => ({
            allTextContents: async () => heading ? [heading] : [],
            count: async () => Number((layer && selector.includes("LoginRequiredLayerView"))
                || (busyness && selector.includes("aria-busy")) || (cards && selector.includes("-_-item"))),
        }),
        getByRole: () => ({ isVisible: async () => true }),
    };
}

test("a bare login button with no recognized posts does not prove a login gate", async () => {
    assert.equal(await ensureSession(sessionFixture(), null), "list_unrecognized");
    assert.equal(await ensureSession(sessionFixture({ busyness: true }), null), "page_loading");
    assert.equal(await ensureSession(sessionFixture({ timeout: true }), null), "page_loading");
    assert.equal(await ensureSession(sessionFixture({ cards: true }), null), null);
});

test("a non-auth subdomain or external login URL is a page mismatch", async () => {
    for (const address of ["https://fixture.weverse.io/activity", "https://fixture.test/login"]) {
        assert.equal(await ensureSession(sessionFixture({ address }), null), "page_mismatch");
    }
});

test("bounded background result preserves the explicit cause of a login pause", async () => {
    for (const [fixture, evidence] of [
        [{ status: 401 }, "http_401"],
        [{ address: "https://weverse.io/auth/session" }, "auth_route"],
        [{ layer: true }, "login_layer"],
        [{ heading: "请先登录" }, "login_notice"],
    ]) {
        const rows = await runRound(sessionFixture(fixture), null, "fixture", {
            recordPauses: false,
            save: () => assert.fail("paused: no database write"),
            discover: () => assert.fail("paused: no list visits"),
        });
        assert.equal(rows[0].result, "login_required");
        assert.equal(rows[0].login_evidence, evidence);
        assert.deepEqual(rows.slice(1).map(row => row.result), Array(3).fill("not_checked"));
    }
});

test("browser settings keep a separate profile even when the data directory changes", () => {
    const settings = resolveBrowserSettings({ LOCALAPPDATA: "fixture-appdata", HEARTS2LINE_HOME: "fixture-db" });
    assert.equal(settings.channel, "chrome");
    assert.equal(settings.profile, join(process.cwd(), "fixture-appdata", "Hearts2Line", "browser-profile"));
    const override = resolveBrowserSettings({ HEARTS2LINE_PROFILE: "named-profile", HEARTS2LINE_BROWSER: "msedge" });
    assert.equal(override.profile, join(process.cwd(), "named-profile"));
    assert.equal(override.channel, "msedge");
});

test("offline Chrome distinguishes loading, a ready activity card, and official login prompts", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ serviceWorkers: "block" });
        for (const [body, status, expected] of [
            ['<button>登录</button><main aria-busy="true"></main>', 200, "page_loading"],
            ['<button>登录</button><main>New list layout</main>', 200, "list_unrecognized"],
            ['<button>登录</button><main id="items" aria-busy="true"></main><script>setTimeout(() => {document.querySelector("#items").innerHTML="<div class=profile-content-post-list-_-item>sample</div>"}, 30)</script>', 200, null],
            ['<button>登录</button><main>Unauthorized</main>', 401, "login_required"],
            ['<main class="empty-module-view-_-description">仅供社区会员使用。</main>', 200, "community_members_only"],
            ['<article>仅供社区会员使用。</article>', 200, "list_unrecognized"],
            ['<dialog open><h1>请先登录</h1></dialog>', 200, "login_required"],
        ]) {
            await context.route("**/*", (route) => route.fulfill({ status, contentType: "text/html; charset=utf-8", body }));
            const page = await context.newPage();
            const wait = page.waitForSelector.bind(page);
            page.waitForSelector = (selector, options) => wait(selector, { ...options, timeout: 320 });
            try {
                assert.equal(await ensureSession(page, null), expected, body);
            } finally {
                await page.close();
                await context.unroute("**/*");
            }
        }
    } finally {
        await browser.close();
    }
});
