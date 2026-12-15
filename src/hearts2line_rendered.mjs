import { createHash } from "node:crypto";

const origin = "https://weverse.io";
const community = origin + "/hearts2hearts";
const cls = (name) => '[class~="' + name + '"]';
const postCard = cls("profile-content-post-list-_-item");
const commentCard = cls("profile-comment-item-_-wrap");
const postHeader = cls("community-artist-postId-_-header");
const postBody = cls("community-artist-postId-_-wrap_weverse_viewer");
const thread = cls("sticky-reply-_-origin_comment");
const commentBody = cls("comment-item-content-_-comment");
const normalize = (text) => text?.replace(/\s+/gu, " ").trim() || "";
const clockParts = label => /(?:^|[. ])(\d{1,2}):(\d{2})$/.exec(normalize(label));
const clockMinute = clock => clock && +clock[1] < 24 && +clock[2] < 60 ? +clock[1] * 60 + +clock[2] : null;

export function activityUrl(id, kind) {
    return community + "/profile/" + id + (kind === "comment" ? "?tab=comment" : "");
}

export function officialActivityUrl(address, kind) {
    const url = new URL(address);
    if (url.origin !== origin || url.username || url.password || url.hash) return null;
    const query = [...url.searchParams];
    if (query.length && (query.length !== 1 || query[0][0] !== "hl"
            || !/^[A-Za-z]{2,3}(?:-[A-Za-z0-9]+)*$/.test(query[0][1]))) return null;
    const path = kind === "post"
        ? /^\/hearts2hearts\/artist\/\d+-\d+$/
        : /^\/hearts2hearts\/(?:artist|fanpost)\/\d+-\d+\/comment\/(\d+-\d+)$/;
    const match = path.exec(url.pathname);
    return match ? { url: origin + url.pathname, id: match[1] } : null;
}

export function renderedDate(evidence) {
    if (!evidence) return null;
    const { label, datetime, nowYear, zone, offsetMinutes } = evidence;
    const text = normalize(label);
    const match = /^(?:(\d{4})\.\s*)?(\d{1,2})\.\s*(\d{1,2})(?:\.(?:\s*(\d{1,2}):(\d{2}))?)?$/.exec(text)
        || /^(\d{4})-(\d{2})-(\d{2})$/.exec(text)
        || /^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日$/.exec(text);
    if (!match) return null;
    const [, explicitYear, month, day, hour, minute] = match;
    if (zone !== "Asia/Singapore" || offsetMinutes !== 480 || +hour > 23 || +minute > 59) return null;
    const year = explicitYear ? Number(explicitYear) : nowYear;
    const isoDay = [year, month.padStart(2, "0"), day.padStart(2, "0")].join("-");
    const validated = new Date(isoDay + "T00:00:00Z");
    if (!Number.isInteger(year) || !Number.isFinite(+validated) || validated.toISOString().slice(0, 10) !== isoDay
            || isoDay > evidence.currentDay) return null;
    const exact = hour !== undefined && typeof datetime === "string"
        && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(datetime)
        && Number.isFinite(Date.parse(datetime));
    if (exact) {
        const local = new Date(Date.parse(datetime) + 480 * 60000).toISOString();
        if (local.slice(0, 16) !== isoDay + "T" + hour.padStart(2, "0") + ":" + minute) return null;
    }
    return { day: isoDay, offset_minutes: offsetMinutes, ...(exact ? { instant: datetime } : {}) };
}

function timeEvidence(element) {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return {
        label: element.innerText.trim(), datetime: element.getAttribute("datetime"),
        nowYear: now.getFullYear(),
        currentDay: [now.getFullYear(), pad(now.getMonth() + 1), pad(now.getDate())].join("-"),
        zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        offsetMinutes: -now.getTimezoneOffset(),
    };
}

