"""Stage 3 acceptance. No real collection, GitHub reads, or GitHub writes."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Empty
from shutil import which
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.error import URLError

from hearts2line_archive import FORMAT, HOSTS, MANIFEST, encode, memory_shards
from hearts2line_cloud import BRANCH, COMMIT_URL, REPOSITORY, CloudServer, CloudState, GitHubArchive, reopen
from hearts2line_cloud_sync import COLLECTION_IDLE_SECONDS, TOKEN_ENV, GitHubWriter, collect_online
from hearts2line_data import Body, Event as Activity, Page, Store
from hearts2line_sync import MEMBERS, account_scope, save
from hearts2line_web import sync_panel
from hearts2line_web_sync import LISTS, RESULTS, read_summary, write_summary, CheckSummary
from hearts2line_worker import collection_worker
from tests import test_hearts2line_cloud as reading_tests
from tests.test_hearts2line_cloud import FIRST, SECOND, request

PARENT_URL = "https://weverse.io/hearts2hearts/fanpost/0-80000/comment/0-80001"
REPLY_BODY = "虚构的已确认回复"
PARENT_BODY = "虚构的补齐父评论正文"
FAKE_KEY = "fixture-credential-not-for-browser"
RACE = "3" * 40


def record(member, kind, *, parent=None):
    values = {"member": member, "kind": kind, "author_id": MEMBERS[member][1],
              "body": f"虚构 {member} 新帖子", "day": "2026-12-06", "offset_minutes": 480}
    if kind == "comment":
        values.update(url=PARENT_URL, independent_reply_id="0-80002", body=REPLY_BODY)
        if parent:
            values["parent_text"] = parent
    else:
        values["url"] = "https://weverse.io/hearts2hearts/artist/0-" + ("80003" if member == "ian" else "80004")
    return values


def round_report(records=(), pause_at=None):
    keys = {(r["member"], r["kind"]) for r in records}
    rows = []
    for index, (member, kind) in enumerate(LISTS):
        found = (member, kind) in keys
        row = dict(member=member, kind=kind, inserted=0, updated=0, duplicate=int(found), skipped=0, errors=0,
                   result="duplicate" if found else "empty_list")
        if pause_at is not None and index >= pause_at:
            row.update(result="login_required" if index == pause_at else "not_checked", errors=int(index == pause_at))
            if index == pause_at:
                row["login_evidence"] = "http_401"
        rows.append(row)
    return {"rows": rows, "records": list(records)}


class ScriptedWorker:
    """A fictional child pipe with delays measured by the watchdog's clock."""

    def __init__(self, frames, status=0):
        self.frames = iter(frames)
        self.status = status
        self.now = 0
        self.closed = False

    def clock(self):
        return self.now

    def wait(self, *, timeout):
        return self.status

    def receive(self, *, timeout):
        delay, message = next(self.frames)
        self.now += min(delay, timeout)
        if delay >= timeout:
            raise Empty
        return None if message is None else json.dumps(message)

    @contextmanager
    def start(self, command, environment):
        self.command, self.environment = command, environment
        try:
            yield self, self.receive
        finally:
            self.closed = True


def worker_progress(member, kind, stage, count, step=0):
    return {"progress": dict(member=member, kind=kind, stage=stage, count=count, step=step)}


class WorkerOwnershipTests(TestCase):
    @skipUnless(which("node"), "Node is needed for the worker handshake fixture")
    def test_managed_node_worker_starts_and_exits_with_a_fictional_browser(self):
        fixture = """
let address = "about:blank";
const page = {
    context: () => context,
    url: () => address,
    isClosed: () => false,
    on() {},
    async goto(url) { address = url; return { status: () => 200 }; },
    locator() { return { allTextContents: async () => ["Please sign in"], count: async () => 0 }; },
};
const context = { route: async () => {}, on() {}, pages: () => [page], close: async () => {} };
exports.chromium = { launchPersistentContext: async () => context };
"""
        with TemporaryDirectory() as directory:
            script = Path(directory, "fictional-playwright.cjs")
            script.write_text(fixture, encoding="utf-8")
            settings = {"HEARTS2LINE_PLAYWRIGHT": str(script), "HEARTS2LINE_HOME": directory,
                        "HEARTS2LINE_PROFILE": str(Path(directory, "unused-fixture-profile"))}
            with patch.dict(os.environ, settings):
                updates = []
                report = collect_online(progress=updates.append, idle_timeout=8)
        self.assertEqual(report["rows"][0]["result"], "login_required")
        self.assertEqual([update["stage"] for update in updates], ["preflight", "closing"])

    def test_worker_gets_start_and_eof_can_stop_it_gracefully(self):
        source = """
import sys
assert sys.stdin.readline().strip() == "start"
print("ready", flush=True)
assert sys.stdin.read() == ""
sys.exit(17)
"""
        environment = {key: os.environ[key] for key in os.environ if key.upper() != TOKEN_ENV}
        with collection_worker([sys.executable, "-B", "-c", source], environment) as (child, receive):
            self.assertEqual(receive(timeout=5).strip(), "ready")
        self.assertEqual(child.returncode, 17)

    @skipUnless(os.name == "nt", "Windows job owns the production browser tree")
    def test_stopped_job_terminates_its_descendant_and_leaves_other_worker_alone(self):
        import ctypes
        from ctypes import wintypes

        source = """
import subprocess
import sys
import time
assert sys.stdin.readline().strip() == "start"
child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
print(child.pid, flush=True)
time.sleep(60)
"""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        environment = {key: os.environ[key] for key in os.environ if key.upper() != TOKEN_ENV}
        with subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"],
                              env=environment, stdin=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW) as independent:
            try:
                with collection_worker([sys.executable, "-B", "-c", source], environment, grace=.1) as (child, receive):
                    pid = int(receive(timeout=5))
                    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                    self.assertTrue(handle)
                    self.addCleanup(kernel.CloseHandle, handle)
                    self.assertEqual(kernel.WaitForSingleObject(handle, 0), 258)
                self.assertIsNotNone(child.returncode)
                self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
                self.assertIsNone(independent.poll())
            finally:
                independent.stdin.close()
                independent.wait(timeout=5)


