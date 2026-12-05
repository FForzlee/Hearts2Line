import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { confirmedBoundary, growth, locateHint, readBoundedBatch } from "../src/hearts2line_backfill.mjs";

test("repeated and reordered batches do not advance the committed boundary", () => {
    assert.equal(growth(["newer", "edge"], ["newer", "edge"]), "no_batch_growth");
    assert.equal(growth(["newer", "edge"], ["newer", "edge", "newer", "edge"]), "repeat_batch");
    assert.equal(growth(["newer", "edge"], ["edge", "newer", "old"]), "batch_shifted");
    assert.equal(growth(["newer", "edge"], ["newer", "edge", "old"]), null);
    assert.equal(locateHint(["inserted", "newer", "edge", "old"], "edge"), 2);
    assert.equal(locateHint(["edge", "edge"], "edge"), -1);
    assert.equal(confirmedBoundary({ record: { url: "other" } }, "edge"), false);
    assert.equal(confirmedBoundary({ record: { url: "edge" } }, "edge"), true);
});

test("browser reload relocates the edge and continues beyond the first rendered batch", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore", viewport: { width: 700, height: 500 } });
        const profile = "/hearts2hearts/profile/fixture";
        const date = "2026. 11. 19. 08:15";
        const row = n => '<li class="profile-content-post-list-_-item" style="height:450px">'
            + '<time class="avatar-decorator-_-subtitle">' + date + '</time>'
            + '<div class="line-clamp-node-view-_-container">Fictional ' + n + '</div>'
            + '<div class="post-module-_-footer"><button onclick="location.href=\'/hearts2hearts/artist/1-'
            + n + '\'">comment</button></div></li>';
        let prepend = false;
        await context.route("https://weverse.io/**", async (route) => {
            const url = new URL(route.request().url());
            let body;
            if (url.pathname === profile) {
                const firstBatch = prepend ? [9, 1, 2] : [1, 2, 3];
                const second = prepend ? [3, 4, 5] : [4, 5];
                body = '<ul id="list">' + firstBatch.map(row).join("") + '</ul>'
                    + '<div id="sentinel">More</div><script>'
                    + 'new IntersectionObserver((entries, observer)=>{if(entries.some(e=>e.isIntersecting)){'
                    + 'observer.disconnect(); document.getElementById("list").insertAdjacentHTML("beforeend",'
                    + JSON.stringify(second.map(row).join("")) + ');}}).observe(document.getElementById("sentinel"))'
                    + '</script>';
            } else {
                body = '<div class="community-artist-postId-_-header">'
                    + '<a class="post-header-_-container" href="' + profile + '">'
                    + '<span class="avatar-decorator-_-subtitle">' + date + '</span></a></div>'
                    + '<div class="community-artist-postId-_-wrap_weverse_viewer">Fictional article</div>';
            }
            await route.fulfill({ contentType: "text/html;charset=UTF-8", body });
        });
        const io = { navigate: async (page, url) => { await page.goto(url); return null; }, gate: async () => null };
        let page = await context.newPage();
        const first = await readBoundedBatch(page, "fixture", "post", null, io);
        assert.equal(first.records.length, 3);
        await page.close();
        page = await context.newPage();
        prepend = true;
        const second = await readBoundedBatch(page, "fixture", "post", first.cursor, io);
        assert.equal(second.relocated, true);
        assert.equal(second.beyond, 1);
        assert.equal(second.records[0].url, first.cursor.edge);
        assert.match(second.cursor.edge, /\/1-4$/);
    } finally {
        await browser.close();
    }
});


test("two unanchored reply cards on the same thread remain separate counted gaps", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore" });
        const profile = "/hearts2hearts/profile/fixture";
        const thread = "/hearts2hearts/artist/1-900/comment/1-901";
        const day = "2026. 11. 19. 08:15";
        const card = (body) => '<div class="profile-comment-item-_-wrap" style="height:35px" onclick="location.href=\''
            + thread + '\'">'
            + '<span class="profile-comment-item-content-_-name">Fixture</span>'
            + '<span class="profile-comment-item-content-_-date">' + day + '</span>'
            + '<span class="profile-comment-item-content-_-text">' + body + '</span></div>';
        await context.route("https://weverse.io/**", (route) => {
            const url = new URL(route.request().url());
            const body = url.pathname === profile
                ? '<h2 class="profile-info-description-v2-_-profile_name">Fixture</h2>'
                    + ["Fictional reply A", "Fictional reply B", "Fictional parent"].map(card).join("")
                : '<div class="sticky-reply-_-origin_comment">'
                    + '<a class="comment-item-header-profile-name-_-name">Fixture'
                    + '<span class="comment-item-header-_-inline-badge"></span></a>'
                    + '<span class="comment-item-header-_-time">' + day + '</span>'
                    + '<div class="comment-item-content-_-comment">Fictional parent</div>'
                    + '<div class="comment-1-901-more-action-slot"></div></div>';
            return route.fulfill({ contentType: "text/html;charset=UTF-8", body });
        });
        const page = await context.newPage();
        const io = { navigate: async (page, url) => { await page.goto(url); return null; }, gate: async () => null };
        const batch = await readBoundedBatch(page, "fixture", "comment", null, io);
        assert.equal(batch.records.length, 1);
        assert.equal(batch.records[0].independent_comment_id, "1-901");
        assert.equal(batch.gaps.unidentified_reply, 2);
        assert.equal(batch.skipped, 2);
    } finally {
        await browser.close();
    }
});


