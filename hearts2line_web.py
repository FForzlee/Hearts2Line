"""Read-only Hearts2Line server. All application assets are served from loopback."""

import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from html import escape
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_urlsafe, compare_digest
import sqlite3
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

from hearts2line_data import SINGAPORE, WINDOW_START, Scope, Store
from hearts2line_web_sync import LISTS, RESULTS, SyncJob, run_online_sync

LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8765
SOURCE = "weverse"
COMMUNITY = "hearts2hearts"
HOSTS = {SOURCE: "weverse.io"}
MEMBERS = {"ian": "Ian", "stella": "Stella"}
KINDS = {"post": "帖子", "comment": "评论", "reply": "回复"}
PAGE_SIZES = (3, 10, 20)
STATIC = Path(__file__).with_name("hearts2line_web.css")
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
       "script-src 'self'; connect-src 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")


def filters_from(query):
    raw = parse_qs(query, keep_blank_values=True, max_num_fields=24)
    form = {key: raw.get(key, [""])[-1] for key in ("member", "kind", "start", "end", "size", "page")}
    if form["kind"] and form["kind"] not in KINDS:
        raise ValueError("请选择有效的动态类型。")
    start = date.fromisoformat(form["start"]) if form["start"] else WINDOW_START.date()
    end = date.fromisoformat(form["end"]) if form["end"] else None
    if end and start > end:
        raise ValueError("结束日期须晚于或等于开始日期。")
    size = int(form["size"] or 10)
    page = int(form["page"] or 1)
    if size not in PAGE_SIZES or page < 1:
        raise ValueError("分页参数无效。")
    form["size"] = str(size)
    selection = dict(source=SOURCE, community=COMMUNITY, subscribed_only=False,
                     member_key=form["member"] or None, kind=form["kind"] or None,
                     since=datetime.combine(start, time.min, SINGAPORE),
                     until=datetime.combine(end + timedelta(days=1), time.min, SINGAPORE) if end else None)
    return form, selection, page, size


def option(value, label, selected):
    flag = " selected" if value == selected else ""
    return f'<option value="{escape(value)}"{flag}>{escape(label)}</option>'


def filter_form(form, members):
    def value(name):
        return escape(form[name])
    member_options = option("", "全部成员", form["member"]) + "".join(
        option(key, label, form["member"]) for key, label in members.items())
    kind_options = option("", "全部类型", form["kind"]) + "".join(
        option(key, label, form["kind"]) for key, label in KINDS.items())
    sizes = "".join(option(str(size), f"{size} 条", form["size"]) for size in PAGE_SIZES)
    return f"""
    <form class="filters" action="/" method="get">
      <label>成员<select name="member">{member_options}</select></label>
      <label>类型<select name="kind">{kind_options}</select></label>
      <label>起始日期<input type="date" name="start" value="{value('start')}"></label>
      <label>结束日期<input type="date" name="end" value="{value('end')}"></label>
      <label>每页<select name="size">{sizes}</select></label>
      <div class="actions"><button class="primary" type="submit">筛选</button><a href="/">清除</a></div>
    </form>"""


def return_target(query):
    try:
        form, _, _, _ = filters_from(query)
    except (ValueError, OverflowError):
        return "/"
    parameters = {key: value for key, value in form.items() if value}
    if parameters.get("size") == "10":
        del parameters["size"]
    return "/?" + urlencode(parameters) if parameters else "/"


