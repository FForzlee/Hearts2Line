"""Pipe-based collection and atomic GitHub commits for the cloud reader."""

from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
from queue import Empty
import re
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import Request

from hearts2line_archive import FORMAT, HOSTS, MANIFEST, encode, load_shards, memory_shards
from hearts2line_data import SINGAPORE, Store
from hearts2line_sync import save
from hearts2line_web_sync import LISTS, RESULTS, TOKEN_ENV, browser_command, normalize_report_rows
from hearts2line_worker import collection_worker


COLLECTION_IDLE_SECONDS = 120
COLLECTION_STAGES = {
    "startup": "正在启动专用浏览器",
    "preflight": "正在确认浏览器会话",
    "open": "正在打开列表",
    "restore": "正在返回列表并恢复阅读位置",
    "next": "正在加载下一批",
    "card": "正在读取卡片和链接",
    "closing": "正在关闭专用浏览器并确认采集结束",
}
PROGRESS_ORDER = {stage: i for i, stage in enumerate(("preflight", "open", "restore", "next", "card"))}


def merge_coverage(ranges):
    if not isinstance(ranges, list) or any(
        not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int for n in pair)
        or not 0 <= pair[0] < pair[1] <= 253402300799999 for pair in ranges
    ):
        raise ValueError("Invalid coverage intervals")
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


class CollectionStalled(TimeoutError):
    def __init__(self, last, seconds):
        super().__init__("Collection stopped making progress")
        self.last, self.seconds = last, seconds


def progress_position(update, selected):
    if not isinstance(update, dict):
        return None
    pair = update.get("member"), update.get("kind")
    stage, count, step = update.get("stage"), update.get("count"), update.get("step", 0)
    if (pair not in selected or not isinstance(stage, str) or stage not in PROGRESS_ORDER
            or type(count) is not int or count < 0 or type(step) is not int or step < 0
            or (stage != "restore" and step) or (stage in ("preflight", "open") and count)):
        return None
    return selected.index(pair), count, PROGRESS_ORDER[stage], step


def archive_candidates(store):
    """Only export independently identified records whose required data is present."""
    candidates = {}
    for row in store.db.execute("""SELECT * FROM events WHERE source='weverse' AND community='hearts2hearts'
                                    AND member_key='ian' AND platform_event_id IS NOT NULL"""):
        key = ':'.join((row['member_key'], row['kind'], row['platform_event_id']))
        candidates[key] = {'complete': False}
        if (row['visibility'] != 'visible' or row['body_status'] != 'complete'
                or not row['published_at_utc'] or not row['observed_date'] or not row['official_url']):
            continue
        if row['kind'] == 'post':
            if store.db.execute('SELECT 1 FROM media_links WHERE event_id=?', (row['id'],)).fetchone():
                continue
            parent = None
        else:
            if not row['root_post_ref']:
                continue
            root = store.db.execute("""SELECT * FROM context WHERE source=? AND community=? AND kind='post'
                                       AND platform_event_id=?""", (row['source'], row['community'], row['root_post_ref'])).fetchone()
            if not root or root['visibility'] != 'visible' or root['body_status'] != 'complete':
                continue
            parent = root['body_text']
            if row['kind'] == 'reply':
                if not row['parent_comment_ref']:
                    continue
                parent_row = store.db.execute("""SELECT * FROM context WHERE source=? AND community=? AND kind='comment'
                                                AND platform_event_id=? AND root_post_ref=?""",
                                              (row['source'], row['community'], row['parent_comment_ref'], row['root_post_ref'])).fetchone()
                if not parent_row or parent_row['visibility'] != 'visible' or parent_row['body_status'] != 'complete':
                    continue
                parent = parent_row['body_text']
        candidates[key] = {'complete': True, 'body': row['body_text'], 'url': row['official_url'],
                           'day': row['observed_date'], 'instant': row['published_at_utc'], 'parent': parent}
    return candidates


def collect_online(scan_window=None, progress=None, selected=LISTS, *, rate_limit=None, archive=None, worker=collection_worker,
                   clock=monotonic, idle_timeout=COLLECTION_IDLE_SECONDS):
    if not selected or any(pair not in LISTS for pair in selected):
        raise ValueError("Invalid check selection")
    with TemporaryDirectory(prefix='hearts2line-check-') as directory:
        path = Path(directory) / 'archive.json'
        path.write_text(json.dumps(archive or {}, ensure_ascii=False), encoding='utf-8')
        return _collect_online(scan_window, progress, selected, rate_limit=rate_limit, archive_path=path,
                               worker=worker, clock=clock, idle_timeout=idle_timeout)


