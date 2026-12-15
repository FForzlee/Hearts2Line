import { activityCardPosition, activityCards, activityUrl, listPostMinute, officialActivityUrl, readActivityCard } from "./hearts2line_rendered.mjs";
import { publicationWindow } from "./hearts2line_coverage.mjs";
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
    const advance = (next, trigger) => {
        rendering.advances.push({ from: hints.length, to: next.length, added: next.length - hints.length, trigger });
        hints = next;
        pages++;
    };
    // Wait on the current navigation first: reopening too early restarts lazy rendering.
    const loadIncrement = async (restoring) => {
        const empty = page.locator('[class~="profile-member-id-_-tabpanel"]:visible [class*="empty"]:visible')
            .filter({ hasText: kind === "post"
                ? /^(?:没有帖子|暂无帖子|暫無貼文|no posts(?: yet)?|게시(?:글|물)이 없습니다)[。.!]?$/i
                : /^(?:没有评论|暂无评论|暫無留言|no comments(?: yet)?|댓글이 없습니다)[。.!]?$/i });
        let sawCard = false;
        for (let navigation = 0; navigation < 2; navigation++) {
            if (restoring && io.budget && !io.budget.take('pages')) return {issue:'page_budget_exhausted'};
            const issue = await io.navigate(page, activityUrl(member, kind), true);
            if (issue === "page_loading" && navigation === 0) {
                const gate = await io.gate(page, true);
                if (gate) return { issue: gate };
                continue;
            }
            if (issue) return { issue };
            for (let tick = 0; tick < 6; tick++) {
                const gate = await io.gate(page, true);
                if (gate) return { issue: gate };
                if (!restoring && await empty.count() && !await activityCards(page, kind).count())
                    return { end: true };
                const first = activityCards(page, kind).first();
                if (!await first.waitFor({ state: "visible", timeout: 2000 }).then(() => true, () => false)) continue;
                sawCard = true;
                const hints = await snapshot(page, kind);
                if (hints.length) return { hints };
            }
            const gate = await io.gate(page, true);
            if (gate) return { issue: gate };
        }
        return { issue: restoring ? "list_restore_failed" : sawCard ? "list_snapshot_empty" : "list_first_timeout" };
    };
    const reload = async (restoring = false) => {
        const result = incremental ? await loadIncrement(restoring) : await openInitial(page, member, kind, io);
        ready = Boolean(result.hints);
        return result;
    };
    const confirmedEnd = async () => incremental && await page
        .locator('[class~="profile-member-id-_-tabpanel"]')
        .getByText(/^(?:没有更多(?:帖子|评论)|暂无更多|no more (?:posts|comments))。?$/i)
        .first().isVisible();
    return {
        rendering,
        async open() {
            io.progress?.("open", 0);
            const result = await reload();
            hints = result.hints;
            rendering.initial = hints?.length || 0;
            pages = 1;
            return result;
        },
        async read(index, skipDetail) {
            if (!ready) {
                io.progress?.("restore", index);
                let current = await reload(true);
                if (!current.issue) io.progress?.("restore", index, 1);
                for (let loaded = 1; !current.issue && current.hints.length < hints.length && loaded < pages; loaded++) {
                    current = await openNext(page, kind, current.hints, io);
                    if (!current.issue) io.progress?.("restore", index, loaded + 1);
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
                io.progress?.("next", index);
                const next = current.length > hints.length ? { hints: current } : await openNext(page, kind, hints, io);
                if (next.issue === "no_batch_growth") {
                    return await confirmedEnd() ? { end: true } : { boundary: "tail_unverified" };
                }
                if (next.issue) return { issue: next.issue, stop: true };
                advance(next.hints, current.length > hints.length ? "already_loaded" : "scroll");
            }
            const current = await snapshot(page, kind);
            const expected = incremental ? hints : hints.slice(0, index + 1);
            if (expected.some((hint, i) => current[i] !== hint)) {
                return { issue: "list_shifted", stop: true };
            }
            // Remember cards already rendered before opening the detail, so a reload must restore them too.
            if (incremental && current.length > hints.length && pages < pageBudget) advance(current, "already_loaded");
            io.progress?.("card", index);
            const before = page.url();
            const card = activityCards(page, kind).nth(index);
            const pinned = incremental && await card.evaluate(node => {
                const marker = '[class*="pinned" i], [class*="pin-badge" i], [aria-label*="pinned" i], [title*="置顶"], [data-pinned="true"]';
                return node.matches(marker) || Boolean(node.querySelector(marker));
            });
            const duplicateHint = incremental && current.indexOf(current[index]) !== current.lastIndexOf(current[index]);
            const batchEnd = index + 1 === current.length;
            const position = skipDetail ? await activityCardPosition(card, kind) : {};
            const window = publicationWindow(position.publication);
            const listKey = duplicateHint ? null : current[index];
            if (skipDetail?.(window))
                return { window, identity: position.identity, listKey, covered: true, pinned, batchEnd };
            const postMinute = incremental && kind === "post" ? await listPostMinute(card) : null;
            const reuse = incremental && (io.archive || io.budget || io.metrics)
                ? {archive: io.archive, member: io.member, budget: io.budget, metrics: io.metrics} : null;
            const priorClicks = io.metrics?.details;
            const started = io.metrics && performance.now();
            const result = await readActivityCard(page, card, kind, member, io.gate, incremental, reuse)
                .catch(() => ({ issue: "detail_unavailable" }));
            if (io.metrics && io.metrics.details > priorClicks) io.metrics.detailMs += performance.now() - started;
            if (result.record && postMinute !== null) result.record.list_minute = postMinute;
            ready = before === page.url();
            const after = await io.gate(page, true);
            if (HARD_PAUSES.has(after)) return { record: result.record, issue: after, stop: true };
            if (HARD_PAUSES.has(result.issue)) return skipDetail ? { ...result, stop: true } : result;
            if (result.passwordDialog || result.issue === "post_password" || after === "post_password") {
                // A popup may already be closed; a same-tab modal can often be dismissed in place.
                if (incremental && ready && after === "post_password") {
                    await page.keyboard.press("Escape").catch(() => {});
                    const gate = await io.gate(page, true);
                    if (HARD_PAUSES.has(gate)) return { record: result.record, issue: gate, stop: true };
                    ready = !gate && page.url() === before;
                } else {
                    ready = incremental && ready && !after;
                }
                if (!result.record?.password_post && !result.record?.card_preview) return { skipped: "post_password", batchEnd: index + 1 === current.length };
            }
            if (!skipDetail) return { ...result, pinned, batchEnd, ambiguous: result.ambiguous || duplicateHint };
            const record = result.record;
            const postUrl = kind === "post" && record?.url && officialActivityUrl(record.url, "post");
            const postId = postUrl && postUrl.url.split("/").at(-1);
            const identity = postId ? "post:" + postId : record?.independent_reply_id
                ? "reply:" + record.independent_reply_id : record?.independent_comment_id
                    ? "comment:" + record.independent_comment_id : position.identity;
            return { ...result, window, identity, listKey, pinned, batchEnd,
                ambiguous: result.ambiguous || (duplicateHint && !identity) };
        },
    };
}
