# Hearts2Line 阶段 4B 归档仓库本地演练

验收日期为 2026-12-05（UTC+8）。使用阶段 4A 的 `export`、`verify`、`restore`，以及 Git for Windows 2.56.1。所有库、Git 裸仓库和工作副本均使用临时目录，Git 传输限定为本地 `file` 协议。

## 保存、重复运行与失败

| 步骤 | 实测结果 | 裸仓库可达提交数 |
|---|---|---:|
| 首次保存 | 验证月度 JSONL 和清单后提交并保存。首次提交为 `b1348f44a05554230df9724aa725f2d5a7fc3982`。 | 1 |
| 相同快照重跑 | 重新导出并校验，Git 暂存区无差异，工作副本和裸仓库均无新提交。 | 1 |
| 修改一条虚构评论再保存 | 变更仅为 `archive/2026-11.jsonl` 和 `archive/manifest.json`。最新成功提交为 `ae9a474b19975115135cdeb110db21649327fc90`。 | 2 |
| 模拟保存失败 | 临时锁住裸仓库的归档分支引用。保存返回退出码 1 和 `cannot lock ref`，分支仍指向上一成功提交。移除模拟锁后，从另一个全新临时目录读回并恢复成功。 | 2 |

两次成功提交的文件树均与清单完全一致，共六个文件。

```text
archive/2026-10.jsonl
archive/2026-11.jsonl
archive/2026-12.jsonl
archive/manifest.json
archive/metadata.jsonl
archive/undated.jsonl
```

Git 中只保存上述清单和分片。虚构源库保留自己的同步游标，恢复库的同步进度为空。导出前后核对了源库文件摘要与修改时间，均一致。

## 从已提交版本恢复

使用 `git clone --no-local` 在全新的临时目录独立读回成功提交，核对版本后先校验清单，再恢复到新 SQLite。校验结果为 7 条有平台 ID 的事件、2 条待核观察、2 位成员和 2 条上文。正常读回和失败后读回的四项阅读结果一致。

| 项目 | 核对结果 |
|---|---|
| 时间线 | 默认 5 条，记录身份、顺序和卡片内容一致。 |
| 原文搜索 | 韩文加表情、含 `% _` 的字面搜索、已成功提交的编辑词各命中 1 条；失败候选词命中 0 条。 |
| 上下文 | 同一旧帖的 2 条一级评论和 2 条同秒回复各自保留。回复保留旧原帖与直接父评论片段及官方链接。 |
| 媒体链接 | 2 个文字入口，照片与视频共用页合并显示，另一视频页单列。标签、官方地址和新标签页属性一致。 |

## 临时副本空间

以下为文件逻辑字节数，不含文件系统簇与目录开销。总量包含演练多份快照和两次恢复，仅代表本次虚构样本。

| 项目 | 字节 |
|---|---:|
| 虚构源 SQLite | 81,920 |
| 第二版 JSONL 加清单 | 8,146 |
| 裸仓库，第二次保存后 / 失败后 | 5,105 / 6,817 |
| 归档写入工作副本，含 Git 元数据 | 16,688 |
| 两份新克隆，含 Git 元数据 | 各 41,904 |
| 两份恢复 SQLite | 各 81,920 |
| 清理前整个临时演练目录 | 385,630 |

失败后裸仓库的松散对象从 14 个增至 19 个。`git fsck --no-reflogs --unreachable` 确认失败候选提交的对象已落盘，归档分支仍指向上一成功版本。临时目录在演练结束时清理。

日常离线全文搜索依赖本地 SQLite，使用归档时应继续保留日常库。若本地库丢失，可用阶段 4A 从校验通过的快照恢复一份新 SQLite 再阅读，恢复范围为该快照中的文字和链接。

## 复跑命令

从项目目录在 PowerShell 执行。命令提取本报告附录中实际执行的脚本，只使用阶段 4A 的虚构样本和临时本机裸仓库。

```powershell
$runtime = (Get-AppxPackage '*CodexPrimaryRuntime*' |
    Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$python = Join-Path $runtime 'dependencies\python\python.exe'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$report = Get-Content -Raw -Encoding utf8 '.\Hearts2Line-阶段4B-归档仓库本地演练.md'
$script = [regex]::Match($report, '(?ms)^```python\r?\n(.*?)^```\r?$')
if (!$script.Success) { throw '未找到复跑脚本' }
$script.Groups[1].Value | & $python -B -
if ($LASTEXITCODE -ne 0) { throw "复跑失败，退出码 $LASTEXITCODE" }
```

本次交付范围为本机演练。实际 GitHub 上传和从 GitHub 恢复等待用户指定私有仓库及允许上传的范围。

