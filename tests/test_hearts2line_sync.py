import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from hearts2line_data import Checkpoint, Page, Store, UTC
from hearts2line_sync import (
    HOST, MEMBERS, account_scope, history, official_route, save,
)


class SyncPrototypeTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name, "prototype.sqlite")

    def store(self):
        return closing(Store(self.path, {"weverse": HOST}))

    def fixture(self):
        def row(member, kind, post, comment=None):
            suffix = f"/comment/{comment}" if comment else ""
            return dict(member=member, kind=kind, author_id=MEMBERS[member][1],
                        url=f"https://weverse.io/hearts2hearts/artist/{post}{suffix}",
                        independent_comment_id=comment, day="2026-12-01", offset_minutes=480,
                        body=f"虚构正文 {post}\n第二行。")

        return [
            row("ian", "post", "1-101"), row("ian", "comment", "1-102", "1-103"),
            row("stella", "post", "2-201"), row("stella", "comment", "2-201", "2-202"),
        ]

    def test_arbitrary_official_records_replay_and_reopen(self):
        with self.store() as store:
            records = self.fixture()
            self.assertEqual([save(store, row)["inserted"] for row in records], [1, 1, 1, 1])
            self.assertEqual(
                [save(store, row) for row in records],
                [{"inserted": 0, "updated": 0}] * 4,
            )
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 2)
            rows = store.timeline()
            self.assertEqual({row["display_name"] for row in rows}, {"Ian", "Stella"})
            self.assertEqual([row["kind"] for row in rows].count("comment"), 2)
            for row in rows:
                original = next(item for item in records if row["official_url"] == item["url"])
                self.assertEqual(row["body_text"], original["body"])
                self.assertEqual(row["observed_date"], original["day"])
                self.assertIsNone(row["published_at_utc"])
            comment = next(row for row in rows if row["platform_event_id"] == "2-202")
            self.assertEqual(store.context_for(comment["id"])["parent"]["platform_event_id"], "2-201")
        with self.store() as reopened:
            self.assertEqual(len(history(reopened)["confirmed"]), 4)
            self.assertEqual(reopened.db.execute(
                "SELECT count(*) FROM members WHERE platform_member_id IS NOT NULL"
            ).fetchone()[0], 2)

    def test_two_artist_replies_retain_the_same_fan_comment(self):
        from hearts2line_web import timeline_page
        record = dict(member="ian", kind="comment", author_id=MEMBERS["ian"][1],
                      url="https://weverse.io/hearts2hearts/fanpost/1-4/comment/2-4",
                      independent_reply_id="3-4", day="2026-12-01", offset_minutes=480,
                      body="Artist reply", parent_text="Fan <parent>")
        with self.store() as store:
            self.assertEqual(save(store, record)["inserted"], 1)
            self.assertEqual(save(store, dict(record, independent_reply_id="3-5"))["inserted"], 1)
            self.assertEqual(save(store, record)["inserted"], 0)
            replies = store.timeline(kind="reply")
            self.assertEqual(len(replies), 2)
            for row in replies:
                self.assertEqual(store.context_for(row["id"])["parent"]["body_text"], "Fan <parent>")
        self.assertIn("Fan &lt;parent&gt;", timeline_page(self.path, "", "fixture"))

    def test_gate_preserves_progress_and_other_list(self):
        with self.store() as store:
            post, comment, *_ = self.fixture()
            save(store, post)
            save(store, comment)
            scope = account_scope("ian")
            progress = Checkpoint(datetime(2026, 12, 5, tzinfo=UTC), "last-good", backfill_status="partial")
            store.import_page(scope, Page(checkpoint=progress), list_key="phase2a-posts")
            before_comment = dict(store.checkpoint(scope, list_key="phase2a-comments"))
            for reason in ("post_password", "account_verification", "rate_limited", "login_required", "body_not_found"):
                self.assertEqual(save(store, {**post, "pause": reason}), {"paused": reason})
                saved = store.checkpoint(scope, list_key="phase2a-posts")
                self.assertEqual(saved["cursor"], "last-good")
                self.assertEqual(saved["last_success_utc"], "2026-12-05T00:00:00.000000+00:00")
                self.assertEqual(saved["last_error"], reason)
            self.assertEqual(dict(store.checkpoint(scope, list_key="phase2a-comments")), before_comment)
            self.assertEqual(len(history(store)["confirmed"]), 2)

    def test_same_thread_replies_use_separate_review_keys(self):
        url = "https://weverse.io/hearts2hearts/artist/2-181854981/comment/0-399032296"
        notes = [dict(member="stella", kind="reply", review_key=key, url=url) for key in ("first", "second")]
        with self.store() as store:
            self.assertEqual([save(store, note)["inserted"] for note in notes], [1, 1])
            self.assertEqual(store.timeline(), [])
            observed = history(store)["pending"]
            self.assertEqual(len(observed), 2)
            self.assertEqual({row["parent"] for row in observed}, {"0-399032296"})
            self.assertEqual({row["thread_url"] for row in observed}, {url})
            self.assertEqual([save(store, note)["inserted"] for note in notes], [0, 0])

    def test_independent_comment_routes_are_strict(self):
        for location in ("artist", "fanpost"):
            with self.subTest(location=location), self.store() as store:
                scope = account_scope("ian")
                url = f"https://weverse.io/hearts2hearts/{location}/4-101/comment/2-202"
                self.assertEqual(official_route(url), (location, "4-101", "2-202"))
                self.assertEqual(store._page_url(scope, url), url)
        good = self.fixture()[1]["url"]
        bad = (
            good + "?anchor=0-1", good + "#comment", good + "/",
            good.replace("weverse.io", "weverse.io.evil.test"),
            good.replace("weverse.io", "someone@weverse.io"),
            good.replace("/artist/", "/live/"),
            good.replace("/comment/", "/reply/"),
            good.replace("1-103", "%31-103"),
        )
        with self.store() as store:
            for url in bad:
                with self.subTest(url=url):
                    with self.assertRaises(ValueError):
                        official_route(url)
                    with self.assertRaises(ValueError):
                        store._page_url(account_scope("ian"), url)

    def test_rejects_unverified_author_body_time_and_parent_only_comment(self):
        first = self.fixture()[0]
        with self.store() as store:
            for edited in (
                dict(first, member="stella"), dict(first, body="  "),
                dict(first, offset_minutes=None),
                dict(first, day="yesterday"),
                dict(self.fixture()[1], independent_comment_id=None),
            ):
                with self.assertRaises(ValueError):
                    save(store, edited)
            self.assertEqual(store.timeline(), [])

