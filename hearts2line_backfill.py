"""Transactional SQLite v2 bridge for the bounded activity interval."""

import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sys

from hearts2line_data import Checkpoint, Page, Store, UTC
from hearts2line_sync import HOST, MEMBERS, account_scope, confirmed_or_pending, official_route

LISTS = {"post": "phase2b-posts", "comment": "phase2b-comments"}


def encoded(cursor):
    return json.dumps(cursor, ensure_ascii=True, sort_keys=True) if cursor is not None else None


def state(store, scope, kind):
    row = store.checkpoint(scope, list_key=LISTS[kind])
    return {
        "cursor": json.loads(row["cursor"]) if row and row["cursor"] else None,
        "gaps": json.loads(row["gap"]) if row and row["gap"] else {},
        "last_error": row["last_error"] if row else None,
        "last_success": row["last_success_utc"] if row else None,
    }


def check_route(url, kind):
    origin, _, comment = official_route(url)
    if (kind == "comment") != (comment is not None) or kind == "post" and origin != "artist":
        raise ValueError("Boundary URL does not match activity type")


def save_batch(store, payload):
    member, kind = payload["member"], payload["kind"]
    scope = account_scope(member)
    name, member_id = MEMBERS[member]
    list_key = LISTS[kind]
    if payload.get("pause"):
        store.put_member(scope, name, platform_member_id=member_id)
        store.import_page(scope, Page(checkpoint=Checkpoint(
            last_error=payload["pause"],
        )), list_key=list_key)
        return {"paused": payload["pause"]}

    records = payload["records"]
    cursor = payload["cursor"]
    for key in ("head", "edge"):
        check_route(cursor[key], kind)
    if not re.fullmatch(r"[a-f0-9]{64}", cursor["hint"]) or cursor["phase"] not in (1, 2):
        raise ValueError("Malformed bounded checkpoint")
    if not records or len({record["url"] for record in records}) != len(records):
        raise ValueError("A committed batch must contain unique verified records")
    if cursor["edge"] != records[-1]["url"]:
        raise ValueError("The edge must be the last verified event in this batch")
    events = tuple(confirmed_or_pending(store, record, scope, kind, member, member_id)
                   for record in records)
    observed_gaps = state(store, scope, kind)["gaps"]
    stored_gaps = {key: observed_gaps[key] for key in ("first", "second") if key in observed_gaps}
    stored_gaps["first" if cursor["phase"] == 1 else "second"] = payload["gaps"]
    checkpoint = Checkpoint(
        last_success=datetime.now(UTC), cursor=encoded(cursor), backfill_status="partial",
        gap=encoded(stored_gaps),
    )
    store.put_member(scope, name, platform_member_id=member_id)
    result = store.import_page(scope, Page(events, checkpoint=checkpoint), list_key=list_key,
                               expected_cursor=encoded(payload["expected"]))
    return {"inserted": result.inserted, "edited": result.updated,
            "duplicate": len(events) - result.inserted - result.updated}


def inventory(store):
    return [dict(member=row[0], kind=row[1], id=row[2], url=row[3], day=row[4]) for row in
            store.db.execute("""SELECT member_key, kind, platform_event_id, official_url, observed_date
              FROM events WHERE source = 'weverse' AND community = 'hearts2hearts'
                AND platform_event_id IS NOT NULL ORDER BY member_key, kind, platform_event_id""")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("state", "commit", "inventory"))
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    args.database.parent.mkdir(parents=True, exist_ok=True)
    with closing(Store(args.database, {"weverse": HOST})) as store:
        if args.action == "inventory":
            result = inventory(store)
        else:
            request = json.load(sys.stdin)
            result = (state(store, account_scope(request["member"]), request["kind"])
                      if args.action == "state" else save_batch(store, request))
    print(json.dumps(result))


if __name__ == "__main__":
    main()

