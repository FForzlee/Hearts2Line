from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from hearts2line_cloud import CloudState, Snapshot, CHECK_REUSE_SECONDS
from hearts2line_data import Store
from hearts2line_archive import HOSTS, memory_shards
from hearts2line_web_sync import LISTS, RESULTS


class ReuseChecksTest(TestCase):
    def test_refresh_version_cache_lifecycle(self):
        class QueuedThread:
            queue = []
            def __init__(self, target, args=(), **kwargs):
                self.target, self.args = target, args
            def start(self):
                self.queue.append(self)
            @classmethod
            def run_next(cls):
                item = cls.queue.pop(0)
                item.target(*item.args)

        def snapshot(version):
            store = Store(':memory:', HOSTS, check_same_thread=False)
            entries, _ = memory_shards(store)
            return Snapshot(version, '', {}, store, entries)

        class Source:
            version_id = 'V1'
            fail = False
            def version(self):
                if self.fail:
                    raise OSError('fictional failure')
                return self.version_id
            def load(self, version):
                return snapshot(version)

        for switch in (False, True):
            with self.subTest(switch=switch), TemporaryDirectory() as directory, patch('hearts2line_cloud.Thread', QueuedThread):
                QueuedThread.queue.clear()
                now = [datetime(2026, 12, 6, 10, tzinfo=timezone.utc)]
                source = Source()
                calls = []
                def collector(heads, *, selected):
                    calls.append(selected)
                    rows = [dict(member=m, kind=k, inserted=0, updated=0, duplicate=0, skipped=0, errors=0,
                                 result='empty_list' if (m,k) in selected else 'not_selected') for m,k in LISTS]
                    batches = [dict(member=m, kind=k, count=0, reason='confirmed_end', head=None,
                                    finished_at=now[0].isoformat()) for m,k in selected]
                    return {'rows': rows, 'records': [], 'batches': batches}
                state = CloudState(source, collector=collector, summary_path=Path(directory)/'summary.json', clock=lambda: now[0])
                state.snapshot = snapshot('V1')
                initial = now[0]
                state.recent_checks = {pair:(initial, (0,0,0,0,0,RESULTS['confirmed_end'])) for pair in LISTS}
                now[0] += timedelta(seconds=30)
                source.version_id = 'V2' if switch else 'V1'
                state.start_refresh()
                self.assertEqual(len(QueuedThread.queue), 1)
                QueuedThread.run_next()
                self.assertEqual(calls, [])
                if not switch:
                    self.assertEqual({v[0] for v in state.recent_checks.values()}, {initial})
                    state.start_check(state.check.generation, LISTS)
                    self.assertEqual(QueuedThread.queue, [])
                    self.assertEqual(calls, [])
                    self.assertEqual({v[0] for v in state.recent_checks.values()}, {initial})
                    source.fail = True
                    state.start_refresh()
                    QueuedThread.run_next()
                    self.assertEqual({v[0] for v in state.recent_checks.values()}, {initial})
                    now[0] = initial + timedelta(seconds=60)
                    state.start_check(state.check.generation, (LISTS[0],))
                    QueuedThread.run_next()
                    self.assertEqual(calls, [(LISTS[0],)])
                else:
                    self.assertEqual(state.snapshot.version, 'V2')
                    self.assertEqual(state.recent_checks, {})
                    state.start_check(state.check.generation, (LISTS[3],))
                    QueuedThread.run_next()
                    self.assertEqual(calls, [(LISTS[3],)])
                    self.assertIn(LISTS[3], state.recent_checks)
                    state.start_check(state.check.generation, (LISTS[0], LISTS[3]))
                    QueuedThread.run_next()
                    self.assertEqual(calls, [(LISTS[3],), (LISTS[0],)])
                self.assertEqual(QueuedThread.queue, [])
                state.snapshot.store.close()

    def test_incomplete_budget_batch_keeps_its_previous_position(self):
        now = datetime(2026,12,6,10,tzinfo=timezone.utc)
        rows = [dict(member=m,kind=k,inserted=0,updated=0,duplicate=0,skipped=0,errors=int(i==1),
                     result=['empty_list','page_budget_exhausted','not_checked','not_checked'][i])
                for i,(m,k) in enumerate(LISTS)]
        report = {'rows':rows,'records':[], 'batches':[
            dict(member='ian',kind='post',count=0,reason='checkpoint',head='post:1-10',stop='checkpoint',skips={},finished_at=now.isoformat()),
            dict(member='ian',kind='comment',count=0,reason='incomplete',head='reply:1-99',stop='page_budget_exhausted',skips={},finished_at=now.isoformat())]}
        store = Store(':memory:', HOSTS, check_same_thread=False)
        entries, _ = memory_shards(store)
        state = CloudState(None, collector=lambda *a,**k: report, clock=lambda:now)
        state.snapshot = Snapshot('fixture','',{},store,entries)
        state.online_selected = LISTS
        state.selected = LISTS
        seen=[]
        def confirm(version):
            seen.append(dict(state.pending_marks))
            state.pending_marks = None
        with patch.object(state,'_marks',return_value={'ian:comment':'reply:1-2'}), patch.object(state,'_confirm_marks',side_effect=confirm):
            state._check(state.snapshot)
        self.assertEqual(seen, [{'ian:post':'post:1-10','ian:comment':'reply:1-2'}])
        self.assertIn(LISTS[0], state.recent_checks)
        self.assertNotIn(LISTS[1], state.recent_checks)
        self.assertEqual(state.check.latest.rows[1][-1], RESULTS['page_budget_exhausted'])
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(state.check.generation, LISTS)
            thread.return_value.start.assert_called_once()
        self.assertEqual(state.online_selected, LISTS[1:])
        state.snapshot.store.close()

    def test_partial_hit_calls_only_missing_list_and_no_repeat_upload(self):
        now = datetime(2026,12,6,10,tzinfo=timezone.utc)
        calls = []
        browser_starts = []
        def collector(heads, *, selected):
            calls.append(selected)
            browser_starts.append('fictional browser')
            rows = [dict(member=m, kind=k, inserted=0, updated=0, duplicate=0, skipped=0, errors=0,
                         result='empty_list' if (m,k) in selected else 'not_selected') for m,k in LISTS]
            return {'rows': rows, 'records': [], 'batches': [dict(member='stella',kind='comment',count=0,
                    reason='confirmed_end', head=None, finished_at=now.isoformat())]}
        store = Store(':memory:', HOSTS, check_same_thread=False)
        entries, _ = memory_shards(store)
        state = CloudState(None, collector=collector, clock=lambda: now)
        state.snapshot = Snapshot('fixture', '', {}, store, entries)
        state.recent_checks = {p:(now,(1,0,0,0,0,RESULTS['checkpoint'])) for p in LISTS[:3]}
        with patch('hearts2line_cloud.Thread'):
            state.start_check(0, LISTS)
        state._check(state.snapshot)
        self.assertEqual(calls, [(LISTS[3],)])
        self.assertEqual(len(browser_starts), 1)
        self.assertEqual([row[0] for row in state.check.latest.rows], [0,0,0,0])
        self.assertIsNone(state.pending)
        state.snapshot.store.close()

    def test_cache_selection_expiry_and_pause(self):
        now = [datetime(2026, 12, 6, 10, tzinfo=timezone.utc)]
        state = CloudState(None, collector=lambda *a, **k: None, clock=lambda: now[0])
        state.snapshot = SimpleNamespace(store=object(), version='fixture')
        row = (4, 2, 0, 0, 0, RESULTS['checkpoint'])
        state.recent_checks = {pair: (now[0], row) for pair in LISTS}
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(0, LISTS)
            thread.assert_not_called()
        self.assertTrue(all(row[:2] == (0, 0) for row in state.check.latest.rows))
        self.assertIn('18:00:00', state.check.latest.diagnostics[0])
        now[0] += timedelta(seconds=30)
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(1, LISTS)
            thread.assert_not_called()
        self.assertEqual(state.recent_checks[LISTS[0]][0].minute, 0)
        state.recent_checks.pop(LISTS[2])
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(2, LISTS)
            thread.return_value.start.assert_called_once()
        self.assertEqual(state.online_selected, (LISTS[2],))
        state.check = state.check.__class__(state.check.generation, 'idle', state.check.latest)
        state.rate_unreadable = True
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(3, LISTS)
            thread.assert_not_called()
        state.rate_unreadable = False
        state.rate_until = now[0] + timedelta(minutes=5)
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(3, LISTS)
            thread.assert_not_called()
        state.rate_until = None
        now[0] += timedelta(seconds=CHECK_REUSE_SECONDS)
        with patch('hearts2line_cloud.Thread') as thread:
            state.start_check(3, LISTS)
            thread.return_value.start.assert_called_once()
        self.assertEqual(state.online_selected, LISTS)