def sync_panel(token, query, job):
    running = job.state == "running"
    disabled = " disabled" if running else ""
    target = escape("/sync" + return_target(query)[1:])
    latest = job.latest
    progress = ('<p role="status" data-sync-state="running">正在检查首批合格记录，仍可阅读本地历史。</p>'
                if running else "")
    summary = ""
    rows_html = ""
    if latest:
        messages = {
            "complete": ("完成", "首批检查完成。"),
            "paused": ("暂停", "本轮已暂停，已存记录仍可阅读。"),
            "failed": ("失败", "本轮检查失败。请检查项目专用浏览器、运行时或本地数据库。"),
        }
        label, message = messages[latest.state]
        ended = latest.ended_at.astimezone(SINGAPORE)
        time_label = ended.strftime("%Y-%m-%d %H:%M:%S")
        totals = "新增与编辑合计未取得。"
        if latest.rows and any(row[-1] != RESULTS["not_checked"] for row in latest.rows):
            added = sum(row[0] for row in latest.rows if row[-1] != RESULTS["not_checked"])
            edited = sum(row[1] for row in latest.rows if row[-1] != RESULTS["not_checked"])
            totals = f"共新增 {added} 条，编辑 {edited} 条。"
        current = f' role="status" data-sync-state="{job.state}"' if job.state == latest.state else ""
        summary = (f'<p{current}><strong>上次检查</strong> · <time datetime="{ended.isoformat(timespec="seconds")}">'
                   f'{time_label}（UTC+8）</time> · {label}。{message}{totals}</p>')
        if job.summary_write_failed:
            summary += '<p>本次摘要未能写入本机文件。</p>'
        rows = latest.rows or ((None, None, None, None, None, "未取得结果"),) * len(LISTS)
        lines = []
        for (member, kind), (*counts, result) in zip(LISTS, rows):
            if result == RESULTS["not_checked"]:
                counts = [None] * len(counts)
            columns = "".join(f"<td>{count if count is not None else '—'}</td>" for count in counts)
            lines.append(f'<tr data-sync-list="{member}-{kind}"><th scope="row">{MEMBERS[member]} · {KINDS[kind]}</th>'
                         f"{columns}<td>{escape(result)}</td></tr>")
        rows_html = (
            '<div class="sync-results"><table aria-label="本轮各列表结果"><thead><tr>'
            '<th scope="col">列表</th><th scope="col">新增</th><th scope="col">编辑</th>'
            '<th scope="col">重复</th><th scope="col">跳过</th><th scope="col">错误</th>'
            '<th scope="col">结果</th></tr></thead><tbody>' + "".join(lines) + "</tbody></table></div>"
        )
    poll = '<script defer src="/sync-status.js"></script>' if running else ""
    return f"""
    <section class="sync-panel" aria-label="检查新动态">
      <form method="post" action="{target}">
        <input type="hidden" name="token" value="{escape(token)}">
        <input type="hidden" name="generation" value="{job.generation}">
        <button class="primary" type="submit"{disabled}>检查新动态</button>
        <p>本次只检查 Ian 和 Stella 各自帖子、评论列表首批合格记录，每个列表最多保存一条。</p>
      </form>
      {progress}{summary}{rows_html}{poll}
    </section>"""


