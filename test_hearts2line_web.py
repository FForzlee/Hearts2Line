"""Stage 3A local read-only checks. All fixture content and page IDs are fictional."""

from contextlib import closing
from datetime import date, timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode
import sqlite3
import sys
import unittest

from hearts2line_data import Body, Context, Event, Media, Page, Publication, Scope, Store, WINDOW_START
from hearts2line_web import HOSTS, ReadingServer, same_instance, timeline_page

MEDIA = "https://weverse.io/hearts2hearts/artist/0-100010"
ROOT = "https://weverse.io/hearts2hearts/fanpost/0-100011"
SPECIAL = """中文 한글 😺 % _ "' <script> &"""


def make_fixture(path):
    with closing(Store(path, HOSTS)) as store:
        ian = Scope("weverse", "hearts2hearts", "ian")
        stella = Scope("weverse", "hearts2hearts", "stella")
        store.put_member(ian, "Ian")
        store.put_member(stella, "Stella")
        store.import_page(ian, Page((
            Event("post", "early", publication=Publication(instant=WINDOW_START - timedelta(seconds=1)),
                  body=Body("complete", "窗口外样本")),
            Event("post", "first", publication=Publication(instant=WINDOW_START),
                  body=Body("complete", SPECIAL), official_url=MEDIA,
                  media=(Media("photo", quantity=2), Media("video", quantity=1))),
            Event("comment", "with-context",
                  publication=Publication(observed_date=date(2026, 12, 1), offset_minutes=480),
                  root_post_ref="0-100011", body=Body("complete", "虚构评论")),
            Event("post", "next-day", publication=Publication(instant=WINDOW_START + timedelta(days=1)),
                  body=Body("complete", "翌日样本")),
        ), (Context("post", "0-100011", body=Body("complete", "已存虚构原帖"), official_url=ROOT),)))
        store.import_page(stella, Page((
            Event("reply", "no-context", publication=Publication(instant=WINDOW_START + timedelta(seconds=5)),
                  root_post_ref="missing-root", parent_comment_ref="missing-parent",
                  body=Body("unknown")),
            Event("post", "unknown-offset", publication=Publication(observed_date=date(2026, 12, 1)),
                  body=Body("complete", "时区待核样本")),
        )))


class ReadingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="hearts2line-web-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name, "test.sqlite")
        make_fixture(self.path)

    def page(self, **values):
        return timeline_page(self.path, urlencode(values), "fixture-token")

    def test_inclusive_local_date_and_page_order(self):
        first = self.page(size=3)
        self.assertIn('data-total="4"', first)
        self.assertEqual(first.count("data-event-id="), 3)
        self.assertIn('rel="next"', first)
        second = self.page(size=3, page=2)
        self.assertEqual(second.count("data-event-id="), 1)
        self.assertIn('rel="prev"', second)
        day = self.page(start="2026-12-01", end="2026-12-01")
        self.assertIn('data-total="3"', day)
        self.assertIn("00:00:00", day)
        self.assertIn("仅日期", day)
        for body in ("窗口外样本", "翌日样本", "时区待核样本"):
            self.assertNotIn(body, day)
        self.assertIn('data-total="1"', self.page(member="ian", kind="comment", end="2026-12-01"))

    def test_legacy_query_is_ignored_and_timeline_still_escapes_text(self):
        options = dict(member="ian", kind="post", end="2026-12-01")
        result = self.page(q="any old search", **options)
        self.assertEqual(result, self.page(**options))
        self.assertIn('data-total="1"', result)
        self.assertIn("&lt;script&gt;", result)
        self.assertNotIn("<script>", result)
        self.assertNotIn('name="q"', result)
        self.assertIn("没有符合筛选条件的动态", self.page(member="stella", kind="comment"))
        self.assertIn("已存虚构原帖", self.page())
        self.assertIn("上文不可见", self.page())
        self.assertIn("本地暂无正文", self.page())

    def test_official_media_is_text_link_and_other_origins_are_omitted(self):
        result = self.page()
        self.assertIn(f'href="{MEDIA}" target="_blank" rel="noopener noreferrer"', result)
        self.assertIn("在 Weverse 查看照片和视频", result)
        self.assertNotIn("<img", result)
        self.assertNotIn("<video", result)
        with closing(sqlite3.connect(self.path)) as writer, writer:
            writer.execute("UPDATE media_links SET page_url = 'https://invalid.example/file'")
        self.assertNotIn("https://invalid.example", self.page())

    def test_read_modes_leave_sample_missing_and_empty_files_unchanged(self):
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        self.page(member="ian")
        with closing(Store(self.path, HOSTS, read_only=True)) as store:
            with self.assertRaises(sqlite3.OperationalError):
                store.db.execute("DELETE FROM members")
        self.assertEqual(before, (self.path.read_bytes(), self.path.stat().st_mtime_ns))
        missing = self.path.parent / "uncreated" / "timeline.sqlite"
        self.assertIn("没有历史数据库", timeline_page(missing, "", "token"))
        self.assertFalse(missing.parent.exists())
        empty = self.path.parent / "empty.sqlite"
        empty.touch()
        self.assertIn("数据库文件为空", timeline_page(empty, "", "token"))
        self.assertEqual(empty.stat().st_size, 0)
        valid_empty = self.path.parent / "initialized.sqlite"
        Store(valid_empty, HOSTS).close()
        self.assertIn("数据库中暂无", timeline_page(valid_empty, "", "token"))

    def test_loopback_health_host_and_exit(self):
        with ReadingServer(self.path, 0) as server:
            runner = Thread(target=server.serve_forever)
            runner.start()
            try:
                port = server.server_port

                def request(method, path, data=None, headers=None):
                    with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as connection:
                        connection.request(method, path, data, headers or {})
                        reply = connection.getresponse()
                        reply.read()
                        return reply.status, dict(reply.getheaders())

                self.assertEqual(server.server_address[0], "127.0.0.1")
                self.assertTrue(same_instance(self.path, port))
                self.assertFalse(same_instance(self.path.with_suffix(".other"), port))
                self.assertEqual(request("GET", "/", headers={"Host": "untrusted.test"})[0], 400)
                status, headers = request("GET", "/")
                self.assertEqual(status, 200)
                self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
                self.assertEqual(headers["X-DNS-Prefetch-Control"], "off")
                self.assertEqual(request("GET", "/reading.css")[0], 200)
                self.assertEqual(request("GET", "/favicon.ico")[0], 204)
                self.assertEqual(request("GET", "/quit")[0], 404)
                self.assertEqual(request("POST", "/quit", "token=invalid")[0], 403)
                data = urlencode({"token": server.token})
                self.assertEqual(request("POST", "/quit", data, {"Origin": "https://other.test"})[0], 403)
                self.assertEqual(request("POST", "/quit", data)[0], 200)
                runner.join(timeout=4)
                self.assertFalse(runner.is_alive())
            finally:
                if runner.is_alive():
                    server.shutdown()
                    runner.join()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--make-fixture":
        make_fixture(Path(sys.argv[2]))
    else:
        unittest.main()