class MockRemote:
    def __init__(self, files):
        self.version = FIRST
        self.versions = {FIRST: files}
        self.reads = []
        self.attempts = []
        self.commits = []
        self.failure = False
        self.race = False
        self.hold = None
        self.offline = False
        self.lost_receipt = False

    def advance(self):
        self.versions[RACE] = self.versions[self.version]
        self.version = RACE

    def open(self, req, *, timeout):
        if req.full_url == "https://api.github.com/graphql":
            assert req.headers["Authorization"] == "Bearer " + FAKE_KEY
            call = json.loads(req.data)["variables"]["input"]
            self.attempts.append(call)
            if self.hold is not None:
                entered, resume = self.hold
                entered.set()
                assert resume.wait(5)
            if self.race:
                self.advance()
            if call["expectedHeadOid"] != self.version:
                return BytesIO(b'{"errors":[{"type":"STALE_DATA"}]}')
            if self.failure:
                return BytesIO(b'{"errors":[{"type":"FORBIDDEN"}]}')
            assert call["branch"] == {"repositoryNameWithOwner": REPOSITORY, "branchName": BRANCH}
            changes = call["fileChanges"]
            result = self.versions[self.version].copy()
            for item in changes["deletions"]:
                del result[item["path"].removeprefix("archive/")]
            for item in changes["additions"]:
                result[item["path"].removeprefix("archive/")] = b64decode(item["contents"], validate=True)
            self.version = SECOND if not self.commits else f"{3 + len(self.commits):x}" * 40
            self.versions[self.version] = result
            self.commits.append(call)
            if self.lost_receipt:
                raise ConnectionResetError("fixture lost the response after committing")
            return BytesIO(json.dumps({"data": {"createCommitOnBranch": {"commit": {"oid": self.version}}}}).encode())
        assert "Authorization" not in req.headers
        self.reads.append(req.full_url)
        if self.offline:
            raise URLError("fictional network outage")
        if req.full_url == COMMIT_URL:
            return BytesIO(json.dumps({"sha": self.version}).encode())
        prefix = f"https://raw.githubusercontent.com/{REPOSITORY}/"
        assert req.full_url.startswith(prefix)
        sha, archive, name = req.full_url.removeprefix(prefix).split("/")
        assert archive == "archive"
        return BytesIO(self.versions[sha][name])


