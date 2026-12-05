# Hearts2Line 日常使用与本地验收记录

日常使用说明更新于 2026-12-05（UTC+8）。下方保留切换前的本地整体验收，默认入口的当前结果见云端迁移阶段 5 报告。 [默认入口与整体验收](./Hearts2Line-云端迁移阶段5-默认入口与整体验收.md)

## 日常使用

1. **启动。** 双击 [Hearts2Line.cmd](../Hearts2Line.cmd)。浏览器打开 `http://127.0.0.1:8767/`，从 GitHub 加载归档到内存，页面显示「云端阅读」和提交 SHA。打开页面只读取 GitHub；手动点击「检查新动态」才会检查 Weverse。
2. **阅读。** 时间线范围从 2026-12-01 00:00（UTC+8，含当天）起。可按成员、类型或日期筛选，设定每页条数、翻页并展开已存上文。照片和视频入口是官方页面的文字链接；主动打开官方链接需要联网。
3. **更新云端版本。** 这个按钮从 GitHub 加载已保存的归档。同版本复用内存。冷启动断网时显示失败原因，可点「重试加载」。若已加载过有效快照，刷新失败则保留它。想离线查看旧库，可双击 [Hearts2Line 本地.cmd](../Hearts2Line%20本地.cmd)，浏览器使用 `8765`。
4. **检查新动态。** 只有主动点击这个按钮，才查看 Ian、Stella 各自帖子与评论列表的首批合格记录，每路最多收录一条。归档内容改变时才尝试写回 GitHub，页面逐路显示新增、编辑、重复、跳过和错误。打开、重载、筛选、翻页和更新云端版本均不触发检查。登录过期、官方验证或限流时，本轮暂停，已存动态仍可读。写回需要服务启动时可用的服务端 `HEARTS2LINE_GITHUB_TOKEN`。
5. **重试及退出。** 上传失败时点「重试上传」，服务会核对远端并复用当前内存里的待上传内容。若远端有不同的新内容，页面显示冲突并保留本次内容。任务结束且没有待上传状态时，即可安全退出。有待上传内容时，可选择「继续阅读」保留它，或明确放弃后退出。只关浏览器标签页，服务仍在运行。结束进程会释放内存。

旧数据库在 `%LOCALAPPDATA%\Hearts2Line\timeline.sqlite`，可用 `HEARTS2LINE_HOME` 指向离线备用入口所读的数据目录。云端入口使用独立摘要 `cloud.last-check.json`，保留旧库及旧摘要。在线检查使用单独的项目浏览器配置，默认位于 `%LOCALAPPDATA%\Hearts2Line\browser-profile`，可由 `HEARTS2LINE_PROFILE` 指定。更换历史目录时，专用浏览器配置仍独立。

### 项目专用窗口登录

需要在线检查时，双击 [账号登录.cmd](../账号登录.cmd)，在打开的 Chrome 里手动登录。看到成员动态后保留该浏览器窗口，回到登录命令窗口按 Enter，由项目保存浏览器会话并关闭。直接点 Chrome 的 × 在本机虚构样本测试中丢失了会话 Cookie。下次在云端阅读页点「检查新动态」时，项目会尝试复用原专用配置。服务器判定登录过期时会暂停，已加载的数据仍可阅读。

## 本地备份与恢复

在项目目录打开 PowerShell。若日常使用了 `HEARTS2LINE_HOME`，先在当前终端设置为同一目录。

```powershell
$dataHome = if ($env:HEARTS2LINE_HOME) { $env:HEARTS2LINE_HOME } else {
    Join-Path $env:LOCALAPPDATA 'Hearts2Line'
}
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $env:LOCALAPPDATA "Hearts2Line-backup-$stamp"
python -B '.\src\hearts2line_archive.py' export --database (Join-Path $dataHome 'timeline.sqlite') --archive $backup
if ($LASTEXITCODE -ne 0) { throw '备份导出失败' }
python -B '.\src\hearts2line_archive.py' verify --archive $backup
if ($LASTEXITCODE -ne 0) { throw '备份校验失败' }
```

