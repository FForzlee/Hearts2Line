"""Stage 3A local read-only checks. All fixture content and page IDs are fictional."""

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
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
from hearts2line_web_sync import CheckSummary, RESULTS, write_summary

MEDIA = "https://weverse.io/hearts2hearts/artist/0-100010"
ROOT = "https://weverse.io/hearts2hearts/fanpost/0-100011"
SPECIAL = """中文 한글 😺 % _ "' <script> &"""
LONG_TERM = "片段찾기 %_ 📖"
LONG_TEXT = ("长文开头\n" + "沿路记下窗边的光。 On my way home. 🌙\n" * 11 +
             f"两行之间的{LONG_TERM}\n第二次：{LONG_TERM} <script>\n" + "바람이 좋아요. 🍃\n" * 15 + "长文结尾")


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


def make_notebook_fixture(path):
    make_fixture(path)
    with closing(Store(path, HOSTS)) as store:
        ian = Scope("weverse", "hearts2hearts", "ian")
        stella = Scope("weverse", "hearts2hearts", "stella")

        def at(day, hour, minute):
            return Publication(instant=WINDOW_START + timedelta(days=day - 1, hours=hour, minutes=minute))

        artist = "https://weverse.io/hearts2hearts/artist/"
        fanpost = "https://weverse.io/hearts2hearts/fanpost/"
        earlier_root = artist + "0-200011"
        grouped_root = artist + "0-300011"
        saved_parent = earlier_root + "/comment/0-200012"
        missing_parent = fanpost + "0-200013/comment/0-200014"
        store.import_page(ian, Page((
            Event("post", "0-200011", publication=Publication(instant=WINDOW_START - timedelta(days=1)),
                  body=Body("complete", "窗边的小手记。\n오늘의 사진을 여기에 남겨요. 🌙"),
                  official_url=earlier_root),
            Event("post", "notebook-text", publication=at(3, 8, 16),
                  body=Body("complete", "좋은 아침! ☁️\n今天给自己留了一点时间散步。\nSee you in the next entry.")),
            Event("post", "notebook-unknown-media", publication=at(2, 16, 35),
                  body=Body("empty", ""), official_url=artist + "0-200015", media=(Media(),)),
            Event("post", "notebook-long", publication=at(2, 1, 47), body=Body("truncated", LONG_TEXT)),
            Event("post", "0-300011", publication=at(2, 9, 10), official_url=grouped_root,
                  body=Body("complete", "오늘은 파란 하늘을 봤어요. ☁️\n今早也给天空留了一页。")),
            Event("reply", "0-300014", publication=at(4, 20, 22), root_post_ref="0-300011",
                  parent_comment_ref="0-300012", body=Body("complete", "I wrote it on the bus. 🚌")),
            Event("comment", "notebook-no-ref-a", publication=at(2, 11, 6),
                  body=Body("complete", "独立记录样本")),
        ), (Context("comment", "0-300012", root_post_ref="0-300011",
                    body=Body("complete", "手记是在哪里写的？")),)))
        store.import_page(stella, Page((
            Event("reply", "notebook-reply", publication=at(3, 19, 42),
                  root_post_ref="0-200011", parent_comment_ref="0-200012",
                  body=Body("complete", "맞아요, 창가에 앉아서 읽었어요! 📖\n中文书签也夹进去了。\nOne page at a time ☁️")),
            Event("post", "notebook-photos", publication=at(2, 21, 8),
                  body=Body("empty", ""), official_url=artist + "0-200016", media=(Media("photo", quantity=2),)),
            Event("post", "notebook-video", publication=at(2, 19, 12),
                  body=Body("empty", ""), official_url=artist + "0-200017", media=(Media("video"),)),
            Event("reply", "notebook-root-only", publication=at(2, 12, 5),
                  root_post_ref="0-200013", parent_comment_ref="0-200014", official_url=missing_parent,
                  body=Body("complete", "따뜻한 하루 보내요! ✨")),
            Event("comment", "0-300016", publication=Publication(observed_date=date(2026, 12, 4), offset_minutes=480),
                  root_post_ref="0-300011", body=Body("complete", "这页的蓝色很适合今天。 🫧")),
            Event("reply", "0-300015", publication=at(5, 9, 14), root_post_ref="0-300011",
                  parent_comment_ref="0-300013", body=Body("complete", "저도 봤어요! 天空给我们留了同一页。 🌸")),
            Event("comment", "notebook-no-ref-b", publication=at(2, 11, 6), root_post_ref="",
                  body=Body("complete", "独立记录样本")),
        ), (
            Context("comment", "0-200012", root_post_ref="0-200011", official_url=saved_parent,
                    body=Body("truncated", "어제 책은 어디서 읽었어요?\n是在窗边吗？ 🌿")),
            Context("post", "0-200013", official_url=fanpost + "0-200013",
                    body=Body("complete", "今天的虚构话题是喜欢的季节。")),
            Context("comment", "0-300013", root_post_ref="0-300011",
                    body=Body("complete", "Stella 也看到了这片云吗？")),
        )))


