import { createHash } from "node:crypto";
import { activityCards, activityUrl, cardHints, readActivityCard } from "./hearts2line_rendered.mjs";

const RULES = {
    post: { initial: 3, next: 8 },
    comment: { initial: 5, next: 20 },
};
export const HARD_PAUSES = new Set(["login_required", "account_verification", "rate_limited", "access_restricted", "community_members_only", "page_budget_exhausted", "detail_budget_exhausted"]);
const hash = (item) => createHash("sha256").update(JSON.stringify(item)).digest("hex");
const samePrefix = (before, after) => before.every((hint, index) => hint === after[index]);

export function locateHint(hints, hint) {
    const first = hints.indexOf(hint);
    return first >= 0 && hints.lastIndexOf(hint) === first ? first : -1;
}

export function growth(before, after) {
    if (!samePrefix(before, after)) return "batch_shifted";
    if (after.length <= before.length) return "no_batch_growth";
    const known = new Set(before);
    return after.slice(before.length).every(hint => known.has(hint)) ? "repeat_batch" : null;
}

export function confirmedBoundary(outcome, edge) {
    return outcome?.record?.url === edge;
}

export async function snapshot(page, kind) {
    return (await cardHints(activityCards(page, kind), kind)).map(hash);
}

export async function openInitial(page, member, kind, io) {
    const issue = await io.navigate(page, activityUrl(member, kind), true);
    if (issue) return { issue };
    try {
        await activityCards(page, kind).first().waitFor({ state: "visible", timeout: 8500 });
    } catch {
        return { issue: await io.gate(page, true) || "list_unrecognized" };
    }
    const hints = await snapshot(page, kind);
    return hints.length ? { hints } : { issue: "list_unrecognized" };
}

export async function openNext(page, kind, before, io) {
    if (io.budget && !io.budget.take('pages')) return {issue: 'page_budget_exhausted'};
    const cards = activityCards(page, kind);
    // Reaching the last rendered card triggers the site's own infinite scroll.
    await cards.nth(before.length - 1).evaluate((node) => {
        node.scrollIntoView({ block: "end" });
        const bottom = document.scrollingElement;
        if (bottom) bottom.scrollTop = bottom.scrollHeight;
    }).catch(() => {});
    await page.waitForFunction(({ selector, size }) => document.querySelectorAll(selector).length > size, {
        selector: kind === "post" ? '[class~="profile-content-post-list-_-item"]'
            : '[class~="profile-comment-item-_-wrap"]',
        size: before.length,
    }, { timeout: 7500 }).catch(() => {});
    const issue = await io.gate(page, true);
    if (issue) return { issue };
    const hints = await snapshot(page, kind);
    const failed = growth(before, hints);
    return failed ? { issue: failed } : { hints };
}

async function readHint(page, member, kind, hint, io, expectNext = false) {
    let first = await openInitial(page, member, kind, io);
    if (first.issue === "list_unrecognized") first = await openInitial(page, member, kind, io);
    if (first.issue) return first;
    let hints = first.hints;
    if (!hints.includes(hint) && expectNext) {
        const next = await openNext(page, kind, hints, io);
        if (next.issue) return next;
        hints = next.hints;
    }
    const index = locateHint(hints, hint);
    if (index < 0) return { issue: hints.includes(hint) ? "ambiguous_card" : "card_moved" };
    // The index is used only for this DOM snapshot, never as stored progress.
    return readActivityCard(page, activityCards(page, kind).nth(index), kind, member, io.gate)
        .catch(() => ({ issue: "detail_unavailable" }));
}

function gapKind(kind, outcome) {
    if (outcome.skipped === "restricted" || outcome.issue === "post_password") return "restricted";
    if (kind === "comment" && outcome.skipped === "reply_or_unmatched") return "unidentified_reply";
    return outcome.skipped || outcome.issue;
}

