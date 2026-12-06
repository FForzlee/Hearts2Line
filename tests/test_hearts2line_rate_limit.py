"""Offline checks for the shared, persistent Weverse cooldown."""
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hearts2line_cloud import CloudState, DEFAULT_RATE_LIMIT_SECONDS, rate_limit_deadline
from hearts2line_cloud_sync import collect_online


class RateLimitTest(unittest.TestCase):
    def test_unreadable_state_blocks_all_lists_and_preserves_reading(self):
        for problem in ('json', 'date', 'permission'):
            with self.subTest(problem=problem), TemporaryDirectory() as directory:
                summary = Path(directory) / 'last-check.json'
                path = summary.with_suffix('.weverse-pause.json')
                original = '{broken' if problem == 'json' else json.dumps({'until': 'invalid' if problem == 'date' else '2026-12-06T12:00:00+00:00'})
                path.write_text(original, encoding='utf-8')
                real_read = Path.read_text
                def read(file, *args, **kwargs):
                    if problem == 'permission' and file == path:
                        raise PermissionError('fixture')
                    return real_read(file, *args, **kwargs)
                for pair in (('ian','post'), ('ian','comment'), ('stella','post'), ('stella','comment')):
                    with patch.object(Path, 'read_text', read):
                        state = CloudState(None, collector=collect_online, summary_path=summary)
                    state.snapshot = SimpleNamespace(store=object(), version='fixture')
                    with patch('hearts2line_cloud.Thread') as thread, patch('hearts2line_cloud_sync.browser_command') as browser:
                        state.start_check(0, (pair,))
                        thread.assert_not_called()
                        browser.assert_not_called()
                    with patch('hearts2line_cloud.render_timeline', return_value='<p>虚构归档正文</p>'):
                        page = state.page('', 'fixture')
                    self.assertIn('无法读取限流状态，在线检查已暂停', page)
                    self.assertIn('虚构归档正文', page)
                self.assertEqual(path.read_text(encoding='utf-8'), original)

    def test_missing_file_does_not_pause(self):
        with TemporaryDirectory() as directory:
            state = CloudState(None, collector=collect_online, summary_path=Path(directory) / 'last-check.json')
            state.snapshot = object()
            with patch('hearts2line_cloud.Thread') as thread:
                state.start_check(0, (('ian','post'),))
                thread.return_value.start.assert_called_once()

    def test_worker_signal_persists_before_report(self):
        now = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)
        with TemporaryDirectory() as directory:
            state = CloudState(None, summary_path=Path(directory) / "last-check.json", clock=lambda: now)
            class Process:
                def wait(self, timeout):
                    return 2
            @contextmanager
            def worker(command, environment):
                lines = iter([json.dumps({"rate_limit": "120"}),
                              json.dumps({"rows": [], "records": [], "batches": []}), None])
                def receive(timeout):
                    value = next(lines)
                    if value and '"rows"' in value:
                        self.assertTrue(state.rate_path.is_file())
                    return value
                yield Process(), receive
            with patch("hearts2line_cloud_sync.browser_command", return_value=([], {})):
                collect_online(worker=worker, rate_limit=state._rate_limit)
            self.assertEqual(state.rate_until, now + timedelta(seconds=120))
            restarted = CloudState(None, collector=collect_online, summary_path=state.summary_path, clock=lambda: now)
            restarted.snapshot = object()
            with patch('hearts2line_cloud.Thread') as thread, patch('hearts2line_cloud_sync.browser_command') as browser:
                restarted.start_check(0, (("stella", "comment"),))
                thread.assert_not_called()
                browser.assert_not_called()

    def test_retry_after_formats_and_default(self):
        now = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)
        self.assertEqual(rate_limit_deadline("120", now), now + timedelta(seconds=120))
        self.assertEqual(rate_limit_deadline("Sun, 06 Dec 2026 10:03:00 GMT", now), now + timedelta(minutes=3))
        for invalid in (None, "invalid", "Sun, 06 Dec 2026 09:00:00 GMT"):
            self.assertEqual(rate_limit_deadline(invalid, now), now + timedelta(seconds=DEFAULT_RATE_LIMIT_SECONDS))

    def test_restart_blocks_another_list_until_manual_retry(self):
        now = [datetime(2026, 12, 6, 10, tzinfo=timezone.utc)]
        calls = []
        def collector(*args, **kwargs):
            calls.append((args, kwargs))
            return {"rows": [], "records": [], "batches": []}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "last-check.json"
            first = CloudState(None, collector=collector, summary_path=path, clock=lambda: now[0])
            first._rate_limit("120")
            second = CloudState(None, collector=collect_online, summary_path=path, clock=lambda: now[0])
            second.snapshot = object()
            with patch("hearts2line_cloud.Thread") as thread, patch("hearts2line_cloud_sync.browser_command") as browser:
                second.start_check(0, (("stella", "comment"),))
                thread.assert_not_called()
                browser.assert_not_called()
            self.assertEqual(calls, [])
            self.assertEqual(second.check.state, "idle")
            self.assertEqual(second.rate_until, now[0] + timedelta(seconds=120))
            second.snapshot = SimpleNamespace(store=object(), version='fixture')
            with patch('hearts2line_cloud.render_timeline', return_value='<p>fictional archive</p>'):
                page = second.page('', 'fixture-token')
            self.assertIn('Weverse 限流', page)
            self.assertIn('2026-12-06 18:02:00', page)
            self.assertIn('fictional archive', page)
            now[0] += timedelta(seconds=120)
            with patch("hearts2line_cloud.Thread") as thread:
                second.start_check(0, (("stella", "comment"),))
                thread.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
