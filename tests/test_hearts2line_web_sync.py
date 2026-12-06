"""Offline stage 3B tests. The production online runner is never invoked."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import urlencode
import unittest
from unittest.mock import patch

from hearts2line_data import Body, Checkpoint, Event as Activity, Page, Publication, Scope, Store, WINDOW_START
from hearts2line_web import HOSTS, ReadingServer
from hearts2line_web_sync import LISTS, decode_report, run_online_sync
from tests.test_hearts2line_web import make_fixture

QUERY = urlencode({"member": "ian", "kind": "post", "start": "2026-12-01",
                   "end": "2026-12-31", "size": 3})
SELECTION = "/?" + QUERY
SYNC_ROUTE = "/sync?" + QUERY + "&q="
SCOPE = Scope("weverse", "hearts2hearts", "ian")


def rows_for(result="inserted"):
    return decode_report(json.dumps({"rows": [
        dict(member=member, kind=kind, inserted=int(index == 0 and result == "inserted"),
             updated=int(index == 1 and result == "inserted"),
             duplicate=int(index == 2 and result == "inserted"),
             skipped=2 if index == 1 and result == "inserted" else 0,
             errors=int(index == 0 and result != "inserted"),
             result=([result, "updated", "duplicate", "empty_list"][index] if result == "inserted"
                     else result if index == 0 else "not_checked"))
        for index, (member, kind) in enumerate(LISTS)
    ]}))


@contextmanager
def fixture_server(path, sync_runner):
    with ReadingServer(path, 0, sync_runner=sync_runner) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .03})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(timeout=5)


def call(server, method, target, data=None, headers=None):
    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
        conn.request(method, target, data, headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8")


def post(server, generation, *, token=None, origin=None, host=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if origin is not None:
        headers["Origin"] = origin
    if host:
        headers["Host"] = host
    values = {"token": server.token if token is None else token, "generation": generation}
    return call(server, "POST", SYNC_ROUTE, urlencode(values), headers)


def wait_state(server, expected):
    end = monotonic() + 5
    while monotonic() < end:
        if server.sync_job.snapshot().state == expected:
            return
        sleep(.015)
    raise AssertionError(f"Expected state {expected}")


def save_new(path):
    with closing(Store(path, HOSTS)) as store:
        store.import_page(SCOPE, Page((Activity(
            "post", "simulated-new", publication=Publication(instant=WINDOW_START + timedelta(days=3)),
            body=Body("complete", "中文新样本"),
        ),)))


class WebSyncTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="hearts2line-web-sync-")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "chosen.sqlite")
        make_fixture(self.path)

    def test_read_reload_search_and_forged_submissions_call_no_runner(self):
        calls = []
        with fixture_server(self.path, calls.append) as server:
            for address in ("/", "/", SELECTION, "/?q=%E4%B8%AD%E6%96%87", "/?size=3&page=2", "/sync/status"):
                self.assertEqual(call(server, "GET", address)[0], 200)
            self.assertEqual(call(server, "GET", "/sync")[0], 404)
            origin = "http://" + server.host
            self.assertEqual(post(server, 0)[0], 403)
            self.assertEqual(post(server, 0, origin="https://elsewhere.test")[0], 403)
            self.assertEqual(post(server, 0, origin=origin, token="wrong")[0], 403)
            self.assertEqual(post(server, 0, origin=origin, host="elsewhere.test")[0], 400)
            self.assertEqual(call(server, "POST", SYNC_ROUTE,
                                  "token=" + server.token + "&generation=0", {"Origin": origin})[0], 403)
            self.assertEqual(server.sync_job.snapshot().state, "idle")
        self.assertEqual(calls, [])

    def test_click_and_parallel_tabs_share_one_worker_then_reread_selected_database(self):
        started, release = Event(), Event()
        calls = []

        def runner(path):
            calls.append(path)
            started.set()
            if not release.wait(5):
                raise TimeoutError
            save_new(path)
            return "complete", rows_for()

        with fixture_server(self.path, runner) as server:
            origin = "http://" + server.host
            self.assertIn('data-total="2"', call(server, "GET", SELECTION)[2])
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    for response in pool.map(lambda _: post(server, 0, origin=origin), range(2)):
                        self.assertEqual((response[0], response[1]["Location"]), (303, SELECTION))
                self.assertTrue(started.wait(3))
                self.assertEqual(post(server, 0, origin=origin)[0], 303)
                self.assertEqual(post(server, 1, origin=origin)[0], 303)
                self.assertTrue(json.loads(call(server, "GET", "/sync/status")[2])["running"])
                self.assertIn('data-total="2"', call(server, "GET", SELECTION)[2])
                self.assertEqual(call(server, "POST", "/quit", "token=" + server.token, {"Origin": origin})[0], 409)
            finally:
                release.set()
            wait_state(server, "complete")
            self.assertEqual(post(server, 0, origin=origin)[0], 303)
            self.assertEqual(calls, [self.path.resolve()])
            self.assertFalse(json.loads(call(server, "GET", "/sync/status")[2])["running"])
            page = call(server, "GET", SELECTION)[2]
            self.assertIn('data-total="3"', page)
            self.assertIn('data-sync-state="complete"', page)
            self.assertIn('data-check-outcome="complete">全部完成', page)
            self.assertIn("已完成 4 / 4 个列表", page)
            self.assertIn("共新增 1 条，编辑 1 条。", page)
            self.assertIn('name="q" value=""', page)
            self.assertIn('<input type="radio" name="member" value="ian" checked>', page)
            self.assertIn('data-sync-list="stella-comment"', page)
            self.assertIn("<dt>编辑</dt><dd>1</dd>", page)
            self.assertIn("<dt>跳过</dt><dd>2</dd>", page)
            self.assertIn("<dt>重复</dt><dd>1</dd>", page)

    def test_graceful_pause_and_worker_failure_leave_existing_progress_readable(self):
        with closing(Store(self.path, HOSTS)) as store:
            key = "phase2a-posts"
            store.import_page(SCOPE, Page(checkpoint=Checkpoint(last_success=WINDOW_START, cursor="saved",
                                                                checked_through=WINDOW_START)),
                              list_key=key)
            previous = dict(store.checkpoint(SCOPE, list_key=key))
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        runs = []

        def runner(path):
            runs.append(path)
            if len(runs) == 4:
                raise OSError("private error must not appear")
            reason = ("login_required", "account_verification", "rate_limited")[len(runs) - 1]
            return "paused", rows_for(reason)

        with fixture_server(self.path, runner) as server:
            origin = "http://" + server.host
            for generation, reason in enumerate(("登录已过期", "要求验证", "官方限流", "检查失败")):
                state = "failed" if generation == 3 else "paused"
                self.assertEqual(post(server, generation, origin=origin)[0], 303)
                wait_state(server, state)
                page = call(server, "GET", SELECTION)[2]
                self.assertIn(reason, page)
                outcome = ("login-paused", "paused", "paused", "failed")[generation]
                self.assertIn(f'data-check-outcome="{outcome}"', page)
                missing = "未取得结果" if state == "failed" else "本轮未检查"
                self.assertIn(f'<p class="list-outcome">{missing}</p>', page)
                self.assertIn("<dt>新增</dt><dd>—</dd>", page)
                if state == "failed":
                    self.assertNotIn("共新增", page)
                self.assertIn('data-total="2"', page)
                self.assertNotIn("private error", page)
            self.assertEqual(len(runs), 4)
        with closing(Store(self.path, HOSTS, read_only=True)) as store:
            self.assertEqual(dict(store.checkpoint(SCOPE, list_key=key)), previous)
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)

    def test_results_distinguish_partial_failure_from_login_after_success(self):
        success = rows_for()
        for state, issue, expected in (("failed", "local_write_failed", "partial"),
                                      ("paused", "community_members_only", "login-paused"),
                                      ("paused", "login_required", "login-paused")):
            problem = rows_for(issue)
            rows = (success[0], *problem[:3])
            with fixture_server(self.path, lambda _: (state, rows)) as server:
                query = urlencode({"q": "中文", "size": 3, "page": 2})
                response = call(server, "POST", "/sync?" + query,
                                urlencode({"generation": 0, "token": server.token}),
                                {"Origin": "http://" + server.host,
                                 "Content-Type": "application/x-www-form-urlencoded"})
                self.assertEqual(response[0], 303)
                self.assertEqual(response[1]["Location"], "/?size=3&page=2&q=%E4%B8%AD%E6%96%87")
                wait_state(server, state)
                page = call(server, "GET", response[1]["Location"])[2]
                self.assertIn(f'data-check-outcome="{expected}"', page)
                self.assertIn("已完成 1 / 4 个列表", page)
                self.assertIn("共新增 1 条，编辑 0 条。", page)
                self.assertEqual(page.count('data-sync-list='), 4)

    def test_login_result_provides_only_allowlisted_evidence(self):
        payload = [{"member": member, "kind": kind, "inserted": 0, "updated": 0,
                    "duplicate": 0, "skipped": 0, "errors": int(index == 0),
                    "result": "login_required" if index == 0 else "not_checked"}
                   for index, (member, kind) in enumerate(LISTS)]
        payload[0]["login_evidence"] = "http_401"
        self.assertEqual(decode_report(json.dumps({"rows": payload}))[0][-1],
                         "登录已过期或会话不可用（官方页面返回 HTTP 401）")
        payload[0]["login_evidence"] = "untrusted marker"
        self.assertEqual(decode_report(json.dumps({"rows": payload}))[0][-1], "登录已过期或会话不可用")
        payload[0]["result"] = "page_loading"
        self.assertEqual(decode_report(json.dumps({"rows": payload}))[0][-1], "页面在等待时间内未就绪")

    def test_production_adapter_passes_exact_database_and_existing_profile_without_a_browser(self):
        payload = [{"member": member, "kind": kind, "inserted": 0, "updated": 0,
                    "duplicate": 0, "skipped": 0, "errors": int(index == 0),
                    "result": "rate_limited" if index == 0 else "not_checked"}
                   for index, (member, kind) in enumerate(LISTS)]
        with patch.dict("os.environ", {"HEARTS2LINE_NODE": "fixture-node",
                                      "HEARTS2LINE_PROFILE": "fixture-profile",
                                      "HEARTS2LINE_GITHUB_TOKEN": "fictional-marker"}, clear=True), patch(
                "hearts2line_web_sync.subprocess.run") as process:
            process.return_value.returncode = 2
            process.return_value.stdout = json.dumps({"rows": payload})
            state, rows = run_online_sync(self.path)
        self.assertEqual(state, "paused")
        self.assertEqual(rows[0], (0, 0, 0, 0, 1, "官方限流"))
        args, kwargs = process.call_args
        self.assertEqual(args[0][0], "fixture-node")
        self.assertEqual(args[0][-4:], ["sync", "--background", "--database", str(self.path)])
        self.assertEqual(kwargs["env"]["HEARTS2LINE_PROFILE"], "fixture-profile")
        self.assertNotIn("HEARTS2LINE_GITHUB_TOKEN", kwargs["env"])

    def test_login_entrypoint_does_not_forward_the_writeback_token(self):
        entry = Path(__file__).resolve().parents[1] / "src" / "hearts2line_web_sync.py"
        settings = {"HEARTS2LINE_NODE": "fixture-node", "hearts2line_github_token": "fictional-marker"}
        with patch.dict("os.environ", settings, clear=True), patch.object(sys, "argv", [str(entry), "login"]), \
                patch("subprocess.call", return_value=0) as process, self.assertRaises(SystemExit):
            runpy.run_path(str(entry), run_name="__main__")
        self.assertEqual(process.call_args.args[0][-1], "login")
        self.assertNotIn("HEARTS2LINE_GITHUB_TOKEN", {key.upper() for key in process.call_args.kwargs["env"]})


if __name__ == "__main__":
    unittest.main()
