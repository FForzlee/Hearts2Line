"""Loopback reader for verified GitHub snapshots held in SQLite memory."""

import argparse
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from time import monotonic
from hashlib import sha256
from html import escape
from http.client import HTTPConnection, HTTPException
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sqlite3
from threading import Lock, Thread
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import webbrowser

from hearts2line_archive import ArchiveError, HOSTS, MANIFEST, load_shards, memory_shards, parse_manifest
from hearts2line_cloud_sync import (COLLECTION_STAGES, TOKEN_ENV, BranchChanged, CollectionStalled,
                                   GitHubWriter, UploadError, UploadUnconfirmed,
                                   apply_round, archive_candidates, batch_diagnostics, collect_online, merge_coverage, prepare_change)
from hearts2line_data import Store, SINGAPORE
from hearts2line_web import LOOPBACK, ReadingHandler, layout, render_timeline, return_target, sync_panel
from hearts2line_web_sync import (CHECK_SINCE, LISTS as LIST_ORDER, RESULTS, CheckSummary, SyncStatus,
                                 read_summary, write_atomic, write_summary)

DEFAULT_RATE_LIMIT_SECONDS = 3600


def rate_limit_deadline(value, now):
    try:
        if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
            try:
                return now + timedelta(seconds=int(value.strip()))
            except OverflowError:
                return datetime.max.replace(tzinfo=timezone.utc) - timedelta(days=1)
        if isinstance(value, str):
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is not None and deadline > now:
                return deadline.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        pass
    return now + timedelta(seconds=DEFAULT_RATE_LIMIT_SECONDS)


REPOSITORY = "FForzlee/Hearts2Line"
BRANCH = "main"
DEFAULT_PORT = 8766
CHECK_PORT = 8767
COMMIT_URL = f"https://api.github.com/repos/{REPOSITORY}/commits/{BRANCH}"
IDENTITY = sha256(os.path.normcase(str(Path(__file__).resolve())).encode()).hexdigest()


def runtime_fingerprint():
    digest = sha256()
    for path in sorted(Path(__file__).parent.iterdir()):
        if path.suffix in (".py", ".mjs", ".js", ".sql", ".css", ".json"):
            digest.update(path.name.encode() + b"\0" + sha256(path.read_bytes()).digest())
    return digest.hexdigest()


RUNTIME_VERSION = runtime_fingerprint()


class OlderService(Exception):
    pass


class CloudError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Snapshot:
    version: str
    manifest_sha256: str
    counts: dict
    store: Store
    entries: dict


class GitHubArchive:
    def __init__(self, open_url=None, direct_open=None):
        if open_url is None:
            open_url = build_opener(NoRedirect()).open
            direct_open = build_opener(ProxyHandler({}), NoRedirect()).open
        self.open_url = open_url
        self.direct_open = direct_open

    def read(self, url, label, maximum):
        routes = (self.open_url, self.direct_open) if self.direct_open else (self.open_url,)
        for attempt, opener in enumerate(routes, start=1):
            # ProxyHandler mutates Request in place; the direct attempt needs a fresh request.
            request = Request(url, headers={"User-Agent": "Hearts2Line-Reader", "Cache-Control": "no-cache"})
            try:
                with opener(request, timeout=12) as response:
                    data = response.read(maximum + 1)
                if len(data) > maximum:
                    raise CloudError(f"{label}超出预期字节数。")
                return data
            except HTTPError as exc:
                exc.close()
                raise CloudError(f"GitHub 无法提供{label}（HTTP {exc.code}）。") from None
            except (URLError, OSError, HTTPException) as exc:
                if attempt < len(routes):
                    continue
                reason = getattr(exc, "reason", exc)
                detail = f"（{reason.errno}）" if isinstance(reason, OSError) and reason.errno else ""
                raise CloudError(f"连接 GitHub 失败，无法读取{label}{detail}。请检查网络后重试。") from None

    def version(self):
        data = self.read(COMMIT_URL, "main 分支版本", 2 * 1024 * 1024)
        try:
            sha = json.loads(data)["sha"]
        except (UnicodeError, ValueError, KeyError, TypeError, RecursionError):
            raise CloudError("GitHub 返回的 main 提交信息无效。") from None
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise CloudError("GitHub 返回的 main 提交 SHA 无效。")
        return sha

    def load(self, sha):
        root = f"https://raw.githubusercontent.com/{REPOSITORY}/{sha}/archive/"
        manifest = self.read(root + MANIFEST, "归档清单", 2 * 1024 * 1024)
        entries = parse_manifest(manifest)
        store = Store(":memory:", HOSTS, check_same_thread=False)
        try:
            counts = load_shards(entries, lambda name, size: self.read(root + name, f"分片 {name}", size), store)
            counts["observations"] = store.db.execute("SELECT count(*) FROM event_observations").fetchone()[0]
            store.db.execute("PRAGMA query_only = ON")
            return Snapshot(sha, sha256(manifest).hexdigest(), counts, store, entries)
        except BaseException:
            store.close()
            raise


