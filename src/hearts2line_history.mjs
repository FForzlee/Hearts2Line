import { activityCards, readActivityCard } from "./hearts2line_rendered.mjs";
import { HARD_PAUSES, openInitial, openNext, snapshot } from "./hearts2line_backfill.mjs";

const start = Date.parse("2026-12-01T00:00:00+08:00");
const cutoff = "2026-12-01";

function publication(record) {
    if (record.instant) {
        const instant = Date.parse(record.instant);
        if (!Number.isFinite(instant)) return null;
        const day = new Date(instant + 8 * 3600_000).toISOString().slice(0, 10);
        return { day, included: instant >= start };
    }
    if (record.offset_minutes === 480 && /^\d{4}-\d{2}-\d{2}$/.test(record.day)) {
        return { day: record.day, included: record.day >= cutoff };
    }
    return null;
}

function extend(range, day) {
    return range ? [day < range[0] ? day : range[0], day > range[1] ? day : range[1]] : [day, day];
}

// Each invocation rechecks the prefix before it advances an old checkpoint.
export async function runHistory(io, { cards, batch }) {
    let stored = io.state().cursor;
    if (stored?.complete) return { reason: "already_complete", cursor: stored };
    const expectedEdge = stored?.edge;
    const stats = { scanned: 0, outsideDate: 0, outsideType: 0, passwordSkipped: 0, skipped: 0,
        inserted: 0, edited: 0, duplicate: 0, errors: 0, gaps: {}, commits: 0,
        relocated: false, observed: null, inWindow: null, head: null, edge: null };
    let anchorAt = 0;
    let pending = new Map();

    function finish(reason, cause) {
        return { ...stats, reason, ...(cause ? { cause } : {}), cursor: stored, rendering: io.rendering };
    }
    function commit(proof = null) {
        if (!stats.edge || (expectedEdge && !stats.relocated)) return false;
        const cursor = { head: stats.head, edge: stats.edge, observed: stats.observed, inWindow: stats.inWindow,
            scanned: stats.scanned, anchorAt, outsideDate: stats.outsideDate, outsideType: stats.outsideType,
            gaps: { ...stats.gaps }, complete: proof !== null, proof };
        const result = io.save({ cursor, expected: stored, records: [...pending.values()] });
        for (const key of ["inserted", "edited", "duplicate"]) stats[key] += result[key];
        stored = cursor;
        stats.commits++;
        pending = new Map();
        return true;
    }
    const opening = await io.open();
    if (opening.issue) {
        stats.errors++;
        return finish(expectedEdge && !HARD_PAUSES.has(opening.issue) ? "boundary_not_relocated" : opening.issue, opening.issue);
    }
    let reason = "card_budget";
    for (let index = 0; index < cards; index++) {
        const outcome = await io.read(index);
        if (outcome.issue && (HARD_PAUSES.has(outcome.issue) || outcome.stop)) {
            stats.errors++;
            return expectedEdge && !stats.relocated && !HARD_PAUSES.has(outcome.issue)
                ? finish("boundary_not_relocated", outcome.issue) : finish(outcome.issue, outcome.issue);
        }
        if (outcome.end || outcome.boundary) {
            reason = outcome.end ? "confirmed_end" : outcome.boundary;
            break;
        }

        stats.scanned++;
        const timing = outcome.record && publication(outcome.record);
        if (timing) {
            const record = outcome.record;
            stats.head ??= record.url;
            stats.edge = record.url;
            anchorAt = stats.scanned;
            if (stats.relocated && !stats.firstBeyond && anchorAt > stats.relocatedAt && record.url !== expectedEdge) {
                stats.firstBeyond = { url: record.url, position: anchorAt, day: timing.day };
            }
            if (record.url === expectedEdge && !stats.relocated) {
                stats.relocated = true;
                stats.relocatedAt = anchorAt;
            }
            stats.observed = extend(stats.observed, timing.day);
            if (timing.included) {
                stats.inWindow = extend(stats.inWindow, timing.day);
                if (pending.has(record.url)) stats.skipped++;
                pending.set(record.url, record);
            } else {
                stats.outsideDate++;
                stats.skipped++;
            }
        } else {
            stats.skipped++;
            if (outcome.skipped === "outside_type") stats.outsideType++;
            else if (outcome.skipped === "post_password") stats.passwordSkipped++;
            else {
                const gap = outcome.record ? "date_unverified" :
                    outcome.skipped === "reply_or_unmatched" ? "unidentified_reply" :
                        outcome.skipped || outcome.issue || "unverified";
                stats.gaps[gap] = (stats.gaps[gap] || 0) + 1;
            }
        }
        if (stats.scanned % batch === 0) commit();
    }
    if (expectedEdge && !stats.relocated) {
        stats.errors++;
        // No writes are possible before the previous official edge is verified again.
        return finish("boundary_not_relocated", reason);
    }
    // A single old record can be pinned. Only a positively confirmed source end,
    // without unresolved candidates and with verified dates straddling the cutoff, proves coverage.
    const proof = reason === "confirmed_end" && stats.observed?.[0] < cutoff &&
        stats.inWindow && !Object.keys(stats.gaps).length ? "confirmed_end_and_date" : null;
    if (stats.scanned !== stored?.scanned || pending.size || !stats.commits || proof) commit(proof);
    return finish(proof ? "date_boundary_confirmed" : reason);
}