def _collect_online(scan_window, progress, selected, *, rate_limit, archive_path, worker, clock, idle_timeout):
    command, environment = browser_command("sync", "--cloud")
    environment['HEARTS2LINE_ARCHIVE_INDEX'] = str(archive_path)
    environment["HEARTS2LINE_SCAN_WINDOW"] = json.dumps(scan_window or {})
    environment["HEARTS2LINE_SELECTED"] = json.dumps([":".join(pair) for pair in selected])
    environment["HEARTS2LINE_MANAGED_WORKER"] = "1"
    member, kind = selected[0]
    last = dict(member=member, kind=kind, stage="startup", count=0)
    position = (-1, 0, 0, 0)
    deadline = clock() + idle_timeout
    report = None
    with worker(command, environment) as (process, receive):
        while True:
            remaining = deadline - clock()
            if remaining <= 0:
                raise CollectionStalled(last, idle_timeout)
            try:
                line = receive(timeout=remaining)
                if clock() >= deadline:
                    raise CollectionStalled(last, idle_timeout)
                if line is None:
                    status = process.wait(timeout=max(0, deadline - clock()))
                    break
            except (Empty, TimeoutExpired):
                raise CollectionStalled(last, idle_timeout) from None
            if isinstance(line, Exception):
                raise ValueError("Collection output could not be read") from line
            message = json.loads(line)
            if report is not None or not isinstance(message, dict):
                raise ValueError("Unexpected collection output")
            if "rate_limit" in message:
                if rate_limit:
                    rate_limit(message["rate_limit"])
                continue
            if "progress" in message:
                update = message["progress"]
                current = progress_position(update, selected)
                if current is None or current <= position:
                    continue
                last, position = update, current
            else:
                if not all(isinstance(message.get(key), list) for key in ("rows", "records", "batches")):
                    raise ValueError("Invalid collection report")
                report = message
                last = dict(last, stage="closing", step=0)
            deadline = clock() + idle_timeout
            if progress:
                progress(last)
        if status not in (0, 2) or report is None:
            raise ValueError("Collection did not return a completed report")
    return report


COVERAGE = {"checkpoint", "date_boundary", "confirmed_end", "incomplete"}


REASONS = {**RESULTS, "page_budget": "达到批次上限", "tail_unverified": "列表未增长，末尾未经确认",
           "boundary_unverified": "已到日期边界，部分卡片或排序未核实",
           "covered_interval": "时间段已归档",
           "list_shifted": "列表顺序变化", "batch_shifted": "批次顺序变化", "repeat_batch": "重复批次",
           "outside_type": "范围外活动", "restricted": "受限内容", "reply_or_unmatched": "回复未能匹配",
           "unidentified_reply": "无法识别回复", "identity_unverified": "身份未核实",
           "detail_unavailable": "详情读取失败"}


def batch_diagnostics(report):
    batches = {(b["member"], b["kind"]): b for b in report.get("batches", [])}
    if "batches" not in report or (batches and not any("stop" in b for b in batches.values())):
        return ()
    notes = []
    startup = report.get("startupMs")
    for row in report["rows"]:
        batch = batches.get((row["member"], row["kind"]), {})
        counts = batch.get("skips", {})
        if any(type(n) is not int or n < 0 for n in counts.values()) or sum(counts.values()) != row["skipped"]:
            raise ValueError("Invalid skip counts")
        detail = "、".join(f"{REASONS.get(key, '其他')} {n}" for key, n in counts.items()) or "无"
        stop = row["result"] if row["errors"] and row["result"] in RESULTS else batch.get("stop", row["result"])
        coverage = merge_coverage(batch.get("coverage", []))
        note = f"跳过明细：{detail}。停止原因：{REASONS.get(stop, '其他读取异常')}。"
        metrics = batch.get("metrics")
        fields = ("lists", "details", "reused", "elapsedMs", "firstLoadMs", "detailMs")
        if isinstance(metrics, dict) and all(type(metrics.get(k)) is int and 0 <= metrics[k] < 10**10 for k in fields):
            if type(startup) is int and 0 <= startup < 10**10:
                note += f"浏览器启动 {startup / 1000:.2f} 秒。"
                startup = None
            note += (f"列表加载 {metrics['lists']} 次，详情点击 {metrics['details']} 次，"
                     f"复用归档 {metrics['reused']} 条。"
                     f"共 {metrics['elapsedMs'] / 1000:.2f} 秒，首屏 {metrics['firstLoadMs'] / 1000:.2f} 秒，"
                     f"详情卡片 {metrics['detailMs'] / 1000:.2f} 秒。")
        if coverage:
            epoch = datetime(1970, 1, 1, tzinfo=timezone.utc).astimezone(SINGAPORE)
            spans = "、".join(" 至 ".join(
                (epoch + timedelta(milliseconds=edge)).strftime("%Y-%m-%d %H:%M:%S") for edge in pair
            ) for pair in coverage)
            note += f"本轮确认覆盖 {spans}（UTC+8）。"
        notes.append(note)
    return tuple(notes)


