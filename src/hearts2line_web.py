"""Read-only Hearts2Line server. All application assets are served from loopback."""

import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import re
from html import escape
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import groupby
import json
import os
from pathlib import Path
from secrets import token_urlsafe, compare_digest
import sqlite3
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

from hearts2line_data import SINGAPORE, WINDOW_START, Scope, Store
from hearts2line_web_sync import (CHECK_SINCE, CHECK_SINCE_LABEL, LEGACY_COMPLETE_RESULTS, LISTS, LOGIN_EVIDENCE,
                                 RESULTS, SyncJob, run_online_sync)

LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8765
SOURCE = "weverse"
COMMUNITY = "hearts2hearts"
HOSTS = {SOURCE: "weverse.io"}
MEMBERS = {"ian": "Ian"}
KINDS = {"post": "帖子", "comment": "评论", "reply": "回复"}
PAGE_SIZES = (3, 10, 20)
FORM_LIMIT = 512
SNIPPET_THRESHOLD = 300
SNIPPET_CONTEXT = 85
CHECKED_RESULTS = {RESULTS[key] for key in ("inserted", "updated", "duplicate", "empty_list", "no_eligible", "checkpoint", "date_boundary", "confirmed_end")}
CHECKED_RESULTS.update(LEGACY_COMPLETE_RESULTS)
LOGIN_RESULTS = {RESULTS["login_required"], RESULTS["community_members_only"],
                 *(f'{RESULTS["login_required"]}（{reason}）' for reason in LOGIN_EVIDENCE.values())}
STATIC = Path(__file__).with_name("hearts2line_web.css")
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
       "script-src 'self'; connect-src 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")


def filters_from(query, *, start_default=WINDOW_START.date()):
    raw = parse_qs(query, keep_blank_values=True, max_num_fields=24)
    form = {key: raw.get(key, [""])[-1] for key in ("kind", "start", "end", "size", "page", "q")}
    if form["kind"] and form["kind"] not in KINDS:
        raise ValueError("请选择有效的动态类型。")
    start = date.fromisoformat(form["start"]) if form["start"] else start_default
    end = date.fromisoformat(form["end"]) if form["end"] else None
    if end and start > end:
        raise ValueError("结束日期须晚于或等于开始日期。")
    size = int(form["size"] or 10)
    page = int(form["page"] or 1)
    if size not in PAGE_SIZES or page < 1:
        raise ValueError("分页参数无效。")
    form["size"] = str(size)
    selection = dict(source=SOURCE, community=COMMUNITY, subscribed_only=False,
                     member_key="ian", kind=form["kind"] or None, query=form["q"],
                     since=datetime.combine(start, time.min, SINGAPORE),
                     until=datetime.combine(end + timedelta(days=1), time.min, SINGAPORE) if end else None)
    return form, selection, page, size


def option(value, label, selected):
    flag = " selected" if value == selected else ""
    return f'<option value="{escape(value)}"{flag}>{escape(label)}</option>'


def radio_group(name, label, choices, selected):
    chips = "".join(
        f'<label class="chip"><input type="radio" name="{name}" value="{escape(key)}"'
        f'{" checked" if key == selected else ""}><span>{escape(title)}</span></label>'
        for key, title in choices.items())
    if selected not in choices:
        chips += f'<input type="radio" name="{name}" value="{escape(selected)}" checked hidden>'
    return f'<div class="chip-group" role="radiogroup" aria-label="{label}">{chips}</div>'


