from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from hearts2line_archive import HOSTS, memory_shards
from hearts2line_cloud import CloudState, Snapshot
from hearts2line_data import Store
from hearts2line_sync import MEMBERS, save
from hearts2line_web import render_timeline
from hearts2line_web_sync import LISTS


class CheckCoverageTest(TestCase):
    def test_cloud_reading_can_show_archived_posts_before_december(self):
        with closing(Store(":memory:", HOSTS)) as store:
            save(store, {"member": "ian", "kind": "post", "author_id": MEMBERS["ian"][1],
                         "body": "Earlier fictional post", "day": "2026-11-30", "offset_minutes": 480,
                         "url": "https://weverse.io/hearts2hearts/artist/0-80003"}, cloud=True)
            with patch("hearts2line_web.CHECK_SINCE", date(2026, 11, 29)):
                self.assertIn("Earlier fictional post", render_timeline(store, "", cloud=True))
                self.assertNotIn("Earlier fictional post", render_timeline(store, ""))

    def test_repeated_checks_use_persisted_ranges_and_call_the_collector(self):
        now = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)
        selected = (LISTS[0], LISTS[3])
        calls = []

        def collect(window, *, selected):
            calls.append((window, selected))
            rows = [dict(member=m, kind=k, inserted=0, updated=0, duplicate=0, skipped=0, errors=0,
                         result="empty_list" if (m, k) in selected else "not_selected") for m, k in LISTS]
            return dict(rows=rows, records=[], batches=[
                dict(member=m, kind=k, count=0, reason="confirmed_end", head=None,
                     stop="confirmed_end", coverage=[[window["cutoff"], window["until"]]])
                for m, k in selected
            ])

        with TemporaryDirectory() as directory:
            state = CloudState(None, collector=collect, clock=lambda: now,
                               summary_path=Path(directory) / "summary.json")
            store = Store(":memory:", HOSTS, check_same_thread=False)
            entries, _ = memory_shards(store)
            state.snapshot = Snapshot("fixture", "manifest", {}, store, entries)
            self.addCleanup(state.close)
            for _ in range(2):
                with patch("hearts2line_cloud.Thread") as thread:
                    state.start_check(state.check.generation, selected)
                    thread.return_value.start.assert_called_once()
                state._check(state.snapshot)
                now += timedelta(seconds=1)
            self.assertEqual([selected for _, selected in calls], [selected, selected])
            self.assertEqual(calls[0][0]["ranges"], {})
            self.assertEqual(calls[1][0]["ranges"], {
                ":".join(pair): [[calls[0][0]["cutoff"], calls[0][0]["until"]]] for pair in selected
            })
            self.assertEqual(set(state._marks(state.snapshot)), {"ian:post", "stella:comment"})
            self.assertIsNone(state.pending)