def layout(inner, token, panel=""):
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hearts2Line · 本地历史</title><link rel="stylesheet" href="/reading.css"><link rel="icon" href="/favicon.ico">
</head><body><a class="skip" href="#reading">跳到时间线</a>
<header class="top"><div class="identity"><a href="/">Hearts2Line</a><span>本地历史</span></div>
<form method="post" action="/quit"><input type="hidden" name="token" value="{escape(token)}"><button class="quiet" type="submit">退出服务</button></form></header>
<main id="main">{panel}<div id="reading" class="reading-column" tabindex="-1">{inner}</div></main>
<footer class="foot">本地只读 · 日期采用 UTC+8</footer></body></html>"""


def body_html(row):
    status = row["body_status"]
    if row["body_text"] is not None and status != "empty":
        note = '<span class="note">仅存部分原文</span>' if status == "truncated" else ""
        return f'{note}<div class="body-copy">{escape(row["body_text"])}</div>'
    text = "无正文" if status == "empty" else "本地暂无正文"
    return f'<p class="muted">{text}</p>'


def event_date(row):
    if row["published_at_utc"]:
        local = datetime.fromisoformat(row["published_at_utc"]).astimezone(SINGAPORE)
        return local.date().isoformat(), local.strftime("%H:%M:%S")
    return row["observed_date"] or "日期未确认", "仅日期"


def official_link(store, scope, url, label):
    try:
        allowed = store._page_url(scope, url) if url else None
    except (TypeError, ValueError):
        allowed = None
    if not allowed:
        return ""
    return (f'<a class="official" href="{escape(allowed)}" target="_blank" '
            f'rel="noopener noreferrer">{escape(label)}</a>')


def context_html(store, row, scope):
    if row["kind"] == "post":
        return ""
    context = store.context_for(row["id"])
    parts = []
    if context["parent_message"]:
        url = row["official_url"] or ""
        root_url, separator, comment_id = url.rpartition("/comment/")
        link = ""
        if separator and root_url.rsplit("/", 1)[-1] == row["root_post_ref"]:
            if row["kind"] == "comment":
                link = official_link(store, scope, root_url, "在 Weverse 查看原帖")
            elif comment_id == row["parent_comment_ref"]:
                link = official_link(store, scope, url, "在 Weverse 查看被回复的原评论")
        parts.append(f'<p class="muted">上文不可见</p>{link}')
    root, parent = context["root"], context["parent"]
    for label, item in (("原帖", root), ("被回复的原评论", parent if row["kind"] == "reply" else None)):
        if item is not None and (item["body_status"] != "unknown" or item["official_url"]):
            link = official_link(store, scope, item["official_url"], "在 Weverse 查看" + label)
            parts.append(f'<section class="ancestor"><h3>{label}</h3>{body_html(item)}{link}</section>')
    if not parts:
        parts.append('<p class="muted">上文不可见</p>')
    return f'<details><summary>已存上文</summary>{"".join(parts)}</details>'


def event_card(store, row):
    day, clock = event_date(row)
    scope = Scope(row["source"], row["community"], row["member_key"])
    media = store.media_entries(row["id"])
    links = [official_link(store, scope, link, label) for label, link in media]
    if row["official_url"] not in {url for _, url in media}:
        links.append(official_link(store, scope, row["official_url"], "在 Weverse 查看原页"))
    return f"""
    <li class="entry" data-event-id="{row['id']}">
      <div class="event-time"><time>{escape(day)}</time><span>{escape(clock)}</span></div>
      <article class="card">
        <header><h2>{escape(row["display_name"])}</h2><span class="kind">{KINDS[row["kind"]]}</span></header>
        {body_html(row)}
        <div class="official-links">{''.join(links)}</div>
        {context_html(store, row, scope)}
      </article>
    </li>"""


def page_links(form, page, last):
    def link(number, label, direction):
        if not 1 <= number <= last:
            return ""
        params = {key: value for key, value in form.items() if value and key != "page"}
        params["page"] = number
        return f'<a rel="{direction}" href="/?{escape(urlencode(params))}">{label}</a>'
    return (f'<nav class="pagination" aria-label="分页">{link(page - 1, "上一页", "prev")}'
            f'<span>第 {page} / {last} 页</span>{link(page + 1, "下一页", "next")}</nav>')


def timeline_page(database, query, token, panel=""):
    since = WINDOW_START.date()
    intro = f'<div class="headline"><h1>时间线</h1><p>从 {since.year} 年 {since.month} 月 {since.day} 日起的已存动态</p></div>'
    default_form = dict(member="", kind="", start="", end="", size="10", page="")
    try:
        form, selection, requested_page, size = filters_from(query)
    except (ValueError, OverflowError):
        warning = '<p class="notice">筛选参数无效。请检查日期范围和分页设置。</p>'
        return layout(intro + filter_form(default_form, MEMBERS) + warning, token, panel)
    members = dict(MEMBERS)
    form_html = filter_form(form, members)
    try:
        if not database.is_file():
            note = '<p class="notice">当前数据目录没有历史数据库。保存过动态后，重新打开本页即可查看。</p>'
            return layout(intro + form_html + note, token, panel)
        if not database.stat().st_size:
            note = '<p class="notice">当前数据库文件为空。</p>'
            return layout(intro + form_html + note, token, panel)
        with closing(Store(database, HOSTS, read_only=True)) as store:
            store.db.execute("BEGIN")
            members.update(store.db.execute(
                "SELECT member_key, display_name FROM members WHERE source = ? AND community = ? ORDER BY member_key",
                (SOURCE, COMMUNITY),
            ))
            total = store.timeline_count(**selection)
            if not total:
                has_history = store.timeline_count(source=SOURCE, community=COMMUNITY, subscribed_only=False)
                message = "没有符合筛选条件的动态。" if has_history else "数据库中暂无窗口内已确认的动态。"
                matches = '<p class="count" data-total="0">共 0 条动态</p>'
                return layout(intro + filter_form(form, members) + matches + f'<p class="notice">{message}</p>', token, panel)
            last = (total + size - 1) // size
            page = min(requested_page, last)
            rows = store.timeline(**selection, limit=size, offset=(page - 1) * size)
            cards = "".join(event_card(store, row) for row in rows)
            results = (f'<p class="count" data-total="{total}">共 {total} 条动态</p>'
                       f'<ol class="timeline">{cards}</ol>{page_links(form, page, last)}')
            return layout(intro + filter_form(form, members) + results, token, panel)
    except (ValueError, OSError, sqlite3.Error):
        failure = '<p class="notice">无法读取当前数据库。请检查数据库格式，或稍后重试。</p>'
        return layout(intro + form_html + failure, token, panel)


class ReadingServer(ThreadingHTTPServer):
    # Windows SO_REUSEADDR can let two unrelated services bind the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, database, port, *, sync_runner=run_online_sync):
        self.database = database.resolve()
        self.identity = sha256(os.path.normcase(str(self.database)).encode()).hexdigest()
        self.token = token_urlsafe(24)
        self.sync_job = SyncJob(self.database, sync_runner)
        super().__init__((LOOPBACK, port), ReadingHandler)

    @property
    def host(self):
        return f"{LOOPBACK}:{self.server_port}"


class ReadingHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # Search strings and private history stay out of HTTP logs.
        pass

    def send_content(self, body, mime="text/html; charset=utf-8", status=200, *, location=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-DNS-Prefetch-Control", "off")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if location is not None:
            self.send_header("Location", location)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def valid_host(self):
        if self.headers.get_all("Host") != [self.server.host]:
            self.send_content("无效的本机地址。", status=400)
            return False
        return True

    def do_GET(self):
        if not self.valid_host():
            return
        target = urlsplit(self.path)
        if target.path == "/":
            token = self.server.token
            panel = sync_panel(token, target.query, self.server.sync_job.snapshot())
            self.send_content(timeline_page(self.server.database, target.query, token, panel))
        elif target.path == "/sync/status":
            status = self.server.sync_job.snapshot()
            self.send_content(json.dumps({"running": status.state == "running"}), "application/json")
        elif target.path == "/sync-status.js":
            script = Path(__file__).with_name("hearts2line_web_status.js")
            self.send_content(script.read_bytes(), "text/javascript; charset=utf-8")
        elif target.path == "/reading.css":
            self.send_content(STATIC.read_bytes(), "text/css; charset=utf-8")
        elif target.path == "/favicon.ico":
            self.send_content(b"", status=204)
        elif target.path == "/__health":
            self.send_content(json.dumps({"hearts2line_reading": self.server.identity}), "application/json")
        else:
            self.send_content("未找到此页面。", status=404)

    def form_data(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 512:
            raise ValueError("Invalid form size")
        fields = parse_qs(self.rfile.read(size).decode("utf-8"), max_num_fields=2)
        if len(fields.get("token", ())) != 1:
            raise ValueError("Missing token")
        if not compare_digest(fields["token"][0].encode(), self.server.token.encode()):
            raise ValueError("Invalid token")
        return fields

    def do_POST(self):
        if not self.valid_host():
            return
        target = urlsplit(self.path)
        if target.path not in {"/sync", "/quit"}:
            self.send_content("未找到此页面。", status=404)
            return
        origins = self.headers.get_all("Origin")
        expected = ["http://" + self.server.host]
        if origins != expected and (origins is not None or target.path == "/sync"):
            self.send_content("请求来源无效。", status=403)
            return
        try:
            if target.path == "/sync" and self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError("Invalid sync form")
            fields = self.form_data()
            if target.path == "/sync":
                generation, = fields.get("generation", ())
                self.server.sync_job.start(int(generation))
        except ValueError:
            self.send_content("请求无效。", status=403)
            return
        if target.path == "/sync":
            self.send_content(b"", status=303, location=return_target(target.query))
            return
        if not self.server.sync_job.close_if_idle():
            self.send_content("检查进行中。请等待本轮结束，再退出服务。", status=409)
            return
        self.send_content("<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                          "<title>Hearts2Line 已退出</title><p>本地服务已退出。你可以关闭这个标签页。</p>")
        Thread(target=self.server.shutdown, daemon=True).start()


def same_instance(database, port):
    identity = sha256(os.path.normcase(str(database.resolve())).encode()).hexdigest()
    try:
        with closing(HTTPConnection(LOOPBACK, port, timeout=1)) as connection:
            connection.request("GET", "/__health")
            reply = connection.getresponse()
            if reply.status == 200:
                return json.loads(reply.read(256)).get("hearts2line_reading") == identity
    except (OSError, ValueError, AttributeError):
        pass
    return False


def main():
    parser = argparse.ArgumentParser(description="Hearts2Line 本地只读网页")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--port", type=int, default=int(os.environ.get("HEARTS2LINE_WEB_PORT", DEFAULT_PORT)))
    parser.add_argument("--no-browser", action="store_true", help="仅启动服务")
    args = parser.parse_args()
    address = f"http://{LOOPBACK}:{args.port}/"
    try:
        server = ReadingServer(args.database, args.port)
    except OSError:
        if not same_instance(args.database, args.port):
            print("本地端口已被其他服务占用。请关闭占用服务，或通过 HEARTS2LINE_WEB_PORT 选择其他端口。")
            return 1
        print("Hearts2Line 已启动，将打开已有页面。")
        if not args.no_browser:
            webbrowser.open(address)
        return 0
    with server:
        address = "http://" + server.host + "/"
        print(f"Hearts2Line 已启动：{address}", flush=True)
        print("在网页点“退出服务”，或回到此窗口按 Ctrl+C。", flush=True)
        if not args.no_browser and not webbrowser.open(address):
            print(f"默认浏览器未自动打开，请访问 {address}", flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            if not server.sync_job.close_if_idle():
                print("本轮检查完成后将退出。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