async function evidence(scope, selector) {
    const visible = scope.locator(selector + ":visible");
    return await visible.count() === 1 ? visible.evaluate(timeEvidence) : null;
}

async function readText(scope, selector) {
    const body = scope.locator(selector + ":visible");
    return await body.count() === 1 ? body.innerText() : null;
}

export function sameComment(preview, detail) {
    if (!normalize(preview.body) || normalize(preview.body) !== normalize(detail.body)) return false;
    if (preview.publication && detail.publication) {
        if (preview.publication.day !== detail.publication.day) return false;
        if (preview.publication.instant && detail.publication.instant) {
            return Date.parse(preview.publication.instant) === Date.parse(detail.publication.instant);
        }
        return clockMinute(clockParts(preview.time)) === clockMinute(clockParts(detail.time));
    }
    return Boolean(normalize(preview.time)) && normalize(preview.time) === normalize(detail.time);
}

async function commentPreview(card) {
    const timing = await evidence(card, cls("profile-comment-item-content-_-date"));
    return {
        rootText: await readText(card, cls("profile-comment-item-parent-_-text")),
        author: await readText(card, cls("profile-comment-item-content-_-name")),
        body: await readText(card, cls("profile-comment-item-content-_-text")),
        time: timing?.label, publication: renderedDate(timing), timing,
    };
}

function authorMatches(href, id) {
    if (!href) return false;
    const url = new URL(href, origin);
    return url.origin === origin && url.pathname === "/hearts2hearts/profile/" + id;
}

async function visibleSoon(locator, timeout = 5500) {
    return locator.first().waitFor({ state: "visible", timeout }).then(() => true, () => false);
}

const budgetExhausted = Symbol('detail budget exhausted');
async function clickCard(page, card, kind, reuse) {
    let commentButton;
    if (kind === 'post') {
        commentButton = card.locator(cls('post-module-_-footer')).getByRole('button', {
            name: /^(?:comments?|评论|留言|댓글|コメント)(?:\s|\d|$)/i,
        });
        if (await commentButton.count() !== 1) return null;
    }
    if (reuse?.budget && !reuse.budget.take('details')) return budgetExhausted;
    if (reuse?.metrics) reuse.metrics.details++;
    const before = page.url();
    // A nested link and its card can start competing navigations. An aborted
    // first request must not hide the next successful main-frame commit.
    let finish;
    const transition = new Promise(resolve => { finish = resolve; });
    const moved = frame => {
        if (frame === page.mainFrame() && frame.url() !== before) finish(page);
    };
    const timer = setTimeout(() => finish(null), 5500);
    page.on("popup", finish);
    page.on("framenavigated", moved);
    let target;
    try {
        if (kind === "post") {
            await commentButton.click({ timeout: 4500 }).catch(() => {});
        } else {
            await card.click({ timeout: 4500, position: { x: 10, y: 10 } }).catch(() => {});
        }
        target = await transition;
    } finally {
        clearTimeout(timer);
        page.off("popup", finish);
        page.off("framenavigated", moved);
    }
    if (!target) return null;
    try {
        if (target === page) await page.waitForLoadState("domcontentloaded", {timeout: 5500});
        else await target.waitForURL(url => url.origin === origin, {timeout: 4500});
        return target;
    } catch (error) {
        if (target !== page) await target.close();
        throw error;
    }
}
function postContent(selector) {
    const viewers = document.querySelectorAll(selector);
    if (viewers.length !== 1) return null;
    const [viewer] = viewers;
    const busy = '[aria-busy="true"], [role="progressbar"], progress:not([value])';
    const rendered = node => {
        for (let current = node; current; current = current.parentElement) {
            const style = getComputedStyle(current);
            if (current.hidden || style.display === "none" || ["hidden", "collapse"].includes(style.visibility)) return false;
        }
        return true;
    };
    if (!rendered(viewer) || viewer.closest(busy) || [...viewer.querySelectorAll(busy)].some(rendered)) return null;
    const body = viewer.innerText;
    if (body.trim()) return { body };
    // Inspect attachment markup only. Media responses are blocked by the browser context.
    const sourceBacked = (node, fields) => fields.some(field => {
        const value = node.getAttribute(field)?.trim();
        const first = field === "srcset" ? value?.split(/[\s,]/, 1)[0] : value;
        if (!first || first.startsWith("#")) return false;
        try {
            return /^https?:$/.test(new URL(first, node.baseURI).protocol);
        } catch {
            return false;
        }
    });
    const mediaNode = node => rendered(node) && !node.closest('[aria-hidden="true"]');
    const photo = [...viewer.querySelectorAll("img")].some(img => {
        if (!mediaNode(img)) return false;
        const attachment = img.closest("figure, picture, button, a, [role='button']");
        if (img.parentElement !== viewer && !viewer.contains(attachment)) return false;
        const picture = img.closest("picture");
        return sourceBacked(img, ["src", "srcset", "data-src"]) ||
            (picture && [...picture.querySelectorAll("source")].some(source => sourceBacked(source, ["srcset"])));
    });
    const video = [...viewer.querySelectorAll("video")].some(node => mediaNode(node) &&
        (sourceBacked(node, ["src", "poster", "data-src"]) ||
            [...node.querySelectorAll("source")].some(source => sourceBacked(source, ["src"]))));
    const media_kinds = [photo && "photo", video && "video"].filter(Boolean);
    return media_kinds.length ? { body: "", media_kinds } : null;
}

