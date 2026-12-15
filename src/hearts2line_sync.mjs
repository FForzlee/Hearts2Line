import { historyPage, runHistory } from "./hearts2line_history.mjs";
import { scanCoverage } from "./hearts2line_coverage.mjs";
import { runBounded } from "./hearts2line_backfill.mjs";
import { activityUrl, discoverOne, listReadIssue } from "./hearts2line_rendered.mjs";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { mkdir, readFile, realpath, stat, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { stdin, stdout } from "node:process";
import { createInterface } from "node:readline/promises";
import { fileURLToPath } from "node:url";

const origin = "https://weverse.io";
const community = origin + "/hearts2hearts";
const sessionUrl = community + "/profile/323e5fb7513e03f04089ed74409c5ba3";
const sourceDirectory = fileURLToPath(new URL(".", import.meta.url));
const project = fileURLToPath(new URL("../", import.meta.url));
const rateLimited = new WeakSet();
const rateLimitedContexts = new WeakSet();
const rateLimitNotifiers = new WeakMap();
const loginEvidence = new WeakMap();

function sessionKey(page) {
    return page.context?.() ?? page;
}

function requireLogin(page, evidence) {
    loginEvidence.set(sessionKey(page), evidence);
    return "login_required";
}

export function resolveBrowserSettings(env = process.env) {
    const defaultDir = join(env.LOCALAPPDATA || homedir(), "Hearts2Line");
    return {
        defaultDir,
        profile: resolve(env.HEARTS2LINE_PROFILE || join(defaultDir, "browser-profile")),
        channel: env.HEARTS2LINE_BROWSER || "chrome",
    };
}
const sessionPauses = new Set(["login_required", "account_verification", "rate_limited", "access_restricted", "community_members_only", "page_budget_exhausted", "detail_budget_exhausted"]);

const DEFAULT_COLLECTION_BUDGET = JSON.parse(readFileSync(new URL('./hearts2line_budget.json', import.meta.url), 'utf8'));
export function createCollectionBudget(limits = DEFAULT_COLLECTION_BUDGET) {
    const used = {pages: 0, details: 0};
    return {limits, used, take(kind) { if (used[kind] >= limits[kind]) return false; used[kind]++; return true; }};
}

export function blockedResource(type, url) {
    const target = new URL(url);
    const binary = /\.(?:m3u8|mpd|m4s|mp4|m4v|mov|webm|aac|mp3|ts|jpg|jpeg|png|gif|svg|webp|avif)(?:$|\/)/i;
    return ["image", "media", "font"].includes(type)
        || binary.test(target.pathname)
        || /(?:^|\.)(?:wevpstatic\.net|vdo\.weverse\.io)$/.test(target.hostname)
            && !["script", "stylesheet"].includes(type);
}

export async function restrictMedia(context) {
    await context.route("**/*", async (route) => {
        const request = route.request();
        if (blockedResource(request.resourceType(), request.url())) {
            await route.abort("blockedbyclient");
        } else {
            await route.fallback();
        }
    });
}

export function sameOfficialPage(actual, expected) {
    const current = new URL(actual);
    const target = new URL(expected);
    if (current.origin !== origin || current.origin !== target.origin
            || current.pathname !== target.pathname || current.username || current.password || current.hash) {
        return false;
    }
    const parameters = [...current.searchParams];
    const remaining = parameters.filter(([key, value]) =>
        key !== "hl" || !/^[A-Za-z]{2,3}(?:-[A-Za-z0-9]+)*$/.test(value));
    if (parameters.length - remaining.length > 1) return false;
    return new URLSearchParams(remaining).toString() === target.searchParams.toString();
}

export function statusPause(code) {
    if (code === 429) return "rate_limited";
    if (code === 401) return "login_required";
    if (code === 403) return "access_restricted";
    if (code >= 400) return "unavailable";
    return null;
}

export async function visibleGate(page, profile = false) {
    if (rateLimited.has(page) || rateLimitedContexts.has(page.context?.())) return "rate_limited";
    const address = new URL(page.url());
    const markers = await page.locator(
        'h1:visible, h2:visible, [role="dialog"]:visible, [role="alert"]:visible, dialog:visible',
    ).allTextContents();
    const ui = markers.join("\n");
    if (/게시글 비밀번호|帖子密码|貼文密碼|投稿のパスワード|post password|password for (?:this|the) post/i.test(ui)) {
        return "post_password";
    }
    if (/captcha|verify (?:your identity|you are human|your account)|본인 인증|身份验证|账号验证/i.test(ui)) {
        return "account_verification";
    }
    if (/too many requests|rate limit|요청이 너무 많|请求过多/i.test(ui)) {
        const context = page.context?.();
        if (context) {
            rateLimitedContexts.add(context);
            rateLimitNotifiers.get(context)?.(null);
        }
        return "rate_limited";
    }
    if (await page.locator('[class*="LoginRequiredLayerView"]:visible').count()) {
        return requireLogin(page, "login_layer");
    }
    if (profile && /log.?in required|please (?:log.?in|sign.?in)|로그인이 필요|로그인해 주세요|请先登录|請先登入/i.test(ui)) {
        return requireLogin(page, "login_notice");
    }
    if (profile && address.origin === origin) {
        const notices = await page.locator('[class~="empty-module-view-_-description"]:visible').allTextContents();
        if (notices.some(text => /^仅供社区会员使用[。.!！]?$/.test(text.trim()))) {
            return "community_members_only";
        }
    }
    if (address.protocol === "https:" && (address.hostname === "weverse.io" || address.hostname.endsWith(".weverse.io"))
            && /^\/(?:login|signin|auth)(?:\/|$)/i.test(address.pathname)) {
        return requireLogin(page, "auth_route");
    }
    return null;
}

async function navigate(page, url, profile = false) {
    if (rateLimitedContexts.has(page.context())) return "rate_limited";
    rateLimited.delete(page);
    let response;
    try {
        response = await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
    } catch (error) {
        return error.name === "TimeoutError" ? "page_loading" : "unavailable";
    }
    const status = statusPause(response?.status() ?? 0);
    if (status === "rate_limited") return status;
    const gate = await visibleGate(page, profile);
    if (gate) return gate;
    if (status === "login_required") return requireLogin(page, "http_401");
    if (status) return status;
    return sameOfficialPage(page.url(), url) ? null : "page_mismatch";
}

function bridge(args, record, script = "hearts2line_sync.py") {
    const python = process.env.HEARTS2LINE_PYTHON || "python";
    const result = spawnSync(python, ["-B", join(sourceDirectory, script), ...args], {
        input: record === undefined ? undefined : JSON.stringify(record),
        encoding: "utf8",
        env: { ...process.env, PYTHONUTF8: "1" },
        windowsHide: true,
    });
    if (result.error) throw new Error("无法启动 Python。请设置 HEARTS2LINE_PYTHON。");
    if (result.status !== 0) throw new Error("本地 SQLite 操作失败。请核对记录、链接和数据库路径。");
    return JSON.parse(result.stdout);
}

export async function persistent(profile, mode) {
    const require = createRequire(import.meta.url);
    let chromium;
    try {
        ({ chromium } = require(process.env.HEARTS2LINE_PLAYWRIGHT || "playwright"));
    } catch {
        throw new Error("找不到 Playwright。请设置 HEARTS2LINE_PLAYWRIGHT 或安装本地依赖。");
    }
    const context = await chromium.launchPersistentContext(profile, {
        channel: resolveBrowserSettings().channel,
        headless: mode === "background",
        ignoreDefaultArgs: ["--password-store=basic", "--use-mock-keychain"],
        serviceWorkers: "block",
        args: ["--disable-sync", "--disable-background-networking", "--restore-last-session"],
    });
    try {
        if (mode !== "login") await restrictMedia(context);
        return context;
    } catch (error) {
        await context.close();
        throw error;
    }
}

// Chrome may open both a restored tab and a fresh about:blank, in either order.
// Keep the tab's native sessionStorage namespace without reading authentication data.
const restingPage = "about:blank#hearts2line-session";

export async function sessionPage(context) {
    const tabs = context.pages();
    const page = tabs.find(tab => tab.url() === restingPage)
        || tabs.find(tab => tab.url().startsWith(origin + "/"))
        || tabs[0] || await context.newPage();
    for (const tab of tabs) {
        if (tab !== page && tab.url() === "about:blank") await tab.close();
    }
    return page;
}

export async function closeSession(context, page) {
    try {
        if (page && !page.isClosed()) {
            // Relaunch into a local blank page rather than reloading the last activity.
            await page.goto(restingPage, { waitUntil: "commit", timeout: 5000 });
        }
    } finally {
        await context.close();
    }
}

const TARGETS = Object.entries({
    ian: "323e5fb7513e03f04089ed74409c5ba3",
}).flatMap(([member, id]) => ["post", "comment"].map(kind => ({ member, id, kind })));

function listenForRateLimit(page) {
    page.on("response", (response) => {
        const host = new URL(response.url()).hostname;
        if (response.status() === 429 && (host === "weverse.io" || host.endsWith(".weverse.io"))) {
            rateLimited.add(page);
        }
    });
}

export function watchWeverseRateLimits(context, onLimit = () => {}) {
    rateLimitNotifiers.set(context, onLimit);
    context.on('response', response => {
        const host = new URL(response.url()).hostname;
        if (response.status() === 429 && (host === 'weverse.io' || host.endsWith('.weverse.io'))) {
            rateLimitedContexts.add(context);
            onLimit(response.headers()['retry-after'] || null);
        }
    });
    return () => rateLimitedContexts.has(context) ? 'rate_limited' : null;
}

async function initialActivityState(page, url, open, kind = "post") {
    const issue = await open(page, url, true);
    if (issue) return issue;
    const cards = kind === "post" ? '[class~="profile-content-post-list-_-item"]:visible' : '[class~="profile-comment-item-_-wrap"]:visible';
    await page.waitForSelector(cards + ', [class*="LoginRequiredLayerView"]:visible',
        { timeout: 7000 }).catch(() => {});
    const gate = await visibleGate(page, true);
    if (gate) return gate;
    if (await page.locator(cards).count()) return null;
    return listReadIssue(page);
}

export async function ensureSession(page, reader, open = navigate) {
    return initialActivityState(page, sessionUrl, open);
}
function validateSelection(selected) {
    if (!Array.isArray(selected) || !selected.length || new Set(selected).size !== selected.length ||
        selected.some(key => !TARGETS.some(t => key === t.member + ":" + t.kind))) {
        throw new Error("Invalid check selection");
    }
}

export async function runRound(page, reader, database, {
    checkSession = (tab, reader, target) => initialActivityState(tab, activityUrl(target.id, target.kind), navigate, target.kind),
    discover = discoverOne,
    save = (record) => bridge(["save", "--database", database], record),
    recordPauses = true,
    probeFirstList = false,
    selected = TARGETS.map(t => t.member + ":" + t.kind),
    interrupt = () => null,
} = {}) {
    validateSelection(selected);
    const rows = [];
    loginEvidence.delete(sessionKey(page));
    const first = TARGETS.find(t => selected.includes(t.member + ":" + t.kind));
    if (!first) throw new Error("Empty selection");
    const initialIssue = await checkSession(page, reader, first);
    // A missing first list says nothing about the remaining selected targets.
    const firstListOnly = initialIssue === "list_unrecognized" || initialIssue === "page_loading";
    let globalPause = firstListOnly ? null : initialIssue;
    let stopped = false;
    for (const { member, id, kind } of TARGETS) {
        const row = { member, kind, found: 0, inserted: 0, duplicate: 0, updated: 0, paused: 0,
            errors: 0, scanned: 0, skipped: 0, restricted: 0 };
        rows.push(row);
        if (!selected.includes(member + ":" + kind)) {
            row.result = "not_selected";
            continue;
        }
        if (stopped) {
            row.result = "not_checked";
            continue;
        }
        const beforeRead = interrupt() || globalPause || (id === first.id && kind === first.kind && firstListOnly && !probeFirstList ? initialIssue : null);
        const outcome = beforeRead ? { issue: beforeRead } : await discover(
            page, id, kind, navigate, visibleGate,
        ).catch(() => ({ issue: "body_not_found" }));
        const { record, candidate, scanned, skipped, restrictedSkipped } = outcome;
        const issue = interrupt() || outcome.issue;
        row.scanned = scanned || 0;
        row.restricted = restrictedSkipped || 0;
        row.skipped = (skipped || 0) + row.restricted;
        if (candidate && recordPauses) row.url = candidate;
        try {
            if (issue) {
                row.paused = row.errors = 1;
                row.result = issue;
                if (issue === "login_required") {
                    const evidence = loginEvidence.get(sessionKey(page));
                    if (evidence) row.login_evidence = evidence;
                }
                if (recordPauses) save({ member, kind, pause: issue });
                if (globalPause || sessionPauses.has(issue)) {
                    globalPause = issue;
                    stopped = !recordPauses;
                }
            } else if (record) {
                row.found = 1;
                const saved = save({ member, kind, ...record });
                row.inserted = saved.inserted;
                row.updated = saved.updated;
                row.duplicate = saved.inserted === 0 && saved.updated === 0 ? 1 : 0;
                row.result = saved.inserted ? "inserted" : saved.updated ? "updated" : "duplicate";
            } else {
                row.result = outcome.empty ? "empty_list" : "no_eligible";
            }
        } catch {
            row.errors = 1;
            row.result = "local_write_failed";
            stopped = true;
        }
    }
    return rows;
}

export async function collectRound(page, options = {}) {
    const records = [];
    const rows = await runRound(page, null, null, {
        ...options,
        recordPauses: false,
        save(record) {
            records.push(record);
            // The parent service determines the actual outcome against its snapshot.
            return { inserted: 0, updated: 0 };
        },
    });
    return { rows, records };
}

export async function runAttachedVerification(page, reader, database, outputDirectory = project) {
    if (!database) throw new Error("验收必须指定独立数据库。");
    await mkdir(dirname(database), { recursive: true });
    listenForRateLimit(page);
    const rounds = [];
    await writeFile(join(outputDirectory, "acceptance-db-path.txt"), database, "utf8");
    for (let index = 0; index < 2; index++) {
        const rows = await runRound(page, reader, database);
        rounds.push(rows);
        await writeFile(join(outputDirectory, "acceptance.json"), JSON.stringify(rounds, null, 2), "utf8");
        console.log(JSON.stringify({ round: index + 1, rows }));
        if (rows.some(row => row.paused)) break;
    }
    return rounds;
}

export async function withBackfillBrowser(task) {
    const { profile } = resolveBrowserSettings();
    const context = await persistent(profile, "sync");
    const reader = stdin.isTTY ? createInterface({ input: stdin, output: stdout }) : null;
    let page;
    try {
        page = await sessionPage(context);
        listenForRateLimit(page);
        const sessionError = await ensureSession(page, reader);
        if (sessionError) return { sessionError };
        return await task((database, mode, minDay, selection = {}) => runBounded(page, TARGETS.filter(target =>
            (!selection.member || target.member === selection.member) &&
            (!selection.kind || target.kind === selection.kind)), mode, {
            navigate,
            gate: visibleGate,
            bridge: (action, record) => bridge([action, "--database", database], record,
                "hearts2line_backfill.py"),
        }, minDay));
    } finally {
        reader?.close();
        await closeSession(context, page);
    }
}

export async function collectCoverageRound(page, { cutoff, until, ranges, archive, selected, reportProgress }) {
    const context = page.context();
    const batches = [];
    const records = [];
    const first = TARGETS.find(({ member, kind }) => !selected || selected.includes(member + ":" + kind));
    const started = performance.now();
    let opened = null;
    if (first) reportProgress(first.member, first.kind, "preflight", 0);
    const round = await collectRound(page, {
        selected,
        probeFirstList: true,
        async checkSession(tab, reader, target) {
            const url = activityUrl(target.id, target.kind);
            const issue = await navigate(tab, url, true);
            if (!issue) opened = url;
            return issue;
        },
        async discover(page, id, kind, navigate, gate) {
            const { member } = TARGETS.find(target => target.id === id && target.kind === kind);
            const initial = kind === first.kind && id === first.id;
            const start = initial ? started : performance.now();
            const metrics = { lists: initial ? 1 : 0, details: 0, detailMs: 0, firstLoadMs: 0 };
            // Only consume the verified page once. Retries and restores must navigate.
            const openList = (tab, url, profile) => {
                const current = opened;
                opened = null;
                if (current === url && sameOfficialPage(tab.url(), url)) return null;
                metrics.lists++;
                return navigate(tab, url, profile);
            };
            const progress = (stage, count, step) => reportProgress(member, kind, stage, count, step);
            const list = historyPage(page, id, { navigate: openList, gate, progress, archive, member, metrics },
                                     Infinity, kind, true);
            const batch = await scanCoverage({
                async open() {
                    const result = await list.open();
                    metrics.firstLoadMs = Math.round(performance.now() - start);
                    return result;
                },
                read: list.read,
            }, { cutoff, until, covered: ranges[member + ":" + kind] || [] });
            metrics.elapsedMs = Math.round(performance.now() - start);
            metrics.detailMs = Math.round(metrics.detailMs);
            metrics.reused = batch.records.filter(record => record.archive_reuse).length;
            records.push(...batch.records.map(record => ({ ...record, member, kind })));
            batches.push({ member, kind, metrics, reason: batch.reason, head: null, count: batch.records.length,
                stop: batch.stop, skips: batch.skipReasons, coverage: batch.coverage });
            return { issue: batch.issue, skipped: batch.skipped };
        },
        interrupt: () => rateLimitedContexts.has(context) ? "rate_limited" : null,
    });
    return { ...round, records, batches };
}

async function main() {
    const [mode, ...args] = process.argv.slice(2);
    const { defaultDir, profile } = resolveBrowserSettings();
    const data = resolve(process.env.HEARTS2LINE_HOME || defaultDir);
    const inspect = mode === "inspect-session";
    const cloud = mode === "sync" && args.length === 1 && args[0] === "--cloud";
    const localBackground = mode === "sync" && args.length === 3
        && args[0] === "--background" && args[1] === "--database" && Boolean(args[2]);
    const background = cloud || localBackground;
    const selected = cloud && process.env.HEARTS2LINE_SELECTED !== undefined
        ? JSON.parse(process.env.HEARTS2LINE_SELECTED) : undefined;
    if (selected !== undefined) validateSelection(selected);
    const database = cloud ? null : localBackground ? resolve(args[2]) : join(data, "timeline.sqlite");
    if (mode === "history-pilot") {
        const [rawCards, rawPages, rawBatch, member = "ian"] = args;
        const budget = [rawCards, rawPages, rawBatch];
        const [cardLimit, pageLimit, batchSize] = budget.map(Number);
        const target = TARGETS.find(item => item.member === member && item.kind === "comment");
        if (args.length < 3 || args.length > 4 || !target || budget.some(value => !/^\d+$/.test(value))
                || cardLimit < 1 || cardLimit > 300 || pageLimit < 1 || pageLimit > 20
                || batchSize < 1 || batchSize > cardLimit) {
            throw new Error("用法：history-pilot <卡片上限 1–300> <渲染批次上限 1–20> <保存批大小> [ian]");
        }
        if (!process.env.HEARTS2LINE_HOME || data === resolve(defaultDir)
                || !await stat(data).then(item => item.isDirectory(), () => false)
                || !await stat(profile).then(item => item.isDirectory(), () => false)) {
            throw new Error("需要独立试点目录和既有专用浏览器配置");
        }
        const dataRoot = await realpath(data);
        const dailyRoot = await realpath(defaultDir).catch(() => resolve(defaultDir));
        const dbPath = join(dataRoot, "timeline.sqlite");
        if (dataRoot.toLowerCase() === dailyRoot.toLowerCase()
                || (await realpath(dbPath).catch(() => dbPath)).toLowerCase() !== dbPath.toLowerCase()) {
            throw new Error("试点数据库必须位于独立目录且不能是链接");
        }
        const official = host => host === "weverse.io" || host.endsWith(".weverse.io");
        const context = await persistent(profile, "sync");
        const restrictedDocuments = new WeakMap();
        let page;
        try {
            context.on("response", response => {
                if (!official(new URL(response.url()).hostname)) return;
                if (response.status() === 429) rateLimitedContexts.add(context);
                if (response.request().resourceType() === "document" && [401, 403].includes(response.status())) {
                    restrictedDocuments.set(response.frame().page(), statusPause(response.status()));
                }
            });
            page = await sessionPage(context);
            const gate = async (tab, profilePage) => await visibleGate(tab, profilePage) || restrictedDocuments.get(tab);
            const live = historyPage(page, target.id,
                                     { navigate, gate }, pageLimit);
            const command = (action, body) => bridge([action, "--database", dbPath], { ...body, member: target.member }, "hearts2line_history.py");
            const result = await runHistory({ ...live, state: () => command("state", {}), save: body => command("commit", body) },
                                            { cards: cardLimit, batch: batchSize });
            console.log(JSON.stringify(result));
            return result.errors ? 2 : 0;
        } finally {
            await closeSession(context, page);
        }
    }
    const specific = args.length === 3 && args[1] === "ian" && ["post", "comment"].includes(args[2]);
    if (mode === "backfill" && (args.length === 1 || specific) && ["both", "first", "resume", "replay"].includes(args[0])) {
        if (!process.env.HEARTS2LINE_HOME || data === resolve(defaultDir)) {
            throw new Error("请为有界回填指定独立的 HEARTS2LINE_HOME。");
        }
        const phases = args[0] === "both" ? ["first", "resume"] : [args[0]];
        const report = await withBackfillBrowser(async (run) => {
            const results = [];
            for (const phase of phases) {
                results.push({ phase, lists: await run(database, phase, null, { member: args[1], kind: args[2] }) });
            }
            return results;
        });
        console.log(JSON.stringify(report));
        return Array.isArray(report) && report.every(batch => batch.lists.every(row => !row.issue)) ? 0 : 2;
    }
    if (mode === "history") {
        console.log(JSON.stringify(bridge(["history", "--database", database]), null, 2));
        return 0;
    }
    if (mode === "review-reply" && args.length === 3 && args[0] === "ian") {
        const [member, review_key, url] = args;
        console.log(JSON.stringify(bridge(["save", "--database", database], { member, kind: "reply", review_key, url })));
        return 0;
    }
    if (!["inspect-session", "login", "sync", "verify"].includes(mode) || (args.length && !background)) {
        console.error("用法：node hearts2line_sync.mjs inspect-session | login | sync | verify | history | history-pilot <cards> <pages> <batch> [ian] | backfill <both|first|resume|replay> [ian post|comment] | review-reply <ian> <本地观察键> <官方父线程URL>");
        return 1;
    }
    if (inspect && (!stdin.isTTY || !(await stat(profile).catch(() => null))?.isDirectory())) {
        console.error("会话观察需要交互式终端和已存在的项目专用浏览器配置。");
        return 1;
    }
    if (!background && !inspect) await mkdir(data, { recursive: true });
    const reader = !background && stdin.isTTY ? createInterface({ input: stdin, output: stdout }) : null;
    const control = cloud && process.env.HEARTS2LINE_MANAGED_WORKER === "1"
        ? createInterface({ input: stdin, crlfDelay: Infinity }) : null;
    let context, page, closingSession;
    let cancelled = false, finished = false;
    const close = () => closingSession ??= closeSession(context, page);
    try {
        if (control) {
            const commands = control[Symbol.asyncIterator]();
            if ((await commands.next()).value !== "start") return 1;
            // The parent closes its pipe when the watchdog stops the round.
            void commands.next().then(() => {
                if (finished) return;
                cancelled = true;
                if (context) void close().catch(() => {});
            }).catch(() => {});
        }
        const browserStart = performance.now();
        context = await persistent(profile, background ? "background" : mode);
        if (cancelled) return 1;
        page = await sessionPage(context);
        const startupMs = Math.round(performance.now() - browserStart);
        if (mode === "login" || inspect) {
            if (!reader) throw new Error("请使用交互式终端。");
            await page.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 30000 });
            const closed = new Promise(done => context.once("close", () => done(null)));
            const confirmation = await Promise.race([closed, reader.question(inspect
                ? "只观察现有会话。看到成员动态或官方登录、验证提示后，按 Enter 正常关闭窗口。"
                : "看到成员动态后，请保留浏览器窗口，回到这里按 Enter 保存会话并正常关闭。")]);
            if (!inspect && confirmation === null) {
                console.error("浏览器已手动关闭，跳过了项目的会话保存步骤。");
                return 1;
            }
            return 0;
        }
        listenForRateLimit(page);
        if (background) {
            watchWeverseRateLimits(context, value => {
                if (cloud) console.log(JSON.stringify({ rate_limit: value }));
            });
        }
        if (cloud) {
            const {cutoff, until, ranges} = JSON.parse(process.env.HEARTS2LINE_SCAN_WINDOW);
            const archive = process.env.HEARTS2LINE_ARCHIVE_INDEX
                ? JSON.parse(await readFile(process.env.HEARTS2LINE_ARCHIVE_INDEX, 'utf8')) : {};
            const reportProgress = (member, kind, stage, count, step = 0) =>
                console.log(JSON.stringify({ progress: { member, kind, stage, count, step } }));
            const round = await collectCoverageRound(page, { cutoff, until, ranges, archive, selected, reportProgress });
            if (cancelled) return 1;
            if (round.rows.some(row => row.result === "rate_limited") && !rateLimitedContexts.has(context))
                console.log(JSON.stringify({ rate_limit: null }));
            console.log(JSON.stringify({ ...round, startupMs }));
            return round.rows.some(row => row.paused > 0) ? 2 : 0;
        }
        const rounds = mode === "verify" ? 2 : 1;
        let paused = false;
        for (let index = 0; index < rounds; index++) {
            const rows = await runRound(page, reader, database, background ? {
                recordPauses: false,
                interrupt: () => rateLimitedContexts.has(context) ? "rate_limited" : null,
            } : undefined);
            console.log(JSON.stringify({ round: index + 1, rows }));
            if (rows.some(row => row.result === "local_write_failed")) return 1;
            paused = rows.some(row => row.paused > 0);
            if (paused) break;
        }
        return paused ? 2 : 0;
    } finally {
        finished = true;
        if (control) {
            control.close();
            stdin.pause();
        }
        reader?.close();
        if (context) await close();
    }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
    main().then((code) => { process.exitCode = code; }).catch(() => {
        console.error("运行暂停。请检查项目专用浏览器、运行时和 SQLite 路径。");
        process.exitCode = 1;
    });
}

