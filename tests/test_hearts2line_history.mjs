import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { runHistory } from "../src/hearts2line_history.mjs";

const origin = "https://weverse.io/hearts2hearts/artist/1-2/comment/";
function candidate(id, day, fields = {}) {
    return { record: { url: origin + id, author_id: "323e5fb7513e03f04089ed74409c5ba3",
        independent_comment_id: id, body: "fictional " + id, day, offset_minutes: 480, ...fields } };
}

async function usingDatabase(task) {
    const directory = await mkdtemp(join(tmpdir(), "hearts2line-history-test-"));
    const database = join(directory, "timeline.sqlite");
    const python = process.env.HEARTS2LINE_PYTHON || "python";
    const run = (script, args, input) => {
        const result = spawnSync(python, ["-B", script, ...args, "--database", database], {
            encoding: "utf-8", input: input === undefined ? undefined : JSON.stringify(input),
        });
        assert.equal(result.status, 0, result.stderr || String(result.error));
        return JSON.parse(result.stdout);
    };
    const bridge = (action, input={}) => run("src/hearts2line_history.py", [action], input);
    function reader(pages, end = false, member) {
        const offsets = pages.flat();
        return {
            open: async () => ({}),
            read: async index => offsets[index] || (end ? { end: true } : { boundary: "page_budget" }),
            state: () => bridge("state", member ? { member } : {}),
            save: body => bridge("commit", member ? { ...body, member } : body),
        };
    }
    try {
        await task(reader, () => run("src/hearts2line_backfill.py", ["inventory"]),
                   () => run("src/hearts2line_backfill.py", ["state"], { member: "ian", kind: "comment" }));
    } finally {
        await rm(directory, { recursive: true, force: true });
    }
}

const pinned = candidate("1-10", "2026-10-11");
const recent = candidate("1-20", "2026-12-02");
const sameDay = candidate("1-21", "2026-12-02");
const boundary = candidate("1-30", "2026-12-01", { instant: "2026-11-30T16:00:00Z" });
const before = candidate("1-31", "2026-12-01", { instant: "2026-11-30T15:59:59.999Z" });
const extra = candidate("1-40", "2026-12-02");
const outside = { skipped: "outside_type" };
const pages = [[pinned, recent, sameDay], [outside, boundary], [before]];

test("three rendered batches: pinned old card, reopen with a new top card, same-day and date boundary", async () => {
    await usingDatabase(async (reader, inventory, oldState) => {
        const first = await runHistory(reader(pages), { cards: 3, batch: 2 });
        assert.equal(first.inserted, 2);
        assert.equal(first.reason, "card_budget");
        assert.equal(first.cursor.edge, sameDay.record.url);
        assert.equal(first.cursor.complete, false);

        const expanded = [[extra, ...pages[0]], pages[1], pages[2]];
        const resumed = await runHistory(reader(expanded), { cards: 9, batch: 2 });
        assert.equal(resumed.relocated, true);
        assert.equal(resumed.inserted, 2);
        assert.equal(resumed.duplicate, 2);
        assert.equal(resumed.outsideDate, 2);
        assert.equal(resumed.outsideType, 1);
        assert.equal(resumed.cursor.edge, before.record.url);
        assert.deepEqual(resumed.cursor.inWindow, ["2026-12-01", "2026-12-02"]);
        assert.equal(resumed.cursor.complete, false);
        assert.equal(oldState().cursor, null);
        assert.deepEqual(inventory().map(row => row.id), ["1-20", "1-21", "1-30", "1-40"]);

        const repeated = await runHistory(reader(expanded, true), { cards: 9, batch: 2 });
        assert.equal(repeated.inserted, 0);
        assert.equal(repeated.edited, 0);
        assert.equal(repeated.duplicate, 4);
        assert.equal(repeated.reason, "date_boundary_confirmed");
        assert.equal(repeated.cursor.complete, true);
    });
});

test("missing official edge and access stop do not replace prior progress", async () => {
    await usingDatabase(async (reader, inventory) => {
        const first = await runHistory(reader(pages), { cards: 3, batch: 2 });
        const missing = await runHistory(reader([[extra, recent], [boundary], [before]]),
                                         { cards: 8, batch: 2 });
        assert.equal(missing.reason, "boundary_not_relocated");
        assert.equal(missing.commits, 0);
        assert.deepEqual(missing.cursor, first.cursor);
        let visits = 0;
        const blocked = reader([[extra, { issue: "community_members_only" }, sameDay]]);
        const access = await runHistory({ ...blocked, read: i => { visits++; return blocked.read(i); } },
                                        { cards: 5, batch: 2 });
        assert.equal(access.reason, "community_members_only");
        assert.equal(visits, 2);
        assert.deepEqual(access.cursor, first.cursor);
        assert.deepEqual(inventory().map(row => row.id), ["1-20", "1-21"]);
    });
});

