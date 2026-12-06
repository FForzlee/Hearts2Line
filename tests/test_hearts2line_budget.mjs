import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createCollectionBudget, collectRound} from '../src/hearts2line_sync.mjs';
import {openNext} from '../src/hearts2line_backfill.mjs';

test('shared budget stops the next action across selected lists', async () => {
    for (const field of ['pages', 'details']) {
        const budget = createCollectionBudget({pages:2, details:2});
        let actions = 0, list = 0;
        const result = await collectRound({}, {checkSession:async()=>null,
            discover:async()=>{
                list++;
                const wanted = list === 1 ? 1 : 2;
                for (let i=0;i<wanted;i++) {
                    if (!budget.take(field)) return {issue:field === 'pages' ? 'page_budget_exhausted' : 'detail_budget_exhausted'};
                    actions++;
                }
                return {empty:true};
            }});
        assert.equal(actions, 2);
        assert.equal(list, 2);
        assert.equal(result.rows[1].result, field === 'pages' ? 'page_budget_exhausted' : 'detail_budget_exhausted');
        assert.deepEqual(result.rows.slice(2).map(row=>row.result), ['not_checked','not_checked']);
    }
});

test('scroll is charged before it happens and exact exhaustion can still finish', async () => {
    const budget = createCollectionBudget({pages:1, details:0});
    let scrolls=0;
    const cards = {nth(){return {evaluate:async()=>scrolls++}}, evaluateAll:async()=>[['new']]};
    const page = {locator:()=>cards, waitForFunction:async()=>{}};
    const io={budget, gate:async()=>null};
    const first=await openNext(page,'comment',['old'],io);
    assert.equal(scrolls,1);
    assert.notEqual(first.issue,'page_budget_exhausted');
    assert.equal((await openNext(page,'comment',['old'],io)).issue,'page_budget_exhausted');
    assert.equal(scrolls,1);
});
