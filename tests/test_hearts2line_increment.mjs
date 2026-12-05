import assert from "node:assert/strict";
import { test } from "node:test";
import { scanIncrement } from "../src/hearts2line_increment.mjs";

const post = (id, day, flags = {}) => ({
    record: {url: "https://weverse.io/hearts2hearts/artist/1-" + id, day: "2026-12-" + day, offset_minutes: 480}, ...flags
});
const read = (rows, checkpoint, kind = "post") => scanIncrement({
    open: async () => ({}), read: async index => rows[index] ? {batchEnd:index === rows.length - 1, ...rows[index]} : {end:true}
}, kind, checkpoint);

test("UTC+8 bootstrap includes every Dec 4 item and ignores a pinned old entry", async () => {
    const rows = [post(9,"02",{pinned:true}),post(8,"05"),post(7,"04"),post(6,"04"),post(4,"03"),post(3,"03")];
    for (const marker of [null, "post:1-999"]) {
        const first = await read(rows, marker);
        assert.equal(first.reason,"date_boundary");
        assert.equal(first.head,"post:1-8");
        assert.deepEqual(first.records,rows.slice(1,4).map(r=>r.record));
    }
    const second = await read([post(10,"06"),...rows],"post:1-8");
    assert.equal(second.reason,"checkpoint");
    assert.equal(second.records.length,2);
});

test("same parent replies are identified separately and the overlap is reread for edits", async () => {
    const rows = ["1-11","1-10","1-9"].map(id => {
        const r = post(1,"04");
        r.record.url += "/comment/1-2";
        r.record.independent_reply_id = id;
        return r;
    });
    const result = await read(rows,"reply:1-10","comment");
    assert.deepEqual(result.records,rows.slice(0,2).map(r=>r.record));
});

test("uncertain tail, interruption, budget, and shifted prefix never prove coverage", async () => {
    for (const stop of [{boundary:"tail_unverified"},{issue:"login_required"},{boundary:"page_budget"},{issue:"list_shifted",stop:true}]) {
        const result = await read([post(1,"04"),stop],null);
        assert.equal(result.reason,"incomplete");
        assert.equal(result.records.length,1);
    }
    const result = await read([post(4,"05"),post(3,"03"),post(2,"04"),{issue:"date_unverified"},{end:true}],null);
    assert.equal(result.records.length,2);
    assert.equal(result.reason,"incomplete");
});

test("browser scans a second rendered batch with independent level-one identities", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { createRequire } = await import("node:module");
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const { historyPage } = await import("../src/hearts2line_history.mjs");
    const browser = await chromium.launch({channel:"chrome", headless:true});
    try {
        const context = await browser.newContext({timezoneId:"Asia/Singapore", viewport:{width:800,height:400}});
        const days = ["02","05","04","04","03","03"];
        function date(i) { return "2026. 12. " + days[i] + ". 08:15"; }
        function card(i) {
            return '<div style="height:280px" class="profile-comment-item-_-wrap" data-pinned="' + (i===0) +
                '" onclick="location.href=\'/hearts2hearts/artist/1-50/comment/1-' + i + '\'">' +
                '<span class="profile-comment-item-content-_-name">Fixture</span>' +
                '<span class="profile-comment-item-content-_-date">' + date(i) + '</span>' +
                '<span class="profile-comment-item-content-_-text">Message ' + i + '</span></div>';
        }
        await context.route("**/*", async route => {
            const path = new URL(route.request().url()).pathname;
            const i = Number(path.split("-").at(-1));
            const html = path.endsWith("/profile/fixture") ?
                '<h2 class="profile-info-description-v2-_-profile_name">Fixture</h2>' +
                [0,1,2].map(card).join("") + '<script>onscroll=()=>{onscroll=null;document.body.insertAdjacentHTML("beforeend",'+
                JSON.stringify([3,4,5].map(card).join("")) + ')}</script>' :
                '<div class="sticky-reply-_-origin_comment"><a class="comment-item-header-profile-name-_-name">' +
                'Fixture<span class="comment-item-header-_-inline-badge"></span></a>' +
                '<span class="comment-item-header-_-time">' + date(i) + '</span>' +
                '<div class="comment-item-content-_-comment">Message ' + i + '</div>' +
                '<div class="comment-1-' + i + '-more-action-slot"></div></div>';
            await route.fulfill({contentType:"text/html; charset=utf-8",body:html});
        });
        const page = await context.newPage();
        await page.clock.setFixedTime(new Date("2026-12-06T12:00:00+08:00"));
        const reader = historyPage(page,"fixture",{navigate:async (tab,url)=>{await tab.goto(url);},gate:async()=>null},20,"comment",true);
        const result = await scanIncrement(reader,"comment",null);
        assert.equal(result.reason,"date_boundary");
        assert.equal(result.head,"comment:1-1");
        assert.deepEqual(result.records.map(record=>record.independent_comment_id),["1-1","1-2","1-3"]);
        assert.ok(reader.rendering.advances.length);
    } finally {
        await browser.close();
    }
});

test("outside cards preserve old-date evidence until a verified batch boundary", async () => {
    const oldA = post(8,"03"), oldB = post(7,"03");
    const result = await read([oldA, {skipped:"outside_type"}, oldB, {skipped:"outside_type", batchEnd:true},
        {boundary:"tail_unverified"}],null);
    assert.equal(result.reason,"date_boundary");
    assert.deepEqual(result.skipReasons,{outside_type:2});
});

test("an in-window card after two old cards is saved and disorder forces continued scanning", async () => {
    const later = post(6,"04");
    const result = await read([post(8,"03"), post(7,"03"), {...later,batchEnd:true},
        post(5,"02"), {...post(4,"01"),batchEnd:true}, {boundary:"page_budget"}],null);
    assert.deepEqual(result.records,[later.record]);
    assert.equal(result.reason,"incomplete");
    assert.equal(result.stop,"page_budget");
});

test("equal totals retain distinct reasons and the exact termination cause", async () => {
    const result = await read([{skipped:"outside_type"}, {issue:"unidentified_reply"},
        {issue:"date_unverified"}, {issue:"unidentified_reply"}, {boundary:"tail_unverified"}],null);
    assert.deepEqual(result.skipReasons,{outside_type:1, unidentified_reply:2, date_unverified:1});
    assert.equal(result.stop,"tail_unverified");
});