async function readPost(page, target, memberId) {
    const ready = await page.waitForFunction(postContent, postBody, { timeout: 5500 }).catch(error => {
        if (error.name === "TimeoutError") return null;
        throw error;
    });
    if (!ready) return { issue: "body_not_found" };
    const content = await ready.jsonValue().finally(() => ready.dispose());
    const header = page.locator(postHeader + ":visible");
    const authorLink = header.locator("a" + cls("post-header-_-container") + ":visible");
    const author = await authorLink.count() === 1 ? await authorLink.getAttribute("href") : null;
    if (!authorMatches(author, memberId)) return { issue: "author_mismatch" };
    const publication = renderedDate(await evidence(header, cls("avatar-decorator-_-subtitle")));
    if (!publication) return { issue: "date_unverified" };
    if (officialActivityUrl(page.url(), "post")?.url !== target.url) return { issue: "page_mismatch" };
    return { record: { url: target.url, author_id: memberId, ...content, ...publication } };
}

async function readComment(page, target, memberId, profileName, preview) {
    const top = page.locator(thread);
    if (!await visibleSoon(top)) return { issue: "body_not_found" };
    const body = await readText(top, commentBody);
    if (!normalize(body)) return { issue: "body_not_found" };
    const time = await evidence(top, cls("comment-item-header-_-time"));
    const publication = renderedDate(time);
    if (!publication) return { issue: "date_unverified" };
    if (!sameComment(preview, { body, time: time.label, publication })) return { skipped: "reply_or_unmatched" };
    const authorLink = top.locator(cls("comment-item-header-profile-name-_-name") + ":visible");
    if (await authorLink.count() !== 1) return { issue: "author_mismatch" };
    const author = await authorLink.evaluate((element) => ({
        href: element.getAttribute("href"),
        name: [...element.childNodes].filter(node => node.nodeType === Node.TEXT_NODE)
            .map(node => node.textContent).join("").trim(),
        badge: !!element.querySelector('[class~="comment-item-header-_-inline-badge"]'),
    }));
    const provedAuthor = author.href ? authorMatches(author.href, memberId)
        : author.badge && Boolean(profileName) && normalize(author.name) === normalize(profileName);
    if (!provedAuthor || normalize(preview.author) !== normalize(profileName)) {
        return { issue: "author_mismatch" };
    }
    const marker = top.locator(cls("comment-" + target.id + "-more-action-slot"));
    if (await marker.count() !== 1) return { issue: "page_mismatch" };
    return { record: { url: target.url, author_id: memberId, independent_comment_id: target.id, root_preview: preview.rootText,
        body, ...publication } };
}

