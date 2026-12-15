"""Cloud mode exercises real HTTP handlers with fictional archive responses."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from unittest import TestCase, main
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from hearts2line_archive import HOSTS, export_archive
from hearts2line_cloud import COMMIT_URL, REPOSITORY, CloudServer, GitHubArchive, reopen
from hearts2line_data import Body, Event as Activity, Page, Publication, SINGAPORE, Store, WINDOW_START
from hearts2line_web import ReadingServer, same_instance
from tests.test_hearts2line_archive import ROOT_URL, IAN, THREAD, VIDEO, make_source

FIRST, SECOND = "1" * 40, "2" * 40


class FictionGitHub:
    def __init__(self, files):
        self.version = FIRST
        self.files = files
        self.calls = []
        self.offline = False
        self.hold = None

    def open(self, request, *, timeout):
        url = request.full_url
        self.calls.append(url)
        if self.offline:
            raise URLError("offline fixture")
        if url == COMMIT_URL:
            return BytesIO(json.dumps({"sha": self.version}).encode())
        prefix = f"https://raw.githubusercontent.com/{REPOSITORY}/{self.version}/archive/"
        if not url.startswith(prefix):
            raise AssertionError("Archive request was not pinned to the selected SHA")
        name = url.removeprefix(prefix)
        if self.hold is not None:
            reached, resume = self.hold
            self.hold = None
            reached.set()
            if not resume.wait(5):
                raise URLError("fixture was not released")
        if name not in self.files:
            raise HTTPError(url, 404, "missing fixture shard", {}, None)
        return BytesIO(self.files[name])


def request(port, path="/", *, form=None, origin=None, method=None):
    body = None
    headers = {}
    if form is not None:
        body = urlencode(form, doseq=True)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if origin:
        headers["Origin"] = origin
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as http:
        http.request(method or ("POST" if form is not None else "GET"), path, body, headers)
        reply = http.getresponse()
        return reply.status, dict(reply.getheaders()), reply.read().decode()


class ReadFallbackTests(TestCase):
    def test_default_then_direct_only_for_connection_errors(self):
        from unittest.mock import Mock
        from hearts2line_cloud import CloudError
        primary = Mock(side_effect=URLError("proxy EOF"))
        direct = Mock(return_value=BytesIO(json.dumps({"sha": FIRST}).encode()))
        archive = GitHubArchive(primary, direct)
        self.assertEqual(archive.version(), FIRST)
        first, retry = primary.call_args.args[0], direct.call_args.args[0]
        self.assertIsNot(first, retry)
        self.assertEqual(first.full_url, retry.full_url)
        self.assertEqual(first.header_items(), retry.header_items())
        direct.side_effect = TimeoutError()
        with self.assertRaises(CloudError):
            archive.version()
        self.assertEqual((primary.call_count, direct.call_count), (2, 2))
        primary.side_effect = HTTPError(COMMIT_URL, 403, "forbidden", {}, None)
        with self.assertRaisesRegex(CloudError, "HTTP 403"):
            archive.version()
        primary.side_effect = None
        primary.return_value = BytesIO(json.dumps({"sha": SECOND}).encode())
        self.assertEqual(archive.version(), SECOND)
        self.assertEqual(direct.call_count, 2)


class CloudTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="hearts2line-cloud-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.database = self.folder / "legacy.sqlite"
        make_source(self.database)
        self.input = self.folder / "cloud-input.sqlite"
        make_source(self.input)
        self.add_posts((("0-93000", WINDOW_START), ("0-93001", datetime(2026, 12, 18, tzinfo=SINGAPORE))))
        self.files = self.export("fixture")
        self.github = FictionGitHub(self.files.copy())
        self.cloud = CloudServer(0, GitHubArchive(self.github.open))
        self.port = self.cloud.server_port
        self.serve(self.cloud)

    def add_posts(self, rows):
        with closing(Store(self.input, HOSTS)) as store:
            events = tuple(Activity("post", key, publication=Publication(instant=when),
                                    body=Body("complete", "虚构的云端帖子")) for key, when in rows)
            store.import_page(IAN, Page(events), seen_at=WINDOW_START)

    def export(self, name):
        folder = self.folder / name
        export_archive(self.input, folder)
        return {p.name: p.read_bytes() for p in folder.iterdir()}

    def serve(self, server):
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return thread

    def state(self):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            value = self.cloud.state.status()
            if not value["loading"]:
                return value
            sleep(0.01)
        self.fail("The refresh did not finish")

    def refresh(self):
        self.assertTrue(reopen(self.port))
        return self.state()

    def test_archive_loading_preserves_snapshot_without_meta_refresh(self):
        reached, resume = Event(), Event()
        self.github.hold = reached, resume
        self.addCleanup(resume.set)
        self.cloud.state.start_refresh()
        self.assertTrue(reached.wait(5))
        initial = request(self.port)[2]
        self.assertIn('http-equiv="refresh"', initial)
        self.assertNotIn('data-snapshot-loading', initial)
        self.assertIn('class="loading-feed"', initial)
        resume.set()
        self.state()

        reached, resume = Event(), Event()
        self.github.hold = reached, resume
        self.addCleanup(resume.set)
        self.github.version = SECOND
        self.cloud.state.start_refresh()
        self.assertTrue(reached.wait(5))
        refreshing = request(self.port)[2]
        self.assertNotIn('http-equiv="refresh"', refreshing)
        self.assertIn('data-snapshot-loading', refreshing)
        self.assertNotIn('class="loading-feed"', refreshing)
        self.assertIn('data-total="7"', refreshing)
        resume.set()
        self.state()
        self.assertNotIn('data-snapshot-loading', request(self.port)[2])

    def test_old_runtime_is_preserved(self):
        from hearts2line_cloud import OlderService
        self.cloud.runtime_version = "old"
        with self.assertRaises(OlderService):
            reopen(self.port)
        self.assertFalse(self.github.calls)

    def test_cold_start_and_reading_without_fetching_or_writing(self):
        before = {p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        fresh = self.refresh()
        self.assertEqual(fresh["version"], FIRST)
        self.assertEqual(fresh["counts"]["pending"], 2)
        self.assertEqual(fresh["counts"]["observations"], 4)
        self.assertEqual(self.github.calls[0], COMMIT_URL)
        self.assertEqual(len(self.github.calls), 1 + len(self.files))
        self.assertTrue(all(f"/{FIRST}/archive/" in url for url in self.github.calls[1:]))
        first, headers, body = request(self.port)
        self.assertEqual(first, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn('data-total="7" data-groups="4"', body)
        self.assertIn('云端只读', body)
        self.assertIn(ROOT_URL, body)
        self.assertIn('<script defer src="/reading.js"></script>', body)
        script_status, script_headers, script = request(self.port, "/reading.js")
        self.assertEqual(script_status, 200)
        self.assertEqual(script_headers["Content-Type"], "text/javascript; charset=utf-8")
        self.assertIn("aria-expanded", script)
        self.assertNotIn("检查新动态", body)
        self.assertNotIn("2026 年 10 月", body)
        with ThreadPoolExecutor(max_workers=3) as pool:
            paths = ("/?member=stella", "/?kind=reply", "/?size=3&page=1", "/?size=3&page=2")
            requests = [pool.submit(request, self.port, path) for path in paths]
            member, reply, page, second = [future.result()[2] for future in requests]
        self.assertIn('data-total="7"', member)
        self.assertIn('data-total="2"', reply)
        self.assertIn('<h4 class="context-label">被回复的原评论</h4>', reply)
        self.assertNotIn('<summary>被回复的原评论</summary>', reply)
        self.assertIn('<summary>原帖上文</summary>', reply)
        self.assertIn('旧帖的虚构父评论片段', reply)
        self.assertIn(f'href="{THREAD}"', reply)
        self.assertIn(f'href="{VIDEO}"', page)
        self.assertIn('第 1 / 2 页', page)
        self.assertIn('第 2 / 2 页', second)
        self.assertIn('datetime="2026-12-01"', second)
        self.assertEqual(len(self.github.calls), 1 + len(self.files))
        self.assertEqual(before, {p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()})

    def test_reopen_reuses_version_and_switches_after_verified_update(self):
        self.refresh()
        first = self.cloud.state.snapshot.store
        self.github.calls.clear()
        self.assertEqual(self.refresh()["version"], FIRST)
        self.assertEqual(self.github.calls, [COMMIT_URL])
        self.assertIs(self.cloud.state.snapshot.store, first)
        self.github.version = SECOND
        self.add_posts((("0-93002", datetime(2026, 12, 21, tzinfo=SINGAPORE)),))
        self.github.files = self.export("updated")
        reached, resume = Event(), Event()
        self.github.hold = reached, resume
        self.addCleanup(resume.set)
        self.assertTrue(reopen(self.port))
        self.assertTrue(reached.wait(5))
        old_page = request(self.port)[2]
        self.assertIn(FIRST, old_page)
        self.assertIn('data-total="7"', old_page)
        resume.set()
        self.assertEqual(self.state()["version"], SECOND)
        self.assertIsNot(self.cloud.state.snapshot.store, first)
        self.assertIn('data-total="8"', request(self.port)[2])
        with self.assertRaises(sqlite3.ProgrammingError):
            first.db.execute("SELECT 1")

    def test_offline_retry_and_archive_failures_preserve_loaded_version(self):
        self.github.offline = True
        self.assertIn("连接 GitHub 失败", self.refresh()["error"])
        page = request(self.port)[2]
        self.assertIn("重试加载", page)
        self.assertNotIn("data-total", page)
        self.github.offline = False
        self.assertEqual(request(self.port, "/refresh", form={"token": self.cloud.token})[0], 303)
        self.assertEqual(self.state()["version"], FIRST)
        self.github.version = SECOND
        self.github.files["manifest.json"] = b'{"shards":[]}'
        self.assertIn("归档校验失败", self.refresh()["error"])
        self.github.files = self.files.copy()
        self.github.files.pop("metadata.jsonl")
        self.assertIn("HTTP 404", self.refresh()["error"])
        self.github.files = self.files.copy()
        data = self.github.files["metadata.jsonl"]
        self.github.files["metadata.jsonl"] = b"X" + data[1:]
        self.assertIn("分片摘要不一致", self.refresh()["error"])
        old = request(self.port)[2]
        self.assertIn(FIRST, old)
        self.assertIn("继续显示最近一次验证通过的版本", old)
        self.assertIn('data-total="7"', old)

    def test_separate_legacy_reader_no_sync_routes_and_exit_release(self):
        legacy = ReadingServer(self.database, 0)
        self.serve(legacy)
        self.assertFalse(reopen(legacy.server_port))
        self.assertFalse(same_instance(self.database, self.port))
        self.refresh()
        legacy_page = request(legacy.server_port)[2]
        self.assertIn("本地只读", legacy_page)
        self.assertIn("检查新动态", legacy_page)
        self.assertIn('data-total="5"', legacy_page)
        cloud_page = request(self.port)[2]
        self.assertIn(FIRST, cloud_page)
        self.assertIn('data-total="7"', cloud_page)
        self.assertEqual(request(self.port, "/sync/status")[0], 404)
        form = {"token": self.cloud.token}
        self.assertEqual(request(self.port, "/sync", form=form)[0], 404)
        self.assertEqual(request(self.port, "/refresh", form=form, origin="https://invalid.test")[0], 403)
        self.assertEqual(request(self.port, "/quit", form={"token": "wrong"})[0], 403)
        store = self.cloud.state.snapshot.store
        self.assertEqual(request(self.port, "/quit", form=form)[0], 200)
        self.assertIsNone(self.cloud.state.snapshot)
        with self.assertRaises(sqlite3.ProgrammingError):
            store.db.execute("SELECT 1")


if __name__ == "__main__":
    main()