<details>
<summary>附录 · 本机复跑脚本</summary>

```python
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
import json
import os
import shutil
import subprocess
import sys

from hearts2line_data import Body, ImportResult, Page, Store
from hearts2line_web import timeline_page
from test_hearts2line_archive import HOSTS, IAN, IAN_EVENTS, PHOTO, VIDEO, SPECIAL, make_source

project = Path.cwd()
env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
env.update(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
           GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_DATE="2026-12-05T12:00:00+08:00",
           GIT_COMMITTER_DATE="2026-12-05T12:00:00+08:00", LC_ALL="C", PYTHONIOENCODING="utf-8")


def run(*args, cwd=project, expect=(0,)):
    proc = subprocess.run(list(map(str, args)), cwd=cwd, env=env,
                          capture_output=True, encoding="utf-8", errors="replace")
    if proc.returncode not in expect:
        raise RuntimeError((args[0], args[1:5], proc.returncode, proc.stderr))
    return proc


def git(*args, cwd=project, expect=(0,)):
    return run("git", "-c", "core.autocrlf=false", "-c", "user.name=Local Archive Fixture",
               "-c", "user.email=fixture@example.invalid", *args, cwd=cwd, expect=expect)


def command(action, directory, database=None):
    extra = [] if database is None else ["--database", database]
    result = run(sys.executable, "-B", project / "hearts2line_archive.py",
                 action, "--archive", directory, *extra)
    return json.loads(result.stdout)


def head(repo):
    return git("rev-parse", "HEAD", cwd=repo).stdout.strip()


def count(repo):
    return int(git("rev-list", "--count", "HEAD", cwd=repo).stdout)


def total_bytes(path):
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def edit(path, body):
    with closing(Store(path, HOSTS)) as store:
        event = replace(IAN_EVENTS[1], body=Body("complete", SPECIAL + "\n" + body))
        assert store.import_page(IAN, Page((event,))) == ImportResult(0, 1)


def readback(reference, restored, text):
    with closing(Store(reference, HOSTS, read_only=True)) as first, \
         closing(Store(restored, HOSTS, read_only=True)) as second:
        expected, actual = first.timeline(), second.timeline()
        assert actual == expected and len(actual) == 5
        searches = {"unicode": ("한글 😺", 1), "literal": ("% _", 1),
                    "edited": (text, 1), "no_match": ("4B candidate never published", 0)}
        for query, hits in searches.values():
            assert first.timeline(query=query) == second.timeline(query=query)
            assert second.timeline_count(query=query) == hits
        comments = second.timeline(kind="comment")
        replies = second.timeline(kind="reply")
        for item in [*comments, *replies]:
            context = second.context_for(item["id"])
            assert context == first.context_for(item["id"]) and context["root"]["official_url"]
            if item["kind"] == "reply":
                assert context["parent"]["official_url"] and context["parent"]["body_status"] == "truncated"
        assert len({row["platform_event_id"] for row in comments}) == len(comments) == 2
        assert len({row["platform_event_id"] for row in replies}) == len(replies) == 2
        post = second.timeline(kind="post")[0]
        media = second.media_entries(post["id"])
        assert media == first.media_entries(post["id"])
        assert media == [("在 Weverse 查看照片和视频", PHOTO), ("在 Weverse 查看视频", VIDEO)]
        assert second.db.execute("SELECT count(*) FROM sync_state").fetchone()[0] == 0
    for query in ["", *(urlencode({"q": value}) for value, _ in searches.values()),
                  "kind=comment", "kind=reply"]:
        assert timeline_page(reference, query, "fixture") == timeline_page(restored, query, "fixture")
    markup = timeline_page(restored, "", "fixture")
    assert all(f'href="{address}" target="_blank"' in markup for _, address in media)
    assert "<img" not in markup and "<video" not in markup
    return {"timeline": len(actual), "search": {name: hits for name, (_, hits) in searches.items()},
            "comments": len(comments), "replies": len(replies), "media_links": len(media)}


with TemporaryDirectory(prefix="hearts2line-4b-") as folder:
    root = Path(folder)
    source, bare, writer = (root / name for name in ("fixture.sqlite", "target.git", "writer"))
    make_source(source)
    git("init", "--bare", "--initial-branch=archive", "--template=", bare)
    git("init", "--initial-branch=archive", "--template=", writer)
    spool = root / "spool"
    spool.mkdir()
    working = writer / "archive"
    working.mkdir()

    def stage(label):
        payload = spool / label
        before = sha256(source.read_bytes()).hexdigest(), source.stat().st_mtime_ns
        assert command("export", payload, source)["status"] == "exported"
        command("verify", payload)
        assert before == (sha256(source.read_bytes()).hexdigest(), source.stat().st_mtime_ns)
        manifest = json.loads((payload / "manifest.json").read_bytes())
        names = sorted(["manifest.json", *(shard["file"] for shard in manifest["shards"])])
        for item in working.iterdir():
            if item.name not in names:
                git("rm", "--", "archive/" + item.name, cwd=writer)
        for name in names:
            shutil.copyfile(payload / name, working / name)
        command("verify", working)
        paths = ["archive/" + name for name in names]
        git("add", "--", *paths, cwd=writer)
        index = git("ls-files", cwd=writer).stdout.splitlines()
        assert index == paths
        if git("diff", "--cached", "--quiet", "--exit-code", cwd=writer, expect=(0, 1)).returncode == 0:
            return False, [], paths
        git("commit", "--no-gpg-sign", "-m", label, cwd=writer)
        tree = git("ls-tree", "-r", "--name-only", "HEAD", cwd=writer).stdout.splitlines()
        assert tree == paths
        delta = git("diff-tree", "--root", "--no-commit-id", "--name-only", "-r",
                    "HEAD", cwd=writer).stdout.splitlines()
        return True, delta, paths

    def push(expect=(0,)):
        return git("push", bare, "HEAD:refs/heads/archive", cwd=writer, expect=expect)

    def recover(name, commit):
        checkout, database = root / name, root / (name + ".sqlite")
        git("clone", "--no-local", "--branch", "archive", bare, checkout)
        assert head(checkout) == commit
        checked = command("verify", checkout / "archive")
        assert command("restore", checkout / "archive", database) == checked
        return checkout, database, checked

    first, first_delta, paths = stage("Initial fixture")
    assert first and first_delta == paths
    push()
    initial = head(bare)
    assert count(bare) == 1
    same, same_delta, _ = stage("Identical fixture")
    assert not same and not same_delta and head(writer) == initial and head(bare) == initial
    assert count(bare) == count(writer) == 1

    marker = "4B edited fixture"
    edit(source, marker)
    second, delta, _ = stage("Edited fixture")
    assert second and delta == ["archive/2026-11.jsonl", "archive/manifest.json"]
    push()
    latest = head(bare)
    assert latest != initial and count(bare) == 2
    checkout, restored, tallies = recover("readback", latest)
    normal = readback(source, restored, marker)
    with closing(Store(source, HOSTS, read_only=True)) as original:
        assert original.checkpoint(IAN, list_key="phase2b-posts")["cursor"] == "fixture-private-cursor"
    bare_success = total_bytes(bare)
    objects_before = int(git("count-objects", cwd=bare).stdout.split()[0])

    edit(source, "4B candidate never published")
    attempted, _, rejected_paths = stage("Rejected fixture")
    assert attempted and rejected_paths == paths and count(writer) == 3
    rejected_commit = head(writer)
    lock = bare / "refs" / "heads" / "archive.lock"
    with lock.open("x"):
        pass
    try:
        failure = push(expect=(1,))
        assert "cannot lock ref" in failure.stderr and "archive.lock" in failure.stderr
        assert head(bare) == latest and count(bare) == 2
    finally:
        lock.unlink()
    objects_after = int(git("count-objects", cwd=bare).stdout.split()[0])
    unreachable = git("fsck", "--no-reflogs", "--unreachable", cwd=bare).stdout.splitlines()
    failed_object = "unreachable commit " + rejected_commit in unreachable
    second_checkout, second_restore, recovered_tallies = recover("after-failure", latest)
    assert recovered_tallies == tallies
    after_failure = readback(restored, second_restore, marker)
    assert after_failure == normal
    print(json.dumps({
        "git": git("--version").stdout.strip(), "commits": [1, 1, 2, 2],
        "first": initial, "last_success": latest, "files": paths, "changed": delta,
        "manifest_counts": tallies, "reading": normal, "read_after_failure": after_failure,
        "failed_push_exit": failure.returncode, "failure": "cannot lock ref",
        "unreachable_failed_commit_object": failed_object,
        "bare_loose_objects": [objects_before, objects_after], "bytes": {
            "fixture_db": source.stat().st_size, "jsonl_plus_manifest_v2": total_bytes(spool / "Edited fixture"),
            "bare_success": bare_success, "bare_after_failure": total_bytes(bare),
            "writer_total": total_bytes(writer), "readback_checkout": total_bytes(checkout),
            "after_failure_checkout": total_bytes(second_checkout),
            "restored_db_each": [restored.stat().st_size, second_restore.stat().st_size],
            "temporary_all": total_bytes(root),
        },
    }, ensure_ascii=False, indent=2))
```

</details>