export function historyPage(page, member, io, pageBudget, kind = "comment", incremental = false) {
    let hints, pages, ready;
    const rendering = { initial: 0, advances: [] };
    const reload = async () => {
        const result = await openInitial(page, member, kind, io);
        ready = !result.issue;
        return result;
    };
    const confirmedEnd = async () => incremental && await page
        .locator('[class~="profile-member-id-_-tabpanel"]')
        .getByText(/^(?:没有更多(?:帖子|评论)|暂无更多|no more (?:posts|comments))。?$/i)
        .first().isVisible();
    return {
        rendering,
        async open() {
            const result = await reload();
            if (incremental && result.issue === "list_unrecognized") {
                const empty = page.locator('[class~="profile-member-id-_-tabpanel"] [class*="empty"]:visible')
                    .filter({ hasText: /没有(?:帖子|评论)|暫無|暂无|no (?:posts|comments)|게시(?:글|물)이 없|댓글이 없/i });
                if (await empty.count()) return { end: true };
            }
            hints = result.hints;
            rendering.initial = hints?.length || 0;
            pages = 1;
            return result;
        },
        async read(index) {
            if (!ready) {
                let current = await reload();
                for (let loaded = 1; !current.issue && current.hints.length < hints.length && loaded < pages; loaded++) {
                    current = await openNext(page, kind, current.hints, io);
                }
                if (current.issue) return { issue: current.issue, stop: true };
                if (hints.some((hint, i) => current.hints[i] !== hint)) return { issue: "list_shifted", stop: true };
            }
            const gate = await io.gate(page, true);
            if (gate) return { issue: gate, stop: true };
            if (index >= hints.length) {
                const current = await snapshot(page, kind);
                if (hints.some((hint, i) => current[i] !== hint)) return { issue: "list_shifted", stop: true };
                if (current.length === hints.length && await confirmedEnd()) return { end: true };
                if (pages >= pageBudget) return { boundary: "page_budget" };
                const next = current.length > hints.length ? { hints: current } : await openNext(page, kind, hints, io);
                if (next.issue === "no_batch_growth") {
                    return await confirmedEnd() ? { end: true } : { boundary: "tail_unverified" };
                }
                if (next.issue) return { issue: next.issue, stop: true };
                rendering.advances.push({ from: hints.length, to: next.hints.length,
                    added: next.hints.length - hints.length, trigger: current.length > hints.length ? "already_loaded" : "scroll" });
                hints = next.hints;
                pages++;
            }
            const current = await snapshot(page, kind);
            if (hints.slice(0, index + 1).some((hint, i) => current[i] !== hint)) {
                return { issue: "list_shifted", stop: true };
            }
            const before = page.url();
            const card = activityCards(page, kind).nth(index);
            const pinned = incremental && await card.evaluate(node => {
                const marker = '[class*="pinned" i], [class*="pin-badge" i], [aria-label*="pinned" i], [title*="置顶"], [data-pinned="true"]';
                return node.matches(marker) || Boolean(node.querySelector(marker));
            });
            const result = await readActivityCard(page, card, kind, member, io.gate, incremental)
                .catch(() => ({ issue: "detail_unavailable" }));
            ready = before === page.url();
            const after = await io.gate(page, true);
            if (HARD_PAUSES.has(after)) return { issue: after, stop: true };
            if (HARD_PAUSES.has(result.issue)) return result;
            if (result.passwordDialog || result.issue === "post_password" || after === "post_password") {
                // A same-tab dialog can leave the URL unchanged and block the next card.
                ready = false;
                if (!result.record?.password_post) return { skipped: "post_password", batchEnd: index + 1 === current.length };
            }
            return { ...result, pinned, batchEnd: index + 1 === current.length, ambiguous: incremental && hints.indexOf(hints[index]) !== hints.lastIndexOf(hints[index]) };
        },
    };
}
