// Boundaries are UTC milliseconds. A card can describe a whole minute or day.
export function publicationWindow(record) {
    if (!record) return null;
    const day = /^\d{4}-\d{2}-\d{2}$/.test(record.day) && record.offset_minutes === 480
        ? Date.parse(record.day + "T00:00:00+08:00") : NaN;
    const instant = Date.parse(record.instant);
    if (Number.isFinite(instant) && !record.card_preview)
        return [instant, instant + 1];
    if (Number.isFinite(day) && Number.isInteger(record.list_minute)
        && record.list_minute >= 0 && record.list_minute < 1440) {
        const start = day + record.list_minute * 60000;
        return [start, start + 60000];
    }
    if (Number.isFinite(day)) return [day, day + 86400000];
    return null;
}

export async function scanCoverage(io, { cutoff, until, covered }) {
    const records = [];
    const skips = {};
    const occurrences = new Map();
    const contains = ([start, end]) => covered.some(([lo, hi]) => lo <= start && end <= hi);
    const skipDetail = window => window && (window[1] <= cutoff || contains(window));
    // If an existing interval reaches the cutoff, there is nothing to collect below its end.
    const bottom = covered.find(([lo, hi]) => lo <= cutoff && cutoff < hi)?.[1] ?? cutoff;
    let earliestUpper = Infinity, gap = false, ordered = true;
    let proof = until;
    const edge = new Set();
    function finish(reason, issue, stop = issue || reason) {
        const low = reason === "incomplete" ? (ordered ? proof : until) : Math.min(bottom, until);
        return {
            records: records.map(record => occurrences.get(record.card_key?.split(".")[0]) > 1
                ? { ...record, card_ambiguous: true } : record),
            reason, issue, stop, skipReasons: skips, skipped: Object.values(skips).reduce((a, b) => a + b, 0),
            coverage: low < until ? [[low, until]] : [],
        };
    }
    const opening = await io.open();
    if (opening.end) return finish("confirmed_end");
    if (opening.issue) return finish("incomplete", opening.issue);
    for (let index = 0; ; index++) {
        const row = await io.read(index, skipDetail).catch(() => ({ stop: true, issue: "detail_unavailable" }));
        if (row.end) return finish(gap || !ordered ? "incomplete" : "confirmed_end", undefined, "confirmed_end");
        let { record } = row;
        const recorded = publicationWindow(record);
        const window = row.window || recorded;
        // A skipped interior card has no record. Cards with uncertain or overlapping times are read in full.
        if (record && recorded && recorded[1] > cutoff && !contains(window)) {
            if (record.card_key) {
                const key = record.card_key;
                const count = (occurrences.get(key) || 0) + 1;
                occurrences.set(key, count);
                if (count > 1) record = { ...record, card_key: key + "." + count };
                if (row.ambiguous) record = { ...record, card_ambiguous: true };
            }
            records.push(record);
        }
        if (row.stop || row.boundary) return finish("incomplete", row.issue, row.boundary || row.issue);
        const cause = row.skipped || row.issue;
        if (cause) skips[cause] = (skips[cause] || 0) + 1;
        if (row.covered && contains(window)) skips.covered_interval = (skips.covered_interval || 0) + 1;
        if (cause !== "outside_type" && (!window || row.ambiguous || cause || (!recorded && !row.covered)
            || (recorded && (recorded[0] >= window[1] || recorded[1] <= window[0])))) gap = true;
        // Reaching the requested boundary and proving full coverage are separate decisions.
        // Anonymous cards below the boundary can still establish where to stop from their list fingerprints.
        if (!row.pinned && cause !== "outside_type") {
            if (!window || window[1] > bottom) {
                edge.clear();
            } else if (!cause) {
                const key = row.identity ? "event:" + row.identity : row.listKey ? "card:" + row.listKey : null;
                if (key) edge.add(key);
            }
        }
        if (!cause && window && !row.pinned) {
            if (window[0] >= earliestUpper) ordered = false;
            earliestUpper = Math.min(earliestUpper, window[1]);
        }
        if (row.batchEnd && edge.size >= 2)
            return gap || !ordered
                ? finish("incomplete", undefined, "boundary_unverified")
                : finish(bottom > cutoff ? "checkpoint" : "date_boundary");
        if (row.batchEnd && !gap && ordered) {
            if (earliestUpper > bottom) proof = Math.min(until, earliestUpper);
        }
    }
}