def filter_form(form):
    def value(name):
        return escape(form[name])
    kinds = radio_group("kind", "类型", {"": "全部类型", **KINDS}, form["kind"])
    sizes = "".join(option(str(size), f"{size} 个讨论", form["size"]) for size in PAGE_SIZES)
    active = sum(bool(form[key]) for key in ("kind", "start", "end")) + (form["size"] != "10")
    filter_label = f"更多筛选 · {active} 项已启用" if active else "更多筛选"
    clear = ""
    if form["q"]:
        target = escape(reader_url(form, omit=("q", "page")))
        clear = f'<a href="{target}" data-clear-search>清空搜索</a>'
    reset = ""
    if active:
        target = escape(reader_url({"q": form["q"]}))
        reset = f'<a href="{target}">重置筛选</a>'
    searching = " data-searching" if form["q"] else ""
    return f"""
    <form id="reader-search" class="filters" role="search" action="/" method="get"{searching}>
      <div class="search-row">
        <label class="search-query"><span class="sr-only">搜索正文</span><input type="search" name="q" value="{value('q')}" placeholder="搜索原文"></label>
        <button class="primary" type="submit">搜索</button>
      </div>
      <div class="filter-tools">
        <details class="more-filters">
          <summary>{filter_label}</summary>
          <div class="filter-fields">
            <div class="kind-filter"><span>类型</span>{kinds}</div>
            <label>起始日期<input type="date" name="start" value="{value('start')}"></label>
            <label>结束日期<input type="date" name="end" value="{value('end')}"></label>
            <label>每页<select name="size">{sizes}</select></label>
            <button class="quiet" type="submit">应用筛选</button>
          </div>
        </details>
        {reset}{clear}
      </div>
    </form>
    <button class="search-shortcut quiet" type="button">搜索正文</button>"""


def reader_url(form, *, omit=()):
    parameters = {key: value for key, value in form.items() if value and key not in omit}
    if parameters.get("size") == "10":
        del parameters["size"]
    return "/?" + urlencode(parameters) if parameters else "/"


def return_target(query):
    try:
        form, _, _, _ = filters_from(query)
    except (ValueError, OverflowError):
        return "/"
    return reader_url(form)


def check_outcome(latest):
    completed = sum(row[-1] in CHECKED_RESULTS and row[4] == 0 for row in latest.rows)
    if any(row[-1] in LOGIN_RESULTS for row in latest.rows):
        return "login-paused", "登录暂停", completed
    if latest.state == "complete" and completed == len(LISTS) - sum(row[-1] == RESULTS["not_selected"] for row in latest.rows):
        return "complete", "全部完成", completed
    if completed:
        return "partial", "部分完成", completed
    if latest.state == "failed":
        return "failed", "检查失败", completed
    return "paused", "检查暂停", completed


