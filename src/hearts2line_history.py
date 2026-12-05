"""Independent transactional checkpoints for the comment history pilot."""
from contextlib import closing
from datetime import datetime
import argparse
import json
import sys

from hearts2line_backfill import check_route, encoded
from hearts2line_data import Checkpoint, Page, Store, UTC, WINDOW_START, utc_text
from hearts2line_sync import HOST, MEMBERS, account_scope, confirmed_or_pending

LIST = "phase2c-history-comments"


def history_state(store, member="stella"):
    row = store.checkpoint(account_scope(member), list_key=LIST)
    return {"cursor": json.loads(row["cursor"]) if row and row["cursor"] else None}


def save_history(store, request):
    member = request.get("member", "stella")
    scope = account_scope(member)
    name, platform_id = MEMBERS[member]
    cursor = request["cursor"]
    for field in ("head", "edge"):
        check_route(cursor[field], "comment")
    proof = cursor.get("proof")
    if cursor["complete"] != (proof == "confirmed_end_and_date"):
        raise ValueError("Unverified completion")
    records = request["records"]
    if len({record["url"] for record in records}) != len(records):
        raise ValueError("Duplicate identity in batch")
    events = tuple(confirmed_or_pending(store, record, scope, "comment", member, platform_id)
                   for record in records)
    for event in events:
        start = event.publication.stored_fields()[4]
        if start is None or start < utc_text(WINDOW_START):
            raise ValueError("Event is outside the confirmed history window")
    store.put_member(scope, name, platform_member_id=platform_id)
    checkpoint = Checkpoint(last_success=datetime.now(UTC), cursor=encoded(cursor),
                            backfill_status="complete" if cursor["complete"] else "partial",
                            gap=encoded(cursor["gaps"]))
    result = store.import_page(scope, Page(events, checkpoint=checkpoint), list_key=LIST,
                               expected_cursor=encoded(request["expected"]))
    return {"inserted": result.inserted, "edited": result.updated,
            "duplicate": len(events) - result.inserted - result.updated}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("state", "commit"))
    parser.add_argument("--database", required=True)
    command = parser.parse_args()
    request = json.load(sys.stdin)
    with closing(Store(command.database, {"weverse": HOST})) as store:
        result = history_state(store, request.get("member", "stella")) if command.action == "state" else save_history(store, request)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
