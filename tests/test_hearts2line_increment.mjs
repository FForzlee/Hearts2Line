import assert from "node:assert/strict";
import { test } from "node:test";
import { scanIncrement } from "../src/hearts2line_increment.mjs";

const post = (id, day, flags = {}) => ({
    record: {url: "https://weverse.io/hearts2hearts/artist/1-" + id, day: "2026-12-" + day, offset_minutes: 480}, ...flags
});
const read = (rows, checkpoint, kind = "post") => scanIncrement({
    open: async () => ({}), read: async index => rows[index] ? {batchEnd:index === rows.length - 1, ...rows[index]} : {end:true}
}, kind, checkpoint);

test("UTC+8 bootstrap includes Dec 3 and ignores a pinned old entry", async () => {
    const rows = [post(9,"01",{pinned:true}),post(8,"05"),post(7,"03"),post(6,"03"),post(4,"02"),post(3,"02")];
    for (const marker of [null, "post:1-999"]) {
        const first = await read(rows, marker);
        assert.equal(first.reason,"date_boundary");
        assert.equal(first.head,"post:1-8");
        assert.deepEqual(first.records,rows.slice(1,4).map(r=>r.record));
    }
    const second = await read([post(10,"06"),...rows],"post:1-8");
    assert.equal(second.reason,"checkpoint");
    assert.deepEqual(second.records, [post(10,"06"), ...rows.slice(1,4)].map(r => r.record));
});

test("reply publication time places both ends of Dec 3 inside the UTC+8 window", async () => {
    const reply = (id, instant) => ({
        record: {
            url: "https://weverse.io/hearts2hearts/fanpost/1-2/comment/1-3",
            independent_reply_id: "1-" + id, instant,
        },
    });
    const rows = [
        reply(8, "2026-12-03T23:59:00+08:00"),
        reply(7, "2026-12-03T00:00:00+08:00"),
        reply(6, "2026-12-02T16:00:00Z"),
        reply(5, "2026-12-02T23:59:00+08:00"),
        reply(4, "2026-12-02T15:58:00Z"),
    ];
    const result = await read(rows, null, "comment");
    assert.equal(result.reason, "date_boundary");
    assert.deepEqual(result.records, rows.slice(0, 3).map(row => row.record));
});

test("same parent replies are identified separately and the overlap is reread for edits", async () => {
    const rows = ["1-11","1-10","1-9"].map(id => {
        const r = post(1,"04");
        r.record.url += "/comment/1-2";
        r.record.independent_reply_id = id;
        return r;
    });
    const result = await read(rows,"reply:1-10","comment");
    assert.deepEqual(result.records,rows.map(r=>r.record));
});

test("an overlap in the middle or at the end stops only after the loaded batch", async () => {
    const a = post(10,"05"), checkpoint = post(9,"05"), b = post(11,"05");
    for (const batch of [[a, checkpoint, b], [a, b, checkpoint]]) {
        const result = await read([...batch.slice(0, 2), {...batch[2], batchEnd:true},
            {boundary:"page_budget"}], "post:1-9");
        assert.deepEqual(result.records, batch.map(row => row.record));
        assert.equal(result.reason, "checkpoint");
        assert.equal(result.stop, "checkpoint");
        assert.equal(result.head, "post:1-10");
    }
});

test("later same-day activity exposes disorder after a checkpoint and scanning reaches the limit", async () => {
    const timed = (id, time, batchEnd = false) => ({
        record: {...post(id,"05").record, instant:"2026-12-05T" + time + ":00+08:00"}, batchEnd,
    });
    const rows = [timed(10,"12:00"), timed(9,"11:00"), timed(11,"11:30",true),
        timed(8,"10:00",true), {boundary:"page_budget"}];
    rows[2].record = {...post(11,"05").record, list_minute: 11 * 60 + 30};
    const result = await read(rows, "post:1-9");
    assert.deepEqual(result.records, rows.slice(0, 4).map(row => row.record));
    assert.equal(result.reason, "incomplete");
    assert.equal(result.stop, "page_budget");
});

test("uncertain tail, interruption, budget, and shifted prefix never prove coverage", async () => {
    for (const stop of [{boundary:"tail_unverified"},{issue:"login_required"},{boundary:"page_budget"},{issue:"list_shifted",stop:true}]) {
        const result = await read([post(1,"04"),stop],null);
        assert.equal(result.reason,"incomplete");
        assert.equal(result.records.length,1);
    }
    const result = await read([post(4,"05"),post(3,"02"),post(2,"04"),{issue:"date_unverified"},{end:true}],null);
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
        const days = ["01","05","04","03","02","02"];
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
        const overlap = await scanIncrement(
            historyPage(page,"fixture",{navigate:async (tab,url)=>{await tab.goto(url);},gate:async()=>null},
                20,"comment",true), "comment", "comment:1-1");
        assert.equal(overlap.stop, "checkpoint");
        assert.deepEqual(overlap.records.map(record => record.independent_comment_id), ["1-1", "1-2"]);
    } finally {
        await browser.close();
    }
});

