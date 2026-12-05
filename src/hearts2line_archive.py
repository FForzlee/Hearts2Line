"""Deterministic local JSONL export, validation, and no-overwrite SQLite recovery."""

import argparse
from contextlib import ExitStack, closing
from datetime import date, datetime
from hashlib import sha256
from html import unescape
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from urllib.parse import unquote

from hearts2line_data import Body, PUBLICATION_FIELDS, Publication, SCHEMA_VERSION, SINGAPORE, Scope, Store, utc_text

FORMAT = {
    "format": "hearts2line-text-archive",
    "version": 1,
    "sqlite_schema": 2,
    "month_policy": "instant-utc+8_observed-day_undated",
    "pending": "preserved-with-observation-keys",
    "sync_progress": "excluded",
}
HOSTS = {"weverse": "weverse.io"}
COMMUNITY = "hearts2hearts"
MANIFEST = "manifest.json"
METADATA = "metadata.jsonl"
UNDATED = "undated.jsonl"
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])\.jsonl")
LINK_SECRET = re.compile(
    r"https?://[^\s<>\"']*[?&](?:x-amz-[\w-]+|x-goog-[\w-]+|"
    r"signature|sig|token|access_token|auth_token|policy|key-pair-id|expires|x-oss-[\w-]+)=",
    re.IGNORECASE,
)

URL_CREDENTIAL = re.compile(r"https?://[^/\s<>@:]+:[^/\s<>@]+@", re.IGNORECASE)

MEMBER_FIELDS = ("source", "community", "member_key", "display_name", "platform_member_id", "subscribed")
EVENT_FIELDS = (
    "id", "source", "community", "kind", "platform_event_id", "observation_key", "member_key",
    *PUBLICATION_FIELDS, "first_seen_at", "body_text", "body_status", "visibility", "official_url",
    "root_post_ref", "parent_comment_ref",
)
CONTEXT_FIELDS = (
    "source", "community", "kind", "platform_event_id", "root_post_ref", "body_text",
    "body_status", "visibility", "official_url",
)
MEDIA_FIELDS = ("kind", "page_url", "quantity", "quantity_conflict", "position")
INT_FIELDS = {"id", "observed_offset_minutes", "subscribed", "quantity", "quantity_conflict", "position"}
VALID_TABLES = {"members": MEMBER_FIELDS, "events": EVENT_FIELDS, "context": CONTEXT_FIELDS,
                "media_links": ("event_id", *MEDIA_FIELDS),
                "event_observations": ("source", "community", "observation_key", "event_id")}


class ArchiveError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ArchiveError(message)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def decode(data):
    def collect(pairs):
        values = dict(pairs)
        require(len(values) == len(pairs), "JSON 对象中有重复字段。")
        return values

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=collect)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ArchiveError("归档含有无效 UTF-8 或 JSON。") from exc


def publication(row):
    instant = datetime.fromisoformat(row["published_at_utc"]) if row["published_at_utc"] else None
    day = date.fromisoformat(row["observed_date"]) if row["observed_date"] else None
    return Publication(instant, day, row["observed_offset_minutes"])


def shard_for(row):
    pub = publication(row)
    if pub.instant is not None:
        day = pub.instant.astimezone(SINGAPORE).date()
    else:
        day = pub.observed_date
    return day.isoformat()[:7] + ".jsonl" if day else UNDATED


def select_rows(connection, table, *, where="", order, parameters=(), fields=None):
    fields = fields or VALID_TABLES[table]
    query = f"SELECT {', '.join(fields)} FROM {table} {where} ORDER BY {order}"
    return (dict(row) for row in connection.execute(query, parameters))