将整份备份目录连同清单和分片一起保存。恢复时将 `$backup` 指向要恢复的已校验目录，并在当前阅读服务退出后运行以下步骤。保留日常库，先从新目录检查恢复内容。

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$restoreHome = Join-Path $env:LOCALAPPDATA "Hearts2Line-restored-$stamp"
New-Item -ItemType Directory -Path $restoreHome -ErrorAction Stop | Out-Null
python -B '.\src\hearts2line_archive.py' verify --archive $backup
if ($LASTEXITCODE -ne 0) { throw '恢复前校验失败' }
python -B '.\src\hearts2line_archive.py' restore --archive $backup --database (Join-Path $restoreHome 'timeline.sqlite')
if ($LASTEXITCODE -ne 0) { throw '恢复失败' }

$previousHome = $env:HEARTS2LINE_HOME
try {
    $env:HEARTS2LINE_HOME = $restoreHome
    & '.\Hearts2Line 本地.cmd'
} finally {
    if ($null -eq $previousHome) { Remove-Item Env:HEARTS2LINE_HOME -ErrorAction SilentlyContinue }
    else { $env:HEARTS2LINE_HOME = $previousHome }
}
```

恢复写入新库，目标文件已存在时会拒绝。恢复范围为归档中的事件、上文、文字链接和待核记录，**恢复库的同步进度为空**。浏览器配置和登录状态由原专用配置独立维护。[阶段 4A 归档格式与恢复范围](../历史资料/Hearts2Line-阶段4A-本地归档验收.md)

## 切换前的本地入口验收记录

当时分别将 `HEARTS2LINE_HOME` 指向虚构源目录和恢复目录，以 Windows 文件关联启动当时的本地默认入口。现在可用 `Hearts2Line 本地.cmd` 运行同一启动逻辑。两次都选中了指定的 `timeline.sqlite`，由系统默认 Chrome 打开页面，服务只监听 `127.0.0.1:8765`。浏览核对在另一独立 Chrome 上下文中进行，从开页之前拦截非本地来源。

| 场景 | 可观察结果 |
|---|---|
| 默认时间线、分页 | 两个库都显示 5 条，顺序与卡片内容相同；每页 3 条时分页为 3／2。 |
| 搜索 | 韩文加表情与含 `% _` 的字面查询各命中同一条；无匹配查询返回 0 条。 |
| 展开上文 | 4 条评论或回复可展开；显示 4 处已存原帖、2 处直接父评论。恢复前后内容与链接一致。 |
| 媒体文字链接 | 2 个入口。照片和视频共用页面时合并显示，另一视频页单列；地址、新标签页属性一致。页面未嵌入媒体，本轮只核对链接。 |
| 离线请求 | 两套浏览器读取流程各观察到 0 个外部页面请求、0 个检查 POST。 |
| 重复启动与退出 | 源库读完后重复启动，第二个入口返回 0 并复用同一监听进程。两个数据目录均用网页退出，均显示退出提示；对应入口进程已结束，端口停止监听。 |
| 归档及恢复 | 用 `归档 Hearts2Line.cmd` 实跑 `export`、`verify`、`restore`。归档校验得到 2 位成员、7 条有平台 ID 的事件、2 条待核观察、2 条上文。恢复目标是新目录中的 `timeline.sqlite`。源虚构库的 1 条同步进度保留，恢复库为 0 条。 |

临时源库文件校验值前后一致，专用浏览器配置与日常数据库未参与。演练目录均已清理。首次清理的路径核对遇到 Windows 临时根目录末尾分隔符差异，规范化路径后完整复跑，退出和清理均通过。

## 模拟检查与依赖

- **只有主动点击才检查。** 复跑既有 Chrome 模拟测试，浏览触发 0 次同步。两个标签各提交一次，只执行 1 个模拟任务。
- **登录过期。** 复跑先检测过期的模拟路径，立即暂停，未继续读取列表、未写入进度；本地过滤查询仍可读。
- **单列表失败。** 使用既有首批同步流程注入 Ian 评论的正文定位失败。Ian 帖子仍显示新增，Stella 帖子显示编辑、Stella 评论显示重复。四个列表结果都可见，本地时间线仍为 5 条，筛选可命中 1 条。
- **实际运行环境。** Windows 构建号 26300，入口自动选中 Codex 随附 Python 3.12.16，SQLite 3.53.1，系统默认 Chrome 158.0.8127.108。Node v24.22.3 与 Playwright 1.62.1 用于浏览器和同步模拟验收。本地阅读、归档、恢复由 Python 标准库和 SQLite 提供；日常离线阅读可直接用默认浏览器。

已复跑 Python 离线回归 **46 项通过**，Node／Chrome 回归 **16 项通过、0 跳过**，另通过双标签模拟和单列表失败的结果页检查。项目入口和程序代码沿用既有版本。

在项目目录可用下列命令复跑既有模拟回归。正常入口的手工复验可依照前述步骤将 `HEARTS2LINE_HOME` 指向含上文的虚构样本目录。

```powershell
$runtime = (Get-AppxPackage '*CodexPrimaryRuntime*' |
  Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$python = Join-Path $runtime 'dependencies\python\python.exe'
$node = Join-Path $runtime 'dependencies\node\bin\node.exe'
$env:HEARTS2LINE_PYTHON = $python
$env:HEARTS2LINE_PLAYWRIGHT = Join-Path $runtime 'dependencies\node\node_modules\playwright'
$env:HEARTS2LINE_BROWSER_SMOKE = '1'
& $python -B -m unittest discover -q
& $node --test tests/test_hearts2line_browser.mjs tests/test_hearts2line_backfill.mjs tests/test_hearts2line_sync_round.mjs tests/test_hearts2line_history.mjs
& $node tests/test_hearts2line_web_sync.mjs
& $node tests/test_hearts2line_web.mjs
& $node tests/test_hearts2line_last_check.mjs
```

## 切换前已验收的真实范围和 GitHub 快照

- **阶段 2A。** Ian 与 Stella 各验证 1 条普通帖和 1 条可独立定位的一级评论，共 4 条。相同记录的第二轮新增 0 条。 [阶段 2A 真实同步验收](../历史资料/Hearts2Line-阶段2A-真实同步验收.md)
- **阶段 2B。** 小范围跨页试验中连续、重启路径各保存 12 条，事件集合一致。重跑完成 3 路，新增 0 条、编辑 0 条、重复 9 条；Stella 评论重跑未完成。这里的试验数来自独立有界验收库。 [阶段 2B 小范围回填验收](../历史资料/Hearts2Line-阶段2B-小范围回填验收.md)
- **早期 GitHub 归档快照。** 实施方案记录了此前的归档提交 `83286a406d1f3fc841a1e019861671c53ab2dee8`。当时从全新目录克隆该提交并恢复到新 SQLite，读回 2 位成员、4 条有平台 ID 的事件、2 条待核观察、0 条已存上文。云端默认入口本次实测的分支提交见新报告。 [早期归档提交](https://github.com/FForzlee/Hearts2Line/commit/83286a406d1f3fc841a1e019861671c53ab2dee8) · [云端迁移阶段 5 验收](./Hearts2Line-云端迁移阶段5-默认入口与整体验收.md)

## 待验证项

- Stella 评论的真实重跑。
- 从 2026-11-01 起（UTC+8，含当天）的完整历史回填。
- 本地网页「检查新动态」按钮的真实在线执行，包括专用会话复用及真实结果。

本段为阶段 5 本地验收。Weverse 登录与 GitHub 上传均未执行，交付后停止。