class CloudSyncTests(TestCase):
    serve = reading_tests.CloudTests.serve
    state = reading_tests.CloudTests.state
    refresh = reading_tests.CloudTests.refresh

    def setUp(self):
        folder = TemporaryDirectory(prefix="hearts2line-cloud-sync-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.summary = self.folder / "cloud.last-check.json"
        with closing(Store(":memory:", HOSTS)) as store:
            save(store, record("ian", "comment"), cloud=True)
            save(store, {"member": "ian", "kind": "reply", "review_key": "pending-fixture", "url": PARENT_URL})
            entries, files = memory_shards(store)
            files[MANIFEST] = encode({**FORMAT, "shards": [entries[n] for n in sorted(entries)]})
        self.remote = MockRemote(files)
        self.source = GitHubArchive(self.remote.open)
        self.report = round_report()
        self.rounds = 0
        self.before_return = None
        self.cloud = CloudServer(0, self.source, collector=self.collect,
                                 writer=GitHubWriter(REPOSITORY, BRANCH, FAKE_KEY, self.remote.open),
                                 summary_path=self.summary)
        self.port = self.cloud.server_port
        self.serve(self.cloud)

    def collect(self, heads, selected):
        self.last_selection = selected
        self.last_heads = dict(heads)
        self.rounds += 1
        if self.before_return:
            self.before_return()
        return deepcopy(self.report)

    def post(self, generation=None, *, token=None, origin=None):
        if generation is None:
            generation = self.cloud.state.check.generation
        form = dict(token=self.cloud.token if token is None else token, generation=generation, list=["ian:post","ian:comment","stella:post","stella:comment"])
        return request(self.port, "/sync", form=form, origin=origin or "http://" + self.cloud.host)[0]

    def retry(self, generation=None):
        if generation is None:
            generation = self.cloud.state.upload_generation
        return request(self.port, "/upload-retry", form={"token": self.cloud.token, "generation": generation},
                       origin="http://" + self.cloud.host)[0]

    def start_post_check(self):
        self.refresh()
        self.report = round_report((record("ian", "post"),))
        self.assertEqual(self.post(), 303)
        return self.done()

    def assert_pinned_retry_reads(self, start, sha):
        self.assertEqual(self.remote.reads[start], COMMIT_URL)
        prefix = f"https://raw.githubusercontent.com/{REPOSITORY}/{sha}/archive/"
        self.assertCountEqual(self.remote.reads[start + 1:], [prefix + name for name in self.remote.versions[sha]])

    def done(self):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = self.cloud.state.status()
            if not state["checking"] and not state["uploading"]:
                return state
            sleep(.01)
        self.fail("Check or upload did not finish")

    def test_password_post_link_survives_archive_and_replay(self):
        self.refresh()
        locked = record("ian", "post")
        del locked["body"]
        locked["password_post"] = True
        self.report = round_report((locked, record("stella", "post")))
        self.post()
        self.assertEqual(self.done()["upload_status"], "saved")
        page = request(self.port)[2]
        self.assertIn("密码帖", page)
        self.assertIn(locked["url"], page)
        recovered = self.source.load(self.remote.version)
        with closing(recovered.store):
            row = recovered.store.db.execute("SELECT visibility, body_text FROM events WHERE official_url=?",
                                            (locked["url"],)).fetchone()
            self.assertEqual(tuple(row), ("restricted", None))
        self.post()
        self.assertEqual(self.done()["upload_status"], "unchanged")

    def test_list_diagnostics_render_and_survive_reopen(self):
        self.refresh()
        self.report = round_report()
        self.report["batches"] = []
        for i, row in enumerate(self.report["rows"]):
            row["skipped"] = i
            self.report["batches"].append(dict(member=row["member"], kind=row["kind"], count=0,
                reason="incomplete", head=None, stop="tail_unverified", skips={"unidentified_reply": i} if i else {}))
        self.post()
        self.done()
        page = request(self.port)[2]
        for i in range(1, 4):
            self.assertIn(f"无法识别回复 {i}。停止原因：列表未增长，末尾未经确认", page)
        with CloudServer(0, self.source, collector=self.collect, summary_path=self.summary) as fresh:
            self.assertEqual(len(fresh.state.check.latest.diagnostics), 4)
            self.assertIn("跳过明细：无。", fresh.state.check.latest.diagnostics[0])

    def test_incremental_partial_upload_retry_and_reopen(self):
        self.refresh()
        old_heads = {"ian:post": "post:1-91", "ian:comment": "reply:0-80001"}
        self.cloud.state.pending_marks = old_heads.copy()
        self.cloud.state._confirm_marks(FIRST)
        posts = [dict(record("ian", "post"), url=f"https://weverse.io/hearts2hearts/artist/1-{90+i}")
                 for i in range(5)]
        reply = record("ian", "comment", parent=PARENT_BODY)
        self.report = round_report(posts + [reply])
        self.report["batches"] = []
        for i, row in enumerate(self.report["rows"]):
            row.update(result="no_eligible", duplicate=0)
            self.report["batches"].append(dict(member=row["member"], kind=row["kind"],
                head=["post:1-90", "reply:0-80002", None, None][i],
                reason=["date_boundary", "incomplete", "confirmed_end", "confirmed_end"][i],
                stop=["date_boundary", "page_budget", "confirmed_end", "confirmed_end"][i],
                count=[5, 1, 0, 0][i]))
        self.remote.failure = True
        self.post()
        self.assertTrue(self.done()["pending"])
        self.assertEqual(self.last_heads, old_heads)
        self.assertEqual(self.cloud.state._marks(FIRST), old_heads)
        self.remote.failure = False
        self.retry()
        self.assertEqual(self.done()["upload_status"], "saved")
        self.assertEqual(len(self.remote.commits), 1)
        expected = {"ian:post": "post:1-90", "ian:comment": "reply:0-80001"}
        self.assertEqual(self.cloud.state._marks(SECOND), expected)
        with CloudServer(0, self.source, collector=self.collect, summary_path=self.summary) as fresh:
            self.assertEqual(fresh.state._marks(SECOND), expected)
            self.assertEqual(fresh.state._marks(FIRST), {})
            self.assertEqual(fresh.state.check.latest.rows[1][-1], "覆盖未完成")
            self.assertIn("达到批次上限", fresh.state.check.latest.diagnostics[1])
        with CloudServer(0, self.source, collector=self.collect, summary_path=self.summary) as reopened:
            reopened.state._refresh(None)
            reopened.state._check(reopened.state.snapshot)
            self.assertEqual(reopened.state.upload_status, "unchanged")
            self.assertEqual(self.last_heads, expected)
            self.assertEqual(reopened.state.check.latest.rows[0][2], 5)
        self.assertEqual(len(self.remote.commits), 1)

    def test_only_explicit_checks_and_request_guards(self):
        self.assertIn('type="submit" disabled>检查新动态', request(self.port)[2])
        self.assertEqual(self.post(), 303)
        self.assertEqual(self.rounds, 0)
        self.refresh()
        for path in ("/", "/?member=ian", "/?kind=reply", "/?size=3&page=2"):
            self.assertEqual(request(self.port, path)[0], 200)
        self.refresh()
        self.assertEqual(self.post(origin="https://invalid.test"), 403)
        self.assertEqual(self.post(token="wrong"), 403)
        self.assertEqual(request(self.port, "/sync", form={"token": self.cloud.token, "generation": 0})[0], 403)
        self.assertEqual((self.rounds, len(self.remote.attempts)), (0, 0))

    def test_double_check_saves_multiple_lists_in_one_commit_and_restores(self):
        self.report = round_report((record("ian", "post"), record("ian", "comment", parent=PARENT_BODY),
                                    record("stella", "post")))
        self.refresh()
        entered, resume = Event(), Event()
        self.remote.hold = entered, resume
        self.addCleanup(resume.set)
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self.post, 0) for _ in range(2)]
            self.assertEqual([r.result() for r in requests], [303, 303])
        self.assertTrue(entered.wait(5))
        page = request(self.port)[2]
        self.assertIn("检查结束", page)
        self.assertIn("待上传", page)
        self.assertNotIn("已保存到 GitHub", page)
        self.assertIn("虚构 stella 新帖子", page)
        resume.set()
        self.assertEqual(self.done()["upload_status"], "saved")
        self.assertIn("已保存到 GitHub", request(self.port)[2])
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 1))
        paths = {a["path"] for a in self.remote.commits[0]["fileChanges"]["additions"]}
        self.assertEqual(paths, {"archive/manifest.json", "archive/metadata.jsonl", "archive/2026-12.jsonl"})
        with closing(self.source.load(self.remote.version).store) as restored:
            rows = restored.db.execute("SELECT kind, platform_event_id, id FROM events").fetchall()
            self.assertEqual({r["platform_event_id"] for r in rows}, {None, "0-80002", "0-80003", "0-80004"})
            for row in rows:
                if row["kind"] == "reply":
                    self.assertEqual(restored.context_for(row["id"])["parent"]["body_text"], PARENT_BODY)
            self.assertEqual(restored.db.execute("SELECT count(*) FROM event_observations").fetchone()[0], 1)
            self.assertEqual(restored.db.execute("SELECT count(*) FROM sync_state").fetchone()[0], 0)
        self.assertEqual(read_summary(self.summary).rows[1][1], 1)
        self.assertNotIn(PARENT_BODY, self.summary.read_text(encoding="utf-8"))
        self.assertNotIn(FAKE_KEY, request(self.port)[2])

    def test_parent_only_then_replay_changes_only_check_summary(self):
        with closing(self.source.load(FIRST).store) as fixture:
            fixture.db.execute("PRAGMA query_only = OFF")
            parent = Activity("comment", "0-80001", body=Body("truncated", "虚构片段"),
                              root_post_ref="0-80000", official_url=PARENT_URL)
            fixture.import_page(account_scope("ian"), Page((parent,)))
            entries, files = memory_shards(fixture)
            files[MANIFEST] = encode({**FORMAT, "shards": [entries[n] for n in sorted(entries)]})
            self.remote.versions[FIRST] = files
        self.refresh()
        self.report = round_report((record("ian", "comment", parent=PARENT_BODY),))
        self.assertEqual(self.post(), 303)
        self.assertEqual(self.done()["version"], SECOND)
        paths = {a["path"] for a in self.remote.commits[0]["fileChanges"]["additions"]}
        self.assertEqual(paths, {"archive/manifest.json", "archive/metadata.jsonl"})
        self.assertEqual(read_summary(self.summary).rows[1][:3], (0, 1, 0))
        self.assertIn(PARENT_BODY, request(self.port, "/?kind=reply")[2])
        self.assertEqual(self.post(), 303)
        self.assertEqual(self.done()["version"], SECOND)
        self.assertEqual(read_summary(self.summary).rows[1][:3], (0, 0, 1))
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (2, 1, 1))

    def test_login_expiry_preserves_completed_and_unchecked_lists(self):
        self.refresh()
        self.report = round_report((record("ian", "post"),), pause_at=1)
        self.assertEqual(self.post(), 303)
        self.done()
        summary = read_summary(self.summary)
        self.assertEqual(summary.state, "paused")
        self.assertEqual(summary.rows[0][0], 1)
        self.assertIn("登录已过期", summary.rows[1][-1])
        self.assertTrue(all(row[-1] == "本轮未检查" for row in summary.rows[2:]))
        self.assertIn("已完成 1 / 4 个列表", request(self.port)[2])
        self.assertEqual((self.rounds, len(self.remote.commits)), (1, 1))

    def test_upload_failure_and_refresh_keep_pending_content(self):
        self.refresh()
        self.report = round_report((record("ian", "post"),))
        self.remote.failure = True
        self.assertEqual(self.post(), 303)
        self.assertEqual(self.done()["upload_status"], "failed")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 0))
        self.assert_pending_refresh_blocked("上传失败")

    def test_advanced_remote_and_api_race_keep_pending_without_commit(self):
        self.refresh()
        self.report = round_report((record("ian", "post"),))
        self.before_return = self.remote.advance
        self.assertEqual(self.post(), 303)
        self.assertEqual(self.done()["upload_status"], "conflict")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 0, 0))
        self.assert_pending_refresh_blocked("上传冲突")

    def test_branch_race_during_commit_uses_expected_head(self):
        self.refresh()
        self.report = round_report((record("ian", "post"),))
        self.remote.race = True
        self.assertEqual(self.post(), 303)
        self.assertEqual(self.done()["upload_status"], "conflict")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 0))
        self.assertEqual(self.remote.attempts[0]["expectedHeadOid"], FIRST)
        self.assert_pending_refresh_blocked("上传冲突")

    def test_retry_reuses_pending_archive_difference_after_code_only_commit(self):
        self.remote.failure = True
        self.assertEqual(self.start_post_check()["upload_status"], "failed")
        original_attempt, = self.remote.attempts
        self.remote.advance()
        self.remote.failure = False
        start = len(self.remote.reads)
        self.assertEqual(self.retry(), 303)
        state = self.done()
        self.assert_pinned_retry_reads(start, RACE)
        self.assertEqual((state["version"], state["upload_status"], state["pending"]), (SECOND, "saved", False))
        self.assertEqual(self.remote.commits, [dict(original_attempt, expectedHeadOid=RACE)])
        self.assertEqual((self.rounds, len(self.remote.attempts)), (1, 2))

    def test_retry_when_branch_moves_again_keeps_pending_without_second_write(self):
        self.remote.failure = True
        self.start_post_check()
        self.remote.advance()
        self.remote.failure = False
        self.remote.race = True
        raced = "5" * 40
        def advance_again():
            self.remote.versions[raced] = self.remote.versions[RACE].copy()
            self.remote.version = raced
        self.remote.advance = advance_again
        self.assertEqual(self.retry(), 303)
        state = self.done()
        self.assertEqual((state["upload_status"], state["pending"]), ("conflict", True))
        self.assertEqual([call["expectedHeadOid"] for call in self.remote.attempts], [FIRST, RACE])
        self.assertEqual(self.remote.versions[raced], self.remote.versions[FIRST])
        self.assertFalse(self.remote.commits)
        self.assertEqual(self.rounds, 1)

    def assert_pending_refresh_blocked(self, outcome):
        before = len(self.remote.reads)
        self.assertTrue(reopen(self.port, True))
        self.assertEqual(request(self.port, "/refresh", form={"token": self.cloud.token})[0], 303)
        self.assertEqual(before, len(self.remote.reads))
        page = request(self.port)[2]
        self.assertIn(outcome, page)
        self.assertIn("基准版本", page)
        self.assertIn(FIRST, page)
        self.assertIn("虚构 ian 新帖子", page)
        self.assertNotIn("已保存到 GitHub", page)

    def test_manual_check_reports_progress_to_reader_without_another_collection(self):
        self.refresh()
        entered, resume = Event(), Event()
        def wait_at_card():
            self.cloud.state._progress(dict(member="stella", kind="comment", stage="card", count=17))
            entered.set()
            resume.wait(5)
        self.before_return = wait_at_card
        self.assertEqual(self.post(), 303)
        try:
            self.assertTrue(entered.wait(5))
            self.assertIn('id="check-progress"', request(self.port)[2])
            for _ in range(2):
                status = json.loads(request(self.port, "/check-progress")[2])
                self.assertTrue(status["running"])
                self.assertIn("第 4/4 路 · Stella 评论及回复 · 已读 17 张", status["text"])
            self.assertEqual(self.rounds, 1)
        finally:
            resume.set()
        self.done()
        self.assertFalse(json.loads(request(self.port, "/check-progress")[2])["running"])

    def test_selected_check_preserves_other_heads(self):
        self.refresh()
        form = dict(token=self.cloud.token, generation=0)
        origin = "http://" + self.cloud.host
        self.assertEqual(request(self.port, "/sync", form=form, origin=origin)[0], 400)
        self.assertEqual(self.rounds, 0)
        self.cloud.state.pending_marks = {"ian:post": "post:1-11"}
        self.cloud.state._confirm_marks(FIRST)
        self.report = round_report()
        for row in self.report["rows"][:-1]:
            row["result"] = "not_selected"
        self.report["batches"] = [dict(member="stella", kind="comment", count=0, head="reply:2-22", reason="checkpoint", stop="checkpoint")]
        self.assertEqual(request(self.port, "/sync", form=dict(form, list="stella:comment"), origin=origin)[0], 303)
        self.done()
        self.assertEqual(self.last_selection, (("stella","comment"),))
        self.assertEqual(self.cloud.state._marks(FIRST), {"ian:post":"post:1-11", "stella:comment":"reply:2-22"})
        page = request(self.port)[2]
        self.assertIn("已完成 1 / 1", page)
        self.assertIn("本次未选择", page)
        self.assertNotIn("重试加载", page)
        self.assertEqual(self.remote.commits, [])

    @skipUnless(which("node"), "Node is needed for the offline incremental scanner")
    def test_old_since_backfills_selected_lists_independently_after_interruptions(self):
        now = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)
        old_heads = {"ian:post": "post:0-80003", "ian:comment": "reply:0-80002",
                     "stella:post": "post:0-80004", "stella:comment": "reply:0-80012"}
        mark_path = self.cloud.state.mark_path
        old_marks = {"version": FIRST, "since": "2026-12-04", "heads": old_heads}
        mark_path.write_text(json.dumps(old_marks), encoding="utf-8")
        legacy_row = (0, 0, 0, 0, 0, "已覆盖至 12 月 4 日")
        write_summary(self.summary, CheckSummary("complete", now, (legacy_row,) * 4))
        scan = """
import { scanIncrement } from './src/hearts2line_increment.mjs';
import { readFileSync } from 'node:fs';
const { fixtures, previous } = JSON.parse(readFileSync(0, 'utf8'));
let reads = 0;
const result = await scanIncrement({
    open: async () => ({}),
    read: async index => { reads++; return fixtures[index] || { end: true }; },
}, 'comment', previous);
console.log(JSON.stringify({ ...result, reads }));
"""
        calls = []
        interruption = None

        def collector(heads, *, selected):
            (pair,) = selected
            member, kind = pair
            key = ":".join(pair)
            base = 80002 if member == "ian" else 80012
            old_reply = dict(record(member, kind), independent_reply_id=f"0-{base}")

            def reply(delta, day, instant):
                return dict(old_reply, independent_reply_id=f"0-{base + delta}", day=f"2026-12-{day}",
                            instant=instant, body=f"虚构同帖回复 {delta}")

            fixtures = [
                dict(record=old_reply, batchEnd=True),
                dict(record=reply(1, "03", "2026-12-03T23:59:00+08:00")),
                dict(record=reply(2, "03", "2026-12-02T16:00:00Z"), batchEnd=True),
                dict(record=reply(3, "02", "2026-12-02T23:59:00+08:00")),
                dict(record=reply(4, "02", "2026-12-02T23:58:00+08:00"), batchEnd=True),
            ]
            if interruption == "tail_unverified":
                fixtures[2:] = [dict(boundary=interruption)]
            elif interruption:
                fixtures[2:] = [dict(issue=interruption, stop=True)]
            batch = json.loads(subprocess.run(
                [which("node"), "--input-type=module", "-e", scan],
                input=json.dumps({"fixtures": fixtures, "previous": heads.get(key)}),
                capture_output=True, encoding="utf-8", check=True, timeout=5,
            ).stdout)
            if interruption == "rate_limited":
                state._rate_limit("120")
            records = batch["records"]
            calls.append((pair, heads, batch))
            rows = round_report()["rows"]
            for row in rows:
                row["result"] = "not_selected"
            rows[LISTS.index(pair)].update(result=batch.get("issue", "no_eligible"),
                                          errors=int("issue" in batch))
            return {"records": records, "rows": rows, "batches": [
                dict(member=member, kind=kind, count=len(records), reason=batch["reason"], head=batch["head"],
                     stop=batch["stop"], skips=batch["skipReasons"], finished_at=now.isoformat())
            ]}

        def reopen_fixture():
            fresh = CloudState(self.source, collector=collector, writer=self.cloud.state.writer,
                               summary_path=self.summary, clock=lambda: now)
            self.addCleanup(fresh.close)
            fresh._refresh(None)
            return fresh

        def check(pair):
            state.start_check(state.check.generation, (pair,))
            deadline = monotonic() + 5
            while state.status()["checking"] or state.status()["uploading"]:
                self.assertLess(monotonic(), deadline)
                sleep(.01)
            self.assertIsNotNone(state.check.latest)
            return state.check.latest.rows[LISTS.index(pair)]

        ian, stella = LISTS[1], LISTS[3]
        state = reopen_fixture()
        panel = sync_panel("fixture", {}, state.check, cloud=True)
        self.assertIn("覆盖至 12 月 3 日零点", panel)
        self.assertIn("已覆盖至 12 月 4 日", panel)
        self.assertIn("已完成 4 / 4", panel)

        interruption = "page_budget_exhausted"
        self.assertEqual(check(ian), (1, 0, 1, 0, 1, RESULTS[interruption]))
        self.assertEqual(calls[-1][:2], (ian, {}))
        self.assertEqual(json.loads(mark_path.read_text(encoding="utf-8")), old_marks)
        self.assertNotIn(ian, state.recent_checks)

        interruption = None
        self.assertEqual(check(ian), (1, 0, 2, 0, 0, RESULTS["date_boundary"]))
        self.assertEqual(calls[-1][2]["reads"], 5)
        self.assertEqual(json.loads(mark_path.read_text(encoding="utf-8")), {
            "version": self.remote.version, "since": "2026-12-03", "heads": {"ian:comment": old_heads["ian:comment"]},
        })

        state.close()
        state = reopen_fixture()
        interruption = "rate_limited"
        self.assertEqual(check(stella), (2, 0, 0, 0, 1, RESULTS[interruption]))
        self.assertEqual(calls[-1][:2], (stella, {"ian:comment": old_heads["ian:comment"]}))
        self.assertNotIn(stella, state.recent_checks)
        self.assertEqual(state._marks(self.remote.version), {"ian:comment": old_heads["ian:comment"]})
        state.close()
        state = reopen_fixture()
        before = len(calls)
        check(stella)
        self.assertEqual(len(calls), before)

        now += timedelta(seconds=120)
        interruption = "tail_unverified"
        self.assertEqual(check(stella), (0, 0, 2, 0, 1, RESULTS["incomplete"]))
        self.assertNotIn(stella, state.recent_checks)
        self.assertEqual(state._marks(self.remote.version), {"ian:comment": old_heads["ian:comment"]})

        interruption = None
        self.assertEqual(check(stella), (1, 0, 2, 0, 0, RESULTS["date_boundary"]))
        self.assertEqual(state.upload_status, "saved")
        self.assertEqual(calls[-1][2]["reads"], 5)
        self.assertEqual(state._marks(self.remote.version), {key: old_heads[key] for key in ("ian:comment", "stella:comment")})
        with state.lock:
            replies = state.snapshot.store.db.execute(
                "SELECT platform_event_id FROM events WHERE kind='reply' AND platform_event_id IS NOT NULL ORDER BY platform_event_id"
            ).fetchall()
            self.assertEqual([row[0] for row in replies], [
                "0-80002", "0-80003", "0-80004", "0-80012", "0-80013", "0-80014",
            ])

        before = len(calls)
        self.assertEqual(check(stella), (0, 0, 0, 0, 0, RESULTS["date_boundary"]))
        self.assertEqual(len(calls), before)
        now += timedelta(seconds=60)
        for pair in (stella, ian):
            self.assertEqual(check(pair), (0, 0, 1, 0, 0, RESULTS["checkpoint"]))
            self.assertEqual(calls[-1][2]["reads"], 1)

    def test_worker_pipe_has_no_database_or_github_credential(self):
        update = worker_progress("ian", "comment", "restore", 12)
        worker = ScriptedWorker([(1, update), (1, dict(round_report(pause_at=0), batches=[])), (0, None)], status=2)
        updates = []
        with patch.dict(os.environ, {TOKEN_ENV: FAKE_KEY, "HEARTS2LINE_NODE": "fixture-node"}, clear=True):
            report = collect_online(progress=updates.append, worker=worker.start, clock=worker.clock)
        self.assertEqual(report["rows"][0]["result"], "login_required")
        self.assertEqual(updates[0], update["progress"])
        self.assertEqual(updates[1]["stage"], "closing")
        self.assertEqual(worker.command[-2:], ["sync", "--cloud"])
        self.assertNotIn("--database", worker.command)
        self.assertNotIn(TOKEN_ENV, worker.environment)

    def test_slow_worker_keeps_running_while_cards_and_restore_batches_advance(self):
        updates = []
        report = dict(round_report(), batches=[])
        worker = ScriptedWorker([
            (95, worker_progress("ian", "post", "open", 0)),
            (95, worker_progress("ian", "post", "card", 0)),
            (95, worker_progress("ian", "post", "restore", 1)),
            (95, worker_progress("ian", "post", "restore", 1, 1)),
            (95, worker_progress("ian", "post", "restore", 1, 2)),
            (95, worker_progress("ian", "post", "card", 1)),
            (95, report), (1, None),
        ])
        with patch.dict(os.environ, {"HEARTS2LINE_NODE": "fixture-node"}, clear=True):
            self.assertEqual(collect_online(progress=updates.append, worker=worker.start, clock=worker.clock), report)
        self.assertGreater(worker.now, COLLECTION_IDLE_SECONDS * 5)
        self.assertTrue(worker.closed)
        self.assertEqual([(u["stage"], u.get("step")) for u in updates[-4:]],
                         [("restore", 1), ("restore", 2), ("card", 0), ("closing", 0)])

    def test_stalled_worker_restores_check_control_and_never_advances_marks(self):
        self.refresh()
        old = {"ian:comment": "comment:1-11"}
        self.cloud.state.pending_marks = old.copy()
        self.cloud.state._confirm_marks(FIRST)
        marks = self.cloud.state.mark_path.read_bytes()
        same = worker_progress("ian", "comment", "restore", 4, 2)
        worker = ScriptedWorker([
            (1, same), (40, same),
            (40, worker_progress("ian", "comment", "restore", 4, 1)),
            (40, same), (1, dict(round_report((record("ian", "post"),)), batches=[])), (0, None),
        ])
        self.cloud.state.collector = partial(collect_online, worker=worker.start, clock=worker.clock,
                                             progress=self.cloud.state._progress)
        with patch.dict(os.environ, {"HEARTS2LINE_NODE": "fixture-node"}, clear=True):
            self.assertEqual(self.post(), 303)
            state = self.done()
        self.assertTrue(worker.closed)
        self.assertEqual(worker.now, 1 + COLLECTION_IDLE_SECONDS)
        self.assertFalse(state["pending"])
        self.assertEqual(state["version"], FIRST)
        self.assertEqual(self.cloud.state.mark_path.read_bytes(), marks)
        self.assertEqual(self.remote.attempts, [])
        page = request(self.port)[2]
        self.assertIn("连续 120 秒未取得采集进展", page)
        self.assertIn("Ian 评论及回复 · 已读 4 张 · 正在返回列表并恢复阅读位置 · 已恢复 2 批", page)
        self.assertIn("已完成 0 / 4 个列表", page)
        self.assertIn('type="submit">检查新动态', page)
        self.assertFalse(json.loads(request(self.port, "/check-progress")[2])["running"])
        self.cloud.state.collector = self.collect
        self.assertEqual(self.post(), 303)
        self.assertFalse(self.done()["pending"])
        self.assertEqual(self.last_heads, old)
        self.assertEqual(self.cloud.state.check.latest.state, "complete")

    def test_cloud_summary_is_separate_and_available_on_reopen(self):
        legacy = self.folder / "timeline.sqlite.last-check.json"
        write_summary(legacy, CheckSummary("failed", datetime.now(timezone.utc), ()))
        before = sha256(legacy.read_bytes()).hexdigest()
        self.refresh()
        self.assertEqual(self.post(), 303)
        self.done()
        with CloudServer(0, self.source, collector=self.collect, summary_path=self.summary) as fresh:
            self.assertIsNotNone(fresh.state.check.latest)
            self.assertEqual(fresh.state.check.latest.state, "complete")
        self.assertEqual(sha256(legacy.read_bytes()).hexdigest(), before)
        self.assertEqual((self.rounds, len(self.remote.commits)), (1, 0))
        self.assertEqual({p.name for p in self.folder.iterdir()}, {legacy.name, self.summary.name})

    def test_offline_retry_waits_for_confirmation_then_can_save(self):
        self.before_return = lambda: setattr(self.remote, "offline", True)
        state = self.start_post_check()
        self.assertEqual(state["upload_status"], "unconfirmed")
        self.assert_pending_refresh_blocked("连接 GitHub 失败")
        self.assertEqual(self.retry(), 303)
        self.assertTrue(self.done()["pending"])
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 0, 0))
        self.remote.offline = False
        start = len(self.remote.reads)
        self.assertEqual(self.retry(), 303)
        self.assertEqual(self.done()["version"], SECOND)
        self.assert_pinned_retry_reads(start, FIRST)
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 1))

    def test_permission_denial_and_stale_retry_form_preserve_pending(self):
        self.remote.failure = True
        self.assertEqual(self.start_post_check()["upload_status"], "failed")
        self.assert_pending_refresh_blocked("写入权限不足")
        generation = self.cloud.state.upload_generation
        self.assertEqual(self.retry(generation), 303)
        self.assertEqual(self.done()["upload_status"], "failed")
        self.assertEqual(self.retry(generation), 303)
        self.assertTrue(self.done()["pending"])
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 2, 0))
        self.remote.failure = False
        self.assertEqual(self.retry(), 303)
        self.assertFalse(self.done()["pending"])
        self.assertTrue(all(payload == self.remote.attempts[0] for payload in self.remote.attempts))
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 3, 1))

    def test_lost_receipt_is_confirmed_by_validating_every_shard_without_write(self):
        self.remote.lost_receipt = True
        state = self.start_post_check()
        self.assertEqual((state["version"], state["upload_status"], self.remote.version), (FIRST, "unconfirmed", SECOND))
        self.assert_pending_refresh_blocked("未收到 GitHub 写入回执")
        self.remote.advance()
        start = len(self.remote.reads)
        self.assertEqual(self.retry(), 303)
        state = self.done()
        self.assert_pinned_retry_reads(start, RACE)
        self.assertEqual((state["version"], state["upload_status"], state["pending"]), (RACE, "saved", False))
        self.assertEqual(state["manifest_sha256"], sha256(self.remote.versions[RACE][MANIFEST]).hexdigest())
        self.assertIn("已保存到 GitHub", request(self.port)[2])
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 1))

    def test_matching_manifest_with_corrupted_unchanged_shard_is_not_acknowledged(self):
        self.remote.lost_receipt = True
        self.start_post_check()
        files = self.remote.versions[SECOND]
        original = files["undated.jsonl"]
        files["undated.jsonl"] = b"X" + original[1:]
        self.assertEqual(self.retry(), 303)
        state = self.done()
        self.assertEqual((state["version"], state["upload_status"], state["pending"]), (FIRST, "unconfirmed", True))
        self.assert_pending_refresh_blocked("远端归档校验失败")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 1))
        files["undated.jsonl"] = original
        self.assertEqual(self.retry(), 303)
        self.assertEqual(self.done()["upload_status"], "saved")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 1))

    def test_retry_against_advanced_distinct_archive_preserves_both_versions(self):
        self.remote.failure = True
        self.start_post_check()
        with closing(self.source.load(FIRST).store) as remote_store:
            remote_store.db.execute("PRAGMA query_only = OFF")
            save(remote_store, record("stella", "post"), cloud=True)
            entries, files = memory_shards(remote_store)
            files[MANIFEST] = encode({**FORMAT, "shards": [entries[n] for n in sorted(entries)]})
        self.remote.versions[RACE] = files.copy()
        self.remote.version = RACE
        self.remote.failure = False
        start = len(self.remote.reads)
        self.assertEqual(self.retry(), 303)
        self.assertEqual(self.done()["upload_status"], "conflict")
        self.assert_pinned_retry_reads(start, RACE)
        self.assert_pending_refresh_blocked("远端分支已前进")
        self.assertNotIn("虚构 stella 新帖子", request(self.port)[2])
        self.assertEqual(self.remote.version, RACE)
        self.assertEqual(self.remote.versions[RACE], files)
        with closing(self.source.load(RACE).store) as remote_store:
            self.assertIsNotNone(remote_store.db.execute(
                "SELECT 1 FROM events WHERE platform_event_id='0-80004'").fetchone())
            self.assertIsNone(remote_store.db.execute(
                "SELECT 1 FROM events WHERE platform_event_id='0-80003'").fetchone())
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 1, 0))

    def test_concurrent_retry_stays_readable_and_blocks_exit_while_uploading(self):
        self.remote.failure = True
        self.start_post_check()
        self.remote.failure = False
        entered, resume = Event(), Event()
        self.addCleanup(resume.set)
        self.remote.hold = entered, resume
        generation = self.cloud.state.upload_generation
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(self.retry, generation) for _ in range(2)]
            self.assertEqual([r.result() for r in results], [303, 303])
        self.assertTrue(entered.wait(5))
        self.assertIn("虚构 ian 新帖子", request(self.port)[2])
        self.assertIn('type="submit" disabled>重试上传', request(self.port)[2])
        with patch("hearts2line_cloud.monotonic", return_value=self.cloud.state.upload_started + COLLECTION_IDLE_SECONDS + 1):
            status = json.loads(request(self.port, "/check-progress")[2])
        self.assertTrue(status["running"])
        self.assertIn("正在写回并确认 GitHub 归档", status["text"])
        self.assertNotIn("距上次进展", status["text"])
        self.assertTrue(self.cloud.state.status()["pending"])
        self.assertEqual(request(self.port, "/quit", form={"token": self.cloud.token})[0], 409)
        resume.set()
        self.assertEqual(self.done()["upload_status"], "saved")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 2, 1))

    def test_quit_cancel_retry_and_explicit_discard(self):
        self.remote.failure = True
        self.start_post_check()
        store = self.cloud.state.snapshot.store
        token = self.cloud.token
        origin = "http://" + self.cloud.host
        self.assert_pending_refresh_blocked("上传失败")
        status, headers, body = request(self.port, "/quit?member=ian", form={"token": token}, origin=origin)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn('href="/?member=ian">继续阅读', body)
        self.assertIn("放弃未上传内容并退出", body)
        stale = self.cloud.state.upload_generation
        _, _, read_page = request(self.port, "/?member=ian")
        self.assertIn("虚构 ian 新帖子", read_page)
        self.assertIn("重试上传", read_page)
        self.assertEqual(self.retry(), 303)
        self.assertTrue(self.done()["pending"])
        self.assertEqual(request(self.port, "/quit/discard", form={"token": token, "generation": stale}, origin=origin)[0], 409)
        generation = self.cloud.state.upload_generation
        self.assertEqual(request(self.port, "/quit/discard", form={"token": token, "generation": generation})[0], 403)
        self.assertEqual(request(self.port, "/quit", form={"token": token}, origin=origin)[0], 200)
        status, _, body = request(self.port, "/quit/discard", form={"token": token, "generation": generation}, origin=origin)
        self.assertEqual(status, 200)
        self.assertIn("云端阅读服务已退出", body)
        self.assertIsNone(self.cloud.state.snapshot)
        self.assertIsNone(self.cloud.state.pending)
        with self.assertRaises(sqlite3.ProgrammingError):
            store.db.execute("SELECT 1")
        self.assertEqual((self.rounds, len(self.remote.attempts), len(self.remote.commits)), (1, 2, 0))
        self.assertEqual({p.name for p in self.folder.iterdir()}, {self.summary.name})
