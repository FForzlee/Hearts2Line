import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from unittest.mock import patch
from hearts2line_backfill import inventory, save_batch, state
from hearts2line_data import Store
from hearts2line_sync import HOST, MEMBERS, account_scope


def record(member, kind, n, body="fixture"):
    root = f"https://weverse.io/hearts2hearts/artist/2-{n}"
    suffix = f"/comment/3-{n}" if kind == "comment" else ""
    return dict(url=root + suffix, author_id=MEMBERS[member][1],
                independent_comment_id=f"3-{n}" if suffix else None,
                body=body, day="2026-11-20", offset_minutes=480)


def batch(member, kind, rows, previous=None, phase=1):
    return dict(member=member, kind=kind, records=rows, expected=previous, gaps={},
                cursor=dict(head=previous["head"] if previous else rows[0]["url"],
                            edge=rows[-1]["url"], hint="1" * 64, phase=phase))


class BoundedWriteTests(unittest.TestCase):
    def setUp(self):
        location = TemporaryDirectory(prefix="hearts2line-bounded-")
        self.addCleanup(location.cleanup)
        self.path = Path(location.name, "timeline.sqlite")

    def test_two_same_day_events_survive_reopen_duplicate_and_edit_counts(self):
        rows = [record("ian", "comment", n) for n in (201, 202)]
        first = batch("ian", "comment", rows)
        with closing(Store(self.path, {"weverse": HOST})) as store:
            self.assertEqual(save_batch(store, first), dict(inserted=2, edited=0, duplicate=0))
        with closing(Store(self.path, {"weverse": HOST})) as store:
            self.assertEqual(
                save_batch(store, batch("ian", "comment", rows, first["cursor"], 2)),
                dict(inserted=0, edited=0, duplicate=2),
            )
            phase2 = state(store, account_scope("ian"), "comment")["cursor"]
            self.assertEqual(
                save_batch(store, batch("ian", "comment", [dict(rows[0], body="edited"), rows[1]], phase2, 2)),
                dict(inserted=0, edited=1, duplicate=1),
            )
            self.assertEqual(len({x["id"] for x in inventory(store)}), 2)

    def test_failed_list_and_stale_compare_cannot_overwrite_two_list_progress(self):
        targets = [(member, kind) for member in MEMBERS for kind in ("post", "comment")]
        with closing(Store(self.path, {"weverse": HOST})) as store:
            for i, (member, kind) in enumerate(targets):
                save_batch(store, batch(member, kind, [record(member, kind, 1000 + i)]))
            before = [state(store, account_scope(member), kind) for member, kind in targets]
            save_batch(store, dict(member="ian", kind="post", pause="rate_limited"))
            got = [state(store, account_scope(member), kind) for member, kind in targets]
            self.assertEqual(got[1:], before[1:])
            self.assertEqual(got[0]["cursor"], before[0]["cursor"])
            self.assertEqual(got[0]["last_success"], before[0]["last_success"])
            with self.assertRaisesRegex(ValueError, "Checkpoint moved"):
                save_batch(store, batch("ian", "post", [record("ian", "post", 3000)]))
            self.assertEqual(len(inventory(store)), 2)

    def test_error_after_first_upsert_rolls_back_that_batch_and_its_edge(self):
        seed = batch("ian", "post", [record("ian", "post", 42)])
        with closing(Store(self.path, {"weverse": HOST})) as store:
            save_batch(store, seed)
            # The second ID already belongs to a different member. SQLite must roll back
            # the first upsert from this batch and leave the committed edge in place.
            with patch.dict(MEMBERS, stella=("Stella", "legacy")):
                save_batch(store, batch("stella", "post", [record("stella", "post", 44)]))
            bad = batch("ian", "post", [record("ian", "post", 43), record("ian", "post", 44)], seed["cursor"], 2)
            with self.assertRaisesRegex(ValueError, "another type or member"):
                save_batch(store, bad)
            self.assertEqual({item["id"] for item in inventory(store)}, {"2-42", "2-44"})
            self.assertEqual(state(store, account_scope("ian"), "post")["cursor"], seed["cursor"])


    def test_gap_history_remains_separate_and_is_not_erased_by_pause(self):
        first = batch("ian", "comment", [record("ian", "comment", 100)])
        first["gaps"] = {"unidentified_reply": 2}
        with closing(Store(self.path, {"weverse": HOST})) as store:
            save_batch(store, first)
            second = batch("ian", "comment", [record("ian", "comment", 101)], first["cursor"], 2)
            second["gaps"] = {"restricted": 1}
            save_batch(store, second)
            before = state(store, account_scope("ian"), "comment")
            save_batch(store, dict(member="ian", kind="comment", pause="account_verification"))
            after = state(store, account_scope("ian"), "comment")
            self.assertEqual(before["cursor"], after["cursor"])
            self.assertEqual(after["gaps"], {
                "first": {"unidentified_reply": 2}, "second": {"restricted": 1},
            })



    def test_continuous_and_reopened_branches_match_id_sets(self):
        members = [("ian", "post"), ("ian", "comment")]
        resume_path = self.path.with_name("interrupted.sqlite")
        with closing(Store(self.path, {"weverse": HOST})) as continuous:
            for i, (member, kind) in enumerate(members):
                save_batch(continuous, batch(member, kind, [record(member, kind, i * 10 + 1)]))
            with closing(sqlite3.connect(resume_path)) as fork:
                continuous.db.backup(fork)
            for i, (member, kind) in enumerate(members):
                edge = state(continuous, account_scope(member), kind)["cursor"]
                save_batch(continuous, batch(member, kind, [record(member, kind, i * 10 + 2)], edge, 2))
            expected = {(row["member"], row["kind"], row["id"]) for row in inventory(continuous)}
        with closing(Store(resume_path, {"weverse": HOST})) as resumed:
            for i, (member, kind) in enumerate(members):
                edge = state(resumed, account_scope(member), kind)["cursor"]
                self.assertEqual(edge["phase"], 1)
                save_batch(resumed, batch(member, kind, [record(member, kind, i * 10 + 2)], edge, 2))
            result = {(row["member"], row["kind"], row["id"]) for row in inventory(resumed)}
        self.assertEqual(result, expected)
        self.assertEqual(len(result), 4)