// A thread URL identifies the parent. Confirm the child separately by its marker, author and card.
async function readThreadReply(page, memberId, preview, profileName, reportAmbiguity = false) {
    const url = new URL(page.url());
    const ids = url.searchParams.getAll("anchor");
    if (ids.length > 1 || (ids.length && !/^\d+-\d+$/.test(ids[0]))) return null;
    url.searchParams.delete("anchor");
    const parent = officialActivityUrl(url.href, "comment");
    if (!parent || parent.id === ids[0]) return null;
    const top = page.locator(thread + ":visible");
    if (!await visibleSoon(top) || await top.count() !== 1 ||
        await top.locator(cls("comment-" + parent.id + "-more-action-slot")).count() !== 1) return null;
    let scope = page;
    let candidates = ids;
    if (!ids.length) {
        // Shared URLs need an independently identified reply in the same visible thread.
        scope = top.locator('xpath=ancestor::*[@role="dialog" or self::dialog][1]');
        if (await scope.count() !== 1 || await scope.locator(thread + ":visible").count() !== 1) return null;
        candidates = await scope.locator('[class*="-more-action-slot"]').evaluateAll(nodes =>
            nodes.flatMap(node => [...node.classList].map(c => /^comment-(\d+-\d+)-more-action-slot$/.exec(c)?.[1]).filter(Boolean)));
    }
    let match = null;
    for (const id of new Set(candidates)) {
        if (id === parent.id) continue;
        const reply = await verifiedReply(scope, id, memberId, preview, profileName);
        if (!reply) continue;
        if (match) return reportAmbiguity ? { ambiguous: true } : null;
        match = reply;
    }
    return match && { ...match, url: parent.url, parent_text: await readText(top, commentBody) };
}

async function verifiedReply(scope, id, memberId, preview, profileName) {
    const marker = scope.locator(cls("comment-" + id + "-more-action-slot"));
    if (!await marker.first().waitFor({ state: "attached", timeout: 3000 }).then(() => true, () => false)
        || await marker.count() !== 1) return null;
    const row = marker.locator('xpath=ancestor::*[.//*[contains(concat(" ",normalize-space(@class)," ")," comment-item-content-_-comment ") ]][1]');
    if (await row.count() !== 1 || await row.locator('[class*="-more-action-slot"]').count() !== 1) return null;
    const author = row.locator(cls("comment-item-header-profile-name-_-name") + ":visible");
    if (await author.count() !== 1 || !profileName || normalize(preview.author) !== normalize(profileName)) return null;
    const href = await author.getAttribute("href");
    if (href) {
        if (!authorMatches(href, memberId)) return null;
    } else if (!await author.locator(cls("comment-item-header-_-inline-badge")).count()
        || normalize(await author.innerText()) !== normalize(profileName)) return null;
    const body = await readText(row, commentBody);
    const time = await evidence(row, cls("comment-item-header-_-time"));
    const publication = renderedDate(time);
    if (!publication || !sameComment(preview, { body, time: time.label, publication })) return null;
    return { author_id: memberId, independent_reply_id: id, body, ...publication };
}

export function activityCards(page, kind) {
    return page.locator(kind === "post" ? postCard : commentCard);
}

export async function cardHints(cards, kind) {
    return await cards.evaluateAll((nodes, type) => nodes.map(node => {
        const text = (selector) => node.querySelector(selector)?.innerText?.replace(/\s+/g, " ").trim() || "";
        return type === "post" ? [
            text('[class~="avatar-decorator-_-subtitle"]'),
            text('[class~="line-clamp-node-view-_-container"]'),
            Boolean(node.querySelector('[class*="secret_post"]')),
        ] : [
            text('[class~="profile-comment-item-content-_-date"]'),
            text('[class~="profile-comment-item-content-_-text"]'),
            text('[class~="profile-comment-item-parent-_-text"]'),
            [...node.querySelectorAll('a[href]')].map(a => a.href).sort(),
        ];
    }), kind);
}