def emit_shards(db, open_shard):
    require(db.execute("PRAGMA user_version").fetchone()[0] == FORMAT["sqlite_schema"],
            "此归档版本只支持 SQLite v2。")
    counts = {METADATA: 0}
    files = {METADATA: open_shard(METADATA)}
    for table, kind, order in (
        ("members", "member", "source, community, member_key"),
        ("context", "context", "source, community, kind, platform_event_id"),
    ):
        for row in select_rows(db, table, order=order):
            files[METADATA].write(encode({"type": kind, "row": row}))
            counts[METADATA] += 1
    aliases = {}
    for row in select_rows(db, "event_observations", order="source, community, observation_key"):
        aliases.setdefault(row["event_id"], []).append(row)
    for row in select_rows(db, "events", order="id"):
        name = shard_for(row)
        if name not in files:
            files[name] = open_shard(name)
            counts[name] = 0
        observations = aliases.pop(row["id"], [])
        require(all((item["source"], item["community"]) == (row["source"], row["community"])
                    for item in observations), "观察标识与事件的来源范围不一致。")
        media = list(select_rows(db, "media_links", where="WHERE event_id = ?",
                                 order="position, kind, page_url", parameters=(row["id"],),
                                 fields=MEDIA_FIELDS))
        files[name].write(encode({"type": "event", "row": row, "media": media,
                                 "observation_keys": [item["observation_key"] for item in observations]}))
        counts[name] += 1
    require(not aliases, "待核观察引用了不存在的事件。")
    require(not db.execute("PRAGMA foreign_key_check").fetchone(), "源数据库有未关联的记录。")
    return counts


def write_shards(source, staging):
    with closing(Store(source, HOSTS, read_only=True)) as store, ExitStack() as stack:
        store.db.execute("BEGIN")
        counts = emit_shards(store.db, lambda name: stack.enter_context((staging / name).open("xb")))
    entries = [{"file": name, "rows": count, "bytes": (staging / name).stat().st_size,
                "sha256": file_hash(staging / name)} for name, count in sorted(counts.items())]
    (staging / MANIFEST).write_bytes(encode({**FORMAT, "shards": entries}))


def memory_shards(store):
    buffers = {}

    def open_shard(name):
        buffers[name] = BytesIO()
        return buffers[name]

    counts = emit_shards(store.db, open_shard)
    data = {name: buffer.getvalue() for name, buffer in buffers.items()}
    entries = {name: {"file": name, "rows": counts[name], "bytes": len(blob),
                     "sha256": sha256(blob).hexdigest()} for name, blob in data.items()}
    return entries, data


