import assert from "node:assert/strict";
import { test } from "node:test";
import { collectRound, runRound } from "../src/hearts2line_sync.mjs";

const record = { body: "fictional activity" };

test("bounded round counts an edit separately from a duplicate and includes restricted skips", async () => {
    const results = [{ inserted: 1, updated: 0 }, { inserted: 0, updated: 1 }, { inserted: 0, updated: 0 }];
    let discoveries = 0;
    const rows = await runRound({}, null, "simulation", {
        checkSession: async () => null,
        discover: async () => ++discoveries === 4 ? { empty: true } :
            { record, scanned: 4, skipped: 2, restrictedSkipped: 1 },
        save: () => results.shift(),
        recordPauses: false,
    });
    assert.equal(discoveries, 4);
    assert.deepEqual(rows.map(row => [row.result, row.inserted, row.updated, row.duplicate, row.skipped]), [
        ["inserted", 1, 0, 0, 3], ["updated", 0, 1, 0, 3], ["duplicate", 0, 0, 1, 3], ["empty_list", 0, 0, 0, 0],
    ]);
});

test("background stops on an expired session, validation or rate limit without writing pause checkpoints", async () => {
    for (const reason of ["login_required", "account_verification", "rate_limited", "community_members_only"]) {
        let discovers = 0;
        let saved = 0;
        const rows = await runRound({}, null, "simulation", {
            checkSession: async () => reason === "login_required" ? reason : null,
            discover: async () => ++discovers === 1 ? { record } : { issue: reason },
            save: () => { saved++; return { inserted: 1, updated: 0 }; },
            recordPauses: false,
        });
        assert.equal(discovers, reason === "login_required" ? 0 : 2);
        assert.equal(saved, reason === "login_required" ? 0 : 1);
        assert.equal(rows.find(row => row.errors === 1).result, reason);
        assert.deepEqual(rows.slice(reason === "login_required" ? 1 : 2).map(row => row.result),
            (reason === "login_required" ? Array(3) : Array(2)).fill("not_checked"));
    }
});

test("an unrecognized Ian post list leaves three independent lists readable", async () => {
    let discoveries = 0;
    const rows = await runRound({}, null, "fixture", {
        checkSession: async () => "list_unrecognized",
        discover: async () => { discoveries++; return { empty: true }; },
        save: () => assert.fail("no fixture records to save"),
        recordPauses: false,
    });
    assert.equal(discoveries, 3);
    assert.deepEqual(rows.map(row => row.result), ["list_unrecognized", "empty_list", "empty_list", "empty_list"]);
});

test("rate-limit signal prevents a save even when a candidate was being read", async () => {
    let blocked = false;
    const rows = await runRound({}, null, "simulation", {
        checkSession: async () => null,
        discover: async () => { blocked = true; return { record }; },
        interrupt: () => blocked ? "rate_limited" : null,
        save: () => assert.fail("limited record must not be stored"),
        recordPauses: false,
    });
    assert.equal(rows[0].result, "rate_limited");
});

test("a later SQLite failure reports earlier success and leaves other lists unattempted", async () => {
    let saves = 0;
    const rows = await runRound({}, null, "simulation", {
        checkSession: async () => null,
        discover: async () => ({ record }),
        save: () => {
            if (++saves > 1) throw new Error("local failure");
            return { inserted: 1, updated: 0 };
        },
        recordPauses: false,
    });
    assert.deepEqual(rows.map(row => row.result), ["inserted", "local_write_failed", "not_checked", "not_checked"]);
    assert.equal(rows[0].inserted, 1);
    assert.equal(rows[1].errors, 1);
});

test("cloud collector returns only completed records and preserves pause and unchecked rows", async () => {
    let discoveries = 0;
    const result = await collectRound({}, {
        checkSession: async () => null,
        discover: async () => ++discoveries === 1 ? { record } : { issue: "login_required" },
    });
    assert.equal(discoveries, 2);
    assert.deepEqual(result.records, [{ member: "ian", kind: "post", ...record }]);
    assert.deepEqual(result.rows.map(row => row.result), ["duplicate", "login_required", "not_checked", "not_checked"]);
});

test("only selected lists participate in preflight and collection", async () => {
    for (const selected of [["stella:comment"], ["ian:comment","stella:post"]]) {
        const probes = [], visits = [];
        const rows = await runRound({}, null, null, { selected,
            checkSession: async (_, reader, t) => { probes.push(t.member + ":" + t.kind); },
            discover: async (_, id, kind) => { visits.push(kind); return {empty:true}; },
        });
        assert.deepEqual(probes, selected.slice(0,1));
        assert.deepEqual(visits, selected.map(key => key.split(":")[1]));
        assert.deepEqual(rows.filter(r=>r.result !== "not_selected").map(r=>r.member+":"+r.kind),selected);
    }
});