// The member card is the source of the visible text; a link only identifies its destination.
export function profileCardRecord(memberId, preview, timing, address = null) {
    const publication = renderedDate(timing);
    if (!publication || !normalize(preview.body)) return null;
    const clock = clockParts(timing.label);
    const minute = clock ? clock[1].padStart(2, "0") + ":" + clock[2] : null;
    const instant = publication.instant || (minute && publication.day + "T" + minute + ":00+08:00");
    let thread = null, reply = null;
    if (address) {
        const url = new URL(address);
        const anchors = url.searchParams.getAll("anchor");
        url.searchParams.delete("anchor");
        thread = officialActivityUrl(url.href, "comment");
        if (thread && anchors.length === 1 && /^\d+-\d+$/.test(anchors[0]) && anchors[0] !== thread.id)
            reply = anchors[0];
    }
    const fingerprint = createHash("sha256").update(JSON.stringify([memberId, publication.day,
        minute, normalize(preview.body), normalize(preview.rootText)]))
        .digest("hex");
    return { author_id: memberId, body: preview.body, parent_text: preview.rootText,
        ...publication, ...(instant ? { instant } : {}), url: thread?.url || null, card_preview: true,
        card_key: fingerprint, list_minute: clockMinute(clock), ...(reply ? { independent_reply_id: reply } : {}) };
}

export function reusableArchiveRecord(archive, member, kind, record) {
    const id = kind === 'post' ? /\/(\d+-\d+)$/.exec(record.url || '')?.[1]
        : record.independent_reply_id || record.independent_comment_id;
    const type = kind === 'comment' && record.independent_reply_id ? 'reply' : kind;
    if (!id || !record.instant || !record.day || typeof record.body !== 'string') return false;
    const old = archive?.[`${member}:${type}:${id}`];
    if (!old?.complete || typeof old.body !== 'string' || old.url !== record.url || old.day !== record.day || old.body.trim() !== record.body.trim()
            || Math.floor(Date.parse(old.instant) / 60000) !== Math.floor(Date.parse(record.instant) / 60000)) return false;
    return type === 'post' || (typeof record.parent_text === 'string' && typeof old.parent === 'string'
        && old.parent.trim() === record.parent_text.trim());
}

