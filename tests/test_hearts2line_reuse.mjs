import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createRequire} from 'node:module';
import {mkdtemp, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import {spawnSync} from 'node:child_process';
import {historyPage} from '../src/hearts2line_history.mjs';
import {scanIncrement} from '../src/hearts2line_increment.mjs';
import {createCollectionBudget, visibleGate} from '../src/hearts2line_sync.mjs';
import {activityCards, activityUrl, readActivityCard} from '../src/hearts2line_rendered.mjs';

const member = '323e5fb7513e03f04089ed74409c5ba3';
const profile = '/hearts2hearts/profile/' + member;
const thread = '/hearts2hearts/artist/1-1/comment/1-2';
const timestamp = '2026. 12. 05. 10:00';
const instant = '2026-12-05T10:00:00+08:00';
const python = process.env.HEARTS2LINE_PYTHON || 'python';

function bridge(action, db, input = {}) {
    const result = spawnSync(python, ['-B', resolve('tests/fixture_archive_bridge.py'), action, db], {
        input: JSON.stringify(input), encoding: 'utf8', env: {...process.env, PYTHONPATH: resolve('src')},
    });
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout);
}

test('offline reply rounds reuse A and independently ingest B, including shared-thread fallback', async () => {
    const {chromium} = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || 'playwright');
    const browser = await chromium.launch({channel:'chrome', headless:true});
    const directory = await mkdtemp(join(tmpdir(), 'h2l-fixture-'));
    try {
        const context = await browser.newContext({timezoneId:'Asia/Singapore', serviceWorkers:'block'});
        const page = await context.newPage();
        await page.clock.setFixedTime(new Date('2026-12-06T12:00:00+08:00'));
        let cards = [], detailId = '2-1', detailBody = 'Same fictional reply', details = 0;
        const card = (id, anchored, body = 'Same fictional reply') =>
            `<div class="profile-comment-item-_-wrap" style="height:45px" onclick="location.href='${thread}'">
             <a href="${thread}${anchored ? '?anchor=' + id : ''}">thread</a>
             <span class="profile-comment-item-content-_-name">Fixture</span>
             <time class="profile-comment-item-content-_-date" datetime="${instant}">${timestamp}</time>
             <span class="profile-comment-item-content-_-text">${body}</span>
             <span class="profile-comment-item-parent-_-text">Fictional parent</span></div>`;
        const detail = (id, body = 'Same fictional reply') => `<dialog open>
          <div class="sticky-reply-_-origin_comment"><a class="comment-item-header-profile-name-_-name">Parent</a>
          <div class="comment-item-content-_-comment">Fictional parent</div>
          <div class="comment-1-2-more-action-slot"></div></div>
          <div><a class="comment-item-header-profile-name-_-name" href="${profile}">Fixture</a>
          <time class="comment-item-header-_-time" datetime="${instant}">${timestamp}</time>
          <div class="comment-item-content-_-comment">${body}</div>
          <div class="comment-${id}-more-action-slot"></div></div></dialog>`;
        await context.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.origin !== 'https://weverse.io') return route.abort();
            const isProfile = url.pathname === profile;
            if (!isProfile) details++;
            return route.fulfill({contentType:'text/html; charset=utf-8', body: isProfile
                ? `<h2 class="profile-info-description-v2-_-profile_name">Fixture</h2><main class="profile-member-id-_-tabpanel">${cards.join('')}<p>No more comments</p></main>`
                : detail(detailId, detailBody)});
        });
        const scan = (archive, previous = null, budget = null) => scanIncrement(historyPage(page, member, {
            archive, member:'ian', budget, gate:visibleGate,
            navigate:async (tab, url) => {await tab.goto(url); return visibleGate(tab, true);},
        }, 20, 'comment', true), 'comment', previous);
        for (const [anchoredB, withCheckpoint] of [[true,false], [false,false], [true,true], [false,true]]) {
            const db = join(directory, `${anchoredB ? 'direct' : 'shared'}${withCheckpoint ? '-checkpoint' : ''}.sqlite`);
            cards = [card('2-1', false)]; detailId = '2-1'; details = 0;
            const first = await scan({});
            assert.equal(details, 1);
            assert.equal(first.records[0].independent_reply_id, '2-1');
            bridge('save', db, first.records);
            const archive = bridge('archive', db);
            assert.equal(archive['ian:reply:2-1'].complete, true);
            cards = [card('2-1', true), card('2-2', anchoredB)]; detailId = '2-2'; details = 0;
            assert.equal(first.head, 'reply:2-1');
            const second = await scan(archive, withCheckpoint ? first.head : null);
            if (withCheckpoint) assert.equal(second.reason, 'checkpoint');
            assert.equal(details, anchoredB ? 0 : 1);
            assert.equal(second.records[0].archive_reuse, true);
            assert.equal(second.records[1].independent_reply_id, '2-2');
            bridge('save', db, second.records);
            assert.deepEqual(bridge('ids', db), [['reply','2-1'],['reply','2-2']]);
            console.log(`fixture ${anchoredB ? 'direct' : 'shared'}: first details=1, second details=${details}`);
        }
        const db = join(directory, 'direct.sqlite');
        cards = [card('2-3', true, 'Earlier new reply'), card('2-1', true), card('2-4', true, 'Later new reply')];
        details = 0;
        const middle = await scan(bridge('archive', db));
        assert.equal(middle.records[1].archive_reuse, true);
        assert.equal(middle.records[2].independent_reply_id, '2-4');
        assert.equal(details, 0);
        bridge('incomplete', db);
        cards = [card('2-1', true)]; detailId = '2-1'; details = 0;
        const incomplete = await scan(bridge('archive', db));
        assert.equal(details, 1);
        assert.equal(incomplete.records[0].archive_reuse, undefined);
        bridge('save', db, incomplete.records);
        cards = [card('2-1', true, 'Changed fictional reply')]; details = 0;
        detailBody = 'Changed fictional reply';
        const changed = await scan(bridge('archive', db));
        assert.equal(details, 1);
        assert.notEqual(changed.records[0]?.archive_reuse, true);
        bridge('save', db, changed.records);
        assert.equal(bridge('body', db), 'Changed fictional reply');
        console.log('fixture incomplete=1 detail, changed=1 detail');
        detailBody = 'Same fictional reply';
        cards = [card('2-1', false), card('2-2', false, 'Another fictional reply')];
        detailId = '2-1'; details = 0;
        const budget = createCollectionBudget({pages:2, details:1});
        const limited = await scan({}, null, budget);
        assert.equal(details, 1);
        assert.equal(limited.issue, 'detail_budget_exhausted');
        assert.equal(limited.records.length, 1);
        assert.equal(budget.used.details, 1);
    } finally {
        await browser.close();
        await rm(directory, {recursive:true, force:true});
    }
});