export async function readBoundedBatch(page, member, kind, cursor, io, minDay = null) {
    const rule = RULES[kind];
    const first = await openInitial(page, member, kind, io);
    const gaps = {};
    const stats = { scanned: 0, initialCards: first.hints?.length || 0, newCards: 0, beyond: 0, skipped: 0,
        reason: "card_budget", repeatedCards: 0, outsideType: 0, gaps };
    const pause = (issue) => ({ ...stats, issue });
    if (first.issue) return pause(first.issue);

    const records = new Map();
    let candidates, earlier = [];
    const scannedHints = new Set();
    if (!cursor) {
        candidates = first.hints.slice(-rule.initial).map(hint => ({ hint, beyond: false }));
        if (kind === "comment") {
            earlier = first.hints.slice(Math.max(0, first.hints.length - 20), Math.max(0, first.hints.length - rule.initial))
                .reverse().map(hint => ({ hint, beyond: false, fallback: true }));
        }
    } else {
        const more = await openNext(page, kind, first.hints, io);
        if (more.issue) return pause(more.issue);
        const position = locateHint(more.hints, cursor.hint);
        if (position < 0) return pause("boundary_not_relocated");
        const edge = await readHint(page, member, kind, cursor.hint, io, position >= first.hints.length);
        if (HARD_PAUSES.has(edge.issue)) return pause(edge.issue);
        if (!confirmedBoundary(edge, cursor.edge)) return pause("boundary_not_relocated");
        records.set(edge.record.url, { record: edge.record, hint: cursor.hint });
        stats.relocated = true;
        stats.newCards = more.hints.length - first.hints.length;
        let start = position + 1;
        for (const hint of cursor.overlap || []) {
            if (more.hints[start] !== hint || locateHint(more.hints, hint) < 0) break;
            start++;
        }
        stats.priorGapCardsMatched = start - position - 1;
        candidates = more.hints.slice(start, start + rule.next)
            .map((hint, index) => ({ hint, beyond: start + index >= first.hints.length }));
    }

    for (const { hint, beyond, fallback } of [...candidates, ...earlier]) {
        if (fallback && records.size) break;
        scannedHints.add(hint);
        const outcome = await readHint(page, member, kind, hint, io, beyond);
        stats.scanned++;
        if (HARD_PAUSES.has(outcome.issue)) return pause(outcome.issue);
        if (outcome.record) {
            if (minDay && outcome.record.day < minDay) {
                stats.reason = "date_boundary";
                break;
            }
            if (records.has(outcome.record.url)) {
                stats.skipped++;
                stats.repeatedCards++;
                continue;
            }
            records.set(outcome.record.url, { record: outcome.record, hint });
            if (beyond) {
                stats.beyond++;
                stats.reason = "sample_boundary";
                break;
            }
        } else {
            const gap = gapKind(kind, outcome) || "unclassified";
            stats.skipped++;
            if (gap === "outside_type") stats.outsideType++;
            else gaps[gap] = (gaps[gap] || 0) + 1;
        }
    }
    if (!records.size) return pause(gaps.restricted ? "restricted_without_boundary" : "no_verified_boundary");
    if (cursor && !stats.beyond && stats.reason !== "date_boundary") return pause("card_budget_without_new_batch_event");
    const rows = [...records.values()];
    const edge = rows.at(-1);
    const checkpoint = {
        head: cursor?.head || rows[0].record.url,
        edge: edge.record.url,
        hint: edge.hint,
        phase: cursor ? 2 : 1,
        ...(!cursor ? { overlap: first.hints.slice(locateHint(first.hints, edge.hint) + 1)
            .filter(hint => scannedHints.has(hint)) } : {}),
        ...(cursor ? { initial: cursor } : {}),
    };
    return { ...stats, cursor: checkpoint, records: rows.map(row => row.record) };
}

export async function runBounded(page, targets, mode, io, minDay = null) {
    const report = [];
    let sharedGate;
    for (const target of targets) {
        const { member, id, kind } = target;
        const stored = io.bridge("state", { member, kind }).cursor;
        const replay = mode === "replay";
        if (mode === "resume" && stored?.phase !== 1 || mode === "first" && stored || replay && stored?.phase !== 2) {
            report.push({ member, kind, issue: "unexpected_checkpoint" });
            continue;
        }
        const boundary = replay ? stored.initial : stored;
        const read = (start) => readBoundedBatch(page, id, kind, start, io, minDay).catch(
            () => ({ issue: "detail_unavailable", gaps: {} }),
        );
        let outcome;
        if (sharedGate) {
            outcome = { issue: sharedGate, gaps: {} };
        } else if (replay) {
            const initial = await read(null);
            if (initial.issue || initial.cursor.head !== boundary.head || initial.cursor.edge !== boundary.edge) {
                const unverified = Object.keys(initial.gaps || {})
                    .some(reason => ["list_unrecognized", "page_mismatch", "body_not_found", "detail_unavailable"].includes(reason));
                outcome = { issue: initial.issue || (unverified ? "replay_window_incomplete" : "interval_changed"),
                    gaps: initial.gaps };
            } else {
                outcome = await read(boundary);
                if (!outcome.issue) {
                    const merged = new Map([...initial.records, ...outcome.records]
                        .map(record => [record.url, record]));
                    outcome = { ...outcome, records: [...merged.values()],
                        replayedInitialCards: initial.scanned, replayedInitialSkipped: initial.skipped,
                        replayedInitialGaps: initial.gaps, replayedInitialOutside: initial.outsideType };
                }
            }
        } else {
            outcome = await read(boundary);
        }
        const { records, cursor, ...stats } = outcome;
        if (outcome.issue || replay && cursor.edge !== stored.edge) {
            const issue = outcome.issue || "interval_changed";
            if (["login_required", "account_verification", "rate_limited"].includes(issue)) sharedGate = issue;
            try {
                io.bridge("commit", { member, kind, pause: issue, gaps: outcome.gaps });
                report.push({ member, kind, ...stats, issue });
            } catch {
                report.push({ member, kind, ...stats, issue, checkpointWriteFailed: true });
            }
        } else {
            try {
                const result = io.bridge("commit", {
                    member, kind, records, cursor: replay ? stored : cursor, expected: stored, gaps: outcome.gaps,
                });
                report.push({ member, kind, ...stats, ...result, head: cursor.head, edge: cursor.edge,
                    verified: records.map(({ url, day }) => ({ url, day })) });
            } catch {
                // The store rolled back the current list; later lists are still independent.
                report.push({ member, kind, ...stats, issue: "local_write_failed" });
            }
        }
    }
    return report;
}

