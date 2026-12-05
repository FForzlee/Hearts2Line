"""Stage 4A fixtures. All source addresses have fictional IDs; no network is used."""

from contextlib import closing
from dataclasses import replace
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from hearts2line_archive import (ArchiveError, HOSTS, MANIFEST, encode, export_archive,
                                 load_archive, restore_archive, verify_archive)
from hearts2line_data import (Body, Checkpoint, Context, Event, ImportResult, Media, Page,
                              Publication, SINGAPORE, Scope, Store, WINDOW_START)
from hearts2line_web import timeline_page

IAN = Scope("weverse", "hearts2hearts", "ian")
STELLA = Scope("weverse", "hearts2hearts", "stella")
ROOT = "0-91000"
PARENT = "0-91001"
SITE = "https://weverse.io/hearts2hearts"
ROOT_URL = f"{SITE}/fanpost/{ROOT}"
THREAD = f"{ROOT_URL}/comment/{PARENT}"
PHOTO = f"{SITE}/artist/0-91200"
VIDEO = f"{SITE}/media/0-91201"
SPECIAL = """样本 한글 😺 % _ "' <script> &
第二行\u2028保留分隔字符"""
DAY = Publication(observed_date=date(2026, 12, 20), offset_minutes=480)
EXACT = Publication(instant=WINDOW_START)
BRIDGE = Event("post", "0-91105", observation_key="fixture-linked-alias")
OTHER_BRIDGE = replace(BRIDGE, observation_key="fixture-second-alias")
CONTEXT = (
    Context("post", ROOT, body=Body("complete", "十月虚构原帖"), visibility="visible", official_url=ROOT_URL),
    Context("comment", PARENT, root_post_ref=ROOT, body=Body("truncated", "旧帖的虚构父评论片段"),
            visibility="visible", official_url=THREAD),
)
IAN_EVENTS = (
    Event("post", "0-91100", publication=Publication(instant=datetime(2026, 10, 21, tzinfo=SINGAPORE)),
          body=Body("empty", "")),
    Event("comment", "0-91101", publication=DAY, body=Body("complete", SPECIAL), root_post_ref=ROOT,
          official_url=f"{ROOT_URL}/comment/0-91101"),
    Event("comment", "0-91102", publication=DAY, body=Body("complete", "同帖独立一级评论"), root_post_ref=ROOT,
          official_url=f"{ROOT_URL}/comment/0-91102"),
    Event("reply", "0-91103", publication=EXACT, body=Body("complete", "同秒虚构回复"),
          root_post_ref=ROOT, parent_comment_ref=PARENT, official_url=THREAD),
    Event("reply", "0-91104", publication=EXACT, body=Body("complete", "同秒虚构回复"),
          root_post_ref=ROOT, parent_comment_ref=PARENT, official_url=THREAD),
    Event("post", "0-91105", publication=Publication(instant=datetime(2027, 1, 1, tzinfo=SINGAPORE)),
          body=Body("truncated", "月界样本"), official_url=PHOTO,
          media=(Media("photo", PHOTO, 3), Media("video", PHOTO), Media("video", VIDEO))),
)
STELLA_EVENTS = (
    Event("reply", observation_key="fixture-pending-one", root_post_ref=ROOT, parent_comment_ref=PARENT,
          body=Body("unknown"), official_url=THREAD),
    Event("reply", observation_key="fixture-pending-two", root_post_ref=ROOT, parent_comment_ref=PARENT,
          publication=DAY, body=Body("truncated", "待核片段"), official_url=THREAD),
    Event("post", "0-92100", publication=Publication(observed_date=date(2026, 12, 30)), body=Body("unknown")),
)


def make_source(path):
    with closing(Store(path, HOSTS)) as store:
        store.put_member(IAN, "Ian", platform_member_id="fixture-member-ian")
        store.put_member(STELLA, "Stella", platform_member_id="fixture-member-stella")
        store.import_page(IAN, Page(IAN_EVENTS, CONTEXT), seen_at=WINDOW_START)
        store.import_page(IAN, Page((BRIDGE, OTHER_BRIDGE)), seen_at=WINDOW_START)
        store.import_page(STELLA, Page(STELLA_EVENTS), seen_at=WINDOW_START)
        store.import_page(IAN, Page(checkpoint=Checkpoint(
            last_success=WINDOW_START, checked_through=WINDOW_START, backfill_status="partial",
            cursor="fixture-private-cursor", gap="fixture-private-gap",
        )), list_key="phase2b-posts")


class ArchiveTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="hearts2line-archive-test-")
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.database = self.base / "source.sqlite"
        self.archive = self.base / "archive"
        make_source(self.database)
        self.original = self.database.read_bytes(), self.database.stat().st_mtime_ns

    def assert_source_untouched(self):
        self.assertEqual(self.original, (self.database.read_bytes(), self.database.stat().st_mtime_ns))

    def before_after(self, restored):
        with closing(Store(self.database, HOSTS, read_only=True)) as source, \
                closing(Store(restored, HOSTS, read_only=True)) as target:
            for table, order in (
                ("members", "source, community, member_key"), ("events", "id"),
                ("context", "source, community, kind, platform_event_id"),
                ("event_observations", "source, community, observation_key"),
                ("media_links", "event_id, position, kind, page_url"),
            ):
                sql = f"SELECT * FROM {table} ORDER BY {order}"
                self.assertEqual(list(source.db.execute(sql)), list(target.db.execute(sql)), table)
            for filters, count in (({}, 5), ({"kind": "comment"}, 2),
                                   ({"query": SPECIAL}, 1), ({"query": "% _"}, 1)):
                self.assertEqual(source.timeline(**filters), target.timeline(**filters))
                self.assertEqual(target.timeline_count(**filters), count)
            replies = target.timeline(kind="reply")
            self.assertEqual({row["platform_event_id"] for row in replies}, {"0-91103", "0-91104"})
            for reply in replies:
                self.assertEqual(source.context_for(reply["id"]), target.context_for(reply["id"]))
                context = target.context_for(reply["id"])
                self.assertEqual(context["root"]["official_url"], ROOT_URL)
                self.assertEqual(context["parent"]["official_url"], THREAD)
                self.assertIsNone(context["parent_message"])
            comments = target.timeline(kind="comment")
            self.assertEqual({row["root_post_ref"] for row in comments}, {ROOT})
            self.assertEqual(len({row["official_url"] for row in comments}), 2)
            self.assertEqual(target.media_entries(target.timeline(kind="post")[0]["id"]),
                             [("在 Weverse 查看照片和视频", PHOTO), ("在 Weverse 查看视频", VIDEO)])
            self.assertEqual([item["observation_key"] for item in target.pending()],
                             ["fixture-pending-one", "fixture-pending-two", None])
            alias_count = target.db.execute(
                "SELECT count(*) FROM event_observations WHERE observation_key IN (?, ?)",
                (BRIDGE.observation_key, OTHER_BRIDGE.observation_key),
            ).fetchone()[0]
            self.assertEqual(alias_count, 2)
            self.assertIsNone(target.checkpoint(IAN, list_key="phase2b-posts"))
            self.assertEqual(source.checkpoint(IAN, list_key="phase2b-posts")["cursor"],
                             "fixture-private-cursor")

    def test_monthly_restore_preserves_reading_identity_pending_and_replay(self):
        totals = export_archive(self.database, self.archive)
        self.assertEqual(totals, dict(status="exported", members=2, context=2, confirmed=7,
                                      pending=2, month_shards=3, undated=1))
        self.assertEqual(sorted(path.name for path in self.archive.iterdir()),
                         ["2026-10.jsonl", "2026-12.jsonl", "2027-01.jsonl", "manifest.json",
                          "metadata.jsonl", "undated.jsonl"])
        self.assertIn("0-91105", (self.archive / "2027-01.jsonl").read_text(encoding="utf-8"))
        manifest = json.loads((self.archive / MANIFEST).read_bytes())
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["sync_progress"], "excluded")
        restored = self.base / "restored.sqlite"
        self.assertEqual(verify_archive(self.archive), restore_archive(self.archive, restored))
        self.before_after(restored)
        self.assertEqual(timeline_page(self.database, "member=ian&kind=comment", "fixed"),
                         timeline_page(restored, "member=ian&kind=comment", "fixed"))
        restored_archive = self.base / "restored-archive"
        self.assertEqual(export_archive(restored, restored_archive)["status"], "exported")
        for path in self.archive.iterdir():
            self.assertEqual(path.read_bytes(), (restored_archive / path.name).read_bytes())
        with closing(Store(restored, HOSTS)) as store:
            self.assertEqual(store.import_page(IAN, Page(IAN_EVENTS, CONTEXT)), ImportResult(0, 0))
            self.assertEqual(store.import_page(STELLA, Page(STELLA_EVENTS)), ImportResult(0, 0))
            self.assertEqual(store.import_page(IAN, Page((BRIDGE, OTHER_BRIDGE))), ImportResult(0, 0))
        self.assert_source_untouched()

    def test_unchanged_export_is_byte_identical_without_writing_existing_files_or_copying_neighbors(self):
        (self.base / "browser-profile").mkdir()
        (self.base / "browser-profile" / "Login Data").write_text("fixture-profile-only")
        (self.base / "photo.jpg").write_bytes(b"fixture-media-only")
        export_archive(self.database, self.archive)
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.archive.iterdir()}
        self.assertEqual(export_archive(self.database, self.archive)["status"], "unchanged")
        other = self.base / "copy"
        export_archive(self.database, other)
        self.assertEqual(before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                                  for path in self.archive.iterdir()})
        self.assertEqual({p.name: p.read_bytes() for p in other.iterdir()},
                         {name: state[0] for name, state in before.items()})
        combined = b"".join(blob for blob, _ in before.values())
        for absent in (b"fixture-private-cursor", b"fixture-private-gap", b"fixture-profile-only",
                       b"fixture-media-only", b"media_files", b"Login Data"):
            self.assertNotIn(absent, combined)
        self.assertIn("한글".encode("utf-8"), combined)
        self.assert_source_untouched()

    def test_empty_archive_restores_new_empty_sqlite_and_never_overwrites(self):
        empty_source = self.base / "empty.sqlite"
        Store(empty_source, HOSTS).close()
        counts = export_archive(empty_source, self.archive)
        self.assertEqual(counts["confirmed"], 0)
        self.assertEqual(counts["month_shards"], 0)
        destination = self.base / "empty-restored.sqlite"
        self.assertEqual(verify_archive(self.archive)["members"], 0)
        restore_archive(self.archive, destination)
        with closing(Store(destination, HOSTS, read_only=True)) as store:
            self.assertEqual(store.timeline_count(), 0)
        empty_file = self.base / "already-present.sqlite"
        empty_file.touch()
        for path in (empty_file, destination, self.database):
            before = path.read_bytes(), path.stat().st_mtime_ns
            with self.assertRaisesRegex(ArchiveError, "目标库已存在"):
                restore_archive(self.archive, path)
            self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))
        self.assert_source_untouched()

    def test_corrupt_missing_and_rehashed_invalid_shards_fail_without_publishing(self):
        export_archive(self.database, self.archive)
        for scenario in ("damaged", "missing", "rehashed-invalid", "unexpected-file", "unknown-version"):
            with self.subTest(scenario=scenario):
                copy = self.base / scenario
                shutil.copytree(self.archive, copy)
                shard = copy / "2026-12.jsonl"
                if scenario == "damaged":
                    shard.write_bytes(shard.read_bytes().replace(b"0-91101", b"0-99001", 1))
                elif scenario == "missing":
                    shard.unlink()
                elif scenario == "rehashed-invalid":
                    lines = shard.read_bytes().split(b"\n")
                    record = json.loads(lines[0])
                    record["row"]["earliest_utc"] = "2026-11-30T00:00:00.000000+00:00"
                    lines[0] = encode(record).rstrip(b"\n")
                    corrupt = b"\n".join(lines)
                    shard.write_bytes(corrupt)
                    manifest = json.loads((copy / MANIFEST).read_bytes())
                    entry = next(item for item in manifest["shards"] if item["file"] == shard.name)
                    entry.update(bytes=len(corrupt), sha256=sha256(corrupt).hexdigest())
                    (copy / MANIFEST).write_bytes(encode(manifest))
                elif scenario == "unexpected-file":
                    (copy / "media.jpg").write_bytes(b"fixture")
                else:
                    manifest = json.loads((copy / MANIFEST).read_bytes())
                    manifest["version"] += 1
                    (copy / MANIFEST).write_bytes(encode(manifest))
                with self.assertRaises(ArchiveError):
                    verify_archive(copy)
                destination = self.base / f"{scenario}.sqlite"
                with self.assertRaises(ArchiveError):
                    restore_archive(copy, destination)
                self.assertFalse(destination.exists())
                self.assertEqual(list(self.base.glob(".hearts2line-restore-*")), [])
                self.assert_source_untouched()

    def test_restore_does_not_replace_a_file_created_during_validation(self):
        export_archive(self.database, self.archive)
        destination = self.base / "concurrent.sqlite"

        def race(archive, store):
            result = load_archive(archive, store)
            destination.write_bytes(b"unrelated destination file")
            return result

        with patch("hearts2line_archive.load_archive", side_effect=race):
            with self.assertRaises(FileExistsError):
                restore_archive(self.archive, destination)
        self.assertEqual(destination.read_bytes(), b"unrelated destination file")
        self.assertEqual(list(self.base.glob(".hearts2line-restore-*")), [])
        self.assert_source_untouched()

    def test_changed_archive_never_overwrites_existing_export(self):
        export_archive(self.database, self.archive)
        before = {path.name: path.read_bytes() for path in self.archive.iterdir()}
        changed = self.base / "changed.sqlite"
        shutil.copyfile(self.database, changed)
        with closing(Store(changed, HOSTS)) as store:
            store.import_page(IAN, Page((replace(IAN_EVENTS[1], body=Body("complete", "编辑过的虚构评论")),)))
        with self.assertRaisesRegex(ArchiveError, "已有不同内容"):
            export_archive(changed, self.archive)
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.archive.iterdir()})
        self.assert_source_untouched()

    def test_refuses_temporary_link_in_a_body_or_media_field_without_touching_source(self):
        for field in ("body", "media"):
            with self.subTest(field=field):
                modified = self.base / f"{field}.sqlite"
                shutil.copyfile(self.database, modified)
                secret = PHOTO + "?X-Amz-Signature=fixture-signature"
                with closing(sqlite3.connect(modified)) as writer, writer:
                    if field == "body":
                        writer.execute("UPDATE events SET body_text=? WHERE platform_event_id=?", (secret, "0-91105"))
                    else:
                        writer.execute("UPDATE media_links SET page_url=? WHERE page_url=?", (secret, VIDEO))
                before = modified.read_bytes(), modified.stat().st_mtime_ns
                with self.assertRaises(ArchiveError):
                    export_archive(modified, self.archive)
                self.assertFalse(self.archive.exists())
                self.assertEqual(before, (modified.read_bytes(), modified.stat().st_mtime_ns))
        self.assert_source_untouched()


if __name__ == "__main__":
    main()
