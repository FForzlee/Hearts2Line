"""SQLite bridge for the rendered first-page activity reader."""

import argparse
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from hearts2line_data import Body, Checkpoint, Context, Event, Media, Page, Publication, Scope, Store, UTC

HOST = "weverse.io"
COMMUNITY = "hearts2hearts"
MEMBERS = {
    "ian": ("Ian", "323e5fb7513e03f04089ed74409c5ba3"),
}
ROUTE = re.compile(r"/hearts2hearts/(artist|fanpost)/([0-9]+-[0-9]+)(?:/comment/([0-9]+-[0-9]+))?")
LIST_KEYS = {"post": "phase2a-posts", "comment": "phase2a-comments", "reply": "phase2a-reply-review"}
PAUSES = {"login_required", "post_password", "account_verification", "rate_limited",
          "access_restricted", "community_members_only", "unavailable", "page_loading", "page_mismatch", "author_mismatch",
          "body_not_found", "date_unverified", "list_unrecognized", "local_write_failed"}


def official_route(url):
    parts = urlsplit(url)
    match = ROUTE.fullmatch(parts.path)
    if (parts.scheme != "https" or parts.netloc != HOST or not match
            or parts.query or parts.fragment or url != parts.geturl()):
        raise ValueError("Expected a clean official Hearts2Hearts post or comment URL")
    return match.groups()


def account_scope(member):
    if member not in MEMBERS:
        raise ValueError("Unknown project member")
    return Scope("weverse", COMMUNITY, member)


def save(store, record, *, cloud=False):
    member, kind = (record[key] for key in ("member", "kind"))
    scope = account_scope(member)
    name, platform_id = MEMBERS[member]
    if kind not in LIST_KEYS:
        raise ValueError("Unknown activity type")
    list_key = LIST_KEYS[kind]

    if "pause" in record:
        reason = record["pause"]
        if reason not in PAUSES:
            raise ValueError("Unknown pause reason")
        store.put_member(scope, name, platform_member_id=platform_id)
        store.import_page(scope, Page(checkpoint=Checkpoint(last_error=reason)), list_key=list_key)
        return {"paused": reason}

    event = confirmed_or_pending(store, record, scope, kind, member, platform_id)
    if not cloud or not store.db.execute(
        "SELECT 1 FROM members WHERE (source, community, member_key) = (?, ?, ?)", scope.values
    ).fetchone():
        store.put_member(scope, name, platform_member_id=platform_id)
    checkpoint = Checkpoint(last_success=datetime.now(UTC)) if kind != "reply" else None
    context = ()
    if event.kind == "reply" and record.get("parent_text"):
        context = (Context("comment", event.parent_comment_ref, event.root_post_ref,
                           Body("truncated" if record.get("card_preview") else "complete", record["parent_text"]), "visible", event.official_url),)
    elif event.kind == "comment" and record.get("root_preview"):
        context = (Context("post", event.root_post_ref, body=Body("truncated", record["root_preview"]),
                           visibility="visible", official_url=event.official_url.rsplit("/comment/", 1)[0]),)
    def saved_context(item):
        return store.db.execute(
            "SELECT * FROM context WHERE (source, community, kind, platform_event_id) = (?, ?, ?, ?)",
            (scope.source, scope.community, item.kind, item.platform_event_id),
        ).fetchone()

    before = tuple(map(saved_context, context)) if cloud else ()
    result = store.import_page(scope, Page((event,), context, checkpoint), list_key=list_key)
    changed = before != tuple(map(saved_context, context)) if cloud else False
    return {"inserted": result.inserted, "updated": int(result.updated or (changed and not result.inserted))}


