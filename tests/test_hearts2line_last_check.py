"""Offline restart, isolation and interrupted-write coverage for the last-check panel."""

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import unittest
from unittest.mock import patch

from tests.test_hearts2line_web import make_fixture
from tests.test_hearts2line_web_sync import SELECTION, call, fixture_server, post, rows_for, wait_state

ZERO = ((0, 0, 1, 0, 0, "已存且无变化"),) * 2


class LastCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="hearts2line-last-check-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "timeline.sqlite"
        self.summary = self.path.with_name("timeline.sqlite.last-check.json")
        make_fixture(self.path)

    def test_legacy_summary_keeps_only_ian_results_and_diagnostics(self):
        from hearts2line_web_sync import read_summary
        data = dict(version=1, ended_at="2026-12-01T00:00:00+00:00", state="paused",
                    rows=[*ZERO, [0, 0, 0, 0, 1, "官方限流"], [0, 0, 0, 0, 0, "本轮未检查"]],
                    diagnostics=["post", "comment", "old post", "old comment"])
        self.summary.write_text(json.dumps(data), encoding="utf-8")
        summary = read_summary(self.summary)
        self.assertEqual(summary.state, "complete")
        self.assertEqual(summary.rows, ZERO)
        self.assertEqual(summary.diagnostics, ("post", "comment"))

    def check(self, server):
        origin = "http://" + server.host
        generation = server.sync_job.snapshot().generation
        self.assertEqual(post(server, generation, origin=origin)[0], 303)

    def quit(self, server):
        reply = call(server, "POST", "/quit", "token=" + server.token)
        self.assertEqual(reply[0], 200)
        self.assertIn("本地服务已退出", reply[2])

    def test_reopen_renders_time_counts_and_rows_then_replaces_with_latest_pause(self):
        runs = []
        fixed = datetime(2026, 12, 4, 18, 7, 9, tzinfo=timezone.utc)

        def complete(database):
            runs.append(database)
            return "complete", ZERO

        with fixture_server(self.path, complete) as server:
            self.assertNotIn("上次检查", call(server, "GET", "/")[2])
            self.assertFalse(self.summary.exists())
            with patch("hearts2line_web_sync.datetime") as timestamp:
                timestamp.now.return_value = fixed
                self.check(server)
                wait_state(server, "complete")
            self.quit(server)

        def pause(database):
            runs.append(database)
            return "paused", rows_for("login_required")

        with fixture_server(self.path, pause) as server:
            self.assertEqual(server.sync_job.snapshot().generation, 0)
            for target in ("/", "/", SELECTION):
                page = call(server, "GET", target)[2]
                self.assertIn("上次检查", page)
                self.assertIn("2026-12-05 02:07:09（UTC+8）", page)
                self.assertIn('datetime="2026-12-05T02:07:09+08:00"', page)
                self.assertIn("全部完成", page)
                self.assertIn("共新增 0 条，编辑 0 条", page)
                self.assertEqual(page.count("data-sync-list="), 2)
                self.assertEqual(page.count("已存且无变化"), 2)
            self.assertEqual(len(runs), 1)
            self.check(server)
            wait_state(server, "paused")
            self.quit(server)
        with fixture_server(self.path, self.no_sync) as server:
            page = call(server, "GET", SELECTION)[2]
            self.assertIn("登录暂停", page)
            self.assertIn("登录已过期", page)
            self.assertEqual(page.count("本轮未检查"), 1)
            self.assertEqual(page.count("<dd>—</dd>"), 5)
            self.assertNotIn("已存且无变化", page)
        self.assertEqual(len(runs), 2)
        data = json.loads(self.summary.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"version", "ended_at", "state", "rows"})
        self.assertEqual(data["state"], "paused")
        self.assertEqual(list(self.path.parent.glob("*.last-check*")), [self.summary])

    def test_corrupt_file_database_switch_and_failed_check_without_results(self):
        with fixture_server(self.path, lambda _: ("complete", ZERO)) as server:
            self.check(server)
            wait_state(server, "complete")

        other = self.path.with_name("other.sqlite")
        make_fixture(other)
        with fixture_server(other, lambda _: ("failed", ())) as server:
            self.assertNotIn("上次检查", call(server, "GET", "/")[2])
            self.check(server)
            wait_state(server, "failed")
        with fixture_server(other, self.no_sync) as server:
            page = call(server, "GET", "/")[2]
            self.assertIn("检查失败", page)
            self.assertIn("新增与编辑合计未取得", page)
            self.assertNotIn("共新增 0 条", page)
            self.assertEqual(page.count('<p class="list-outcome">未取得结果</p>'), 2)

        data = json.loads(self.summary.read_text(encoding="utf-8"))
        for payload in (b"{truncated", b"\xff\xff", b"[" * 6000,
                        json.dumps({**data, "state": "running"}).encode(),
                        json.dumps({**data, "ended_at": "9999-12-31T23:59:59+00:00"}).encode(),
                        json.dumps({**data, "rows": [[0, 0, 0, 0, 0, "bogus"]] * 4}).encode()):
            self.summary.write_bytes(payload)
            with fixture_server(self.path, self.no_sync) as server:
                page = call(server, "GET", "/")[2]
                self.assertNotIn("上次检查", page)
                self.assertIn('data-total="4"', page)
                self.assertEqual(payload, self.summary.read_bytes())

    def test_running_job_and_interrupted_atomic_write_preserve_previous_summary(self):
        with fixture_server(self.path, lambda _: ("complete", ZERO)) as server:
            self.check(server)
            wait_state(server, "complete")
        previous = self.summary.read_bytes()
        started, release = Event(), Event()

        def runner(_):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return "paused", rows_for("rate_limited")

        with fixture_server(self.path, runner) as server:
            self.check(server)
            try:
                self.assertTrue(started.wait(3))
                active = call(server, "GET", SELECTION)[2]
                self.assertIn('data-sync-state="running"', active)
                self.assertIn("上次检查", active)
                self.assertIn("已存且无变化", active)
                self.assertEqual(self.summary.read_bytes(), previous)
                with patch("hearts2line_web_sync.os.replace", side_effect=OSError("injected interruption")):
                    release.set()
                    wait_state(server, "paused")
                self.assertIn("官方限流", call(server, "GET", "/")[2])
                self.assertIn("本次摘要未能写入", call(server, "GET", "/")[2])
                self.assertEqual(self.summary.read_bytes(), previous)
                self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
            finally:
                release.set()
            self.quit(server)
        with fixture_server(self.path, self.no_sync) as server:
            page = call(server, "GET", "/")[2]
            self.assertIn("已存且无变化", page)
            self.assertNotIn("官方限流", page)

    def no_sync(self, _):
        self.fail("unexpected synchronization")
