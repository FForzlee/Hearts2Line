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
    const match = /^(?:(\d{4})\.\s*)?(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{1,2}):(\d{2})$/.exec(normalize(label));
    if (!match) return null;
    const [, explicitYear, month, day, hour, minute] = match;
    if (zone !== "Asia/Singapore" || offsetMinutes !== 480 || +hour > 23 || +minute > 59) return null;
    const year = explicitYear ? Number(explicitYear) : nowYear;
    const isoDay = [year, month.padStart(2, "0"), day.padStart(2, "0")].join("-");
    const validated = new Date(isoDay + "T00:00:00Z");
    if (!Number.isInteger(year) || !Number.isFinite(+validated) || validated.toISOString().slice(0, 10) !== isoDay
            || isoDay > evidence.currentDay) return null;
    const exact = typeof datetime === "string"
        && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(datetime)
        && Number.isFinite(Date.parse(datetime));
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
    const visible = scope.locator(selector + ":visible").first();
    return await visible.count() ? visible.evaluate(timeEvidence) : null;
}

async function readText(scope, selector) {
    const body = scope.locator(selector + ":visible");
    return await body.count() === 1 ? body.innerText() : null;
}

export function sameComment(preview, detail) {
    return Boolean(normalize(preview.body)) && normalize(preview.body) === normalize(detail.body)
        && Boolean(normalize(preview.time)) && normalize(preview.time) === normalize(detail.time);
}

function authorMatches(href, id) {
    if (!href) return false;
    const url = new URL(href, origin);
    return url.origin === origin && url.pathname === "/hearts2hearts/profile/" + id;
}

async function visibleSoon(locator, timeout = 5500) {
    return locator.first().waitFor({ state: "visible", timeout }).then(() => true, () => false);
}

async function clickCard(page, card, kind) {
    const before = page.url();
    const opened = page.waitForEvent("popup", { timeout: 5500 }).then(async (tab) => {
        try {
            await tab.waitForURL((url) => url.origin === origin, { timeout: 4500 });
            return tab;
        } catch {
            await tab.close();
            throw new Error("No official popup");
        }
    });
    const moved = page.waitForURL((url) => url.href !== before, { timeout: 5500 }).then(() => page);
    const transition = Promise.any([opened, moved]).catch(() => null);
    if (kind === "post") {
        const commentButton = card.locator(cls("post-module-_-footer")).getByRole("button", {
            name: /^(?:comments?|评论|留言|댓글|コメント)(?:\s|\d|$)/i,
        });
        if (await commentButton.count() !== 1) return null;
        await commentButton.click({ timeout: 4500 }).catch(() => {});
    } else {
        await card.click({ timeout: 4500, position: { x: 10, y: 10 } }).catch(() => {});
    }
    return transition;
}
async function readPost(page, target, memberId) {
    if (!await visibleSoon(page.locator(postBody))) return { issue: "body_not_found" };
    const header = page.locator(postHeader);
    const author = await header.locator("a" + cls("post-header-_-container")).getAttribute("href");
    if (!authorMatches(author, memberId)) return { issue: "author_mismatch" };
    const body = await readText(page, postBody);
    if (!normalize(body)) return { issue: "body_not_found" };
    const publication = renderedDate(await evidence(header, cls("avatar-decorator-_-subtitle")));
    if (!publication) return { issue: "date_unverified" };
    return { record: { url: target.url, author_id: memberId, body, ...publication } };
}

async function readComment(page, target, memberId, profileName, preview) {
    const top = page.locator(thread);
    if (!await visibleSoon(top)) return { issue: "body_not_found" };
    const body = await readText(top, commentBody);
    if (!normalize(body)) return { issue: "body_not_found" };
    const time = await evidence(top, cls("comment-item-header-_-time"));
    if (!sameComment(preview, { body, time: time?.label })) return { skipped: "reply_or_unmatched" };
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
    const publication = renderedDate(time);
    if (!publication) return { issue: "date_unverified" };
    return { record: { url: target.url, author_id: memberId, independent_comment_id: target.id, root_preview: preview.rootText,
        body, ...publication } };
}

// A thread URL identifies the parent. Confirm the child separately by its marker, author and card.
async function readThreadReply(page, memberId, preview, profileName) {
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
        if (match) return null;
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
    if (!publication || !sameComment(preview, { body, time: time?.label })) return null;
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
        ];
    }), kind);
}

export async function readActivityCard(page, card, kind, memberId, detectGate, includeReplies = false) {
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
    if (marked && !lockedRecord) return { skipped: "restricted" };
    let preview, profileName;
    if (kind === "comment") {
        profileName = await readText(page, cls("profile-info-description-v2-_-profile_name"));
        preview = {
            rootText: await readText(card, cls("profile-comment-item-parent-_-text")),
            author: await readText(card, cls("profile-comment-item-content-_-name")),
            body: await readText(card, cls("profile-comment-item-content-_-text")),
            time: await readText(card, cls("profile-comment-item-content-_-date")),
        };
        if (!preview.body || !preview.time) return { issue: "body_not_found" };
    }
    const detailPage = await clickCard(page, card, kind);
    try {
        const current = detailPage || page;
        const target = officialActivityUrl(current.url(), kind);
        const gate = await detectGate(current);
        if ((gate === "post_password" || (marked && !gate)) && lockedRecord) {
            const url = target?.url || listPostUrl;
            if (url && (!target || !listPostUrl || target.url === listPostUrl))
                return { record: { ...lockedRecord, url }, passwordDialog: gate === "post_password" };
            return { skipped: "restricted" };
        }
        if (gate) return { issue: gate };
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
    } finally {
        if (detailPage && detailPage !== page) await detailPage.close();
    }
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
            preview = {
                rootText: await readText(card, cls("profile-comment-item-parent-_-text")),
                author: await readText(card, cls("profile-comment-item-content-_-name")),
                body: await readText(card, cls("profile-comment-item-content-_-text")),
                time: await readText(card, cls("profile-comment-item-content-_-date")),
            };
            if (!preview.body || !preview.time) return { ...unfinished, issue: "body_not_found" };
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

