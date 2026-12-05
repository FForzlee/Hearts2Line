import { HARD_PAUSES } from "./hearts2line_backfill.mjs";

const cutoff = "2026-12-04";
function localDay(record) {
    if (record.instant) {
        const millis = Date.parse(record.instant);
        return Number.isFinite(millis) ? new Date(millis + 8 * 3600000).toISOString().slice(0, 10) : null;
    }
    return record.offset_minutes === 480 && /^\d{4}-\d{2}-\d{2}$/.test(record.day) ? record.day : null;
}

function identity(kind, record) {
    let type = kind, id;
    if (kind === "post") id = /\/(\d+-\d+)$/.exec(record.url)?.[1];
    else if (record.independent_reply_id) { type = "reply"; id = record.independent_reply_id; }
    else id = record.independent_comment_id;
    return /^\d+-\d+$/.test(id) ? type + ":" + id : null;
}

export async function scanIncrement(io, kind, previous) {
    const records = [];
    let head = null, skipped = 0, gap = false, lastDay = null, oldId = null, ordered = true;
    const skipReasons = {};
    let crossed = false;
    function skip(cause, uncertain) {
        skipped++;
        skipReasons[cause] = (skipReasons[cause] || 0) + 1;
        if (uncertain) {
            gap = true;
            oldId = null;
            crossed = false;
        }
    }
    const finish = (reason, issue, stop = issue || reason) => ({ records, skipped, head, reason, issue, stop, skipReasons });
    const opening = await io.open();
    if (opening.end) return finish("confirmed_end");
    if (opening.issue) return finish("incomplete", opening.issue);
    for (let index = 0; ; index++) {
        let row;
        try {
            row = await io.read(index);
        } catch {
            return finish("incomplete", "detail_unavailable");
        }
        if (row.end) return finish(gap ? "incomplete" : "confirmed_end", undefined, "confirmed_end");
        if (row.boundary || row.stop || HARD_PAUSES.has(row.issue)) return finish("incomplete", row.issue, row.boundary || row.issue);
        if (row.skipped || !row.record) {
            const cause = row.skipped || row.issue || "detail_unavailable";
            skip(cause, !["outside_type", "restricted", "post_password"].includes(cause));
        } else {
            const day = localDay(row.record), id = identity(kind, row.record);
            if (!day || !id) {
                skip(!day ? "date_unverified" : "identity_unverified", true);
            } else {
                if (day >= cutoff) records.push(row.record);
                if (!row.pinned) {
                    if (lastDay && day > lastDay) ordered = false;
                    lastDay = day;
                }
                if (!row.pinned && !row.ambiguous) {
                    if (day >= cutoff) {
                        head ??= id;
                        oldId = null;
                        crossed = false;
                        if (ordered && id === previous) return finish(gap ? "incomplete" : "checkpoint", undefined, "checkpoint");
                    } else {
                        if (oldId && oldId !== id) crossed = true;
                        oldId = id;
                    }
                }
            }
        }
        if (row.batchEnd && ordered && crossed && !gap) return finish("date_boundary");
    }
}
