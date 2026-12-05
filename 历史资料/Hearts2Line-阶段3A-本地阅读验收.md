# Hearts2Line 阶段 3A 本地阅读验收

验收日期为 2026-12-05（UTC+8）。

## 使用入口

双击 [打开 Hearts2Line.cmd](../Hearts2Line.cmd) 后，Windows 默认浏览器打开 `http://127.0.0.1:8765/`。重复双击会用同一个服务打开页面。点右上角「退出服务」即可停止，也可以回启动窗口按 `Ctrl+C`。原有 `阅读本地历史.cmd`（当时的入口） 继续提供命令行阅读。

两个入口共用解释器定位与数据目录选择。默认库为 `%LOCALAPPDATA%\Hearts2Line\timeline.sqlite`，可用 `HEARTS2LINE_HOME` 指定其他目录。阶段 3A 使用 Python 标准库和本地 CSS，避开项目默认解释器中缺失的 Flask 依赖。查询以 SQLite 的 `mode=ro` 和 `query_only` 打开文件，两个入口共用 2026-11-01 00:00（UTC+8，含当天）的时间边界。页面按成员、类型及 UTC+8 日期筛选，按字面搜索已存原文，并提供分页和上文展开。日期仅确认到日时保留该精度。

## 本机现有库

按正常 Windows 文件关联启动项目里的双击入口，启动环境采用默认解释器、数据目录和端口。系统关联为 Chrome，并观察到 Hearts2Line 页面打开。重复启动返回 0，仍由同一进程监听 `127.0.0.1:8765`。在浏览器中点击「退出服务」后，入口进程结束，端口停止监听。数据库文件的 SHA-256、大小和修改时间在验收前后一致。

| 条件 | 页面条数 | 同条件本地只读查询 |
|---|---:|---:|
| 默认时间线 | 4 | 4（命令行阅读也为 4） |
| 每页 3 条，第一页 / 第二页 | 3 / 1 | 3 / 1，顺序和记录 ID 一致 |
| Ian 评论，2026-11-01 当天 | 0 | 0 |
| 从现有记录选择成员、类型和同一天 | 1 | 1 |
| 原文片段搜索 | 1 | 1 |

Chrome 验收从第一次打开前开始拦截所有非本地来源的页面网络请求。现有库的打开、重载、筛选、搜索、前后翻页及退出总共观察到 **0 个外部页面请求**。计数范围为测试页面及其浏览器上下文，浏览器自身的后台服务在范围之外。

## 临时虚构样本

| 检查 | 结果 |
|---|---|
| 日期边界 | 默认窗口 4 条。筛选 11 月 1 日得到 3 条，包含 UTC+8 零点与日期精度为日的样本。前一秒、次日零点和时区待核的样本均被排除。 |
| 筛选、搜索与分页 | Ian 当天的评论 1 条。含中韩文、表情及 `%`、`_`、引号和 HTML 字样的内容可按字面搜索，命中 1 条。无匹配时总数 0 并显示提示。两页分别 3 条和 1 条。 |
| 上文 | 可展开已存原帖。缺上文显示「上文不可见」，未知正文显示「本地暂无正文」。 |
| 媒体 | 照片与视频共用一个页面时显示合并的官方文字链接。点击后发起一次指向预期 HTTPS 官方地址格式的样本跳转，已被拦截。非法地址省略。 |
| 网络 | 临时库普通浏览 **0 个外部页面请求**。主动点击样本链接单独计 **1 次外部导航尝试、0 次放行**。 |
| 空库与保护 | 缺库显示提示且目录未创建。零字节文件和空 SQLite 库均显示提示。只读连接拒绝写入，样本库内容与修改时间保持一致。 |
| 监听与退出 | 只绑定回环地址。拒绝非本机 Host、错误退出令牌及跨站退出请求。 |

## 改动文件

| 文件 | 改动 |
|---|---|
| `打开 Hearts2Line.cmd`、`hearts2line_python.cmd`、`阅读本地历史.cmd` | 新增网页入口与共用启动检查，保留命令行阅读。 |
| `hearts2line_web.py`、`hearts2line_web.css` | 本机 HTTP 服务、只读时间线、筛选、搜索、分页、上文、官方链接和退出。 |
| `hearts2line_data.py`、`hearts2line_sync.py` | 共用只读连接、时间线查询和计数。`hearts2line_sync.py` 的改动限于本地 `read` 命令。 |
| `test_hearts2line_web.py`、`test_hearts2line_web.mjs` | 新增临时库与浏览器拦截验收。 |

## 复现命令与结果

从项目目录打开 PowerShell。以下命令使用本机 Codex 运行时及已安装的 Chrome。

```powershell
$runtime = (Get-AppxPackage '*CodexPrimaryRuntime*' |
  Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$python = Join-Path $runtime 'dependencies\python\python.exe'
$node = Join-Path $runtime 'dependencies\node\bin\node.exe'

& $python -B -m unittest discover -q

$env:HEARTS2LINE_PYTHON = $python
$env:HEARTS2LINE_PLAYWRIGHT = Join-Path $runtime 'dependencies\node\node_modules\playwright'
$env:HEARTS2LINE_BROWSER_SMOKE = '1'
& $node --test test_hearts2line_browser.mjs test_hearts2line_backfill.mjs
& $node test_hearts2line_web.mjs
```

| 命令 | 结果 |
|---|---|
| Python `unittest discover -q` | 35 项通过，含原 30 项及阶段 3A 新增 5 项 |
| 原 Node／Chrome 回归 | 12 项通过，0 跳过 |
| `test_hearts2line_web.mjs` | 临时库验收通过 |
| `test_hearts2line_web.mjs <现有数据库路径> http://127.0.0.1:8765/ --exit` | 从双击启动的现有库验收通过，页面退出成功 |

复测现有库时，先从资源管理器双击入口使用默认环境启动服务，然后在设置了测试解释器和 Playwright 的终端运行表中最后一条，数据库路径为 `Join-Path $env:LOCALAPPDATA 'Hearts2Line\timeline.sqlite'`。省略 `--exit` 可在测试后继续使用该服务。

本次验证的是本机阅读和链接指向，官方媒体页的在线可达性留待实际点击时确认。阶段 3A 到此结束，手动在线更新接线、Stella 评论补跑和远端归档留待后续审查。
