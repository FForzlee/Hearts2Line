"""Fictional SQLite fixture for browser-only offline acceptance tests."""
from contextlib import closing
import json
import sys

from hearts2line_archive import HOSTS
from hearts2line_cloud_sync import archive_candidates
from hearts2line_data import Store
from hearts2line_sync import save

action, path = sys.argv[1:]
data = json.load(sys.stdin)
with closing(Store(path, HOSTS)) as store:
    if action == 'save':
        for record in data:
            if not record.get('archive_reuse'):
                save(store, {'member': 'ian', 'kind': 'comment', **record}, cloud=True)
        store.db.execute("""INSERT OR REPLACE INTO context VALUES
            ('weverse','hearts2hearts','post','1-1',NULL,'Fictional root','complete','visible',
             'https://weverse.io/hearts2hearts/artist/1-1')""")
        store.db.commit()
        result = True
    elif action == 'archive':
        result = archive_candidates(store)
    elif action == 'incomplete':
        store.db.execute("UPDATE context SET body_status='truncated' WHERE kind='comment'")
        store.db.commit()
        result = True
    elif action == 'body':
        result = store.db.execute("SELECT body_text FROM events WHERE kind='reply' AND platform_event_id='2-1'").fetchone()[0]
    else:
        result = [list(row) for row in store.db.execute("SELECT kind,platform_event_id FROM events ORDER BY platform_event_id")]
    print(json.dumps(result))