def sync_panel(token, query, job, *, cloud=False, enabled=True, selected=LISTS):
    running = job.state == "running"
    disabled = " disabled" if running or not enabled else ""
    target = escape("/sync" + return_target(query)[1:])
    latest = job.latest
    source = "当前时间线" if cloud else "本地历史"
    activity = "检查选中的列表" if cloud else "检查首批合格记录"
    progress = (f'<p role="status" data-sync-state="running">正在{activity}，仍可阅读{source}。</p>'
                if running else "")
    summary = "" if running or cloud else '<p>每个列表最多保存一条符合条件的动态。</p>'
    rows_html = ""
    warning = ""
    if latest:
        outcome, label, completed = check_outcome(latest)
        ended = latest.ended_at.astimezone(SINGAPORE)
        time_label = ended.strftime("%Y-%m-%d %H:%M:%S")
        totals = "新增与编辑合计未取得。"
        checked = [row for row in latest.rows if row[-1] != RESULTS["not_checked"]]
        if checked:
            added = sum(row[0] for row in checked)
            edited = sum(row[1] for row in checked)
            totals = f"共新增 {added} 条，编辑 {edited} 条。"
        current = f' role="status" data-sync-state="{job.state}"' if job.state == latest.state else ""
        finished = '<p><strong>检查结束</strong></p>' if cloud and job.state == latest.state else ""
        summary = (f'<div{current} class="sync-summary">{finished}'
                   f'<p><strong>上次检查</strong> <time datetime="{ended.isoformat(timespec="seconds")}">'
                   f'{time_label}（UTC+8）</time></p><div class="sync-summary-line">'
                   f'<strong class="check-outcome" data-check-outcome="{outcome}">{label}</strong>'
                   f'<span>已完成 {completed} / {len(LISTS) - sum(row[-1] == RESULTS["not_selected"] for row in latest.rows)} 个列表</span></div>'
                   f'<p>{totals}</p></div>')
        if job.summary_write_failed:
            warning = '<p>本次摘要未能写入本机文件。</p>'
        rows = latest.rows or ((None, None, None, None, None, "未取得结果"),) * len(LISTS)
        lines = []
        for (member, kind), (*counts, result) in zip(LISTS, rows):
            if result in (RESULTS["not_checked"], RESULTS["not_selected"]):
                counts = [None] * len(counts)
            columns = "".join(f"<div><dt>{name}</dt><dd>{count if count is not None else '—'}</dd></div>"
                              for name, count in zip(("新增", "编辑", "重复", "跳过", "错误"), counts))
            note = latest.diagnostics[len(lines)] if latest.diagnostics else ""
            detail = f'<p class="sync-diagnostics">{escape(note)}</p>' if note else ""
            if result == RESULTS["collection_stalled"] and not running:
                summary += detail
                detail = ""
            lines.append(f'<li data-sync-list="{member}-{kind}"><strong>{MEMBERS[member]} {KINDS[kind]}</strong>'
                         f'<p class="list-outcome">{escape(result)}</p>{detail}<dl class="sync-counts">{columns}</dl></li>')
        rows_html = (
            '<details class="sync-details"><summary>查看各列表明细</summary>'
            '<ul class="sync-results" aria-label="上次检查各列表结果">' + "".join(lines) + "</ul></details>"
        )
    poll = '<script defer src="/sync-status.js"></script>' if running and not cloud else ""
    choices = ""
    if cloud:
        boxes = "".join(f'<label><input type="checkbox" name="list" value="{m}:{k}"'
                        f'{" checked" if (m, k) in selected else ""}{disabled}> {MEMBERS[m]} '
                        f'{"帖子" if k == "post" else "评论及回复"}</label> '
                        for m, k in LISTS)
        choices = (f'<fieldset><legend>本次检查</legend>{boxes}</fieldset>'
                   f'<p>最早查询 {CHECK_SINCE_LABEL}零点（UTC+8，含当天）。按艺人发言时间检查，跳过已确认归档的时间段。'
                   '</p><script defer src="/check-selection.js"></script>')
    form = f"""
        <form method="post" action="{target}">
          <input type="hidden" name="token" value="{escape(token)}">
          <input type="hidden" name="generation" value="{job.generation}">
          {choices}<button class="primary" type="submit"{disabled}>检查新动态</button>
        </form>"""
    status = f"{progress}{summary}{warning}{rows_html}{poll}"
    if cloud:
        return f'''<section aria-label="检查新动态">
          <details class="check-control"><summary>检查新动态</summary>{form}</details>
          {status}
        </section>'''
    return f'<aside class="sync-panel" aria-label="检查新动态" tabindex="0">{form}{status}</aside>'


def layout(inner, token, panel, *, cloud=False, loading=False, snapshot_loading=False, cloud_checks=False, quit_action="/quit"):
    since = min(CHECK_SINCE, WINDOW_START.date()) if cloud else WINDOW_START.date()
    mode = "云端阅读" if cloud_checks else "云端只读" if cloud else "本地只读"
    title = f" · {mode}" if cloud else ""
    reader_mode = ' data-cloud' if cloud else ''
    if snapshot_loading:
        reader_mode += ' data-snapshot-loading'
    reload_page = '<meta http-equiv="refresh" content="1">' if loading else ''
    if loading and not inner:
        inner = ('<div class="loading-feed" aria-hidden="true">'
                 '<i></i><i></i><i></i></div>')
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hearts2Line · 动态手记{title}</title><link rel="stylesheet" href="/reading.css"><link rel="icon" href="/favicon.ico">
<script defer src="/reading.js"></script>{reload_page}
</head><body{reader_mode}><a class="skip" href="#reading">跳到时间线</a>
<main class="workspace"><div class="side-column">
<header class="top"><div class="identity"><p>Ian</p>
<h1 class="sr-only">动态手记</h1><a class="wordmark" href="/">Hearts<span>2</span>Line</a></div>
<svg class="site-graphic" aria-hidden="true" viewBox="0 0 300 210" fill="none">
  <g stroke="currentColor" transform="rotate(-24 166 112)">
    <ellipse cx="166" cy="112" rx="158" ry="46"/>
    <ellipse cx="166" cy="112" rx="142" ry="67" opacity=".55"/>
    <circle cx="60" cy="78" r="4" fill="white"/>
  </g>
  <path d="M158 150C139 130 95 112 111 78Q128 52 158 81Q186 51 205 77C225 109 181 136 158 150Z"
        fill="currentColor" fill-opacity=".14" stroke="white" stroke-width="2" transform="rotate(12 158 110)"/>
  <path fill="#ffedac" d="M222 29Q224 49 242 51Q224 52 222 73Q220 52 202 51Q220 49 222 29Z"/>
  <path fill="white" d="M88 77Q89 89 100 90Q89 91 88 103Q87 91 76 90Q87 89 88 77Z"/>