def apply_batches(store, report):
    rows = [dict(row) for row in report["rows"]]
    if [(r["member"], r["kind"]) for r in rows] != list(LISTS):
        raise ValueError("Unexpected list order")
    records = report["records"]
    batches = {(b["member"], b["kind"]): b for b in report["batches"]}
    if len(batches) != len(report["batches"]) or not batches.keys() <= set(LISTS):
        raise ValueError("Unexpected batches")
    if not isinstance(records, list):
        raise ValueError("Invalid collection records")
    offset = 0
    for key, row in zip(LISTS, rows):
        batch = batches.get(key)
        if batch is None:
            if not row["errors"] and row["result"] not in ("not_checked", "not_selected"):
                raise ValueError("Missing scan")
            continue
        count, reason = batch["count"], batch["reason"]
        if type(count) is not int or count < 0 or offset + count > len(records) or reason not in COVERAGE:
            raise ValueError("Invalid batch")
        head = batch["head"]
        if head is not None and (not isinstance(head, str) or not re.fullmatch(r"(post|comment|reply):[0-9]+-[0-9]+", head)):
            raise ValueError("Invalid head")
        row.update(inserted=0, updated=0, duplicate=0)
        for record in records[offset:offset + count]:
            if (record["member"], record["kind"]) != key or "pause" in record:
                raise ValueError("Invalid list membership")
            if record.get('archive_reuse') is True:
                kind = 'reply' if record.get('independent_reply_id') else key[1]
                event_id = (record.get('independent_reply_id') or record.get('independent_comment_id')
                            or record.get('url', '').rsplit('/', 1)[-1])
                if not store.db.execute("""SELECT 1 FROM events WHERE source='weverse' AND community='hearts2hearts'
                                           AND member_key=? AND kind=? AND platform_event_id=?""",
                                        (key[0], kind, event_id)).fetchone():
                    raise ValueError('Reused event missing from snapshot')
                row['duplicate'] += 1
                continue
            counts = save(store, record, cloud=True)
            row["inserted"] += counts["inserted"]
            row["updated"] += counts["updated"]
            row["duplicate"] += int(not any(counts.values()))
        offset += count
        if not row["errors"] or row["result"] not in RESULTS:
            row["result"] = reason
        if reason == "incomplete":
            row["errors"] = max(row["errors"], 1)
    if offset != len(records):
        raise ValueError("Unexpected records")
    return ("paused" if any(r["errors"] for r in rows) else "complete"), normalize_report_rows(rows)


def apply_round(store, report):
    if "batches" in report:
        return apply_batches(store, report)
    rows = [dict(row) for row in report["rows"]]
    normalize_report_rows(rows)
    records = report["records"]
    if not isinstance(records, list) or len(records) > len(LISTS):
        raise ValueError("Invalid collection records")
    keys = [(record["member"], record["kind"]) for record in records]
    found = [(row["member"], row["kind"]) for row in rows if row["result"] == "duplicate"]
    if keys != found or any("pause" in record for record in records):
        raise ValueError("Records do not match collected lists")

    by_list = dict(zip(keys, records))
    failed = False
    for row in rows:
        record = by_list.get((row["member"], row["kind"]))
        if failed:
            row.update(inserted=0, updated=0, duplicate=0, skipped=0, errors=0, result="not_checked")
        elif record is not None:
            try:
                counts = save(store, record, cloud=True)
            except (KeyError, ValueError, TypeError) as exc:
                # The service discards the staging snapshot on invalid input.
                raise ValueError("Invalid collected record") from exc
            row.update(counts)
            row["duplicate"] = int(not (counts["inserted"] or counts["updated"]))
            row["result"] = "inserted" if counts["inserted"] else "updated" if counts["updated"] else "duplicate"
        failed |= row["result"] == "local_write_failed"
    state = "failed" if failed else "paused" if any(row["errors"] for row in rows) else "complete"
    return state, normalize_report_rows(rows)


