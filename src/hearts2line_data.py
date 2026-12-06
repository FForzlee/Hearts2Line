"""Offline storage and the source-page contract for Hearts2Line."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import re
import sqlite3
from typing import Literal, Protocol
from urllib.parse import urlsplit


SCHEMA_VERSION = 2
DEFAULT_LIST = "default"
LEGACY_LIST = "legacy"
UTC = timezone.utc
SINGAPORE = timezone(timedelta(hours=8))
WINDOW_START = datetime(2026, 12, 1, tzinfo=SINGAPORE)
Kind = Literal["post", "comment", "reply"]
Visibility = Literal["visible", "unknown", "login_required", "restricted", "missing", "network_error"]
PUBLICATION_FIELDS = (
    "published_at_utc", "observed_date", "observed_offset_minutes", "date_precision",
    "earliest_utc", "latest_exclusive_utc",
)
PROFILE_OBSERVATION = re.compile(r"profile-card:[a-z0-9_-]+:[a-f0-9]{64}(?:\.[1-9][0-9]*)?")


_NO_CURSOR_CHECK = object()


def utc_text(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("Timestamp requires a confirmed timezone")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Publication:
    """A confirmed instant or the observed calendar day and its known UTC offset."""

    instant: datetime | None = None
    observed_date: date | None = None
    offset_minutes: int | None = None

    def stored_fields(self):
        exact = utc_text(self.instant)
        if self.observed_date is not None and type(self.observed_date) is not date:
            raise ValueError("An observed date must contain a calendar day only")
        day = self.observed_date.isoformat() if self.observed_date is not None else None
        offset = self.offset_minutes
        if offset is not None and (
            day is None or type(offset) is not int or not -1440 < offset < 1440
        ):
            raise ValueError("A date offset requires an observed date and a valid UTC offset")
        if exact is not None:
            return exact, day, offset, "instant", exact, None
        if day is not None and offset is not None:
            zone = timezone(timedelta(minutes=offset))
            start = datetime.combine(self.observed_date, time.min, zone)
            return None, day, offset, "day", utc_text(start), utc_text(start + timedelta(days=1))
        return None, day, None, "day" if day is not None else "unknown", None, None


@dataclass(frozen=True)
class Body:
    """Plain text supplied by the caller, with its observed completeness."""

    status: Literal["complete", "truncated", "empty", "unknown"] = "unknown"
    text: str | None = None

    def __post_init__(self):
        if self.status in ("complete", "truncated") and (
            not isinstance(self.text, str) or not self.text
        ):
            raise ValueError("Visible text requires a nonempty string")
        if self.status == "empty" and self.text != "":
            raise ValueError("Confirmed empty text must be an empty string")
        if self.status == "unknown" and self.text is not None:
            raise ValueError("Unknown text must be null")

    def merged_fields(self, existing):
        if existing is not None and (
            self.status == "unknown"
            or self.status == "truncated" and existing["body_status"] in ("complete", "empty")
        ):
            return existing["body_text"], existing["body_status"]
        return self.text, self.status


@dataclass(frozen=True)
class Scope:
    source: str
    community: str
    member_key: str

    @property
    def values(self):
        return self.source, self.community, self.member_key


@dataclass(frozen=True)
class Media:
    kind: Literal["photo", "video"] | None = None
    page_url: str | None = None
    quantity: int | None = None
    quantity_conflict: bool = False


@dataclass(frozen=True)
class Event:
    kind: Kind
    platform_event_id: str | None = None
    # Supplied by the caller for replay, independently of any event metadata.
    observation_key: str | None = None
    publication: Publication = Publication()
    body: Body = Body()
    visibility: Visibility = "unknown"
    official_url: str | None = None
    root_post_ref: str | None = None
    parent_comment_ref: str | None = None
    media: tuple[Media, ...] | None = None
    observation_ambiguous: bool = False


@dataclass(frozen=True)
class Context:
    kind: Literal["post", "comment"]
    platform_event_id: str
    root_post_ref: str | None = None
    body: Body = Body()
    visibility: Visibility = "unknown"
    official_url: str | None = None


@dataclass(frozen=True)
class Checkpoint:
    """A list progress snapshot, or an error observation when last_error is set."""

    last_success: datetime | None = None
    cursor: str | None = None
    checked_through: datetime | None = None
    backfill_status: Literal["unknown", "partial", "complete"] = "unknown"
    gap: str | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class Page:
    events: tuple[Event, ...] = ()
    context: tuple[Context, ...] = ()
    checkpoint: Checkpoint | None = None


class PageSource(Protocol):
    def read_page(self, scope: Scope, cursor: str | None, *, list_key: str) -> Page: ...


@dataclass(frozen=True)
class ImportResult:
    inserted: int
    updated: int


class Store:
    """One local SQLite connection. Source hosts must be supplied by the caller."""

    def __init__(self, path: str | Path, source_hosts: dict[str, str], *, read_only: bool = False,
                 check_same_thread: bool = True):
        self.source_hosts = dict(source_hosts)
        database = Path(path).resolve().as_uri() + "?mode=ro" if read_only else path
        self.db = sqlite3.connect(database, isolation_level=None, uri=read_only,
                                  check_same_thread=check_same_thread)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            if path == ":memory:":
                self.db.execute("PRAGMA temp_store = MEMORY")
            if read_only:
                self.db.execute("PRAGMA query_only = ON")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (1, SCHEMA_VERSION):
                    raise ValueError(f"Unsupported Hearts2Line database version: {version}")
            else:
                self._initialize()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def _write(self):
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            yield

    def _initialize(self):
        with self._write():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return
            if version == 0 and not self.db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone():
                self._apply_schema("hearts2line_schema.sql")
                version = 1
            if version != 1:
                raise ValueError(f"Unsupported Hearts2Line database version: {version}")
            self._apply_schema("hearts2line_migrate_v2.sql")
            self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _apply_schema(self, filename: str):
        schema = Path(__file__).with_name(filename).read_text(encoding="utf-8")
        statement = ""
        for line in schema.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                self.db.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError("Incomplete Hearts2Line schema")

    def put_member(self, scope: Scope, display_name: str, *,
                   platform_member_id: str | None = None, subscribed: bool = True):
        with self._write():
            self.db.execute(
                """INSERT INTO members VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (source, community, member_key) DO UPDATE SET
                       display_name = excluded.display_name,
                       platform_member_id = coalesce(excluded.platform_member_id,
                                                     members.platform_member_id),
                       subscribed = excluded.subscribed""",
                (*scope.values, display_name, platform_member_id, subscribed),
            )

    def _page_url(self, scope: Scope, url: str | None):
        if url is None:
            return None
        parts = urlsplit(url)
        host = self.source_hosts.get(scope.source)
        prefix = rf"/{re.escape(scope.community)}"
        root = rf"{prefix}/(?:artist|fanpost|media|live)/[A-Za-z0-9_-]+"
        comment = rf"{prefix}/(?:artist|fanpost)/[0-9]+-[0-9]+/comment/[0-9]+-[0-9]+"
        page_pattern = rf"(?:{root}|{comment})"
        if (
            not host or parts.scheme != "https" or parts.netloc != host
            or not re.fullmatch(page_pattern, parts.path) or url != parts.geturl()
            or parts.query or parts.fragment
        ):
            raise ValueError("Link must be a clean HTTPS page on the configured source")
        return url

    def import_page(self, scope: Scope, page: Page, *, list_key: str = DEFAULT_LIST,
                    seen_at: datetime | None = None, expected_cursor=_NO_CURSOR_CHECK):
        if not isinstance(list_key, str) or not list_key.strip() or list_key == LEGACY_LIST:
            raise ValueError("Use a nonempty activity list key other than the reserved legacy range")
        seen = utc_text(seen_at if seen_at is not None else datetime.now(UTC))
        inserted = updated = 0
        with self._write():
            if not self.db.execute(
                "SELECT 1 FROM members WHERE (source, community, member_key) = (?, ?, ?)",
                scope.values,
            ).fetchone():
                raise ValueError("Import scope requires a registered local member")
            if expected_cursor is not _NO_CURSOR_CHECK:
                current = self.checkpoint(scope, list_key=list_key)
                if (current["cursor"] if current else None) != expected_cursor:
                    raise ValueError("Checkpoint moved before the batch could commit")
            for event in page.events:
                created, changed = self._put_event(scope, event, seen)
                inserted += created
                updated += changed
            for item in page.context:
                self._put_context(scope, item)
            if page.checkpoint is not None:
                self._put_checkpoint(scope, list_key, page.checkpoint)
        return ImportResult(inserted, updated)

    def _put_event(self, scope: Scope, event: Event, seen: str):
        platform_id, observation_key = event.platform_event_id, event.observation_key
        if not platform_id and not observation_key:
            raise ValueError("Supply a confirmed event ID or a local observation key")
        if platform_id == "" or observation_key == "":
            raise ValueError("An identity cannot be empty")
        namespace = scope.values[:2]
        existing = self.db.execute(
            """SELECT * FROM events WHERE (source, community, kind, platform_event_id)
               = (?, ?, ?, ?)""",
            (*namespace, event.kind, platform_id),
        ).fetchone()
        observed = self.db.execute(
            """SELECT e.* FROM event_observations o JOIN events e ON e.id = o.event_id
               WHERE (o.source, o.community, o.observation_key) = (?, ?, ?)""",
            (*namespace, observation_key),
        ).fetchone()
        profile_card = observation_key is not None and PROFILE_OBSERVATION.fullmatch(observation_key)
        if profile_card and observed is not None and observed["member_key"] == scope.member_key:
            bound = observed["platform_event_id"]
            if platform_id is None and bound is not None:
                # A fallback replay can still be labelled as a reply after promotion.
                return False, False
            if platform_id is not None and (
                (bound is not None and (bound, observed["kind"]) != (platform_id, event.kind))
                or (observed["official_url"] and observed["official_url"] != event.official_url)
            ):
                event = replace(event, observation_key=None)
                observation_key, observed = None, None
        if profile_card and platform_id is not None and observation_key is not None:
            # Occurrence numbers preserve cards within a scan and can shift between scans.
            base = observation_key.split(".", 1)[0]
            if event.observation_ambiguous or base != observation_key or self.db.execute(
                """SELECT 1 FROM event_observations WHERE (source, community) = (?, ?)
                   AND observation_key GLOB ? LIMIT 1""", (*namespace, base + ".*"),
            ).fetchone():
                event = replace(event, observation_key=None)
                observation_key, observed = None, None
        promoting_card = (
            profile_card and observed is not None and observed["platform_event_id"] is None
            and observed["kind"] == "reply" and event.kind == "comment" and platform_id is not None
        )
        for row in (existing, observed):
            if row is not None and (
                (row["kind"] != event.kind and not (promoting_card and row is observed))
                or row["member_key"] != scope.member_key
            ):
                raise ValueError("An event identity already belongs to another type or member")
        if observed is not None and platform_id is not None and (
            observed["platform_event_id"] not in (None, platform_id)
        ):
            raise ValueError("Observation already bound to a different confirmed ID")
        if platform_id is None and observed is not None and observed["platform_event_id"] is not None:
            return False, False
        previous = existing or observed
        duplicate = existing is not None and observed is not None and existing["id"] != observed["id"]
        baseline = self._merge_event_records(existing, observed) if duplicate else previous
        fields = self._event_fields(scope, event, seen, baseline)
        if previous is None:
            placeholders = ", ".join("?" for _ in fields)
            cursor = self.db.execute(
                f"INSERT INTO events ({', '.join(fields)}) VALUES ({placeholders})",
                tuple(fields.values()),
            )
            self._bind_observation(namespace, observation_key, cursor.lastrowid)
            self._put_media(scope, cursor.lastrowid, event.media, fields["official_url"])
            return True, False

        event_id = previous["id"]
        # A confirmed event seen through an observation key can receive partial media lists.
        media_changed = self._put_media(
            scope, event_id, event.media, fields["official_url"],
            keep_existing=fields["platform_event_id"] is not None and fields["observation_key"] is not None,
            merge_from=observed["id"] if duplicate else None,
        )
        if duplicate:
            self.db.execute(
                "UPDATE event_observations SET event_id = ? WHERE event_id = ?",
                (event_id, observed["id"]),
            )
            self.db.execute("DELETE FROM events WHERE id = ?", (observed["id"],))
        alias_added = self._bind_observation(namespace, observation_key, event_id)
        changes = {key: value for key, value in fields.items() if value != previous[key]}
        if changes:
            assignments = ", ".join(f"{name} = ?" for name in changes)
            self.db.execute(
                f"UPDATE events SET {assignments} WHERE id = ?", (*changes.values(), event_id)
            )
        if profile_card and observed is not None:
            self._prune_profile_quote(namespace, observed["parent_comment_ref"], fields["parent_comment_ref"])
        return False, bool(duplicate or alias_added or changes or media_changed)

    def _prune_profile_quote(self, namespace, previous, current):
        if previous != current and previous and PROFILE_OBSERVATION.fullmatch(previous):
            self.db.execute(
                """DELETE FROM context AS c WHERE (source, community, kind, platform_event_id) = (?, ?, 'comment', ?)
                   AND NOT EXISTS (SELECT 1 FROM events AS e WHERE (e.source, e.community, e.parent_comment_ref)
                                   = (c.source, c.community, c.platform_event_id))""", (*namespace, previous),
            )

    def _bind_observation(self, namespace, observation_key: str | None, event_id: int):
        if observation_key is None:
            return False
        return self.db.execute(
            """INSERT INTO event_observations VALUES (?, ?, ?, ?)
               ON CONFLICT (source, community, observation_key) DO NOTHING""",
            (*namespace, observation_key, event_id),
        ).rowcount == 1

    @staticmethod
    def _merge_publication(preferred, fallback):
        def precision(fields):
            exact, day, _, _, start, _ = fields
            return 3 if exact else 2 if start else 1 if day else 0

        if precision(fallback) > precision(preferred):
            preferred, fallback = fallback, preferred
        exact, day, offset, *bounds = preferred
        _, other_day, other_offset, *_ = fallback
        if day is None or day == other_day and offset is None:
            day, offset = other_day, other_offset
        return (exact, day, offset, *bounds)

    def _merge_event_records(self, confirmed, observation):
        merged = dict(confirmed)
        dates = self._merge_publication(
            tuple(confirmed[key] for key in PUBLICATION_FIELDS),
            tuple(observation[key] for key in PUBLICATION_FIELDS),
        )
        merged.update(zip(PUBLICATION_FIELDS, dates))
        merged["first_seen_at"] = min(confirmed["first_seen_at"], observation["first_seen_at"])
        body = Body(confirmed["body_status"], confirmed["body_text"])
        merged["body_text"], merged["body_status"] = body.merged_fields(observation)
        if merged["visibility"] == "unknown":
            merged["visibility"] = observation["visibility"]
        for key in ("observation_key", "official_url", "root_post_ref", "parent_comment_ref"):
            if merged[key] is None:
                merged[key] = observation[key]
        return merged

    def _event_fields(self, scope: Scope, event: Event, seen: str, previous):
        dates = event.publication.stored_fields()
        visibility = event.visibility
        observation_key = event.observation_key
        if previous is not None:
            dates = self._merge_publication(dates, tuple(previous[key] for key in PUBLICATION_FIELDS))
            if visibility == "unknown":
                visibility = previous["visibility"]
            observation_key = previous["observation_key"] or observation_key
        text, status = event.body.merged_fields(previous)
        fields = dict(zip(PUBLICATION_FIELDS, dates))
        fields.update(
            source=scope.source, community=scope.community, member_key=scope.member_key,
            kind=event.kind, first_seen_at=seen if previous is None else previous["first_seen_at"],
            body_text=text, body_status=status, visibility=visibility,
        )
        optional = {
            "platform_event_id": event.platform_event_id,
            "observation_key": observation_key,
            "official_url": self._page_url(scope, event.official_url),
            "root_post_ref": event.root_post_ref,
            "parent_comment_ref": event.parent_comment_ref,
        }
        for key, value in optional.items():
            fields[key] = previous[key] if previous is not None and value is None else value
        if event.kind != "reply" and event.parent_comment_ref is None:
            fields["parent_comment_ref"] = None
        return fields

    def _put_context(self, scope: Scope, item: Context):
        if not item.platform_event_id:
            raise ValueError("Context requires a confirmed reference")
        url = self._page_url(scope, item.official_url)
        column = {"post": "root_post_ref", "comment": "parent_comment_ref"}[item.kind]
        namespace = scope.values[:2]
        if not self.db.execute(
            f"SELECT 1 FROM events WHERE source = ? AND community = ? AND {column} = ?",
            (*namespace, item.platform_event_id),
        ).fetchone():
            return
        key = (*namespace, item.kind, item.platform_event_id)
        previous = self.db.execute(
            "SELECT * FROM context WHERE (source, community, kind, platform_event_id) = (?, ?, ?, ?)",
            key,
        ).fetchone()
        text, status = item.body.merged_fields(previous)
        self.db.execute(
            """INSERT INTO context VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT DO UPDATE SET
                   root_post_ref = coalesce(excluded.root_post_ref, context.root_post_ref),
                   body_text = excluded.body_text, body_status = excluded.body_status,
                   visibility = excluded.visibility,
                   official_url = coalesce(excluded.official_url, context.official_url)""",
            (*key, item.root_post_ref, text, status, item.visibility, url),
        )

    def _put_checkpoint(self, scope: Scope, list_key: str, checkpoint: Checkpoint):
        key = (*scope.values, list_key)
        if checkpoint.last_error is not None:
            self.db.execute(
                """INSERT INTO sync_state (source, community, member_key, list_key,
                                          backfill_status, gap, last_error)
                   VALUES (?, ?, ?, ?, 'unknown', ?, ?)
                   ON CONFLICT DO UPDATE SET gap = coalesce(excluded.gap, sync_state.gap),
                                             last_error = excluded.last_error""",
                (*key, checkpoint.gap, checkpoint.last_error),
            )
            return
        self.db.execute(
            """INSERT INTO sync_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT DO UPDATE SET last_success_utc = excluded.last_success_utc,
                   cursor = excluded.cursor, checked_through_utc = excluded.checked_through_utc,
                   backfill_status = excluded.backfill_status, gap = excluded.gap,
                   last_error = excluded.last_error""",
            (*key, utc_text(checkpoint.last_success), checkpoint.cursor,
             utc_text(checkpoint.checked_through), checkpoint.backfill_status,
             checkpoint.gap, checkpoint.last_error),
        )

    def checkpoint(self, scope: Scope, *, list_key: str = DEFAULT_LIST):
        return self.db.execute(
            "SELECT * FROM sync_state WHERE (source, community, member_key, list_key) = (?, ?, ?, ?)",
            (*scope.values, list_key),
        ).fetchone()

    def _media_rows(self, event_id: int):
        return self.db.execute(
            "SELECT * FROM media_links WHERE event_id = ? ORDER BY position", (event_id,)
        ).fetchall()

    def _put_media(self, scope: Scope, event_id: int, media, fallback_url: str | None, *,
                   keep_existing: bool = False, merge_from: int | None = None):
        if media is None and merge_from is None:
            return False
        old_rows = self._media_rows(event_id)
        previous = {
            (row["kind"], row["page_url"]): (row["quantity"], row["quantity_conflict"])
            for row in old_rows
        }
        entries = previous.copy() if keep_existing else {}
        transferred = () if merge_from is None else tuple(
            Media(row["kind"], row["page_url"], row["quantity"], bool(row["quantity_conflict"]))
            for row in self._media_rows(merge_from)
        )
        for item in (*transferred, *(media or ())):
            if item.quantity is not None and (type(item.quantity) is not int or item.quantity < 1):
                raise ValueError("A confirmed media quantity must be a positive integer")
            url = self._page_url(scope, item.page_url) or fallback_url
            if url is None:
                continue
            key = item.kind, url
            known, conflict = entries.get(key, previous.get(key, (None, 0)))
            quantity = known if item.quantity is None else item.quantity
            disagree = known is not None and quantity != known
            conflict = int(conflict or item.quantity_conflict or disagree)
            entries[key] = (None if conflict else quantity, conflict)

        rows = [(event_id, *key, *value, pos) for pos, (key, value) in enumerate(entries.items())]
        if rows == [tuple(row) for row in old_rows]:
            return False
        self.db.execute("DELETE FROM media_links WHERE event_id = ?", (event_id,))
        self.db.executemany("INSERT INTO media_links VALUES (?, ?, ?, ?, ?, ?)", rows)
        return True

    def media_entries(self, event_id: int):
        pages = {}
        for row in self._media_rows(event_id):
            pages.setdefault(row["page_url"], {})[row["kind"]] = row["quantity"]
        links = []
        for url, kinds in pages.items():
            if "photo" in kinds and "video" in kinds:
                label = "在 Weverse 查看照片和视频"
            elif "photo" in kinds:
                count = kinds["photo"]
                label = f"在 Weverse 查看 {count} 张照片" if count is not None else "在 Weverse 查看照片"
            elif "video" in kinds:
                count = kinds["video"]
                label = f"在 Weverse 查看 {count} 段视频" if count is not None else "在 Weverse 查看视频"
            else:
                label = "查看原帖"
            links.append((label, url))
        return links

    def timeline(self, *, since: datetime = WINDOW_START, until: datetime | None = None,
                 member_key: str | None = None, kind: Kind | None = None,
                 query: str = "", limit: int = 50, offset: int = 0,
                 source: str | None = None, community: str | None = None,
                 subscribed_only: bool = True):
        if type(limit) is not int or limit < 1 or type(offset) is not int or offset < 0:
            raise ValueError("Invalid timeline pagination")
        clause, params = self._timeline_selection(since, until, member_key, kind, query,
                                                  source, community, subscribed_only)
        return self.db.execute(
            f"""SELECT e.*, m.display_name {clause}
                ORDER BY e.earliest_utc DESC, e.id DESC LIMIT :limit OFFSET :offset""",
            dict(params, limit=limit, offset=offset),
        ).fetchall()

    def timeline_count(self, *, since: datetime = WINDOW_START, until: datetime | None = None,
                       member_key: str | None = None, kind: Kind | None = None,
                       query: str = "", source: str | None = None, community: str | None = None,
                       subscribed_only: bool = True):
        clause, params = self._timeline_selection(since, until, member_key, kind, query,
                                                  source, community, subscribed_only)
        return self.db.execute(f"SELECT count(*) {clause}", params).fetchone()[0]

    def grouped_timeline(self, *, page: int, size: int, since: datetime = WINDOW_START,
                         until: datetime | None = None, member_key: str | None = None,
                         kind: Kind | None = None, query: str = "", source: str | None = None,
                         community: str | None = None, subscribed_only: bool = True,
                         floor: datetime = WINDOW_START):
        if type(page) is not int or type(size) is not int or page < 1 or size < 1:
            raise ValueError("Invalid grouped timeline pagination")
        clause, params = self._timeline_selection(since, until, member_key, kind, query,
                                                  source, community, subscribed_only, floor)
        # Post IDs and child root references use the same source/community namespace.
        # An absent reference gets its own partition keyed by the local event ID.
        scope = "source, community, thread_ref, standalone_id"
        selected = f"""WITH selected AS (
            SELECT e.id, e.source, e.community, e.earliest_utc,
                   CASE WHEN e.kind = 'post' THEN e.platform_event_id ELSE e.root_post_ref END AS reference
            {clause}
        ), identified AS (
            SELECT *, CASE WHEN trim(reference) <> '' THEN reference END AS thread_ref,
                   CASE WHEN reference IS NULL OR trim(reference) = '' THEN id END AS standalone_id
            FROM selected
        )"""
        total, groups = self.db.execute(f"""{selected}
            SELECT coalesce(sum(n), 0), count(*)
            FROM (SELECT count(*) AS n FROM identified GROUP BY {scope})""", params).fetchone()
        if not groups:
            return total, groups, 1, []
        page = min(page, (groups + size - 1) // size)
        rows = self.db.execute(f"""{selected}, ranked AS (
            SELECT *, first_value(id) OVER thread AS group_id,
                   first_value(earliest_utc) OVER thread AS group_utc
            FROM identified WINDOW thread AS (PARTITION BY {scope} ORDER BY earliest_utc DESC, id DESC)
        ), page_groups AS (
            SELECT id FROM ranked WHERE id = group_id
            ORDER BY group_utc DESC, group_id DESC LIMIT :limit OFFSET :offset
        )
        SELECT e.*, m.display_name, r.group_id, r.group_utc, r.thread_ref
        FROM page_groups p JOIN ranked r ON r.group_id = p.id JOIN events e ON e.id = r.id
        JOIN members m ON (m.source, m.community, m.member_key) = (e.source, e.community, e.member_key)
        ORDER BY r.group_utc DESC, r.group_id DESC, e.kind <> 'post', e.earliest_utc, e.id
        """, dict(params, limit=size, offset=(page - 1) * size)).fetchall()
        return total, groups, page, rows

    @staticmethod
    def _timeline_selection(since, until, member_key, kind, query, source, community, subscribed_only,
                            floor=WINDOW_START):
        return (
            """FROM events e JOIN members m USING (source, community, member_key)
               WHERE (:subscribed = 0 OR m.subscribed = 1) AND (e.platform_event_id IS NOT NULL OR e.observation_key GLOB 'profile-card:*')
                   AND e.earliest_utc >= :start
                   AND (:end IS NULL OR
                        (e.earliest_utc < :end AND
                         (e.latest_exclusive_utc IS NULL OR e.latest_exclusive_utc <= :end)))
                   AND (:member IS NULL OR e.member_key = :member)
                   AND (:kind IS NULL OR e.kind = :kind)
                   AND (:source IS NULL OR e.source = :source)
                   AND (:community IS NULL OR e.community = :community)
                   AND (:query = '' OR instr(e.body_text, :query) > 0)""",
            dict(start=max(utc_text(since), utc_text(floor)), end=utc_text(until),
                 member=member_key, kind=kind, query=query, source=source, community=community,
                 subscribed=subscribed_only),
        )

    def pending(self):
        return self.db.execute(
            """SELECT e.* FROM events e JOIN members m USING (source, community, member_key)
               WHERE m.subscribed = 1 AND (
                   e.earliest_utc IS NULL OR
                   (e.earliest_utc < :start AND e.latest_exclusive_utc > :start) OR
                   (e.platform_event_id IS NULL AND e.observation_key NOT GLOB 'profile-card:*' AND e.earliest_utc >= :start))
               ORDER BY e.id""",
            {"start": utc_text(WINDOW_START)},
        ).fetchall()

    def context_for(self, event_id: int):
        event = self.db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise KeyError(event_id)
        root_ref = event["root_post_ref"]
        root = self._context_record(event, "post", root_ref)
        parent = root if event["kind"] == "comment" else self._context_record(
            event, "comment", event["parent_comment_ref"]
        )
        if (event["kind"] == "reply" and root_ref and parent and parent["member_key"]
                and parent["body_status"] in ("truncated", "unknown")):
            # An archived quote can supply more text for the same confirmed parent.
            quote = self.db.execute(
                """SELECT body_text, body_status, visibility, official_url FROM context
                   WHERE (source, community, kind, platform_event_id, root_post_ref) = (?, ?, 'comment', ?, ?)
                     AND (body_status IN ('complete', 'empty') OR
                          (body_status = 'truncated' AND length(body_text) > ?))""",
                (event["source"], event["community"], event["parent_comment_ref"], root_ref,
                 len(parent["body_text"] or "")),
            ).fetchone()
            if quote is not None:
                parent.update(body_text=quote["body_text"], body_status=quote["body_status"],
                              visibility=quote["visibility"], official_url=parent["official_url"] or quote["official_url"])
        result = {"root": root, "parent": parent, "parent_message": None}
        if event["kind"] != "post" and (parent is None or parent["body_status"] == "unknown"):
            result["parent_message"] = "上文不可见"
        return result

    def _context_record(self, event, kind: str, reference: str | None):
        if reference is None:
            return None
        fields = "kind, platform_event_id, root_post_ref, body_text, body_status, visibility, official_url"
        key = (event["source"], event["community"], kind, reference)
        root_ref = event["root_post_ref"]
        record = self.db.execute(
            f"""SELECT {fields}, published_at_utc, earliest_utc, observed_date, observed_offset_minutes,
                       member_key, display_name
                FROM events JOIN members USING (source, community, member_key)
                WHERE (source, community, kind, platform_event_id) = (?, ?, ?, ?)
                  AND (kind = 'post' OR (root_post_ref = ? AND root_post_ref <> ''))
                UNION ALL SELECT {fields}, NULL, NULL, NULL, NULL, NULL, NULL FROM context
                WHERE (source, community, kind, platform_event_id) = (?, ?, ?, ?)
                  AND (root_post_ref IS NULL OR ? IS NULL OR root_post_ref = ?)
                LIMIT 1""",
            (*key, root_ref, *key, root_ref, root_ref),
        ).fetchone()
        return dict(record) if record is not None else None
