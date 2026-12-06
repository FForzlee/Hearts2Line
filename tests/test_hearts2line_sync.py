import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from hearts2line_archive import load_shards, memory_shards
from hearts2line_data import Body, Checkpoint, Context, Event, Page, Publication, Store, UTC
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

    def test_profile_cards_reopen_without_duplicate_and_preserve_parent(self):
        base = dict(self.fixture()[1], day="2026-12-05", instant="2026-12-05T12:31:00+08:00",
                    card_preview=True, parent_text="Fan question", independent_comment_id=None)
        cards = [dict(base, independent_reply_id="9-1"), dict(base, independent_reply_id="9-2"),
                 dict(base, card_key="f"*64, body="Reply without a child ID"),
                 dict(base, url=None, card_key="b"*64, body="Card without a link")]
        with self.store() as store:
            self.assertEqual([save(store, r, cloud=True)["inserted"] for r in cards], [1]*4)
        with self.store() as store:
            self.assertEqual([save(store, r, cloud=True) for r in cards], [dict(inserted=0, updated=0)]*4)
            rows = store.timeline()
            self.assertEqual(len(rows), 4)
            for row in rows:
                self.assertEqual(store.context_for(row["id"])["parent"]["body_text"], "Fan question")
                self.assertIsNotNone(row["published_at_utc"])
            entries, data = memory_shards(store)
            with closing(Store(":memory:", {"weverse": HOST})) as restored:
                load_shards(entries, lambda name, _: data[name], restored)
                self.assertEqual(len(restored.timeline()), 4)
                self.assertEqual([save(restored, r, cloud=True) for r in cards], [dict(inserted=0, updated=0)]*4)
                promoted = dict(cards[-1], url=base["url"], independent_reply_id="9-3")
                self.assertEqual(save(restored, promoted, cloud=True)["inserted"], 0)
                self.assertEqual(len(restored.timeline()), 4)


    def test_profile_card_upgrades_to_comment_in_place_and_survives_archive(self):
        comment = dict(self.fixture()[1], card_key="c"*64,
                       instant="2026-12-05T12:31:00+08:00", day="2026-12-05", root_preview="Original post")
        preview = dict(comment, url=None, independent_comment_id=None, card_preview=True,
                       parent_text="Original post")

        def check(store, event_id):
            self.assertEqual(save(store, comment, cloud=True)["inserted"], 0)
            self.assertEqual(save(store, comment, cloud=True), dict(inserted=0, updated=0))
            self.assertEqual(save(store, preview, cloud=True), dict(inserted=0, updated=0))
            self.assertEqual(store.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
            row, = store.timeline()
            self.assertEqual((row["id"], row["kind"], row["platform_event_id"], row["official_url"]),
                             (event_id, "comment", comment["independent_comment_id"], comment["url"]))
            self.assertIsNone(row["parent_comment_ref"])
            self.assertEqual(row["body_text"], comment["body"])
            parent = store.context_for(row["id"])["parent"]
            self.assertEqual((parent["kind"], parent["body_text"]), ("post", "Original post"))

        with self.store() as store:
            self.assertEqual(save(store, preview, cloud=True)["inserted"], 1)
            prior, = store.timeline()
            self.assertEqual(prior["kind"], "reply")
            event_id = prior["id"]
            # Restore both the unresolved observation and the upgraded snapshot.
            unresolved = memory_shards(store)
            check(store, event_id)
            for entries, shards in (unresolved, memory_shards(store)):
                with closing(Store(":memory:", {"weverse": HOST})) as restored:
                    load_shards(entries, lambda name, _: shards[name], restored)
                    check(restored, event_id)

    def test_restore_legacy_card_alias_and_correct_its_parent_without_losing_full_body(self):
        scope = account_scope("ian")
        card_key = "d"*64
        comment = dict(self.fixture()[1], card_key=card_key, day="2026-12-05",
                       card_preview=True, body="Partial preview", root_preview="Original post")
        full_body = "Partial preview followed by the complete stored text"
        prior = Event("reply", observation_key="profile-card:ian:" + "e"*64,
                      publication=Publication(instant=datetime(2026, 12, 5, 1, tzinfo=UTC)),
                      body=Body("complete", full_body), official_url=comment["url"],
                      root_post_ref="1-102", parent_comment_ref="1-103")
        with closing(Store(":memory:", {"weverse": HOST})) as source:
            source.put_member(scope, "Ian", platform_member_id=MEMBERS["ian"][1])
            context = Context("comment", "1-103", "1-102", Body("truncated", "Legacy quote"))
            source.import_page(scope, Page((prior,), (context,)))
            original, = source.timeline()
            source.db.execute("INSERT INTO event_observations VALUES (?, ?, ?, ?)",
                              (*scope.values[:2], f"profile-card:ian:{card_key}", original["id"]))
            entries, shards = memory_shards(source)
        with closing(Store(":memory:", {"weverse": HOST})) as restored:
            load_shards(entries, lambda name, _: shards[name], restored)
            self.assertEqual(save(restored, comment, cloud=True), dict(inserted=0, updated=1))
            self.assertEqual(save(restored, comment, cloud=True), dict(inserted=0, updated=0))
            row, = restored.timeline()
            self.assertEqual((row["id"], row["kind"], row["body_text"]), (original["id"], "comment", full_body))
            self.assertEqual(restored.context_for(row["id"])["parent"]["kind"], "post")
            self.assertEqual(restored.db.execute("SELECT count(*) FROM event_observations").fetchone()[0], 2)

    def test_occurrence_suffixes_do_not_bind_an_ambiguous_card_to_a_confirmed_reply(self):
        base = dict(self.fixture()[1], card_key="a"*64, day="2026-12-05",
                    parent_text="Same parent", independent_comment_id=None, card_preview=True)
        with self.store() as store:
            self.assertEqual(save(store, base, cloud=True)["inserted"], 1)
            self.assertEqual(save(store, dict(base, card_key=base["card_key"] + ".2"), cloud=True)["inserted"], 1)
            for reply_id in ("7-1", "7-2"):
                reply = dict(base, independent_reply_id=reply_id)
                self.assertEqual(save(store, reply, cloud=True)["inserted"], 1)
                self.assertEqual(save(store, reply, cloud=True)["inserted"], 0)
            rows = store.timeline(kind="reply")
            self.assertCountEqual([row["platform_event_id"] for row in rows], [None, None, "7-1", "7-2"])
            self.assertTrue(all(store.context_for(row["id"])["parent"]["body_text"] == "Same parent" for row in rows))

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
                dict(first, body=""), dict(first, body="", media_kinds=[]),
                dict(first, body="", media_kinds=["https://fixture.test/asset.jpg"]),
                dict(self.fixture()[1], body="", media_kinds=["photo"]),
            ):
                with self.assertRaises(ValueError):
                    save(store, edited)
            self.assertEqual(store.timeline(), [])

