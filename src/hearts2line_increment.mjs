import { HARD_PAUSES } from "./hearts2line_backfill.mjs";

const cutoff = "2026-12-03";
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

function listMinute(record) {
    if (Number.isInteger(record.list_minute)) return record.list_minute;
    const instant = Date.parse(record.instant);
    return Number.isFinite(instant) ? (Math.floor(instant / 60000) + 480) % 1440 : null;
}

export async function scanIncrement(io, kind, previous) {
    const records = [];
    let head = null, skipped = 0, gap = false, lastDay = null, lastMinute = null, oldId = null, ordered = true;
    const skipReasons = {};
    const cardOccurrences = new Map();
    let crossed = false, checkpointCandidate = false;
    function skip(cause, uncertain) {
        skipped++;
        skipReasons[cause] = (skipReasons[cause] || 0) + 1;
        if (uncertain) {
            gap = true;
            oldId = null;
            crossed = false;
        }
    }
    const finish = (reason, issue, stop = issue || reason) => ({
        records: records.map(record => cardOccurrences.get(record.card_key?.split(".")[0]) > 1
            ? { ...record, card_ambiguous: true } : record),
        skipped, head, reason, issue, stop, skipReasons,
    });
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
        let { record } = row;
        if (record?.card_key) {
            const key = record.card_key;
            const occurrence = (cardOccurrences.get(key) || 0) + 1;
            cardOccurrences.set(key, occurrence);
            record = { ...record, card_key: occurrence === 1 ? key : key + "." + occurrence };
            if (row.ambiguous) record.card_ambiguous = true;
        }
        const day = record && localDay(record);
        if (row.boundary || row.stop || HARD_PAUSES.has(row.issue)) {
            if (day && day >= cutoff) records.push(record);
            return finish("incomplete", row.issue, row.boundary || row.issue);
        }
        if (row.skipped || !record) {
            const cause = row.skipped || row.issue || "detail_unavailable";
            skip(cause, !["outside_type", "restricted", "post_password"].includes(cause));
        } else {
            const id = identity(kind, record);
            if (!day || (!id && !record.card_key)) {
                skip(!day ? "date_unverified" : "identity_unverified", true);
            } else {
                if (day >= cutoff) records.push(record);
                if (!row.pinned) {
                    const minute = listMinute(record);
                    if (lastDay && (day > lastDay || (day === lastDay && minute !== null &&
                        lastMinute !== null && minute > lastMinute))) ordered = false;
                    if (day !== lastDay || minute !== null) lastMinute = minute;
                    lastDay = day;
                    if (day >= cutoff) {
                        if (!row.ambiguous || !id) {
                            oldId = null;
                            crossed = false;
                        }
                        if (id && !row.ambiguous) {
                            head ??= id;
                            if (id === previous) checkpointCandidate = true;
                        }
                    } else if (id && !row.ambiguous) {
                        if (oldId && oldId !== id) crossed = true;
                        oldId = id;
                    }
                }
            }
        }
        if (row.batchEnd && ordered && !gap) {
            if (checkpointCandidate) return finish("checkpoint");
            if (crossed) return finish("date_boundary");
        }
    }
}