@dataclass(frozen=True)
class ArchiveChange:
    entries: dict
    files: dict
    removed: tuple


def prepare_change(store, before, upstream):
    after, data = memory_shards(store)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    if not changed:
        return None
    entries = {name: entry for name, entry in upstream.items() if name not in changed}
    entries.update({name: after[name] for name in changed if name in after})
    manifest = encode({**FORMAT, "shards": [entries[name] for name in sorted(entries)]})
    # Verify all current records before sending any bytes, including context-only changes.
    with closing(Store(":memory:", HOSTS)) as verified:
        load_shards(after, lambda name, _: data[name], verified)
    files = {name: data[name] for name in sorted(changed & after.keys())}
    files[MANIFEST] = manifest
    return ArchiveChange(entries, files, tuple(sorted((changed & upstream.keys()) - after.keys())))


class UploadError(Exception):
    pass


class BranchChanged(UploadError):
    pass


class UploadUnconfirmed(UploadError):
    pass


COMMIT_MUTATION = """mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}"""


class GitHubWriter:
    def __init__(self, repository, branch, token, open_url):
        self.repository, self.branch = repository, branch
        self._token = token
        self._open = open_url

    def __call__(self, expected, change):
        if not self._token:
            raise UploadError("服务端尚未配置 GitHub 写入凭据。")
        payload = {"query": COMMIT_MUTATION, "variables": {"input": {
            "branch": {"repositoryNameWithOwner": self.repository, "branchName": self.branch},
            "expectedHeadOid": expected,
            "message": {"headline": "Update Hearts2Line archive"},
            "fileChanges": {
                "additions": [{"path": "archive/" + name, "contents": b64encode(data).decode("ascii")}
                              for name, data in change.files.items()],
                "deletions": [{"path": "archive/" + name} for name in change.removed],
            },
        }}}
        request = Request("https://api.github.com/graphql", data=json.dumps(payload).encode("utf-8"),
                          headers={"User-Agent": "Hearts2Line-Reader", "Content-Type": "application/json",
                                   "Authorization": "Bearer " + self._token}, method="POST")
        try:
            with self._open(request, timeout=30) as response:
                result = json.loads(response.read(256 * 1024))
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403) and (exc.headers or {}).get("X-RateLimit-Remaining") != "0":
                raise UploadError(f"GitHub 写入权限不足或凭据无效（HTTP {exc.code}）。") from None
            if exc.code < 500:
                raise UploadError(f"GitHub 拒绝写入（HTTP {exc.code}）。") from None
            raise UploadUnconfirmed(f"GitHub 返回服务错误（HTTP {exc.code}），无法确认是否已保存。") from None
        except (URLError, OSError, HTTPException):
            raise UploadUnconfirmed("网络连接中断或超时，未收到 GitHub 写入回执。") from None
        except (ValueError, RecursionError):
            raise UploadUnconfirmed("GitHub 返回的写入回执无法核验。") from None

        try:
            if result.get("errors"):
                errors = result["errors"]
                if any(e.get("type") == "STALE_DATA" or "expected branch to point" in e.get("message", "").lower()
                       for e in errors):
                    raise BranchChanged("远端分支已前进，本轮内容仍保存在内存中。")
                if any(e.get("type") in ("FORBIDDEN", "UNAUTHORIZED", "INSUFFICIENT_SCOPES") for e in errors):
                    raise UploadError("GitHub 写入权限不足或凭据无效。")
                raise UploadError("GitHub 未接受本轮归档提交。")
            sha = result["data"]["createCommitOnBranch"]["commit"]["oid"]
        except (AttributeError, KeyError, TypeError):
            raise UploadUnconfirmed("GitHub 返回的提交信息无效，无法确认是否已保存。") from None
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha) or sha == expected:
            raise UploadUnconfirmed("GitHub 返回的提交信息无效，无法确认是否已保存。")
        return sha