def confirmed_or_pending(store, record, scope, kind, member, platform_id):
    url = record["url"]
    card_key = record.get("card_key")
    if card_key is not None and (kind != "comment" or not isinstance(card_key, str)
                                 or not re.fullmatch(r"[a-f0-9]{64}(?:\.[1-9][0-9]*)?", card_key)):
        raise ValueError("Invalid profile card identity")
    origin_type, post_id, comment_id = official_route(url) if url or not card_key else (None, None, None)
    if kind == "post" and (origin_type != "artist" or comment_id is not None):
        raise ValueError("Expected an Artist post")
    if kind != "post" and comment_id is None and not card_key:
        raise ValueError("Expected an official comment page")

    observation_key = None
    media = None
    event_id = post_id if kind == "post" else comment_id
    if kind == "reply":
        key = record.get("review_key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
            raise ValueError("Each reply needs its own local review key")
        observation_key = f"phase2a-reply:{member}:{key}"
        previous = store.db.execute(
            """SELECT e.root_post_ref, e.parent_comment_ref FROM event_observations o
               JOIN events e ON e.id = o.event_id
               WHERE o.source = ? AND o.community = ? AND o.observation_key = ?""",
            (scope.source, scope.community, observation_key),
        ).fetchone()
        if previous is not None and tuple(previous) != (post_id, comment_id):
            raise ValueError("Review key is already associated with another thread")
        event_id = None
        content = Body()
        publication = Publication()
    else:
        if record.get("author_id") != platform_id:
            raise ValueError("Author evidence does not match the member")
        if kind == "comment":
            reply_id = record.get("independent_reply_id")
            independent_comment_id = record.get("independent_comment_id")
            if reply_id is not None:
                if (not isinstance(reply_id, str) or not re.fullmatch(r"[0-9]+-[0-9]+", reply_id)
                        or not comment_id or reply_id == comment_id or independent_comment_id is not None):
                    raise ValueError("Invalid independent reply identity")
                kind, event_id = "reply", reply_id
            elif independent_comment_id is not None:
                if not comment_id or independent_comment_id != comment_id:
                    raise ValueError("Independent level-one comment identity does not match the URL")
            elif card_key:
                kind, event_id = "reply", None
            else:
                raise ValueError("Missing independent level-one comment identity")
        if card_key:
            observation_key = f"profile-card:{member}:{card_key}"
        body = record.get("body")
        locked = kind == "post" and record.get("password_post") is True
        if "media_kinds" in record:
            kinds = record["media_kinds"]
            if (kind != "post" or locked or not isinstance(kinds, list) or not kinds
                    or any(item not in ("photo", "video") for item in kinds)):
                raise ValueError("Invalid rendered post media")
            media = tuple(Media(item, url) for item in dict.fromkeys(kinds))
        if locked:
            content = Body()
        elif body == "" and media:
            content = Body("empty", "")
        elif isinstance(body, str) and body.strip():
            content = Body("truncated" if record.get("card_preview") else "complete", body)
        else:
            raise ValueError("Missing rendered body")
        day = date.fromisoformat(record["day"])
        offset = record.get("offset_minutes")
        instant = datetime.fromisoformat(record["instant"]) if record.get("instant") else None
        if offset is None and instant is None:
            raise ValueError("Missing time zone evidence")
        publication = Publication(instant=instant, observed_date=day, offset_minutes=offset)
        publication.stored_fields()

    return Event(
        kind, event_id,
        observation_key=observation_key, publication=publication,
        body=content, visibility="restricted" if kind == "post" and record.get("password_post") is True else "visible", official_url=url,
        root_post_ref=None if kind == "post" else post_id,
        parent_comment_ref=(observation_key if card_key and event_id is None else comment_id) if kind == "reply" else None,
        media=media,
        observation_ambiguous=record.get("card_ambiguous") is True,
    )


def history(store):
    confirmed = [
        dict(member=row["member_key"], kind=row["kind"], day=row["observed_date"],
             body_available=bool(row["body_text"]), root=row["root_post_ref"], url=row["official_url"])
        for row in store.timeline(member_key="ian", limit=100) if row["source"] == "weverse" and row["community"] == COMMUNITY
    ]
    pending = [
        dict(member=row["member_key"], parent=row["parent_comment_ref"], thread_url=row["official_url"])
        for row in store.pending() if row["member_key"] == "ian" and row["source"] == "weverse" and row["kind"] == "reply"
    ]
    return {"confirmed": confirmed, "pending": pending}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("save", "history", "read"))
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "read":
        if not args.database.is_file():
            print("此数据目录还没有已保存的历史。")
            return
        with closing(Store(args.database, {"weverse": HOST}, read_only=True)) as store:
            rows = store.timeline(member_key="ian", source="weverse", community=COMMUNITY, subscribed_only=False, limit=100)
            for row in rows:
                day = row["observed_date"] or row["published_at_utc"] or ""
                body = row["body_text"] or "〔无可显示正文〕"
                print(f'{row["member_key"]} · {row["kind"]} · {day}\n{body}\n')
            if not rows:
                print("当前数据库暂无窗口内已确认的动态。")
        return
    args.database.parent.mkdir(parents=True, exist_ok=True)
    with closing(Store(args.database, {"weverse": HOST})) as store:
        result = save(store, json.load(sys.stdin)) if args.action == "save" else history(store)
    print(json.dumps(result))


if __name__ == "__main__":
    main()