test("outside cards preserve old-date evidence until a verified batch boundary", async () => {
    const oldA = post(8,"02"), oldB = post(7,"02");
    const result = await read([oldA, {skipped:"outside_type"}, oldB, {skipped:"outside_type", batchEnd:true},
        {boundary:"tail_unverified"}],null);
    assert.equal(result.reason,"date_boundary");
    assert.deepEqual(result.skipReasons,{outside_type:2});
});

test("an in-window card after two old cards is saved and disorder forces continued scanning", async () => {
    const later = post(6,"03");
    const result = await read([post(8,"02"), post(7,"02"), {...later,batchEnd:true},
        post(5,"01"), {...post(4,"01"),batchEnd:true}, {boundary:"page_budget"}],null);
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

test("identical visible replies without child IDs keep separate repeatable observation keys", async () => {
    const record = { day:"2026-12-05", offset_minutes:480, card_key:"a".repeat(64), body:"same" };
    const rows = [{record}, {record}];
    const first = await read(rows, null, "comment");
    assert.equal(first.records.length, 2);
    assert.notEqual(first.records[0].card_key, first.records[1].card_key);
    assert.deepEqual((await read(rows, null, "comment")).records, first.records);
    assert.equal(first.head, null);
});

test("delayed Stella comments with no Dec 3 activity and password dialog followed by two dated posts", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { createRequire } = await import("node:module");
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT);
    const { historyPage } = await import("../src/hearts2line_history.mjs");
    const { visibleGate } = await import("../src/hearts2line_sync.mjs");
    const browser = await chromium.launch({channel:"chrome", headless:true});
    try {
        const context = await browser.newContext({timezoneId:"Asia/Singapore", serviceWorkers:"block"});
        const page = await context.newPage();
        await page.clock.setFixedTime(new Date("2026-12-06T12:00:00+08:00"));
        let navigations = 0;
        const io = {gate:visibleGate, navigate:async (tab,url) => {navigations++; await tab.goto(url);}};
        const comments = [1,2].map(n => '<div class="profile-comment-item-_-wrap"><a href="/hearts2hearts/artist/1-10/comment/1-20?anchor=2-'+n+'">link</a>'
            + '<span class="profile-comment-item-content-_-date">2026. 12. 02. 09:15</span>'
            + '<span class="profile-comment-item-content-_-name">Stella</span>'
            + '<span class="profile-comment-item-content-_-text">reply '+n+'</span></div>').join("");
        const posts = '<dialog id="lock"><h2>Post password</h2></dialog>'
            + '<div class="profile-content-post-list-_-item"><div class="post-module-_-footer">'
            + '<button onclick="document.getElementById(&quot;lock&quot;).showModal()">Comments</button></div></div>'
            + [1,2].map(n => '<div class="profile-content-post-list-_-item"><a href="/hearts2hearts/artist/2-'+n+'">link</a>'
                + '<span class="secret_post">locked</span><span class="avatar-decorator-_-subtitle">2026. 12. 02. 09:1'+(5-n)+'</span></div>').join("");
        await context.route("**/*", route => route.fulfill({contentType:"text/html; charset=utf-8",
            body:new URL(route.request().url()).search ? '<h2 class="profile-info-description-v2-_-profile_name">Stella</h2>'
                + '<script>setTimeout(()=>document.body.insertAdjacentHTML("beforeend",'+JSON.stringify(comments)+'),9000)</script>' : posts}));
        for (const kind of ["comment","post"]) {
            const result = await scanIncrement(historyPage(page,"fixture",io,20,kind,true),kind,null);
            assert.equal(result.reason,"date_boundary",JSON.stringify({kind, result}));
            assert.equal(result.records.length,0);
            if (kind === "post") assert.equal(result.skipReasons.post_password,1);
        }
        assert.equal(navigations,2);
    } finally { await browser.close(); }
});

test("a blank profile stays incomplete after one retry; an access gate stops immediately", async () => {
    const { historyPage } = await import("../src/hearts2line_history.mjs");
    const absent = {filter(){return this;}, first(){return this;}, async count(){return 0;},
        async waitFor(){throw Error("fixture timeout");}};
    const page = {locator:()=>absent};
    for (const gate of [null,"rate_limited"]) {
        let visits = 0;
        const reader = historyPage(page,"fixture",{navigate:async()=>{visits++;},gate:async()=>gate},20,"comment",true);
        const result = await scanIncrement(reader,"comment",null);
        assert.equal(result.reason,"incomplete");
        assert.equal(result.stop,gate || "list_first_timeout");
        assert.equal(visits,gate ? 1 : 2);
        assert.equal(result.head,null);
    }
});