def file_hash(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_manifest(data):
    raw = decode(data)
    require(type(raw) is dict and set(raw) == {*FORMAT, "shards"} and
            all(type(raw[key]) is type(expected) and raw[key] == expected for key, expected in FORMAT.items()),
            "不支持的归档版本或恢复策略。")
    require(type(raw["shards"]) is list, "校验清单缺少分片列表。")
    entries = {}
    for item in raw["shards"]:
        require(type(item) is dict and set(item) == {"file", "rows", "bytes", "sha256"},
                "分片清单字段无效。")
        name = item["file"]
        require(type(name) is str and (name in {METADATA, UNDATED} or MONTH.fullmatch(name)) and
                name not in entries, "分片名称无效或重复。")
        require(all(type(item[field]) is int and item[field] >= 0 for field in ("rows", "bytes")) and
                type(item["sha256"]) is str and re.fullmatch("[0-9a-f]{64}", item["sha256"]),
                "分片计数或摘要无效。")
        entries[name] = item
    require(METADATA in entries, "校验清单缺少元数据分片。")
    return entries


def read_manifest(archive):
    manifest_path = archive / MANIFEST
    require(manifest_path.is_file() and not manifest_path.is_symlink(), "归档缺少有效校验清单。")
    entries = parse_manifest(manifest_path.read_bytes())
    files = {entry.name: entry for entry in archive.iterdir()}
    require(set(files) == {*entries, MANIFEST}, "归档有缺失分片或额外文件。")
    require(all(path.is_file() and not path.is_symlink() for path in files.values()),
            "归档仅允许普通文件。")
    return entries


def data_row(value, fields):
    require(type(value) is dict and set(value) == set(fields), "记录字段不符合归档版本。")
    require(all(cell is None or type(cell) is (int if key in INT_FIELDS else str)
                for key, cell in value.items()), "记录字段类型无效。")
    require(not any(signed_address(cell) for cell in value.values()), "记录含疑似临时签名或访问令牌的链接。")
    return value


def signed_address(value):
    if not isinstance(value, str):
        return False
    text = unquote(unescape(value))
    return LINK_SECRET.search(text) is not None or URL_CREDENTIAL.search(text) is not None


def source_scope(row):
    require(row["source"] in HOSTS and row["community"] == COMMUNITY, "记录不属于本项目来源。")
    return Scope(row["source"], row["community"], row.get("member_key"))


def check_body_and_link(store, scope, row):
    Body(row["body_status"], row["body_text"])
    store._page_url(scope, row["official_url"])


def insert_row(store, table, row):
    fields = VALID_TABLES[table]
    values = tuple(row[field] for field in fields)
    store.db.execute(f"INSERT INTO {table} ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})", values)


def load_metadata(store, record, counts):
    require(set(record) == {"type", "row"}, "元数据记录字段无效。")
    if record["type"] == "member":
        row = data_row(record["row"], MEMBER_FIELDS)
        source_scope(row)
        require(row["member_key"] and row["display_name"], "成员标识或名称缺失。")
        insert_row(store, "members", row)
        counts["members"] += 1
    elif record["type"] == "context":
        row = data_row(record["row"], CONTEXT_FIELDS)
        require(row["platform_event_id"], "上文缺少平台身份。")
        check_body_and_link(store, source_scope(row), row)
        insert_row(store, "context", row)
        counts["context"] += 1
    else:
        raise ArchiveError("元数据记录类型无效。")


def load_event(store, name, record, counts):
    require(set(record) == {"type", "row", "media", "observation_keys"} and record["type"] == "event",
            "事件记录字段无效。")
    row = data_row(record["row"], EVENT_FIELDS)
    require(type(row["id"]) is int and row["id"] > 0 and row["member_key"], "事件行号或成员无效。")
    require((row["platform_event_id"] or row["observation_key"]) and
            row["platform_event_id"] != "" and row["observation_key"] != "", "事件身份缺失或无效。")
    scope = source_scope(row)
    check_body_and_link(store, scope, row)
    known = publication(row).stored_fields()
    require(tuple(row[field] for field in PUBLICATION_FIELDS) == known and shard_for(row) == name,
            "时间精度、区间或月份分片不一致。")
    require(row["first_seen_at"] is not None and
            utc_text(datetime.fromisoformat(row["first_seen_at"])) == row["first_seen_at"], "首次观察时间无效。")
    keys = record["observation_keys"]
    require(type(keys) is list and all(type(key) is str and key and not signed_address(key) for key in keys)
            and (row["observation_key"] is None or row["observation_key"] in keys), "待核或别名身份无效。")
    insert_row(store, "events", row)
    for key in keys:
        insert_row(store, "event_observations",
                   dict(source=scope.source, community=scope.community, observation_key=key, event_id=row["id"]))
    require(type(record["media"]) is list, "媒体链接列表无效。")
    for item in record["media"]:
        link = data_row(item, MEDIA_FIELDS)
        store._page_url(scope, link["page_url"])
        insert_row(store, "media_links", {**link, "event_id": row["id"]})
    counts["pending" if row["platform_event_id"] is None else "confirmed"] += 1


def load_archive(archive, store):
    return load_shards(read_manifest(archive), lambda name, size: (archive / name).read_bytes(), store)


def load_shards(entries, read_shard, store):
    require(SCHEMA_VERSION == FORMAT["sqlite_schema"], "此归档版本需要兼容的 SQLite 恢复器。")
    counts = dict(members=0, context=0, confirmed=0, pending=0, month_shards=0, undated=0)
    with store._write():
        for name in [METADATA, *sorted(entries.keys() - {METADATA})]:
            index = entries[name]
            data = read_shard(name, index["bytes"])
            require(len(data) == index["bytes"] and sha256(data).hexdigest() == index["sha256"],
                    f"分片摘要不一致（{name}）。")
            lines = data.split(b"\n")
            require(lines.pop() == b"" and len(lines) == index["rows"], f"分片行数无效（{name}）。")
            for line_number, line in enumerate(lines, 1):
                try:
                    record = decode(line)
                    require(type(record) is dict and "type" in record, "记录类型缺失。")
                    if name == METADATA:
                        load_metadata(store, record, counts)
                    else:
                        load_event(store, name, record, counts)
                except ArchiveError as exc:
                    raise ArchiveError(f"{name} 第 {line_number} 行：{exc}") from exc
                except (ValueError, OverflowError, sqlite3.IntegrityError) as exc:
                    raise ArchiveError(f"{name} 第 {line_number} 行违反数据约束。") from exc
            if MONTH.fullmatch(name):
                counts["month_shards"] += 1
            elif name == UNDATED:
                counts["undated"] = index["rows"]
        require(store.db.execute("PRAGMA quick_check").fetchone()[0] == "ok" and
                not store.db.execute("PRAGMA foreign_key_check").fetchone(), "恢复后的库未通过完整性检查。")
    return counts


def verify_archive(archive):
    with closing(Store(":memory:", HOSTS)) as store:
        return load_archive(Path(archive), store)


def path_exists(path):
    return os.path.lexists(path)


def publish_archive(staging, destination):
    # Claim the name exclusively and publish the manifest last.
    destination.mkdir()
    created = []
    try:
        files = sorted(staging.iterdir(), key=lambda path: (path.name == MANIFEST, path.name))
        for file in files:
            target = destination / file.name
            with target.open("xb") as output:
                created.append(target)
                with file.open("rb") as stream:
                    shutil.copyfileobj(stream, output)
    except BaseException:
        for target in reversed(created):
            target.unlink(missing_ok=True)
        try:
            destination.rmdir()
        except OSError:
            pass
        raise


def export_archive(database, archive):
    destination = Path(archive)
    with TemporaryDirectory(prefix="hearts2line-export-") as temporary:
        staging = Path(temporary)
        write_shards(Path(database), staging)
        counts = verify_archive(staging)
        try:
            publish_archive(staging, destination)
        except FileExistsError:
            require(verify_archive(destination) == counts and
                    (destination / MANIFEST).read_bytes() == (staging / MANIFEST).read_bytes(),
                    "目标归档已有不同内容，请指定新目录。")
            return {"status": "unchanged", **counts}
    return {"status": "exported", **counts}


def restore_archive(archive, database):
    destination = Path(database)
    require(not path_exists(destination), "目标库已存在，请指定新文件。")
    # Build and validate beside the destination, then publish without overwriting a concurrent file.
    with TemporaryDirectory(prefix=".hearts2line-restore-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "timeline.sqlite"
        with closing(Store(staged, HOSTS)) as store:
            counts = load_archive(Path(archive), store)
        if os.name == "nt":
            staged.rename(destination)
        else:
            os.link(staged, destination)
    return counts


def main():
    parser = argparse.ArgumentParser(description="Hearts2Line 本地 JSONL 归档")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("export", "verify", "restore"):
        command = actions.add_parser(action)
        command.add_argument("--archive", type=Path, required=True)
        if action != "verify":
            command.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "export":
            result = export_archive(args.database, args.archive)
        elif args.action == "verify":
            result = verify_archive(args.archive)
        else:
            result = restore_archive(args.archive, args.database)
    except ArchiveError as exc:
        print(f"归档操作失败。{exc}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        print("归档操作失败。请检查本机路径、文件占用、权限或 SQLite 内容。", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
