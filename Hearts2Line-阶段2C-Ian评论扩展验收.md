# Hearts2Line 阶段 2C Ian 评论扩展验收

验收日期为 2026-12-05（UTC+8）。Ian 评论真实跨渲染批次重开续接通过，11 月 1 日边界尚未证实，状态保持部分完成。

## 成员选择及数据隔离

- `history-pilot <cards> <pages> <batch> ian` 使用 Ian 的官方评论列表、作者校验和 SQLite 成员范围。原三参数入口默认 Stella，仍可读取既有断点，两路分别使用自己的 `phase2c-history-comments` 进度。日期下限仍为 2026-11-01 00:00（UTC+8，含当天）。
- 用 SQLite backup 从 18 条 Stella 评论的工作库建立离线验证副本和真实试点副本。Ian 的初始事件和历史断点均为空。原 Stella 断点为 `4-528636539`（第 58 张），最近成功时间为 2026-12-05 19:06:57.132165（UTC+8）。
- 在离线副本模拟 Ian 评论，确认作者错填 Stella 会被拒绝，Ian 事件和断点均未写入。正确的虚构 Ian 评论在重开重读时新增 0、重复 1。模拟会员限制后只检查一次并停止，保留 Ian 断点。离线及两段真实试点前后，Stella 的 18 条事件、独立断点、缺口和最近成功时间均一致。Node／Chrome 的 8 项 2B 和历史测试通过。

## 真实分段结果

沿用现有专用 Chrome。两段预算均包含顶部重读。首段正常退出并保存官方事件断点后，才关闭重开执行第二段。

| 段 | 实际核对与渲染 | 核实日期（UTC+8） | 保存断点 | 旧记录重复命中 | 重复新增 | 真实新增 | 编辑 | 跳过 | 错误 | 缺口 | 停止原因 |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| 第一段 | 40 / 40 张，2 / 2 批，20→40 | 2026-12-03 至 12-04 | `3-530288028`，第 40 张，第二批 | 0 | 0 | 3 | 0 | 37 | 0 | 0 | 卡片预算用尽 |
| 重开续接 | 60 / 60 张，3 / 3 批，20→40→60 | 2026-11-29 至 12-04 | `4-529461162`，第 46 张，第三批 | 3 | 0 | 3 | 0 | 54 | 0 | 0 | 卡片预算用尽 |

第一段结束时 Ian 有 3 条独立平台 ID。重开后在第二批第 40 张按官方 ID 找回 `3-530288028`，在第三批第 41 张核实 `2-398940506`（12 月 2 日），继续推进到第 46 张 `4-529461162`（11 月 29 日）。按 ID 对比第二段前后的 SQLite 集合，原 3 个 ID 均保留，新增 `2-398940429`、`2-398940506`、`4-529461162`，最终有 6 条 Ian 评论。

第一段跳过的 37 张均为其他范围外类型。第二段跳过 50 张其他范围外类型和 4 张密码帖。两段都未出现日期范围外记录或无法确认的候选缺口。原 Stella 工作库和日常数据库文件校验值一致，本轮未读取其他成员的在线列表。

## 复现与结论

在既有专用 Chrome、Node／Playwright／Python 环境中，将 `HEARTS2LINE_HOME` 指向独立副本目录，依序执行：

```powershell
$runtime = (Get-AppxPackage '*CodexPrimaryRuntime*' |
  Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$node = Join-Path $runtime 'dependencies\node\bin\node.exe'
$env:HEARTS2LINE_PYTHON = Join-Path $runtime 'dependencies\python\python.exe'
$env:HEARTS2LINE_PLAYWRIGHT = Join-Path $runtime 'dependencies\node\node_modules\playwright'
& $node .\hearts2line_sync.mjs history-pilot 40 2 5 ian
# 仅首段正常结束且保存官方事件断点时重开
& $node .\hearts2line_sync.mjs history-pilot 60 3 5 ian
```

Ian 评论跨批重开、向旧记录推进、成员隔离及重读去重均通过。两段都按预算停止，未获得 2026-11-01 00:00（UTC+8，含当天）边界或可信列表结束证据，Ian 进度仍为 `partial`。Stella 评论保持原进度，Ian 和 Stella 的帖子列表仍待分别验证。本轮到此停止。
