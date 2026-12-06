from contextlib import closing
import unittest

from hearts2line_archive import HOSTS
from hearts2line_cloud_sync import apply_batches, archive_candidates
from hearts2line_data import Store
from hearts2line_sync import MEMBERS, save
from hearts2line_web_sync import LISTS


class ArchiveReuseTest(unittest.TestCase):
    def test_posts_need_no_context_comments_and_replies_need_their_context(self):
        with closing(Store(':memory:', HOSTS)) as store:
            base = dict(member='ian', author_id=MEMBERS['ian'][1], body='Fictional',
                        day='2026-12-05', offset_minutes=480, instant='2026-12-05T10:00:00+08:00')
            post = 'https://weverse.io/hearts2hearts/artist/1-1'
            save(store, {**base, 'kind':'post', 'url':post}, cloud=True)
            comment = {**base, 'kind':'comment', 'url':post+'/comment/1-2', 'independent_comment_id':'1-2'}
            reply = {**base, 'kind':'comment', 'url':post+'/comment/1-2', 'independent_reply_id':'2-1',
                     'parent_text':'Parent'}
            save(store, comment, cloud=True)
            save(store, reply, cloud=True)
            candidates = archive_candidates(store)
            self.assertTrue(candidates['ian:post:1-1']['complete'])
            self.assertFalse(candidates['ian:comment:1-2']['complete'])
            self.assertFalse(candidates['ian:reply:2-1']['complete'])
            store.db.execute("""INSERT INTO context VALUES
                ('weverse','hearts2hearts','post','1-1',NULL,'Root','complete','visible',?)""", (post,))
            candidates = archive_candidates(store)
            self.assertTrue(candidates['ian:comment:1-2']['complete'])
            self.assertTrue(candidates['ian:reply:2-1']['complete'])
            store.db.execute("UPDATE context SET body_status='truncated' WHERE kind='comment'")
            self.assertFalse(archive_candidates(store)['ian:reply:2-1']['complete'])

    def test_batch_reuses_old_reply_and_still_saves_new_reply(self):
        with closing(Store(':memory:', HOSTS)) as store:
            common = dict(member='ian', kind='comment', author_id=MEMBERS['ian'][1], body='Same fictional body',
                          day='2026-12-05', offset_minutes=480, instant='2026-12-05T10:00:00+08:00',
                          url='https://weverse.io/hearts2hearts/artist/1-1/comment/1-2', parent_text='Parent')
            save(store, {**common, 'independent_reply_id':'2-1'}, cloud=True)
            rows = [dict(member=m, kind=k, inserted=0, updated=0, duplicate=0, skipped=0, errors=0,
                         result='duplicate' if (m,k)==('ian','comment') else 'not_selected') for m,k in LISTS]
            report = {'rows':rows, 'records':[{**common, 'independent_reply_id':'2-1', 'archive_reuse':True},
                                               {**common, 'independent_reply_id':'2-2', 'card_preview':True}],
                      'batches':[dict(member='ian', kind='comment', count=2, head='reply:2-1', reason='checkpoint')]}
            state, result = apply_batches(store, report)
            self.assertEqual(state, 'complete')
            self.assertEqual(result[1][:3], (1, 0, 1))
            self.assertEqual([row[0] for row in store.db.execute("SELECT platform_event_id FROM events ORDER BY platform_event_id")],
                             ['2-1','2-2'])


if __name__ == '__main__':
    unittest.main()