class CloudState:
    def __init__(self, source, collector=None, writer=None, summary_path=None, *, clock=lambda: datetime.now(timezone.utc)):
        self.source = source
        self.lock = Lock()
        self.snapshot = None
        self.error = None
        self.loading = False
        self.login_active = False
        self.load_failed = False
        self.closed = False
        self.collector = partial(collector, progress=self._progress, rate_limit=self._rate_limit) if collector is collect_online else collector
        self.live_collector = collector is collect_online
        self.clock = clock
        self.rate_path = summary_path.with_suffix(".weverse-pause.json") if summary_path else None
        self.rate_unreadable = False
        self.rate_until = self._read_rate_limit()
        self.rate_write_failed = False
        self.selected = LIST_ORDER
        self.progress_text = ""
        self.check_started = 0
        self.progress_at = None
        self.writer = writer
        self.summary_path = summary_path
        self.check = SyncStatus(latest=read_summary(summary_path) if summary_path else None)
        self.pending_marks = None
        self.mark_path = summary_path.with_suffix(".increment.json") if summary_path else None
        self.pending = None
        self.uploading = False
        self.upload_started = 0
        self.upload_elapsed = None
        self.upload_generation = 0
        self.upload_status = ""
        self.upload_error = ""

    def _read_rate_limit(self):
        if self.rate_path is None:
            return None
        try:
            data = json.loads(self.rate_path.read_text(encoding="utf-8"))
            value = datetime.fromisoformat(data["until"])
            if value.tzinfo is None:
                raise ValueError('Missing timezone')
            return value.astimezone(timezone.utc)
        except FileNotFoundError:
            try:
                self.rate_path.lstat()
            except FileNotFoundError:
                return None
            except OSError:
                pass
            self.rate_unreadable = True
            return None
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            self.rate_unreadable = True
            return None

    def _rate_limit(self, retry_after):
        with self.lock:
            deadline = rate_limit_deadline(retry_after, self.clock())
            self.rate_until = max(self.rate_until, deadline) if self.rate_until else deadline
            if self.rate_path:
                try:
                    self.rate_path.parent.mkdir(parents=True, exist_ok=True)
                    write_atomic(self.rate_path, {"until": self.rate_until.isoformat()})
                    self.rate_write_failed = False
                except OSError:
                    self.rate_write_failed = True

    def start_refresh(self):
        with self.lock:
            if self.loading or self.closed or self.check.state == "running" or self.pending is not None:
                return
            self.loading = True
            self.error = None
            version = self.snapshot.version if self.snapshot else None
            try:
                Thread(target=self._refresh, args=(version,), daemon=True).start()
            except RuntimeError:
                self.loading = False
                self.error = "无法启动云端加载，请重试。"

    def _refresh(self, current):
        replacement = None
        problem = None
        try:
            sha = self.source.version()
            if sha != current:
                replacement = self.source.load(sha)
        except CloudError as exc:
            problem = str(exc)
        except ArchiveError as exc:
            problem = f"归档校验失败。{exc}"
        except (OSError, ValueError, OverflowError, RecursionError, sqlite3.Error):
            problem = "归档读取或恢复失败，请重试。"
        finally:
            with self.lock:
                if self.closed:
                    if replacement:
                        replacement.store.close()
                else:
                    if replacement:
                        previous, self.snapshot = self.snapshot, replacement
                        if previous:
                            previous.store.close()
                    self.load_failed = problem is not None
                    self.error = problem
                self.loading = False

    def start_check(self, generation, selected):
        if not selected or any(pair not in LIST_ORDER for pair in selected):
            raise ValueError("Invalid check selection")
        with self.lock:
            if (self.collector is None or self.closed or self.loading or self.login_active or self.snapshot is None
                    or self.check.state == "running" or generation != self.check.generation
                    or self.pending is not None or self.rate_unreadable or (self.rate_until and self.clock() < self.rate_until)):
                return
            self.selected = selected
            self.progress_text = "正在启动浏览器并确认会话"
            self.check_started = monotonic()
            self.progress_at = self.check_started
            self.check = replace(self.check, generation=generation + 1, state="running")
            self.upload_status = self.upload_error = ""
            self.upload_elapsed = None
            try:
                Thread(target=self._check, args=(self.snapshot,), daemon=True).start()
            except RuntimeError:
                self._finish_check("failed", ())

    def _finish_check(self, state, rows, diagnostics=()):
        self.progress_at = None
        latest = CheckSummary(state, datetime.now(timezone.utc), rows, diagnostics)
        failed = False
        if self.summary_path:
            try:
                self.summary_path.parent.mkdir(parents=True, exist_ok=True)
                write_summary(self.summary_path, latest)
            except OSError:
                failed = True
        self.check = SyncStatus(self.check.generation, state, latest, failed)

    def _marks(self, snapshot):
        if not self.mark_path:
            return {}
        try:
            raw = json.loads(self.mark_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return {}
            if raw.get("schema") == 2 and raw.get("manifest") == snapshot.manifest_sha256:
                return {key: merge_coverage(ranges) for key, ranges in raw["ranges"].items()
                        if key in {":".join(pair) for pair in LIST_ORDER}}
            if raw.get("since") == "2026-12-03" and isinstance(raw.get("heads"), dict):
                return self._legacy_coverage(raw, snapshot)
        except (AttributeError, KeyError, ValueError, OSError, CloudError, ArchiveError):
            pass
        return {}

    def _legacy_coverage(self, raw, snapshot):
        version = raw.get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{40}", version):
            return {}
        if version != snapshot.version:
            old = self.source.load(version)
            with closing(old.store):
                if old.manifest_sha256 != snapshot.manifest_sha256:
                    return {}
        start = int(datetime(2026, 12, 3, tzinfo=SINGAPORE).timestamp() * 1000)
        ranges = {}
        for member, list_kind in LIST_ORDER:
            key = member + ":" + list_kind
            match = re.fullmatch(r"(post|comment|reply):([0-9]+-[0-9]+)", str(raw["heads"].get(key)))
            if not match:
                continue
            kind, event_id = match.groups()
            if (kind == "post") != (list_kind == "post"):
                continue
            rows = snapshot.store.db.execute(
                """SELECT earliest_utc FROM events WHERE source='weverse' AND community='hearts2hearts'
                   AND member_key=? AND kind=? AND platform_event_id=?""", (member, kind, event_id)).fetchall()
            if len(rows) == 1 and rows[0][0]:
                instant = datetime.fromisoformat(rows[0][0])
                if instant.tzinfo is not None:
                    end = int(instant.timestamp() * 1000)
                    if start < end:
                        ranges[key] = [[start, end]]
        return ranges

    def _confirm_marks(self, manifest):
        if self.pending_marks is not None and self.mark_path:
            try:
                self.mark_path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(self.mark_path, {"schema": 2, "manifest": manifest, "ranges": self.pending_marks})
            except OSError:
                self.error = "检查覆盖未能保存，下次会重新核对。"
        self.pending_marks = None

    def _progress_label(self, update):
        member, kind = update["member"], update["kind"]
        number = self.selected.index((member, kind)) + 1
        stage = COLLECTION_STAGES[update["stage"]]
        label = "帖子" if kind == "post" else "评论及回复"
        milestone = f" · 已恢复 {update['step']} 批" if update.get("step") else ""
        return (f"第 {number}/{len(self.selected)} 路 · {member.title()} {label} · "
                f"已扫描 {update['count']} 张卡片 · {stage}{milestone}")

    def _progress(self, update):
        with self.lock:
            self.progress_text = self._progress_label(update)
            self.progress_at = monotonic()

    def _finish_stalled(self, stalled):
        target = stalled.last["member"], stalled.last["kind"]
        note = (f"连续 {stalled.seconds} 秒未取得采集进展，已停止本次检查。"
                f"最后步骤为「{self._progress_label(stalled.last)}」。本轮采集结果未入库，原断点已保留。")
        rows = tuple((0, 0, 0, 0, int(pair == target),
                      RESULTS["collection_stalled" if pair == target else
                              "not_checked" if pair in self.selected else "not_selected"])
                     for pair in LIST_ORDER)
        self._finish_check("failed", rows, tuple(note if pair == target else "" for pair in LIST_ORDER))

    def progress_status(self):
        with self.lock:
            running = self.check.state == "running" or self.uploading
            now = monotonic()
            started = self.upload_started if self.uploading else self.check_started
            elapsed = max(0, int(now - started)) if running else 0
            stage = "正在写回并确认 GitHub 归档" if self.uploading else self.progress_text
            text = f"{stage} · 已用 {elapsed // 60} 分 {elapsed % 60} 秒" if running else ""
            if running and not self.uploading and self.progress_at is not None:
                text += f" · 距上次进展 {max(0, int(now - self.progress_at))} 秒"
            return {"running": running, "text": text}

    def _check(self, original):
        staged = None
        change = None
        state, rows = "failed", ()
        try:
            ranges = self._marks(original)
            cutoff = int(datetime.combine(CHECK_SINCE, time.min, SINGAPORE).timestamp() * 1000)
            until = int(self.clock().timestamp() * 1000)
            window = dict(cutoff=cutoff, until=until, ranges=ranges)
            if self.live_collector:
                report = self.collector(window, selected=self.selected, archive=archive_candidates(original.store))
            else:
                report = self.collector(window, selected=self.selected)
            with self.lock:
                self.progress_text = "正在核对记录并整理归档"
                self.progress_at = None
            staged = Store(":memory:", HOSTS, check_same_thread=False)
            with self.lock:
                if self.closed:
                    return
                original.store.db.backup(staged.db)
            # Empty scans and verified archive hits need validation and coverage
            # updates but cannot change any shard. Enforce that in SQLite too.
            read_only = "batches" in report and all(
                record.get("archive_reuse") is True for record in report["records"])
            if read_only:
                staged.db.execute("PRAGMA query_only = ON")
            else:
                before = memory_shards(staged)[0]
            state, rows = apply_round(staged, report)
            diagnostics = batch_diagnostics(report)
            diagnostics = diagnostics or ('',) * len(LIST_ORDER)
            next_ranges = ranges.copy()
            for batch in report.get("batches", []):
                pair = batch["member"], batch["kind"]
                added = merge_coverage(batch.get("coverage", []))
                if pair not in self.selected or any(not cutoff <= lo < hi <= until for lo, hi in added):
                    raise ValueError("Coverage outside requested scan")
                if added:
                    key = ":".join(pair)
                    next_ranges[key] = merge_coverage(ranges.get(key, []) + added)
            if not read_only:
                change = prepare_change(staged, before, original.entries)
            counts = dict(original.counts)
            if change is not None:
                for name, query in {
                    "confirmed": "SELECT count(*) FROM events WHERE platform_event_id IS NOT NULL",
                    "pending": "SELECT count(*) FROM events WHERE platform_event_id IS NULL",
                    "context": "SELECT count(*) FROM context",
                    "members": "SELECT count(*) FROM members",
                    "observations": "SELECT count(*) FROM event_observations",
                }.items():
                    counts[name] = staged.db.execute(query).fetchone()[0]
                counts["undated"] = change.entries.get("undated.jsonl", {}).get("rows", 0)
                counts["month_shards"] = len(change.entries) - 1 - int("undated.jsonl" in change.entries)
            staged.db.execute("PRAGMA query_only = ON")
            with self.lock:
                if self.closed:
                    return
                self.snapshot = replace(original, store=staged, counts=counts)
                staged = None
                original.store.close()
                if next_ranges != ranges or (change is not None and ranges):
                    self.pending_marks = next_ranges
                if change is not None:
                    self.pending = change
                    self.uploading = True
                    self.upload_started = monotonic()
                    self.upload_generation += 1
                    self.upload_status = "pending"
                elif state != "failed":
                    self.upload_status = "unchanged"
                    self._confirm_marks(original.manifest_sha256)
                self._finish_check(state, rows, diagnostics)
        except CollectionStalled as stalled:
            with self.lock:
                if not self.closed:
                    self._finish_stalled(stalled)
            return
        except Exception:
            # Suppress worker output and exception values, which may include source text.
            with self.lock:
                if not self.closed:
                    self._finish_check("failed", ())
            return
        finally:
            if staged is not None:
                staged.close()
        if change is not None:
            self._publish(original, change)

    def start_retry(self, generation):
        with self.lock:
            if self.closed or self.pending is None or self.uploading or generation != self.upload_generation:
                return
            self.uploading = True
            self.upload_started = monotonic()
            self.upload_generation += 1
            self.upload_status, self.upload_error = "pending", ""
            self.upload_elapsed = None
            try:
                Thread(target=self._publish, args=(self.snapshot, self.pending),
                       kwargs={"reconcile": True}, daemon=True).start()
            except RuntimeError:
                self.uploading = False
                self.upload_status, self.upload_error = "failed", "无法启动重试，待上传数据已保留。"

    def _save_or_confirm(self, original, change, manifest_sha, reconcile):
        head = self.source.version()
        if reconcile:
            remote = self.source.load(head)
            with closing(remote.store):
                if remote.entries == change.entries:
                    return head, remote.manifest_sha256
                if remote.entries != original.entries:
                    if head == original.version:
                        raise UploadUnconfirmed("原基准的归档校验值已变化，无法确认远端状态。")
                    raise BranchChanged("远端分支已前进且归档内容发生变化，本轮待上传内容仍保存在内存中。")
        elif head != original.version:
            raise BranchChanged("远端分支已前进，当前内存内容仍保留。")
        if self.writer is None:
            raise UploadError("服务端尚未配置 GitHub 写入。")
        saved = self.writer(head, change)
        if not isinstance(saved, str) or not re.fullmatch(r"[a-f0-9]{40}", saved) or saved == head:
            raise UploadUnconfirmed("未取得新提交的有效确认。")
        return saved, manifest_sha

    def _publish(self, original, change, *, reconcile=False):
        manifest_sha = sha256(change.files[MANIFEST]).hexdigest()
        try:
            saved, manifest_sha = self._save_or_confirm(original, change, manifest_sha, reconcile)
        except BranchChanged as exc:
            outcome, detail = "conflict", str(exc)
        except (CloudError, UploadUnconfirmed) as exc:
            outcome, detail = "unconfirmed", str(exc)
        except ArchiveError:
            outcome, detail = "unconfirmed", "远端归档校验失败，无法确认是否已保存。"
        except UploadError as exc:
            outcome, detail = "failed", str(exc)
        except Exception:
            outcome, detail = "unconfirmed", "无法确认 GitHub 状态。"
        else:
            outcome, detail = "saved", ""
        with self.lock:
            if not self.closed and outcome == "saved":
                self.snapshot = replace(self.snapshot, version=saved, entries=change.entries,
                                        manifest_sha256=manifest_sha)
                self.pending = None
                self.error = None
                self._confirm_marks(manifest_sha)
            self.upload_status, self.upload_error = outcome, detail
            self.upload_elapsed = max(0, monotonic() - self.upload_started)
            self.uploading = False

    def close(self):
        with self.lock:
            self._close()

    def _close(self):
        self.closed = True
        if self.snapshot:
            self.snapshot.store.close()
            self.snapshot = None
        self.pending = None

    def request_exit(self, discard_generation=None):
        with self.lock:
            if self.loading or self.uploading or self.login_active or self.check.state == "running":
                return "busy", None
            if discard_generation is not None:
                if self.pending is None or discard_generation != self.upload_generation:
                    return "stale", None
            elif self.pending is not None:
                return "confirm", self.upload_generation
            self._close()
            return "closed", None

    def status(self):
        with self.lock:
            snap = self.snapshot
            return {"loading": self.loading, "error": self.error,
                    "version": snap.version if snap else None,
                    "manifest_sha256": snap.manifest_sha256 if snap else None,
                    "counts": snap.counts if snap else None,
                    "checking": self.check.state == "running", "upload_status": self.upload_status,
                    "pending": self.pending is not None, "uploading": self.uploading}

    def page(self, query, token):
        # Reading, replacement and closing share the same lock. Network IO never takes it.
        with self.lock:
            snap = self.snapshot
            inner = render_timeline(snap.store, query, cloud=True) if snap else ""
            action = "/refresh" + ("?" + query if query else "")
            version_label = "基准版本" if self.pending else "当前版本"
            version = f'<p>{version_label} <code>{snap.version}</code></p>' if snap else ""
            message = self.error or ("正在从 GitHub 加载并校验归档…" if self.loading else "")
            notice = f'<p role="status">{escape(message)}</p>' if message else ""
            if self.error and snap:
                notice += '<p>继续显示最近一次验证通过的版本。</p>'
            busy = self.loading or self.uploading or self.login_active or self.check.state == "running"
            paused = self.rate_unreadable or (self.rate_until and self.clock() < self.rate_until)
            blocked = busy or self.pending is not None or paused
            disabled = " disabled" if blocked else ""
            mode = "云端阅读" if self.collector else "云端只读"
            controls = sync_panel(token, query, self.check, cloud=True, enabled=bool(snap) and not blocked,
                                  selected=self.selected if self.check.state == "running" else LIST_ORDER) if self.collector else ""
            if self.rate_unreadable:
                controls += '<p role="alert">无法读取限流状态，在线检查已暂停</p>'
            elif paused:
                local = self.rate_until.astimezone(SINGAPORE).strftime("%Y-%m-%d %H:%M:%S")
                controls += f'<p role="status">Weverse 限流，检查已暂停；最早可在 {local}（UTC+8）刷新页面后手动再次检查。</p>'
                if self.rate_write_failed:
                    controls += '<p role="alert">暂停状态未能保存，重启后可能失效。</p>'
            tracking = self.check.state == "running" or self.uploading
            if tracking:
                stage = "正在写回并确认 GitHub 归档" if self.uploading else self.progress_text
                controls += (f'<p role="status" id="check-progress">{escape(stage)}</p>'
                             '<script defer src="/sync-status.js"></script>')
            upload = {
                "pending": "待上传 · 正在确认 GitHub 状态。",
                "saved": "已保存到 GitHub。",
                "unchanged": "归档内容无变化，本轮未提交。",
                "failed": "上传失败 · 本轮内容待上传。",
                "conflict": "上传冲突 · 本轮内容待上传。",
                "unconfirmed": "尚未确认已保存 · 本轮内容待上传。",
            }.get(self.upload_status, "")
            if upload:
                if self.upload_elapsed is not None:
                    upload += f" 写回核对耗时 {self.upload_elapsed:.2f} 秒。"
                upload = f'<p role="status">{upload} {escape(self.upload_error)}</p>'
            retained = ""
            if self.pending:
                retry = escape("/upload-retry" + return_target(query)[1:])
                retained = f'''<p>待上传内容只保存在当前进程，刷新不会替换它。</p>
                  <form method="post" action="{retry}">
                    <input type="hidden" name="token" value="{escape(token)}">
                    <input type="hidden" name="generation" value="{self.upload_generation}">
                    <button class="quiet" type="submit"{' disabled' if self.uploading else ''}>重试上传</button>
                  </form>'''
            retry_load = f'''              <form method="post" action="{escape(action)}">
                <input type="hidden" name="token" value="{escape(token)}">
                <button class="quiet" type="submit"{disabled}>重试加载</button>
              </form>''' if self.load_failed else ""
            panel = f'''<aside class="sync-panel" aria-label="云端阅读状态">
              {notice}{retry_load}{controls}{upload}{retained}
              <div class="cloud-source"><span>{mode} · GitHub main</span>{version}</div></aside>'''
            return layout(inner, token, panel, cloud=True, loading=self.loading and snap is None,
                          snapshot_loading=self.loading and snap is not None, cloud_checks=self.collector is not None,
                          quit_action="/quit" + return_target(query)[1:])


class CloudHandler(ReadingHandler):
    def do_GET(self):
        target = urlsplit(self.path)
        if target.path in ("/reading.css", "/reading.js", "/favicon.ico", "/sync-status.js", "/check-selection.js"):
            super().do_GET()
            return
        if not self.valid_host():
            return
        if target.path == "/":
            self.send_content(self.server.state.page(target.query, self.server.token))
        elif target.path == "/check-progress":
            self.send_content(json.dumps(self.server.state.progress_status()), "application/json")
        elif target.path == "/__health":
            info = {"hearts2line_cloud": IDENTITY, "runtime_version": self.server.runtime_version, "token": self.server.token,
                    "checks_enabled": self.server.state.collector is not None, **self.server.state.status()}
            self.send_content(json.dumps(info), "application/json")
        else:
            self.send_content("未找到此页面。", status=404)

    def do_POST(self):
        if not self.valid_host():
            return
        target = urlsplit(self.path)
        guarded = target.path in ("/sync", "/upload-retry", "/quit/discard")
        state = self.server.state
        if (not guarded and target.path not in ("/refresh", "/quit")) or (guarded and state.collector is None):
            self.reject_post("未找到此页面。", 404)
            return
        origins = self.headers.get_all("Origin")
        if (origins is not None or guarded) and origins != ["http://" + self.server.host]:
            self.reject_post("请求来源无效。", 403)
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.reject_post("请求无效。", 403)
            return
        try:
            fields = self.form_data(6 if target.path == "/sync" else 2)
            generation = None
            if guarded:
                raw, = fields.get("generation", ())
                generation = int(raw)
        except ValueError:
            self.send_content("请求无效。", status=403)
            return
        if target.path in ("/quit", "/quit/discard"):
            self.exit_page(target.query, generation)
            return
        if target.path == "/refresh":
            state.start_refresh()
        elif target.path == "/sync":
            keys = fields.get("list", [])
            selected = tuple(pair for pair in LIST_ORDER if ":".join(pair) in keys)
            if not keys or len(keys) != len(selected):
                self.send_content("请选择有效的检查列表。", status=400)
                return
            state.start_check(generation, selected)
        elif target.path == "/upload-retry":
            state.start_retry(generation)
        self.send_content(b"", status=303, location=return_target(target.query))

    def exit_page(self, query, generation):
        outcome, current = self.server.state.request_exit(generation)
        if outcome == "closed":
            self.send_content("<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                              "<title>Hearts2Line 已退出</title><p>云端阅读服务已退出。</p>")
            Thread(target=self.server.shutdown, daemon=True).start()
            return
        target = return_target(query)
        stay = f'<p><a href="{escape(target)}">继续阅读</a></p>'
        if outcome == "confirm":
            action = escape("/quit/discard" + target[1:])
            token = escape(self.server.token)
            content = f'''<h1>还有未上传的内容</h1><p>继续阅读可以保留当前内存快照并重试上传。放弃并退出将释放本次未上传的数据。</p>
                {stay}<form method="post" action="{action}">
                  <input type="hidden" name="token" value="{token}">
                  <input type="hidden" name="generation" value="{current}">
                  <button class="quiet" type="submit">放弃未上传内容并退出</button>
                </form>'''
        elif outcome == "busy":
            content = f'<h1>操作进行中</h1><p>请等待操作结束后再退出服务。</p>{stay}'
        else:
            content = f'<h1>待上传状态已变化</h1><p>请返回查看当前状态，再决定是否退出。</p>{stay}'
        self.send_content(f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Hearts2Line · 退出服务</title><link rel="stylesheet" href="/reading.css">
            <main class="workspace"><section class="reading-column notice">{content}</section></main></html>''',
            status=200 if outcome == "confirm" else 409)


class CloudServer(ThreadingHTTPServer):
    runtime_version = RUNTIME_VERSION
    allow_reuse_address = os.name != "nt"

    def __init__(self, port, source=None, *, collector=None, writer=None, summary_path=None):
        self.state = CloudState(source if source is not None else GitHubArchive(), collector, writer, summary_path)
        self.token = token_urlsafe(24)
        super().__init__((LOOPBACK, port), CloudHandler)

    @property
    def host(self):
        return f"{LOOPBACK}:{self.server_port}"

    def server_close(self):
        self.state.close()
        super().server_close()


def reopen(port, checks_enabled=None):
    try:
        with closing(HTTPConnection(LOOPBACK, port, timeout=2)) as http:
            http.request("GET", "/__health")
            response = http.getresponse()
            state = json.loads(response.read(4096)) if response.status == 200 else {}
            if state.get("hearts2line_cloud") != IDENTITY or not isinstance(state.get("token"), str):
                return False
            if checks_enabled is not None and state.get("checks_enabled") != checks_enabled:
                return False
            if state.get("runtime_version") != RUNTIME_VERSION:
                raise OlderService()
            http.request("POST", "/refresh", urlencode({"token": state["token"]}),
                         {"Content-Type": "application/x-www-form-urlencoded"})
            response = http.getresponse()
            return response.status == 303
    except (OSError, ValueError, AttributeError, HTTPException):
        return False


def main():
    parser = argparse.ArgumentParser(description="Hearts2Line 云端阅读与手动检查")
    parser.add_argument("--port", type=int)
    parser.add_argument("--checks", action="store_true", help="启用手动检查及有变化时的归档提交")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    default = CHECK_PORT if args.checks else DEFAULT_PORT
    port = args.port if args.port is not None else int(os.environ.get("HEARTS2LINE_CLOUD_PORT", default))
    try:
        if args.checks:
            source = GitHubArchive()
            writer = GitHubWriter(REPOSITORY, BRANCH, os.environ.pop(TOKEN_ENV, None), source.open_url)
            data_dir = Path(os.environ.get("HEARTS2LINE_HOME") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Hearts2Line")
            server = CloudServer(port, source, collector=collect_online, writer=writer,
                                 summary_path=data_dir / "cloud.last-check.json")
        else:
            server = CloudServer(port)
    except OSError:
        try:
            reused = reopen(port, args.checks)
        except OlderService:
            print("已有旧版 Hearts2Line 正在运行。请在原网页确认检查和上传结束，点击「退出服务」，再重新启动。")
            return 1
        if not reused:
            print("云端阅读端口已被其他服务占用。可通过 HEARTS2LINE_CLOUD_PORT 指定其他端口。")
            return 1
        if not args.no_browser:
            webbrowser.open(f"http://{LOOPBACK}:{port}/")
        return 0
    with server:
        address = "http://" + server.host + "/"
        server.state.start_refresh()
        mode = "云端阅读" if args.checks else "云端只读"
        print(f"Hearts2Line {mode}已启动。{address}", flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
