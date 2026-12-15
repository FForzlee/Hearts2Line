"""One manually requested check for the local reading service."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Lock, Thread

from hearts2line_data import SINGAPORE


LISTS = (("ian", "post"), ("ian", "comment"))
TOKEN_ENV = "HEARTS2LINE_GITHUB_TOKEN"
CHECK_SINCE = date.fromisoformat(os.environ.get("HEARTS2LINE_CHECK_SINCE", "2026-12-01"))
CHECK_SINCE_LABEL = f"{CHECK_SINCE.year} 年 {CHECK_SINCE.month} 月 {CHECK_SINCE.day} 日"
PREVIOUS_DATE_BOUNDARY = "已覆盖至 12 月 4 日"
LEGACY_COMPLETE_RESULTS = {PREVIOUS_DATE_BOUNDARY, "已覆盖至 12 月 3 日", "已查到上次位置"}
RESULTS = {
    "checkpoint": "所选时间范围已覆盖", "date_boundary": "已到达最早查询时间",
    "confirmed_end": "已查至列表末尾", "incomplete": "覆盖未完成",
    "inserted": "已保存", "updated": "已编辑", "duplicate": "已存且无变化",
    "empty_list": "首批为空", "no_eligible": "首批未发现合格记录",
    "login_required": "登录已过期或会话不可用", "account_verification": "官方页面要求验证",
    "rate_limited": "官方限流", "access_restricted": "官方页面受限", "post_password": "密码帖",
    "page_budget_exhausted": "本轮翻页额度已用完", "detail_budget_exhausted": "本轮详情额度已用完",
    "community_members_only": "需要在项目专用窗口登录 Weverse，本轮已暂停（官方提示「仅供社区会员使用」）。",
    "unavailable": "官方页面暂不可用", "page_loading": "页面在等待时间内未就绪",
    "page_mismatch": "页面地址未确认",
    "author_mismatch": "作者未确认", "body_not_found": "正文定位失败",
    "date_unverified": "发布时间未确认", "list_unrecognized": "列表未能识别",
    "list_restore_failed": "返回成员列表后仍未恢复卡片",
    "list_first_timeout": "两次打开列表均未等到首张卡片",
    "list_snapshot_empty": "首张卡片出现后列表快照为空",
    "collection_stalled": "采集无进展",
    "local_write_failed": "无法写入本地数据库", "not_checked": "本轮未检查", "not_selected": "本次未选择",
}
LOGIN_EVIDENCE = {
    "http_401": "官方页面返回 HTTP 401",
    "login_layer": "官方页面显示登录要求弹层",
    "login_notice": "官方页面明确提示先登录",
    "auth_route": "页面转到官方认证路由",
}
COUNTS = ("inserted", "updated", "duplicate", "skipped", "errors")


def decode_report(stdout):
    return normalize_report_rows(json.loads(stdout)["rows"])


def normalize_report_rows(rows):
    if [(row["member"], row["kind"]) for row in rows] != list(LISTS):
        raise ValueError("Unexpected sync lists")
    normalized = []
    for row in rows:
        counts = tuple(row[key] for key in COUNTS)
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("Unexpected sync counts")
        label = RESULTS[row["result"]]
        if row["result"] == "login_required":
            evidence = LOGIN_EVIDENCE.get(row.get("login_evidence"))
            if evidence:
                label += f"（{evidence}）"
        normalized.append((*counts, label))
    return tuple(normalized)


def browser_command(*arguments):
    """Resolve login and background checks through the same Node, Playwright and environment."""
    runtime = Path(sys.executable).resolve().parent.parent
    bundled_node = runtime / "node" / "bin" / "node.exe"
    bundled_playwright = runtime / "node" / "node_modules" / "playwright"
    node = os.environ.get("HEARTS2LINE_NODE") or (str(bundled_node) if bundled_node.is_file() else which("node"))
    if not node:
        raise FileNotFoundError("找不到可运行的 Node.js")
    environment = {key: os.environ[key] for key in os.environ if key.upper() != TOKEN_ENV}
    environment["HEARTS2LINE_PYTHON"] = sys.executable
    if bundled_playwright.is_dir():
        environment.setdefault("HEARTS2LINE_PLAYWRIGHT", str(bundled_playwright))
    entry = Path(__file__).with_name("hearts2line_sync.mjs")
    return [node, str(entry), *arguments], environment


def run_online_sync(database):
    try:
        command, environment = browser_command("sync", "--background", "--database", str(database))
    except FileNotFoundError:
        return "failed", ()
    process = subprocess.run(
        command,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", errors="replace", env=environment, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    rows = decode_report(process.stdout) if process.stdout.strip() else ()
    state = {0: "complete", 2: "paused"}.get(process.returncode, "failed") if rows else "failed"
    return state, rows


FINISHED_STATES = {"complete", "paused", "failed"}
RESULT_LABELS = frozenset(RESULTS.values()) | LEGACY_COMPLETE_RESULTS | {
    f'{RESULTS["login_required"]}（{evidence}）' for evidence in LOGIN_EVIDENCE.values()
}


@dataclass(frozen=True)
class CheckSummary:
    state: str
    ended_at: datetime
    rows: tuple
    diagnostics: tuple = ()


def validated_rows(rows):
    if not isinstance(rows, (tuple, list)) or len(rows) not in (0, len(LISTS)):
        raise ValueError("Unexpected sync rows")
    normalized = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != len(COUNTS) + 1:
            raise ValueError("Unexpected sync result")
        *counts, label = row
        if (any(type(value) is not int or value < 0 for value in counts)
                or not isinstance(label, str) or label not in RESULT_LABELS):
            raise ValueError("Unexpected sync counts or label")
        normalized.append(tuple(row))
    return tuple(normalized)


def read_summary(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return None
        entry = json.loads(raw)
        if (not isinstance(entry, dict) or set(entry) - {"version", "ended_at", "state", "rows", "diagnostics"} or not {"version", "ended_at", "state", "rows"} <= set(entry)
                or type(entry["version"]) is not int or entry["version"] != 1
                or not isinstance(entry["state"], str) or entry["state"] not in FINISHED_STATES):
            return None
        ended_at = datetime.fromisoformat(entry["ended_at"])
        if ended_at.utcoffset() != timedelta(0):
            return None
        notes = entry.get("diagnostics", [])
        rows = entry["rows"]
        # Legacy summaries stored Ian post/comment first, followed by two retired lists.
        state = entry["state"]
        if isinstance(rows, list) and len(rows) == 4:
            rows = validated_rows(rows[:len(LISTS)])
            if all(row[-1] == RESULTS["not_selected"] for row in rows):
                return None
            # A pause on a retired list must not mark a successful Ian check as paused.
            if state == "paused" and all(not row[4] and row[-1] != RESULTS["not_checked"] for row in rows):
                state = "complete"
        if isinstance(notes, list) and len(notes) == 4:
            notes = notes[:len(LISTS)]
        if not isinstance(notes, list) or len(notes) not in (0, len(LISTS)) or not all(isinstance(n, str) for n in notes):
            return None
        return CheckSummary(state, ended_at.astimezone(SINGAPORE), validated_rows(rows), tuple(notes))
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None


def write_summary(path, summary):
    write_atomic(path, {"version": 1, "ended_at": summary.ended_at.isoformat(timespec="seconds"),
                        "state": summary.state, "rows": summary.rows,
                        **({"diagnostics": summary.diagnostics} if summary.diagnostics else {})})


def write_atomic(path, value):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class SyncStatus:
    generation: int = 0
    state: str = "idle"
    latest: CheckSummary | None = None
    summary_write_failed: bool = False


class SyncJob:
    def __init__(self, database, run=run_online_sync):
        self.database = database
        self.run = run
        self.lock = Lock()
        self.summary_path = database.with_name(database.name + ".last-check.json")
        self.status = SyncStatus(latest=read_summary(self.summary_path))
        self.closing = False

    def snapshot(self):
        with self.lock:
            return self.status

    def start(self, generation):
        with self.lock:
            if self.closing or self.status.state == "running" or generation != self.status.generation:
                return
            current = generation + 1
            self.status = SyncStatus(current, "running", self.status.latest, self.status.summary_write_failed)
            try:
                Thread(target=self._run, args=(current,)).start()
            except RuntimeError:
                self._finish(current, "failed", ())

    def _run(self, generation):
        try:
            state, rows = self.run(self.database)
            if state not in FINISHED_STATES:
                raise ValueError("Check did not finish")
            rows = validated_rows(rows)
        except Exception:
            state, rows = "failed", ()
        with self.lock:
            self._finish(generation, state, rows)

    def _finish(self, generation, state, rows):
        summary = CheckSummary(state, datetime.now(timezone.utc), rows)
        failed = False
        try:
            write_summary(self.summary_path, summary)
        except OSError:
            failed = True
        self.status = SyncStatus(generation, state, summary, failed)

    def close_if_idle(self):
        with self.lock:
            if self.status.state == "running":
                return False
            self.closing = True
            return True


if __name__ == "__main__" and sys.argv[1:] == ["login"]:
    try:
        command, environment = browser_command("login")
        sys.exit(subprocess.call(command, env=environment))
    except OSError as error:
        sys.exit(str(error))