def seed_notebook_check(path):
    rows = (
        (1, 0, 0, 0, 0, RESULTS["inserted"]),
        (0, 0, 1, 0, 0, RESULTS["duplicate"]),
        (0, 0, 0, 0, 1, RESULTS["body_not_found"]),
        (0, 1, 0, 0, 0, RESULTS["updated"]),
    )
    write_summary(path.with_name(path.name + ".last-check.json"),
                  CheckSummary("paused", datetime(2026, 12, 5, 2, 24, tzinfo=timezone.utc), rows))


def serve_reading_fixture(path):
    from hearts2line_archive import export_archive
    from hearts2line_cloud import CloudServer, GitHubArchive
    from tests.test_hearts2line_cloud import FictionGitHub

    def at(day, hour):
        return Publication(instant=WINDOW_START + timedelta(days=day - 1, hours=hour))

    def comment_url(root, parent):
        return f"https://weverse.io/hearts2hearts/fanpost/{root}/comment/{parent}"

    root = "0-510"
    ian_parent = comment_url(root, "0-511")
    stella_parent = comment_url(root, "0-512")
    fan_parent = comment_url(root, "0-513")
    partial_parent = comment_url("0-530", "0-531")
    with closing(Store(path, HOSTS)) as store:
        ian, stella, fan = (Scope("weverse", "hearts2hearts", member) for member in ("ian", "stella", "fan"))
        store.put_member(ian, "Ian")
        store.put_member(stella, "Stella")
        store.put_member(fan, "虚构粉丝", subscribed=False)
        store.import_page(ian, Page((
            Event("post", root, publication=at(0, 7), body=Body("complete", "混合讨论原帖上文")),
            Event("post", "0-500", publication=at(5, 8), body=Body("complete", "Ian 单独帖子")),
            Event("comment", "0-511", publication=at(5, 9), root_post_ref=root,
                  official_url=ian_parent, body=Body("complete", LONG_TEXT)),
            Event("reply", "0-514", publication=at(6, 12), root_post_ref=root, parent_comment_ref="0-512",
                  official_url=stella_parent, body=Body("complete", "Ian 回复 Stella")),
            Event("reply", "0-515", publication=at(6, 13), root_post_ref=root, parent_comment_ref="0-513",
                  official_url=fan_parent, body=Body("complete", "Ian 回复粉丝")),
            Event("reply", "0-522", publication=at(6, 9), root_post_ref="0-520", parent_comment_ref="0-521",
                  body=Body("complete", "Ian 单独回复")),
            Event("comment", "0-551", publication=at(6, 8), root_post_ref="0-550",
                  body=Body("complete", "Ian 评论未知作者原帖")),
            Event("comment", "0-531", root_post_ref="0-540",
                  body=Body("complete", "不能串用另一个讨论的评论")),
        ), (Context("post", "0-550", body=Body("complete", "仅存文字的原帖")),)))
        store.import_page(stella, Page((
            Event("post", "0-520", publication=at(0, 8), body=Body("complete", "Stella 原帖上文")),
            Event("comment", "0-512", publication=at(6, 10), root_post_ref=root,
                  official_url=stella_parent, body=Body("complete", "Stella 已存原评论")),
            Event("comment", "0-521", root_post_ref="0-520", body=Body("complete", "Stella 未存时间的评论")),
            Event("reply", "0-516", publication=at(6, 14), root_post_ref=root, parent_comment_ref="0-511",
                  official_url=ian_parent, body=Body("complete", f"Stella 回复 Ian {LONG_TERM}")),
            Event("reply", "0-532", publication=at(6, 11), root_post_ref="0-530", parent_comment_ref="0-531",
                  official_url=partial_parent, body=Body("complete", "Stella 回复部分存档")),
        ), (Context("comment", "0-531", "0-530", Body("truncated", "仅存开头\n仅存结尾"),
                    official_url=partial_parent),)))
        store.import_page(fan, Page((
            Event("post", "0-530", publication=at(0, 9), body=Body("complete", "粉丝原帖上文")),
            Event("comment", "0-513", publication=at(6, 11), root_post_ref=root,
                  official_url=fan_parent, body=Body("complete", "粉丝独立评论")),
        )))

    archive = path.parent / "reading-fixture-archive"
    export_archive(path, archive)
    github = FictionGitHub({file.name: file.read_bytes() for file in archive.iterdir()})

    def offline_collector(*args, **kwargs):
        raise AssertionError("Reading must not trigger collection")

    with ReadingServer(path, 0) as local, CloudServer(0, GitHubArchive(github.open), collector=offline_collector) as cloud:
        cloud.state.start_refresh()
        worker = Thread(target=cloud.serve_forever, daemon=True)
        worker.start()
        try:
            print(f"http://{local.host}/ http://{cloud.host}/", flush=True)
            local.serve_forever()
        finally:
            cloud.shutdown()
            worker.join()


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
        self.assertIn('<time datetime="00:00">00:00</time>', day)
        self.assertEqual(day.count('<time datetime="2026-12-01">'), 1)
        self.assertIn("仅日期", day)
        for body in ("窗口外样本", "翌日样本", "时区待核样本"):
            self.assertNotIn(body, day)
        self.assertIn('data-total="1"', self.page(member="ian", kind="comment", end="2026-12-01"))

    def test_search_is_literal_and_timeline_still_escapes_text(self):
        options = dict(member="ian", kind="post", end="2026-12-01")
        result = self.page(q="<script>", **options)
        self.assertIn('data-total="1"', result)
        self.assertIn("<mark>&lt;script&gt;</mark>", result)
        self.assertNotIn("<mark><script>", result)
        self.assertIn('name="q" value="&lt;script&gt;"', result)
        self.assertIn('data-total="1"', self.page(q="한글 😺 % _", **options))
        self.assertIn('data-total="0"', self.page(q="%_", **options))
        self.assertIn('data-total="0"', self.page(q="已存虚构原帖"))
        self.assertIn("没有符合筛选条件的动态", self.page(member="stella", kind="comment"))
        self.assertIn("已存虚构原帖", self.page())
        self.assertIn("本地暂无被回复的原评论。", self.page())
        self.assertIn("本地暂无正文", self.page())

    def test_day_group_uses_utc8_sort_key_even_for_date_only_from_another_offset(self):
        with closing(Store(self.path, HOSTS)) as store:
            store.import_page(Scope("weverse", "hearts2hearts", "ian"), Page((
                Event("post", "another-offset", body=Body("complete", "另一个时区的日期"),
                      publication=Publication(observed_date=date(2026, 12, 2), offset_minutes=540)),
                Event("post", "late", body=Body("complete", "靠近午夜的精确时间"),
                      publication=Publication(instant=WINDOW_START + timedelta(hours=23, minutes=30))),
            )))
        page = self.page()
        self.assertEqual(page.count('<time datetime="2026-12-02">'), 1)
        self.assertEqual(page.count('<time datetime="2026-12-01">'), 1)
        self.assertIn("仅日期 · 原记录 2026-12-02", page)
        self.assertLess(page.index("靠近午夜的精确时间"), page.index("另一个时区的日期"))

    def test_missing_direct_comment_context_preserves_checked_root_and_comment_links(self):
        comment_url = ROOT + "/comment/0-100012"
        with closing(sqlite3.connect(self.path)) as writer, writer:
            writer.execute("DELETE FROM context")
            writer.execute("UPDATE events SET official_url = ? WHERE platform_event_id = 'with-context'",
                           (comment_url,))
        page = self.page(kind="comment")
        self.assertEqual(page.count("本地暂无原帖上文。"), 1)
        self.assertIn(f'href="{ROOT}"', page)
        self.assertIn(f'href="{comment_url}"', page)
        self.assertNotIn('class="earlier"', page)

    def test_official_media_is_text_link_and_other_origins_are_omitted(self):
        result = self.page()
        self.assertIn(f'href="{MEDIA}" target="_blank" rel="noopener noreferrer"', result)
        self.assertIn("在 Weverse 查看照片和视频", result)
        self.assertNotIn("<img", result)
        self.assertNotIn("<video", result)
        with closing(sqlite3.connect(self.path)) as writer, writer:
            writer.execute("UPDATE media_links SET page_url = 'https://invalid.example/file'")
        self.assertNotIn("https://invalid.example", self.page())

    def test_notebook_search_scope_and_ancestor_link_validation(self):
        path = self.path.parent / "notebook.sqlite"
        make_notebook_fixture(path)
        with closing(Store(path, HOSTS, read_only=True)) as store:
            for query, expected in (("One page", 1), ("是在窗边吗", 0), ("窗边的小手记", 0)):
                self.assertEqual(store.timeline_count(query=query), expected)
                self.assertEqual(len(store.timeline(query=query)), expected)
        with closing(sqlite3.connect(path)) as writer, writer:
            writer.execute("UPDATE context SET official_url = 'https://other.test/path' WHERE kind = 'comment'")
            writer.execute("UPDATE events SET official_url = official_url || '?signed=fixture' "
                           "WHERE platform_event_id = 'notebook-root-only'")
        page = timeline_page(path, "size=20", "fixture-token")
        self.assertNotIn("https://other.test", page)
        self.assertNotIn("/comment/0-200014", page)
        self.assertIn("/fanpost/0-200013", page)
        self.assertIn("是在窗边吗？ 🌿", page)

    def test_grouped_pagination_keeps_namespaces_and_unidentified_records_separate(self):
        path = self.path.parent / "notebook.sqlite"
        make_notebook_fixture(path)
        with closing(Store(path, HOSTS)) as store:
            for scope in (Scope("fictional", "hearts2hearts", "ian"), Scope("weverse", "fictional", "ian")):
                store.put_member(scope, "Ian")
                store.import_page(scope, Page((Event("post", "0-300011", publication=Publication(instant=WINDOW_START)),)))
            selected = dict(source="weverse", community="hearts2hearts")
            total, groups, page, first = store.grouped_timeline(page=1, size=3, **selected)
            root = [row["platform_event_id"] for row in first if row["thread_ref"] == "0-300011"]
            self.assertEqual(root, ["0-300011", "0-300016", "0-300014", "0-300015"])
            seen = [row["id"] for row in first]
            for page in range(2, (groups + 2) // 3 + 1):
                _, _, _, rows = store.grouped_timeline(page=page, size=3, **selected)
                seen.extend(row["id"] for row in rows)
            self.assertEqual(len(seen), total)
            self.assertEqual(len(set(seen)), total)
            _, _, _, all_rows = store.grouped_timeline(page=1, size=30)
            same_ref = {row["group_id"] for row in all_rows if row["thread_ref"] == "0-300011"}
            self.assertEqual(len(same_ref), 3)
            unidentified = [row for row in all_rows if row["platform_event_id"].startswith("notebook-no-ref")]
            self.assertEqual(len({row["group_id"] for row in unidentified}), 2)

    def test_long_body_excerpt_and_saved_text_are_available_only_for_search(self):
        path = self.path.parent / "notebook.sqlite"
        make_notebook_fixture(path)
        page = timeline_page(path, urlencode({"q": LONG_TERM}), "fixture-token")
        self.assertIn('data-total="1"', page)
        self.assertIn('class="body-copy hit-excerpt" lang="ko">…', page)
        self.assertIn("展开已存正文", page)
        self.assertIn(f"<mark>{LONG_TERM}</mark>\n第二次", page)
        self.assertEqual(page.count("仅存部分原文"), 0)
        self.assertIn("长文开头\n", page)
        self.assertNotIn("<script>\n", page)
        regular = timeline_page(path, "size=20", "fixture-token")
        self.assertNotIn("<mark>", regular)
        self.assertNotIn('class="search-full"', regular)
        self.assertIn("长文结尾", regular)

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
    if len(sys.argv) == 3 and sys.argv[1] == "--make-notebook-fixture":
        path = Path(sys.argv[2])
        make_notebook_fixture(path)
        seed_notebook_check(path)
    elif len(sys.argv) == 3 and sys.argv[1] == "--make-fixture":
        make_fixture(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--serve-reading-fixture":
        serve_reading_fixture(Path(sys.argv[2]))
    else:
        unittest.main()

