"""Pipe-based collection and atomic GitHub commits for the cloud reader."""

from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPException
import json
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request

from hearts2line_archive import FORMAT, HOSTS, MANIFEST, encode, load_shards, memory_shards
from hearts2line_data import Store
from hearts2line_sync import save
from hearts2line_web_sync import LISTS, RESULTS, browser_command, normalize_report_rows

TOKEN_ENV = "HEARTS2LINE_GITHUB_TOKEN"


def collect_online(checkpoints=None):
    command, environment = browser_command("sync", "--cloud")
    environment = {key: value for key, value in environment.items() if key.upper() != TOKEN_ENV}
    environment["HEARTS2LINE_CHECKPOINTS"] = json.dumps(checkpoints or {})
    process = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, encoding="utf-8", check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process.returncode not in (0, 2) or not process.stdout:
        raise ValueError("Collection did not return a completed report")
    return json.loads(process.stdout)


COVERAGE = {"checkpoint", "date_boundary", "confirmed_end", "incomplete"}


REASONS = {**RESULTS, "page_budget": "达到批次上限", "tail_unverified": "列表未增长，末尾未经确认",
           "list_shifted": "列表顺序变化", "batch_shifted": "批次顺序变化", "repeat_batch": "重复批次",
           "outside_type": "范围外活动", "restricted": "受限内容", "reply_or_unmatched": "回复未能匹配",
           "unidentified_reply": "无法识别回复", "identity_unverified": "身份未核实",
           "detail_unavailable": "详情读取失败"}


def batch_diagnostics(report):
    batches = {(b["member"], b["kind"]): b for b in report.get("batches", [])}
    if "batches" not in report or (batches and not any("stop" in b for b in batches.values())):
        return ()
    notes = []
    for row in report["rows"]:
        batch = batches.get((row["member"], row["kind"]), {})
        counts = batch.get("skips", {})
        if any(type(n) is not int or n < 0 for n in counts.values()) or sum(counts.values()) != row["skipped"]:
            raise ValueError("Invalid skip counts")
        detail = "、".join(f"{REASONS.get(key, '其他')} {n}" for key, n in counts.items()) or "无"
        stop = row["result"] if row["errors"] and row["result"] in RESULTS else batch.get("stop", row["result"])
        notes.append(f"跳过明细：{detail}。停止原因：{REASONS.get(stop, '其他读取异常')}。")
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
            if not row["errors"] and row["result"] != "not_checked":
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