test("unidentified replies are gaps, separate from out-of-type cards, and prevent completion", async () => {
    await usingDatabase(async reader => {
        const result = await runHistory(reader([pages[0], pages[1],
            [{ skipped: "reply_or_unmatched" }, before]], true), { cards: 10, batch: 2 });
        assert.equal(result.reason, "confirmed_end");
        assert.equal(result.outsideType, 1);
        assert.deepEqual(result.gaps, { unidentified_reply: 1 });
        assert.equal(result.cursor.complete, false);
        assert.deepEqual(result.cursor.gaps, result.gaps);
    });
});


test("a password dialog on an unchanged list URL is skipped and the next ordinary comment is read", {
    skip: !process.env.HEARTS2LINE_BROWSER_SMOKE,
}, async () => {
    const { createRequire } = await import("node:module");
    const { chromium } = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright");
    const { historyPage } = await import("../src/hearts2line_history.mjs");
    const { visibleGate } = await import("../src/hearts2line_sync.mjs");
    const browser = await chromium.launch({ channel: "chrome", headless: true });
    try {
        const context = await browser.newContext({ timezoneId: "Asia/Singapore" });
        const profile = "/hearts2hearts/profile/fixture";
        const thread = "/hearts2hearts/artist/1-900/comment/1-901";
        const day = "2026. 12. 02. 08:15";
        const card = (body, action) => '<div class="profile-comment-item-_-wrap" style="height:35px" onclick="' + action + '">'
            + '<span class="profile-comment-item-content-_-name">Fixture</span>'
            + '<span class="profile-comment-item-content-_-date">' + day + '</span>'
            + '<span class="profile-comment-item-content-_-text">' + body + '</span></div>';
        await context.route("**/*", route => {
            const path = new URL(route.request().url()).pathname;
            const html = path === profile
                ? '<h2 class="profile-info-description-v2-_-profile_name">Fixture</h2>'
                    + '<dialog id="password"><h2>Post password</h2></dialog>'
                    + card("Fictional password card", "document.querySelector('#password').showModal()")
                    + card("Ordinary comment", "location.href='" + thread + "'")
                : '<div class="sticky-reply-_-origin_comment">'
                    + '<a class="comment-item-header-profile-name-_-name">Fixture'
                    + '<span class="comment-item-header-_-inline-badge"></span></a>'
                    + '<span class="comment-item-header-_-time">' + day + '</span>'
                    + '<div class="comment-item-content-_-comment">Ordinary comment</div>'
                    + '<div class="comment-1-901-more-action-slot"></div></div>';
            return route.fulfill({contentType:"text/html; charset=utf-8", body:html});
        });
        const page = await context.newPage();
        let listOpens = 0;
        const live = historyPage(page, "fixture", {
            navigate: async (tab, url) => { listOpens++; await tab.goto(url); return null; },
            gate: visibleGate,
        }, 1);
        const batches = [];
        const result = await runHistory({ ...live, state: () => ({ cursor: null }),
            save: item => { batches.push(item); return { inserted: item.records.length, edited: 0, duplicate: 0 }; },
        }, { cards:2, batch:2 });
        assert.equal(listOpens, 2);
        assert.equal(result.passwordSkipped, 1);
        assert.equal(result.inserted, 1);
        assert.equal(result.errors, 0);
        assert.deepEqual(result.gaps, {});
        assert.deepEqual(batches[0].records.map(item => item.independent_comment_id), ["1-901"]);
    } finally {
        await browser.close();
    }
});


test("default and explicit Ian history share one SQLite checkpoint", async () => {
    await usingDatabase(async (reader, inventory) => {
        const implicit = reader([[recent]]);
        const old = await runHistory(implicit, { cards:1, batch:1 });
        const record = candidate("1-55", "2026-12-01", { author_id: "323e5fb7513e03f04089ed74409c5ba3" });
        const ian = reader([[recent, record]], false, "ian");
        assert.deepEqual(ian.state().cursor, old.cursor);
        assert.equal((await runHistory(ian, { cards:2, batch:2 })).inserted, 1);
        const replay = await runHistory(ian, { cards:2, batch:2 });
        assert.equal(replay.inserted, 0);
        assert.equal(replay.duplicate, 2);
        assert.deepEqual(implicit.state().cursor, ian.state().cursor);
        assert.deepEqual(inventory().map(row => [row.member, row.id]), [["ian", "1-20"], ["ian", "1-55"]]);
    });
});
