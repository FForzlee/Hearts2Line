"""Offline regression fixtures. All content, IDs and page addresses are fictional."""

from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from hearts2line_data import (
    Body, Checkpoint, Context, Event, ImportResult, Media, Page, Publication,
    SCHEMA_VERSION, Scope, Store, WINDOW_START,
)


IAN = Scope("fixture", "fictional-club", "local-ian")
STELLA = Scope("fixture", "fictional-club", "local-stella")
HOSTS = {"fixture": "hearts2line.test", "other-fixture": "other.hearts2line.test"}
ROOT = "fictional-old-root"
PARENT = "fictional-parent-comment"
POST_URL = "https://hearts2line.test/fictional-club/artist/fictional-post"
ROOT_URL = "https://hearts2line.test/fictional-club/fanpost/fictional-old-root"
VIDEO_URL = "https://hearts2line.test/fictional-club/media/fictional-video"
AT = Publication(instant=WINDOW_START)
FIRST_SEEN = WINDOW_START + timedelta(days=17)


def fictional_post(platform_id, **fields):
    return replace(Event("post", platform_id, publication=AT, visibility="visible"), **fields)


def fictional_replies():
    first = Event(
        "reply", "alpha-42", publication=AT, body=Body("complete", "练习用的同秒句子。"),
        visibility="visible", root_post_ref=ROOT, parent_comment_ref=PARENT,
    )
    return first, replace(first, platform_event_id="beta-42")


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="hearts2line-test-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "test.sqlite")
        self.store = Store(self.path, HOSTS)
        self.addCleanup(self.store.close)
        self.store.put_member(IAN, "IAN")
        self.store.put_member(STELLA, "STELLA")

    def timeline_by_id(self, **filters):
        return {row["platform_event_id"]: row for row in self.store.timeline(**filters)}

    def test_activity_lists_keep_separate_progress(self):
        event = fictional_post("shared-event")
        self.store.import_page(IAN, Page((event,), checkpoint=Checkpoint(cursor="posts-token")), list_key="posts")
        result = self.store.import_page(
            IAN, Page((event,), checkpoint=Checkpoint(cursor="comments-token")), list_key="comments"
        )
        self.assertEqual(result, ImportResult(0, 0))
        cursors = {row["cursor"] for row in self.store.db.execute("SELECT cursor FROM sync_state")}
        self.assertEqual(cursors, {"posts-token", "comments-token"})
        self.assertEqual(self.store.checkpoint(IAN, list_key="posts")["cursor"], "posts-token")
        self.assertEqual(self.store.checkpoint(IAN, list_key="comments")["cursor"], "comments-token")

    def test_failed_list_read_preserves_its_last_success_and_other_lists(self):
        progress = Checkpoint(FIRST_SEEN, "p-1", WINDOW_START, "partial", "待翻页")
        self.store.import_page(IAN, Page(checkpoint=progress), list_key="posts")
        self.store.import_page(IAN, Page(checkpoint=replace(progress, cursor="c-1")), list_key="comments")
        before = dict(self.store.checkpoint(IAN, list_key="posts"))
        failure = Checkpoint(cursor="failed-token", last_error="虚构网络错误")
        self.store.import_page(IAN, Page(checkpoint=failure), list_key="posts")
        after = dict(self.store.checkpoint(IAN, list_key="posts"))
        self.assertEqual(after.pop("last_error"), "虚构网络错误")
        self.assertIsNone(before.pop("last_error"))
        self.assertEqual(after, before)
        self.assertEqual(self.store.checkpoint(IAN, list_key="comments")["cursor"], "c-1")
        self.store.import_page(IAN, Page(checkpoint=failure), list_key="first-failure")
        first = self.store.checkpoint(IAN, list_key="first-failure")
        self.assertIsNone(first["cursor"])
        self.assertIsNone(first["last_success_utc"])
        self.assertEqual(first["last_error"], "虚构网络错误")
        self.store.import_page(
            IAN, Page(checkpoint=replace(progress, cursor=None, backfill_status="complete", gap=None)),
            list_key="posts",
        )
        recovered = self.store.checkpoint(IAN, list_key="posts")
        self.assertIsNone(recovered["cursor"])
        self.assertIsNone(recovered["last_error"])
        self.assertEqual(recovered["backfill_status"], "complete")

    def test_bridge_keeps_complete_pending_observation(self):
        pending = fictional_post(
            None, observation_key="local-observation", body=Body("complete", "待核时保留的虚构完整正文"),
            official_url=POST_URL, media=(Media("photo", quantity=3),),
            publication=Publication(instant=WINDOW_START, observed_date=date(2026, 12, 1), offset_minutes=480),
        )
        confirmed = fictional_post(
            "confirmed-post", publication=Publication(), media=(Media("video", VIDEO_URL),),
        )
        bridge = Event("post", "confirmed-post", "local-observation")
        self.store.import_page(IAN, Page((pending,)), seen_at=FIRST_SEEN)
        self.store.import_page(IAN, Page((confirmed,)), seen_at=FIRST_SEEN + timedelta(days=1))
        self.store.import_page(IAN, Page((bridge,)), seen_at=FIRST_SEEN + timedelta(days=2))
        row = self.store.db.execute("SELECT * FROM events WHERE platform_event_id = 'confirmed-post'").fetchone()
        self.assertEqual((row["body_status"], row["body_text"]), ("complete", pending.body.text))
        self.assertEqual(row["first_seen_at"], FIRST_SEEN.astimezone(timezone.utc).isoformat(
            timespec="microseconds"
        ))
        self.assertEqual(row["published_at_utc"], "2026-11-30T16:00:00.000000+00:00")
        self.assertEqual((row["observed_date"], row["observed_offset_minutes"]), ("2026-12-01", 480))
        expected_media = [("在 Weverse 查看视频", VIDEO_URL), ("在 Weverse 查看 3 张照片", POST_URL)]
        self.assertEqual(self.store.media_entries(row["id"]), expected_media)
        self.assertEqual(self.store.pending(), [])
        replay = Page((pending, confirmed, bridge))
        self.assertEqual(self.store.import_page(IAN, replay), ImportResult(0, 0))
        self.store.close()
        with closing(Store(self.path, HOSTS)) as reopened:
            self.assertEqual(reopened.import_page(IAN, replay), ImportResult(0, 0))
            self.assertEqual(dict(reopened.timeline()[0]), {**dict(row), "display_name": "IAN"})
            self.assertEqual(reopened.media_entries(row["id"]), expected_media)

    def test_several_observation_keys_remain_replayable_after_merge(self):
        post = fictional_post("canonical", observation_key="original-key", official_url=POST_URL,
                              media=(Media("photo", quantity=5),))
        pending = replace(post, platform_event_id=None, observation_key="second-key",
                          media=(Media("photo", quantity=4),))
        bridge = Event("post", "canonical", "second-key")
        self.store.import_page(IAN, Page((post, pending, bridge)))
        row = self.timeline_by_id()["canonical"]
        self.assertEqual(self.store.media_entries(row["id"]), [("在 Weverse 查看照片", POST_URL)])
        with closing(Store(self.path, HOSTS)) as reopened:
            old_observation = replace(post, platform_event_id=None)
            self.assertEqual(reopened.import_page(IAN, Page((old_observation, pending, post, bridge))),
                             ImportResult(0, 0))
            self.assertEqual(reopened.pending(), [])
            self.assertEqual(reopened.db.execute("SELECT count(*) FROM event_observations").fetchone()[0], 2)

    def test_identity_conflict_rolls_back_merge_media_aliases_and_checkpoint(self):
        pending = fictional_post(
            None, observation_key="pending-key", body=Body("complete", "虚构正文"),
            official_url=POST_URL, media=(Media("photo", quantity=2),),
        )
        existing = fictional_post("established")
        other = fictional_post("other-confirmed", observation_key="bound-elsewhere")
        page = Page((pending, existing, other), checkpoint=Checkpoint(cursor="last-good"))
        self.store.import_page(IAN, page, list_key="comments")
        tables = ("events", "media_links", "event_observations", "sync_state")
        snapshots = {
            table: self.store.db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in tables
        }
        bridge = Event("post", "established", "pending-key")
        conflict = Event("post", "established", "bound-elsewhere")
        with self.assertRaisesRegex(ValueError, "different confirmed ID"):
            self.store.import_page(
                IAN, Page((bridge, conflict), checkpoint=Checkpoint(cursor="invalid")), list_key="comments"
            )
        for table, rows in snapshots.items():
            self.assertEqual(self.store.db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall(), rows)
        self.assertEqual(self.store.import_page(IAN, Page((bridge,)), list_key="comments"), ImportResult(0, 1))

    def test_same_post_same_second_two_replies_and_duplicate_import(self):
        page = Page(events=fictional_replies())
        self.assertEqual(self.store.import_page(IAN, page, seen_at=FIRST_SEEN), ImportResult(2, 0))
        self.assertEqual(self.store.import_page(IAN, page), ImportResult(0, 0))
        replies = self.timeline_by_id(member_key=IAN.member_key, kind="reply")
        self.assertEqual(set(replies), {"alpha-42", "beta-42"})
        for field in ("published_at_utc", "body_text", "root_post_ref", "parent_comment_ref"):
            self.assertEqual(replies["alpha-42"][field], replies["beta-42"][field])
        self.assertEqual(replies["alpha-42"]["first_seen_at"], FIRST_SEEN.astimezone(timezone.utc).isoformat(
            timespec="microseconds"
        ))

    def test_old_root_and_direct_parent_are_context_only(self):
        reply = fictional_replies()[0]
        top_level = Event(
            "comment", "top-level", publication=AT, root_post_ref=ROOT,
            body=Body("complete", "一条虚构一级评论"), visibility="visible",
        )
        context = (
            Context("post", ROOT, body=Body("complete", "十月的虚构原帖"),
                    visibility="visible", official_url=ROOT_URL),
            Context("comment", PARENT, ROOT, Body("complete", "虚构的直接父评论"), "visible"),
            Context("post", "unrelated", body=Body("complete", "无关文字")),
        )
        self.store.import_page(IAN, Page((reply, top_level), context))
        rows = self.timeline_by_id()
        self.assertEqual(set(rows), {"alpha-42", "top-level"})
        reply_context = self.store.context_for(rows["alpha-42"]["id"])
        self.assertEqual(reply_context["root"]["body_text"], "十月的虚构原帖")
        self.assertEqual(reply_context["parent"]["platform_event_id"], PARENT)
        self.assertEqual(reply_context["parent"]["body_text"], "虚构的直接父评论")
        comment_context = self.store.context_for(rows["top-level"]["id"])
        self.assertEqual(comment_context["root"], comment_context["parent"])
        self.assertEqual(self.store.timeline(query="十月的虚构原帖"), [])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events").fetchone()[0], 2)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM context").fetchone()[0], 2)

    def test_unavailable_or_mismatched_parent_never_guessed_from_root(self):
        reply = fictional_replies()[0]
        root = Context("post", ROOT, body=Body("complete", "已知上文"), visibility="visible")
        wrong_parent = Context("comment", PARENT, "different-root")
        self.store.import_page(IAN, Page((reply,), (root, wrong_parent)))
        row = self.timeline_by_id()["alpha-42"]
        self.assertEqual(self.store.context_for(row["id"])["root"]["platform_event_id"], ROOT)
        self.assertIsNone(self.store.context_for(row["id"])["parent"])
        self.assertEqual(self.store.context_for(row["id"])["parent_message"], "上文不可见")
        missing_parent = replace(reply, platform_event_id="without-parent", parent_comment_ref=None)
        self.store.import_page(IAN, Page((missing_parent,)))
        row = self.timeline_by_id()["without-parent"]
        self.assertIsNone(self.store.context_for(row["id"])["parent"])

    def test_exact_utc_plus_eight_boundary_and_search(self):
        def post_at(event_id, seconds):
            return fictional_post(
                event_id, publication=Publication(instant=WINDOW_START + timedelta(seconds=seconds)),
                body=Body("complete", "中 한글 English 🪁 100%_"),
            )
        self.store.import_page(IAN, Page((post_at("before", -1), post_at("equal", 0), post_at("after", 1))))
        self.assertEqual(set(self.timeline_by_id()), {"equal", "after"})
        self.assertEqual(self.timeline_by_id()["equal"]["published_at_utc"], "2026-11-30T16:00:00.000000+00:00")
        self.assertEqual(set(self.timeline_by_id(until=WINDOW_START + timedelta(seconds=1))), {"equal"})
        for query in ("中", "한글", "English", "🪁", "%_"):
            self.assertEqual(set(self.timeline_by_id(query=query)), {"equal", "after"})
        self.assertEqual(self.store.timeline(query="' OR 1=1 --"), [])
        self.assertEqual(self.store.timeline(limit=1, offset=1)[0]["platform_event_id"], "equal")
        self.assertEqual(set(self.timeline_by_id(since=WINDOW_START - timedelta(days=3))), {"equal", "after"})

    def test_date_only_with_unknown_zone_or_straddling_boundary_remains_pending(self):
        def date_post(event_id, day, offset=None):
            return fictional_post(event_id, publication=Publication(observed_date=day, offset_minutes=offset))
        dec1 = date(2026, 12, 1)
        self.store.import_page(STELLA, Page((
            date_post("unknown-zone", dec1),
            date_post("straddles", dec1, 540),
            date_post("confirmed-date", dec1, 480),
            date_post("before-date", date(2026, 11, 30), 480),
            fictional_post("unknown-date", publication=Publication()),
        )), seen_at=FIRST_SEEN)
        displayed = self.timeline_by_id()
        self.assertEqual(set(displayed), {"confirmed-date"})
        self.assertIsNone(displayed["confirmed-date"]["published_at_utc"])
        self.assertEqual(displayed["confirmed-date"]["observed_date"], "2026-12-01")
        self.assertEqual(displayed["confirmed-date"]["date_precision"], "day")
        pending = {row["platform_event_id"]: row for row in self.store.pending()}
        self.assertEqual(set(pending), {"unknown-zone", "straddles", "unknown-date"})
        self.assertIsNone(pending["unknown-zone"]["observed_offset_minutes"])
        self.assertIsNone(pending["unknown-date"]["published_at_utc"])
        self.assertEqual(self.store.timeline(until=WINDOW_START + timedelta(hours=1)), [])

    def test_body_truncated_empty_unknown_and_emoji_are_distinct(self):
        self.store.import_page(STELLA, Page((
            fictional_post("excerpt", body=Body("truncated", "虚构长文的开头\n第二行…")),
            fictional_post("media-only", body=Body("empty", ""), official_url=POST_URL, media=(Media("photo"),)),
            fictional_post("unloaded", visibility="login_required"),
            fictional_post("emoji", body=Body("complete", "🦦🪁")),
        )))
        rows = self.timeline_by_id(member_key=STELLA.member_key, kind="post")
        expected = {
            "excerpt": ("truncated", "虚构长文的开头\n第二行…"),
            "media-only": ("empty", ""),
            "unloaded": ("unknown", None),
            "emoji": ("complete", "🦦🪁"),
        }
        self.assertEqual({key: (row["body_status"], row["body_text"]) for key, row in rows.items()}, expected)
        self.assertEqual(rows["unloaded"]["visibility"], "login_required")
        self.assertEqual(self.store.media_entries(rows["media-only"]["id"]), [
            ("在 Weverse 查看照片", POST_URL),
        ])

    def test_edit_and_later_partial_read_keep_identity_and_full_text(self):
        original = fictional_post("edited", body=Body("complete", "假设的旧版本"))
        self.store.import_page(IAN, Page((original,)), seen_at=FIRST_SEEN)
        before = self.timeline_by_id()["edited"]
        edited = replace(original, body=Body("complete", "假设的新版本"))
        self.assertEqual(self.store.import_page(IAN, Page((edited,))), ImportResult(0, 1))
        self.assertEqual(self.store.import_page(IAN, Page((edited,))), ImportResult(0, 0))
        partial = replace(edited, publication=Publication(observed_date=date(2026, 12, 1)),
                          body=Body("truncated", "假设"), visibility="network_error")
        self.store.import_page(IAN, Page((partial,)))
        after = self.timeline_by_id()["edited"]
        for key in ("id", "first_seen_at", "published_at_utc"):
            self.assertEqual(before[key], after[key])
        self.assertEqual((after["body_text"], after["body_status"], after["visibility"]),
                         ("假设的新版本", "complete", "network_error"))

    def test_conflicting_media_quantity_uses_generic_text_entry(self):
        photo = fictional_post("quantity-conflict", official_url=POST_URL, media=(Media("photo", quantity=4),))
        self.store.import_page(IAN, Page((photo,)))
        event_id = self.timeline_by_id()["quantity-conflict"]["id"]
        self.assertEqual(self.store.media_entries(event_id), [("在 Weverse 查看 4 张照片", POST_URL)])
        changed = replace(photo, media=(Media("photo", quantity=5),))
        self.assertEqual(self.store.import_page(IAN, Page((changed,))), ImportResult(0, 1))
        self.assertEqual(self.store.import_page(IAN, Page((changed,))), ImportResult(0, 0))
        self.assertEqual(self.store.media_entries(event_id), [("在 Weverse 查看照片", POST_URL)])
        row = self.store.db.execute("SELECT quantity, quantity_conflict FROM media_links").fetchone()
        self.assertEqual(tuple(row), (None, 1))

    def test_multimedia_shared_page_and_unknown_type_are_link_text_only(self):
        video_url = "https://hearts2line.test/fictional-club/media/fictional-video"
        mixed = fictional_post(
            "mixed", official_url=POST_URL, media=(
                Media("photo", quantity=2), Media("photo", quantity=2), Media("video"),
                Media("video", video_url),
            ),
        )
        unknown = fictional_post("unknown-media", official_url=POST_URL, media=(Media(),))
        self.store.import_page(STELLA, Page((mixed, unknown)))
        rows = self.timeline_by_id()
        self.assertEqual(self.store.media_entries(rows["mixed"]["id"]), [
            ("在 Weverse 查看照片和视频", POST_URL), ("在 Weverse 查看视频", video_url),
        ])
        self.assertEqual(self.store.media_entries(rows["unknown-media"]["id"]), [("查看原帖", POST_URL)])
        self.assertIsNone(self.store.db.execute(
            "SELECT kind FROM media_links WHERE event_id = ?", (rows["unknown-media"]["id"],)
        ).fetchone()[0])

    def test_unconfirmed_identity_replays_locally_and_can_be_confirmed(self):
        first = replace(fictional_replies()[0], platform_event_id=None, observation_key="fixture-note-1")
        second = replace(first, observation_key="fixture-note-2")
        page = Page((first, second))
        self.assertEqual(self.store.import_page(IAN, page), ImportResult(2, 0))
        self.assertEqual(self.store.import_page(IAN, page), ImportResult(0, 0))
        self.assertEqual(self.store.timeline(), [])
        self.assertEqual([row["platform_event_id"] for row in self.store.pending()], [None, None])
        confirmed = replace(first, platform_event_id="confirmed-one")
        self.assertEqual(self.store.import_page(IAN, Page((confirmed,))), ImportResult(0, 1))
        self.assertEqual(set(self.timeline_by_id()), {"confirmed-one"})
        self.assertEqual(len(self.store.pending()), 1)
        replay = replace(first, body=Body("complete", "过期的虚构观察"))
        self.assertEqual(self.store.import_page(IAN, Page((replay, second))), ImportResult(0, 0))
        self.assertEqual(self.timeline_by_id()["confirmed-one"]["body_text"], first.body.text)

    def test_namespaced_identity_and_nullable_member_id(self):
        original = fictional_post("same-opaque-id")
        other = Scope("other-fixture", IAN.community, IAN.member_key)
        self.store.put_member(other, "IAN fixture")
        self.store.import_page(IAN, Page((original,)))
        self.store.import_page(other, Page((original,)))
        comment = Event("comment", "same-opaque-id", publication=AT)
        self.store.import_page(IAN, Page((comment,)))
        self.assertEqual(len(self.store.timeline()), 3)
        self.assertIsNone(self.store.db.execute(
            "SELECT platform_member_id FROM members WHERE (source, community, member_key) = (?, ?, ?)",
            IAN.values,
        ).fetchone()[0])
        self.store.put_member(IAN, "IAN", platform_member_id="confirmed-fixture-member")
        self.store.put_member(IAN, "Ian fixture", subscribed=False)
        self.assertEqual(len(self.store.timeline()), 1)
        self.assertEqual(self.store.db.execute(
            "SELECT platform_member_id FROM members WHERE (source, community, member_key) = (?, ?, ?)",
            IAN.values,
        ).fetchone()[0], "confirmed-fixture-member")

    def test_batch_validation_rolls_back_events_and_preserves_checkpoint(self):
        self.store.import_page(IAN, Page(checkpoint=Checkpoint(cursor="old", backfill_status="partial")))
        urls = (
            "http://hearts2line.test/fictional-club/artist/id",
            "https://cdn.hearts2line.test/fictional-club/media/id",
            "https://hearts2line.test/fictional-club/media/id.m3u8",
            "https://hearts2line.test/fictional-club/media/id?token=fake",
            "https://user:fake@hearts2line.test/fictional-club/media/id",
        )
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                good = fictional_post("valid")
                bad = fictional_post("invalid-link", media=(Media("video", url),))
                self.store.import_page(IAN, Page((good, bad), checkpoint=Checkpoint(cursor="new")))
        self.assertEqual(self.store.timeline(), [])
        self.assertEqual(self.store.checkpoint(IAN)["cursor"], "old")
        self.assertIsNone(self.store.checkpoint(IAN)["checked_through_utc"])
        self.assertIsNone(self.store.checkpoint(STELLA))
        bad_checkpoint = Checkpoint(backfill_status="invalid")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.import_page(IAN, Page((fictional_post("valid"),), checkpoint=bad_checkpoint))
        self.assertEqual(self.store.timeline(), [])
        self.store.import_page(IAN, Page((fictional_post("valid"),), checkpoint=Checkpoint(cursor="new")))
        self.assertEqual(self.store.checkpoint(IAN)["cursor"], "new")

    def test_initial_version_reopen_and_reject_unsupported_version(self):
        self.store.import_page(STELLA, Page((fictional_post("reopen-me"),)))
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        reopened = Store(self.path, HOSTS)
        try:
            self.assertEqual(reopened.timeline()[0]["platform_event_id"], "reopen-me")
        finally:
            reopened.close()
        self.store.db.execute("PRAGMA user_version = 999")
        with self.assertRaisesRegex(ValueError, "999"):
            Store(self.path, HOSTS)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="hearts2line-v1-test-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "v1.sqlite")
        schema = (Path(__file__).resolve().parents[1] / "src" / "hearts2line_schema.sql").read_text(encoding="utf-8")
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.executescript(schema)
            connection.execute("PRAGMA user_version = 1")
            connection.executemany("INSERT INTO members VALUES (?, ?, ?, ?, ?, ?)", (
                (*IAN.values, "IAN", "fictional-member", 1),
                (*STELLA.values, "STELLA", None, 0),
            ))
            instant = "2026-11-30T16:00:00.000000+00:00"
            connection.executemany(
                """INSERT INTO events (
                       id, source, community, member_key, kind, platform_event_id, observation_key,
                       first_seen_at, published_at_utc, earliest_utc, date_precision,
                       body_text, body_status, visibility, root_post_ref, official_url
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'instant', ?, 'complete', 'visible', ?, ?)""",
                (
                    (17, *IAN.values, "comment", "old-confirmed", "old-bound-key", instant, instant,
                     instant, "旧版虚构评论", ROOT, None),
                    (31, *IAN.values, "post", None, "old-pending-key", instant, instant,
                     instant, "旧版待核虚构正文", None, POST_URL),
                ),
            )
            connection.execute(
                "INSERT INTO context VALUES (?, ?, 'post', ?, NULL, ?, 'complete', 'visible', ?)",
                (*IAN.values[:2], ROOT, "旧版虚构上文", ROOT_URL),
            )
            connection.execute("INSERT INTO media_links VALUES (31, 'photo', ?, 2, 0, 0)", (POST_URL,))
            connection.executemany("INSERT INTO sync_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                (*IAN.values, instant, "looks-like-posts-token", instant, "partial", "旧缺口", "旧错误"),
                (*STELLA.values, None, None, None, "unknown", None, None),
            ))
            self.original = self.snapshot(connection)

    @staticmethod
    def snapshot(connection):
        return {
            table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("members", "events", "context", "media_links", "sync_state")
        }

    def test_upgrade_v1_preserves_data_and_keeps_legacy_cursors_unassigned(self):
        with closing(Store(self.path, HOSTS)) as store:
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 2)
            after = self.snapshot(store.db)
            progress = after.pop("sync_state")
            self.assertEqual(after, {name: rows for name, rows in self.original.items() if name != "sync_state"})
            expected_progress = [(*row[:3], "legacy", *row[3:]) for row in self.original["sync_state"]]
            self.assertEqual(progress, expected_progress)
            self.assertEqual(store.db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(store.context_for(17)["parent"]["body_text"], "旧版虚构上文")
            for key in ("posts", "comments", "default"):
                self.assertIsNone(store.checkpoint(IAN, list_key=key))
            with self.assertRaises(ValueError):
                store.import_page(IAN, Page(checkpoint=Checkpoint(cursor="new")), list_key="legacy")
            store.import_page(IAN, Page(checkpoint=Checkpoint(cursor="new-posts")), list_key="posts")

        with closing(Store(self.path, HOSTS)) as reopened:
            self.assertEqual(tuple(reopened.checkpoint(IAN, list_key="legacy")), expected_progress[0])
            self.assertEqual(tuple(reopened.checkpoint(STELLA, list_key="legacy")), expected_progress[1])
            self.assertEqual(reopened.checkpoint(IAN, list_key="posts")["cursor"], "new-posts")
            replay = Event("comment", observation_key="old-bound-key")
            self.assertEqual(reopened.import_page(IAN, Page((replay,))), ImportResult(0, 0))
            confirmation = Event("post", "newly-confirmed", "old-pending-key")
            self.assertEqual(reopened.import_page(IAN, Page((confirmation,))), ImportResult(0, 1))
            self.assertEqual(reopened.import_page(IAN, Page((confirmation,))), ImportResult(0, 0))
            self.assertEqual(reopened.media_entries(31), [("在 Weverse 查看 2 张照片", POST_URL)])
            row = next(row for row in reopened.timeline() if row["id"] == 31)
            self.assertEqual(row["body_text"], "旧版待核虚构正文")

    def test_failed_migration_restores_v1_tables_progress_and_version(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            # Force a schema collision after progress has already been copied.
            connection.execute("CREATE TABLE event_observations (fixture TEXT)")
        with self.assertRaisesRegex(sqlite3.OperationalError, "event_observations already exists"):
            Store(self.path, HOSTS)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(self.snapshot(connection), self.original)
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'sync_state_v1'"
            ).fetchone())


if __name__ == "__main__":
    unittest.main()