</svg>
<button type="button" class="theme-switch quiet" hidden>跟随系统</button>
<form class="exit-form" method="post" action="{escape(quit_action)}"><input type="hidden" name="token" value="{escape(token)}"><button class="quiet" type="submit">退出服务</button></form></header>
{panel}</div><div id="reading" class="reading-column" tabindex="-1">{inner}</div></main>
<footer class="foot">{mode} · {since.year} 年 {since.month} 月 {since.day} 日起的已存动态 · 日期采用 UTC+8</footer></body></html>"""


def marked_text(text, query):
    if not query:
        return escape(text)
    return f'<mark>{escape(query)}</mark>'.join(escape(part) for part in text.split(query))


def body_html(row, query="", *, excerpt=True):
    status = row["body_status"]
    if row["body_text"] is not None and status != "empty":
        text = row["body_text"]
        full = f'<div class="body-copy" lang="ko">{marked_text(text, query)}</div>'
        hit = text.find(query) if query else -1
        if not excerpt or hit < 0 or len(text) <= SNIPPET_THRESHOLD:
            return full
        start = max(0, hit - SNIPPET_CONTEXT)
        end = min(len(text), hit + len(query) + SNIPPET_CONTEXT)
        if start == 0 and end == len(text):
            return full
        snippet = marked_text(text[start:end], query)
        return (f'<div class="body-copy hit-excerpt" lang="ko">{"…" if start else ""}{snippet}'
                f'{"…" if end < len(text) else ""}</div>'
                f'<details class="search-full"><summary>展开已存正文</summary>{full}</details>')
    text = "无正文" if status == "empty" else "本地暂无正文"
    return f'<p class="muted">{text}</p>'


def event_date(row):
    # Group on the existing sort key. For a day-only record this is an interval
    # boundary, so it supplies a group but never a display time.
    local = datetime.fromisoformat(row["earliest_utc"]).astimezone(SINGAPORE)
    clock = local.strftime("%H:%M") if row["published_at_utc"] else None
    return local.date(), clock


def event_time_html(row, show_date, *, day_only="仅日期"):
    day, clock = event_date(row)
    time_html = f'<time datetime="{clock}">{clock}</time>' if clock else day_only
    if show_date:
        date_html = f'<time datetime="{day.isoformat()}">{day.isoformat()}</time>'
        time_html = f"{date_html} · {time_html}" if time_html else date_html
    if not clock and row["observed_offset_minutes"] != SINGAPORE.utcoffset(None).total_seconds() / 60:
        time_html += f' · 原记录 {escape(row["observed_date"])}'
    return time_html


def checked_url(store, scope, url):
    try:
        return store._page_url(scope, url) if url else None
    except (TypeError, ValueError):
        return None


def official_link(url, label):
    if not url:
        return ""
    return (f'<a class="official" href="{escape(url)}" target="_blank" '
            f'rel="noopener noreferrer">{escape(label)}</a>')


def context_quote(item, url, label, missing, *, level, link_label, when="", query="",
                  collapsible=False, show_unknown_author=True):
    member = (item["member_key"] or "") if item else ""
    author = item["display_name"] if item else None
    if not author and show_unknown_author:
        author = "作者未知"
    member_attr = f' data-member="{escape(member)}"'
    time_html = f'<span class="context-time">{when}</span>' if when else ""
    if item is not None and item["body_status"] != "unknown":
        content = f'<blockquote>{body_html(item, query, excerpt=False)}</blockquote>'
    else:
        content = f'<p class="muted">{missing}</p>'
    link = f'<div class="context-links">{official_link(url, link_label)}</div>' if url else ""
    unknown = ' is-unknown' if author == "作者未知" else ""
    author_html = f'<span class="context-author{unknown}">{escape(author)}</span>' if author else ""
    meta = " ".join(part for part in (author_html, time_html) if part)
    meta_html = f'<div class="context-meta">{meta}</div>' if meta else ""
    quote = (f'<section class="context-quote"{member_attr}>'
             f'<h{level} class="context-label">{label}</h{level}>'
             f'{meta_html}'
             f'{content}{link}</section>')
    if collapsible:
        return f'<details class="context-details"{member_attr}><summary>{label}</summary>{quote}</details>'
    return quote


def parent_quote(store, row, scope, event_url, query):
    parent = store.context_for(row["id"])["parent"]
    parent_url = None
    reference = row["parent_comment_ref"]
    if reference and row["root_post_ref"]:
        for candidate in (parent["official_url"] if parent else None, event_url):
            url = checked_url(store, scope, candidate)
            page, _, comment_id = (url or "").partition("/comment/")
            if page.rsplit("/", 1)[-1] == row["root_post_ref"] and comment_id == reference:
                parent_url = url
                break

    when = ""
    if parent and parent["earliest_utc"]:
        when = event_time_html(parent, True, day_only="")
    elif parent and parent["observed_date"]:
        when = f'原记录 {escape(parent["observed_date"])}'
    quote = context_quote(parent, None, "被回复的原评论", "本地暂无被回复的原评论。",
                          level=4, link_label="在 Weverse 查看被回复的原评论", when=when, query=query,
                          show_unknown_author=False)
    return quote, parent_url


def root_quote(store, rows, *, cloud):
    first = rows[0]
    reference = first["thread_ref"]
    root = store.context_for(first["id"])["root"] if reference else None
    scope = Scope(first["source"], first["community"], first["member_key"])
    root_url = checked_url(store, scope, root["official_url"] if root else None)
    if reference and not root_url:
        # Preserve the containing-post link of a validated direct comment permalink.
        for row in rows:
            event_url = checked_url(store, scope, row["official_url"])
            if row["kind"] == "comment" and event_url:
                page = event_url.partition("/comment/")[0]
                if page.rsplit("/", 1)[-1] == reference:
                    root_url = checked_url(store, scope, page)
                    break
    missing = "本地暂无原帖上文。" if reference else "本地暂无可核对的原帖标识。"
    when = event_time_html(root, True) if root and root["earliest_utc"] else ""
    quote = context_quote(root, root_url, "原帖上文", missing, level=3,
                          link_label="在 Weverse 查看原帖", when=when, collapsible=cloud and root is not None and root["body_status"] != "unknown")
    return quote, root_url


def event_card(store, row, query, show_date, root_url, previous_member):
    time_html = event_time_html(row, False)
    scope = Scope(row["source"], row["community"], row["member_key"])
    event_url = checked_url(store, scope, row["official_url"])
    lead, parent_url = "", None
    if row["kind"] == "reply":
        lead, parent_url = parent_quote(store, row, scope, event_url, query)

    original_label = "在 Weverse 查看原页"
    media = {url: label if label != "查看原帖" else original_label
             for label, link in store.media_entries(row["id"])
             if (url := checked_url(store, scope, link))}
    links = [official_link(url, label) for url, label in media.items() if label != original_label]
    original_urls = [url for url, label in media.items() if label == original_label]
    if (event_url and row["kind"] == "reply" and row["platform_event_id"]
            and re.fullmatch(r"[0-9]+-[0-9]+", row["platform_event_id"])
            and event_url.endswith("/comment/" + str(row["parent_comment_ref"]))):
        links.append(official_link(event_url + "?anchor=" + row["platform_event_id"], "在 Weverse 查看回复"))
    elif event_url and event_url not in media and event_url not in (root_url, parent_url):
        original_urls.append(event_url)
    if parent_url:
        links.append(official_link(parent_url, "在 Weverse 查看被回复的原评论"))
    media_only = row["kind"] == "post" and row["body_status"] == "empty" and bool(media)
    continuation = not media_only and row["member_key"] == previous_member
    continuation_attr = " data-continuation" if continuation else ""
    date_html = f'<span class="event-date">{event_date(row)[0].isoformat()}</span>' if show_date else ""
    time_label = f'<span class="event-time">{time_html}</span>'
    text = body_html(row, query)
    restriction = ""
    if row["kind"] == "post" and row["visibility"] == "restricted":
        restriction = '<p class="note">密码帖 · 需要密码才能查看原帖</p>'
        text = restriction + (text if row["body_text"] else "")
    body = f'<div class="artist-copy">{text}</div>'
    stamp = f'<div class="entry-stamp">{date_html}{time_label}</div>'
    if original_urls:
        originals = "".join(official_link(url, original_label) for url in original_urls)
        links.append(f'<span class="official-originals">{originals}</span>')
    link_class = "official-links media-only" if media_only else "official-links"
    links_html = f'<div class="{link_class}">{"".join(links)}</div>' if links else ""
    return f"""
      <article id="entry-{row['id']}" class="entry card" data-event-id="{row['id']}" data-kind="{row['kind']}" data-member="{escape(row['member_key'])}"{continuation_attr}>
        <span class="kind">{KINDS[row["kind"]]}</span>
        <header class="entry-head"><h3 class="entry-name">{escape(row["display_name"])}</h3></header>
        {stamp}{lead}{restriction if media_only else body}{links_html}
      </article>"""


def thread_html(store, rows, day, query, *, cloud=False):
    root, root_url = "", None
    if rows[0]["kind"] != "post":
        root, root_url = root_quote(store, rows, cloud=cloud)
        root = f'<div class="thread-root">{root}</div>'
    show_date = any(event_date(row)[0] != day for row in rows)
    cards = "".join(event_card(store, row, query, show_date, root_url,
                               rows[index - 1]["member_key"] if index else None)
                    for index, row in enumerate(rows))
    return f'<li class="thread" data-group-id="{rows[0]["group_id"]}">{root}{cards}</li>'


def timeline_html(store, rows, query, *, cloud=False):
    days = []
    for day, events in groupby(rows, key=lambda row: datetime.fromisoformat(row["group_utc"]).astimezone(SINGAPORE).date()):
        heading = f'<time datetime="{day.isoformat()}">{day.year} 年 {day.month} 月 {day.day} 日</time>'
        cards = "".join(thread_html(store, list(thread), day, query, cloud=cloud)
                        for _, thread in groupby(events, key=lambda row: row["group_id"]))
        days.append(f'<section class="timeline-day"><div class="day-heading"><h2>{heading}</h2>'
                    '<div class="day-controls"></div></div>'
                    f'<ol class="day-entries">{cards}</ol></section>')
    return '<div class="timeline">' + "".join(days) + '</div>'


def page_links(form, page, last):
    def link(number, label, direction):
        if not 1 <= number <= last:
            return ""
        target = escape(reader_url({**form, "page": number}))
        return f'<a rel="{direction}" href="{target}">{label}</a>'
    return (f'<nav class="pagination" aria-label="分页">{link(page - 1, "上一页", "prev")}'
            f'<span>第 {page} / {last} 页</span>{link(page + 1, "下一页", "next")}</nav>')


def render_timeline(store, query, *, cloud=False):
    try:
        start = min(CHECK_SINCE, WINDOW_START.date()) if cloud else WINDOW_START.date()
        filters = filters_from(query, start_default=start)
        if cloud:
            filters[1]["floor"] = datetime.combine(start, time.min, SINGAPORE)
    except (ValueError, OverflowError):
        return invalid_filters()
    return timeline_content(store, filters, cloud=cloud)


def invalid_filters():
    form = dict(kind="", start="", end="", size="10", page="", q="")
    return filter_form(form) + '<p class="notice">筛选参数无效。请检查日期范围和分页设置。</p>'


def timeline_content(store, filters, *, cloud=False):
    form, selection, requested_page, size = filters
    total, groups, page, rows = store.grouped_timeline(**selection, page=requested_page, size=size)
    if not total:
        has_history = store.timeline_count(member_key="ian", source=SOURCE, community=COMMUNITY, subscribed_only=False)
        if not has_history:
            message = "数据库中暂无窗口内已确认的动态。"
        elif form["q"]:
            message = "当前筛选范围内没有匹配的艺人正文。"
        else:
            message = "没有符合筛选条件的动态。"
        matches = '<p class="count" data-total="0" data-groups="0">共 <b>0</b> 条动态 · <b>0</b> 个讨论</p>'
        return filter_form(form) + matches + f'<p class="notice">{message}</p>'
    last = (groups + size - 1) // size
    return (filter_form(form) +
            f'<p class="count" data-total="{total}" data-groups="{groups}">共 <b>{total}</b> 条动态 · <b>{groups}</b> 个讨论</p>'
            f'{timeline_html(store, rows, form["q"], cloud=cloud)}{page_links(form, page, last)}')


def timeline_page(database, query, token, panel=""):
    try:
        filters = filters_from(query)
    except (ValueError, OverflowError):
        return layout(invalid_filters(), token, panel)
    form = filters[0]
    try:
        if not database.is_file():
            note = '<p class="notice">当前数据目录没有历史数据库。保存过动态后，重新打开本页即可查看。</p>'
            return layout(filter_form(form) + note, token, panel)
        if not database.stat().st_size:
            note = '<p class="notice">当前数据库文件为空。</p>'
            return layout(filter_form(form) + note, token, panel)
        with closing(Store(database, HOSTS, read_only=True)) as store:
            store.db.execute("BEGIN")
            return layout(timeline_content(store, filters), token, panel)
    except (ValueError, OSError, sqlite3.Error):
        failure = '<p class="notice">无法读取当前数据库。请检查数据库格式，或稍后重试。</p>'
        return layout(filter_form(form) + failure, token, panel)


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
            if self.command == "POST":
                self.reject_post("无效的本机地址。", 400)
            else:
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
        elif target.path in ("/reading.js", "/sync-status.js", "/check-selection.js"):
            name = "hearts2line_web_reading.js" if target.path == "/reading.js" else "hearts2line_web_status.js"
            if target.path == "/check-selection.js":
                name = "hearts2line_selection.js"
            script = Path(__file__).with_name(name)
            self.send_content(script.read_bytes(), "text/javascript; charset=utf-8")
        elif target.path == "/reading.css":
            self.send_content(STATIC.read_bytes(), "text/css; charset=utf-8")
        elif target.path == "/favicon.ico":
            self.send_content(b"", status=204)
        elif target.path == "/__health":
            self.send_content(json.dumps({"hearts2line_reading": self.server.identity}), "application/json")
        else:
            self.send_content("未找到此页面。", status=404)

    def form_data(self, max_fields=2):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= FORM_LIMIT:
            raise ValueError("Invalid form size")
        fields = parse_qs(self.rfile.read(size).decode("utf-8"), max_num_fields=max_fields)
        if len(fields.get("token", ())) != 1:
            raise ValueError("Missing token")
        if not compare_digest(fields["token"][0].encode(), self.server.token.encode()):
            raise ValueError("Invalid token")
        return fields

    def reject_post(self, message, status):
        # Windows can abort the connection on close while a small form is still unread.
        # Discard only a bounded body before sending the rejection.
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if 0 < size <= FORM_LIMIT:
                self.connection.settimeout(1)
                self.rfile.read(size)
        except (ValueError, OSError):
            pass
        self.send_content(message, status=status)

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
            self.reject_post("请求来源无效。", 403)
            return
        if target.path == "/sync" and self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.reject_post("请求无效。", 403)
            return
        try:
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