test('post and first-level comment reuse require their own identities and visible text', async () => {
    const {chromium} = createRequire(import.meta.url)(process.env.HEARTS2LINE_PLAYWRIGHT || 'playwright');
    const browser = await chromium.launch({channel:'chrome', headless:true});
    try {
        const context = await browser.newContext({timezoneId:'Asia/Singapore', serviceWorkers:'block'});
        const page = await context.newPage();
        await page.clock.setFixedTime(new Date('2026-12-06T12:00:00+08:00'));
        let kind = 'post', changed = false, details = 0;
        const post = '/hearts2hearts/artist/1-1';
        const source = () => kind === 'post'
            ? `<div class="profile-content-post-list-_-item"><a href="${post}">post</a>
               <time class="avatar-decorator-_-subtitle" datetime="${instant}">${timestamp}</time>
               <span class="line-clamp-node-view-_-container">${changed ? 'Changed' : 'Fictional'}</span>
               <div class="post-module-_-footer"><button onclick="location.href='${post}'">Comments</button></div></div>`
            : `<h2 class="profile-info-description-v2-_-profile_name">Fixture</h2>
               <div class="profile-comment-item-_-wrap" data-event-kind="comment" data-comment-id="1-2" style="height:45px" onclick="location.href='${thread}'">
               <a href="${thread}">thread</a><span class="profile-comment-item-content-_-name">Fixture</span>
               <time class="profile-comment-item-content-_-date" datetime="${instant}">${timestamp}</time>
               <span class="profile-comment-item-content-_-text">${changed ? 'Changed' : 'Fictional'}</span>
               <span class="profile-comment-item-parent-_-text">Root</span></div>`;
        await context.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.origin !== 'https://weverse.io') return route.abort();
            const list = url.pathname === profile;
            if (!list) details++;
            return route.fulfill({contentType:'text/html; charset=utf-8', body:list ? source() : '<p>Fictional detail</p>'});
        });
        const archive = {
            'ian:post:1-1': {complete:true, body:'Fictional', url:'https://weverse.io'+post, day:'2026-12-05', instant},
            'ian:comment:1-2': {complete:true, body:'Fictional', url:'https://weverse.io'+thread, day:'2026-12-05', instant, parent:'Root'},
        };
        for (kind of ['post','comment']) {
            changed = false; details = 0;
            await page.goto(activityUrl(member, kind));
            let result = await readActivityCard(page, activityCards(page,kind).first(), kind, member, visibleGate, true, {archive,member:'ian'});
            assert.equal(result.record.archive_reuse, true);
            assert.equal(details, 0);
            changed = true;
            await page.goto(activityUrl(member, kind));
            result = await readActivityCard(page, activityCards(page,kind).first(), kind, member, visibleGate, true, {archive,member:'ian'});
            assert.equal(details, 1);
            assert.notEqual(result.record?.archive_reuse, true);
        }
    } finally { await browser.close(); }
});