export async function readActivityCard(page, card, kind, memberId, detectGate, includeReplies = false, reuse = null) {
    const marked = await card.locator("[class*='secret_post']:visible").count();
    let lockedRecord = null;
    if (includeReplies && kind === "post" && new URL(page.url()).pathname === new URL(activityUrl(memberId, kind)).pathname) {
        const date = renderedDate(await evidence(card, cls("avatar-decorator-_-subtitle")));
        if (date) lockedRecord = { author_id: memberId, password_post: true, ...date };
    }
    let listPostUrl = null;
    if (lockedRecord) {
        const hrefs = await card.evaluate(node => [
            node.closest("a[href]")?.href, ...Array.from(node.querySelectorAll("a[href]"), a => a.href),
        ].filter(Boolean));
        const urls = new Set(hrefs.map(href => officialActivityUrl(href, "post")?.url).filter(Boolean));
        if (urls.size === 1) listPostUrl = [...urls][0];
    }
    if (marked && listPostUrl) return { record: { ...lockedRecord, url: listPostUrl } };
    if (marked && !lockedRecord && !(includeReplies && kind === "comment")) return { skipped: "restricted" };
    if (reuse && kind === 'post' && !marked && listPostUrl) {
        const text = await readText(card, cls('line-clamp-node-view-_-container'));
        const timing = await evidence(card, cls('avatar-decorator-_-subtitle'));
        const publication = renderedDate(timing);
        const clock = timing && clockParts(timing.label);
        const minute = clockMinute(clock);
        const media = await card.locator('img, video, [class*="media" i], [class*="photo" i]').count();
        const instant = publication?.instant || (minute !== null && publication?.day
            ? publication.day + 'T' + String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0') + ':00+08:00' : null);
        const record = {author_id: memberId, url: listPostUrl, body: text, ...publication, instant};
        if (!media && reusableArchiveRecord(reuse.archive, reuse.member, kind, record))
            return {record: {...record, archive_reuse: true}};
    }
    let preview, profileName, cardRecord;
    if (kind === "comment") {
        profileName = await readText(page, cls("profile-info-description-v2-_-profile_name"));
        preview = await commentPreview(card);
        if (!preview.body) return { issue: "body_not_found" };
        if (!preview.publication) return { issue: "date_unverified" };
        if (includeReplies && page.url().split("?")[0] === activityUrl(memberId, "post")
            && normalize(profileName) && normalize(profileName) === normalize(preview.author)) {
            const hrefs = await card.evaluate(node => [...new Set([node.closest("a[href]")?.href,
                ...Array.from(node.querySelectorAll("a[href]"), a => a.href)].filter(Boolean))]);
            const links = hrefs.filter(href => {
                const url = new URL(href);
                url.searchParams.delete("anchor");
                return officialActivityUrl(url.href, "comment");
            });
            cardRecord = profileCardRecord(memberId, preview, preview.timing, links.length === 1 ? links[0] : null);
            let reuseRecord = cardRecord;
            if (cardRecord && !cardRecord.independent_reply_id && links.length === 1) {
                const explicit = await card.getAttribute('data-comment-id');
                const explicitKind = await card.getAttribute('data-event-kind');
                const id = officialActivityUrl(cardRecord.url || origin, 'comment')?.id;
                if (id && explicitKind === 'comment' && explicit === id && !new URL(links[0]).searchParams.has('anchor'))
                    reuseRecord = {...cardRecord, independent_comment_id: id};
            }
            if (reuseRecord && reuse && reusableArchiveRecord(reuse.archive, reuse.member, kind, reuseRecord))
                return {record: {...reuseRecord, archive_reuse: true}};
            const knownReply = cardRecord?.independent_reply_id && reuse?.archive?.[`${reuse.member}:reply:${cardRecord.independent_reply_id}`];
            if (cardRecord && (marked || (cardRecord.independent_reply_id && !knownReply))) return { record: cardRecord };
        }
    }
    if (marked && !lockedRecord) return { skipped: "restricted" };
    const detailPage = await clickCard(page, card, kind, reuse).catch(() => null);
    if (detailPage === budgetExhausted) return {issue:'detail_budget_exhausted', stop:true};
    try {
        const current = detailPage || page;
        const target = officialActivityUrl(current.url(), kind);
        if (cardRecord) {
            const landed = new URL(current.url());
            if (landed.origin === origin && landed.pathname.includes("/moment/")) return { skipped: "outside_type" };
            const linked = profileCardRecord(memberId, preview, preview.timing, landed.href);
            if (linked?.url) cardRecord = linked;
        }
        const gate = await detectGate(current);
        if (cardRecord && (!gate || gate === "post_password")) {
            if (cardRecord.independent_reply_id && reuse?.archive?.[`${reuse.member}:reply:${cardRecord.independent_reply_id}`]) {
                if (gate) return {issue: gate};
                const child = await readThreadReply(current, memberId, preview, profileName, true);
                if (!child || child.ambiguous || child.independent_reply_id !== cardRecord.independent_reply_id)
                    return {issue: 'identity_unverified'};
                return {record: {...cardRecord, ...child, card_preview: false}};
            }
            if (cardRecord.independent_reply_id || !target || gate) return { record: cardRecord, passwordDialog: gate === "post_password" };
            // Plain thread URLs can describe either a top-level comment or a child reply.
            const detail = await readComment(current, target, memberId, profileName, preview);
            const child = await readThreadReply(current, memberId, preview, profileName, true);
            if (child?.ambiguous || (detail.record && child)) return { record: cardRecord, ambiguous: true };
            if (detail.record) return { record: { ...(cardRecord.instant ? { instant: cardRecord.instant } : {}), ...detail.record,
                card_key: cardRecord.card_key, list_minute: cardRecord.list_minute } };
            if (child) return { record: { ...cardRecord, ...child, card_preview: false, parent_text: child.parent_text || preview.rootText } };
            return { record: cardRecord };
        }
        if ((gate === "post_password" || (marked && !gate)) && lockedRecord) {
            const url = target?.url || listPostUrl;
            if (url && (!target || !listPostUrl || target.url === listPostUrl))
                return { record: { ...lockedRecord, url }, passwordDialog: gate === "post_password" };
            return { skipped: "restricted" };
        }
        if (gate) return cardRecord ? { record: cardRecord, issue: gate } : { issue: gate };
        if (!target) {
            const landed = new URL(current.url());
            if (kind === "comment" && landed.origin === origin) {
                if (landed.pathname.includes("/moment/")) return { skipped: "outside_type" };
                if (landed.searchParams.has("anchor")) {
                    if (!includeReplies) return { skipped: "outside_type" };
                    const reply = await readThreadReply(current, memberId, preview, profileName);
                    return reply ? { record: reply } : { issue: "unidentified_reply" };
                }
            }
            return { issue: "page_mismatch" };
        }
        const detail = kind === "post" ? await readPost(current, target, memberId)
            : await readComment(current, target, memberId, profileName, preview);
        if (includeReplies && kind === "comment" && (detail.skipped === "reply_or_unmatched" || detail.issue === "author_mismatch")) {
            const reply = await readThreadReply(current, memberId, preview, profileName);
            if (reply) return { record: reply };
        }
        return { candidate: target.url, ...detail };
    } catch (error) {
        if (cardRecord?.independent_reply_id && reuse?.archive?.[`${reuse.member}:reply:${cardRecord.independent_reply_id}`])
            return {issue: 'detail_unavailable'};
        if (cardRecord) return { record: cardRecord };
        throw error;
    } finally {
        if (detailPage && detailPage !== page) await detailPage.close();
    }
}

export async function activityCardPosition(card, kind) {
    const timing = await evidence(card, kind === "post"
        ? cls("avatar-decorator-_-subtitle") : cls("profile-comment-item-content-_-date"));
    const publication = renderedDate(timing);
    if (!publication) return {};
    const addresses = await card.evaluate(node => [...new Set([
        node.closest("a[href]")?.href, ...Array.from(node.querySelectorAll("a[href]"), link => link.href),
    ].filter(Boolean))]);
    const ids = new Set();
    for (const address of addresses) {
        const url = new URL(address);
        const anchors = url.searchParams.getAll("anchor");
        if (kind === "comment") url.searchParams.delete("anchor");
        const target = officialActivityUrl(url.href, kind);
        if (!target) continue;
        if (kind === "post") ids.add("post:" + url.pathname.split("/").at(-1));
        if (kind === "comment" && anchors.length === 1 && /^\d+-\d+$/.test(anchors[0]) && anchors[0] !== target.id)
            ids.add("reply:" + anchors[0]);
    }
    const id = await card.getAttribute("data-comment-id");
    if (kind === "comment" && /^\d+-\d+$/.test(id || "")
        && await card.getAttribute("data-event-kind") === "comment") ids.add("comment:" + id);
    const identity = ids.size === 1 ? [...ids][0] : null;
    return {
        // Without a stable ID, keep the full visible bucket at interval boundaries.
        publication: { ...publication, instant: identity ? publication.instant : undefined,
            list_minute: clockMinute(clockParts(timing.label)) },
        identity,
    };
}

export async function listPostMinute(card) {
    return clockMinute(clockParts(await readText(card, cls("avatar-decorator-_-subtitle"))));
}

export async function listReadIssue(page) {
    const loading = 'html[aria-busy="true"], body[aria-busy="true"], '
        + 'main[aria-busy="true"], main [aria-busy="true"]:visible, [role="progressbar"]:visible';
    return await page.locator(loading).count() ? "page_loading" : "list_unrecognized";
}

export async function discoverOne(page, memberId, kind, navigate, detectGate) {
    const list = activityUrl(memberId, kind);
    const unfinished = { scanned: 0, skipped: 0, restrictedSkipped: 0 };
    let hasCandidates = false;
    for (let index = 0; index < 16; index++) {
        const blocked = await navigate(page, list, true);
        if (blocked) return { ...unfinished, issue: blocked };
        const cards = page.locator(kind === "post" ? postCard : commentCard);
        if (!await visibleSoon(cards, index === 0 ? 8500 : 4200)) {
            const issue = await detectGate(page, true);
            if (issue) return { ...unfinished, issue };
            const empty = page.locator(cls("profile-member-id-_-tabpanel") +
                " [class*='empty']:visible").filter({
                hasText: /没有(?:帖子|评论)|暫無|暂无|no (?:posts|comments)|게시(?:글|물)이 없|댓글이 없/i,
            });
            if (index === 0 && await empty.count()) return { ...unfinished, empty: true };
            return { ...unfinished, issue: await listReadIssue(page) };
        }
        if (await cards.count() <= index) break;
        const card = cards.nth(index);
        unfinished.scanned++;
        const secret = card.locator("[class*='secret_post']:visible");
        if (await secret.count()) {
            unfinished.restrictedSkipped++;
            continue;
        }
        hasCandidates = true;
        let preview, profileName;
        if (kind === "comment") {
            profileName = await readText(page, cls("profile-info-description-v2-_-profile_name"));
            preview = await commentPreview(card);
            if (!preview.body) return { ...unfinished, issue: "body_not_found" };
            if (!preview.publication) return { ...unfinished, issue: "date_unverified" };
        }
        const detailPage = await clickCard(page, card, kind);
        try {
            const current = detailPage || page;
            const target = officialActivityUrl(current.url(), kind);
            const gate = await detectGate(current);
            if (gate) return { ...unfinished, issue: gate };
            if (!target) {
                const landed = new URL(current.url());
                if (kind === "comment" && landed.origin === origin && landed.searchParams.has("anchor")) {
                    const reply = await readThreadReply(current, memberId, preview, profileName);
                    if (reply) return { ...unfinished, candidate: reply.url, record: reply };
                }
                if (kind === "comment" && landed.origin === origin
                        && (landed.pathname.includes("/moment/") || landed.searchParams.has("anchor"))) {
                    unfinished.skipped++;
                    continue;
                }
                return { ...unfinished, issue: "page_mismatch" };
            }
            const detail = kind === "post" ? await readPost(current, target, memberId)
                : await readComment(current, target, memberId, profileName, preview);
            if (detail.skipped === "reply_or_unmatched" || detail.issue === "author_mismatch") {
                const reply = await readThreadReply(current, memberId, preview, profileName);
                if (reply) return { ...unfinished, candidate: target.url, record: reply };
            }
            if (!detail.skipped) return { ...unfinished, candidate: target.url, ...detail };
        } finally {
            if (detailPage && detailPage !== page) await detailPage.close();
        }
        unfinished.skipped++;
    }
    if (!hasCandidates && unfinished.restrictedSkipped) return { ...unfinished, issue: "post_password" };
    return { ...unfinished, noEligible: true };
}

