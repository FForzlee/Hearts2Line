# Hearts2Line 阶段 3B 手动检查验收

验收日期为 2026-12-05（UTC+8）。

## 使用范围

从 [打开 Hearts2Line.cmd](./打开%20Hearts2Line.cmd) 打开时间线。点击「检查新动态」后，后台复用已有 `sync` 的首批检查流程、项目专用 Chrome 配置和当前窗口使用的 SQLite。检查 Ian、Stella 的帖子和评论四个列表，每个列表最多保存一条合格记录。结果表逐列表显示新增、编辑、重复、跳过、错误及原因。跳过包含首批里识别出的受限项和类型或身份不合格项。结果只代表本轮首批。

按钮使用本地 POST。服务器检查本机 Host、精确同源和防伪令牌，并以页面提交代次把正在执行的请求和同一轮的迟到重复提交合并。运行期间可以继续浏览；结果返回后保留已应用的筛选、搜索和分页参数，重新读取本地结果。网页读取始终使用 SQLite 只读连接。

后台使用同一专用配置的无界面 Chrome。登录失效、官方要求验证或限流时停止后续读取，保留本轮此前已提交的记录、未检查列表及阶段 2B 断点。页面显示暂停原因，下一轮由用户主动发起。运行时退出按钮会提示等待本轮结束。

## 模拟同步结果

| 场景 | 实测结果 |
|---|---|
| 打开、重载、搜索、翻页和读取状态 | 模拟器调用 0 次。伪造的 Host、跨站或缺失 Origin、错误令牌和错误表单格式均被拒绝。 |
| 点击与并发 | Chrome 两个标签各提交一次，实际模拟任务 1 次。HTTP 回归也覆盖运行期间的重复点击，以及任务完成后的旧表单重放。 |
| 成功 | 模拟器收到网页所选临时库的完整路径。任务执行期间筛选仍读到 1 条，结束后两个标签分别在已应用的筛选下读到 2 条。 |
| 登录失效、验证、限流 | 三种模拟暂停均显示原因。当前读写流程保留此前成功结果，后续列表显示「本轮未检查」，不会重试。模拟暂停验收中，已有记录、断点、文件内容和修改时间一致。 |
| 运行异常、SQLite 写入失败 | 读取仍可用。模拟的后续写入失败报出错误，保留此前列表的成功计数。 |
| 浏览器外部请求 | 阶段 3B 浏览器验收从页面初次打开前拦截所有非本地页面请求，观察到 0 次。 |

模拟成功轮的结果表如下。

| 列表 | 新增 | 编辑 | 重复 | 跳过 | 错误 |
|---|---:|---:|---:|---:|---:|
| Ian 帖子 | 1 | 0 | 0 | 0 | 0 |
| Ian 评论 | 0 | 1 | 0 | 2 | 0 |
| Stella 帖子 | 0 | 0 | 1 | 0 | 0 |
| Stella 评论 | 0 | 0 | 0 | 0 | 0 |

以上计数由模拟器提供，用于核对页面显示。临时库实际写入了一条虚构帖子用于验证自动重读。编辑、重复和跳过的计数规则由独立的 Node 首批流程回归验证。

## 阶段 3A 离线浏览器回归

阶段 3A 的测试脚本原样复跑。临时库默认 4 条，分页 3 / 1，组合筛选与特殊字符搜索均命中 1 条，普通浏览外部请求 0 次。虚构媒体链接的主动跳转单独记录 1 次拦截，0 次放行。

现有库从正常双击入口启动后，以拦截外部请求的 Chrome 复跑。默认 4 条、分页 3 / 1、有匹配的组合筛选 1 条、搜索 1 条，均与独立只读查询一致。普通浏览外部请求 0 次，数据库文件校验值和修改时间一致，网页退出后监听关闭。

## 改动与复现

| 文件 | 改动 |
|---|---|
| `hearts2line_web.py`、`hearts2line_web.css`、`hearts2line_web_status.js` | 按钮、结果表、POST 校验和本地状态查询。 |
| `hearts2line_web_sync.py`、`hearts2line_sync.mjs` | 单任务协调、已有首批流程的后台接线、暂停与逐列表计数。 |
| `test_hearts2line_web_sync.py`、`test_hearts2line_web_sync.mjs`、`test_hearts2line_sync_round.mjs` | HTTP、并发浏览器及首批同步模拟回归。 |

在项目目录的 PowerShell 中运行。测试需能连接本机回环端口。

```powershell
$runtime = (Get-AppxPackage '*CodexPrimaryRuntime*' |
    Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$python = Join-Path $runtime 'dependencies\python\python.exe'
$node = Join-Path $runtime 'dependencies\node\bin\node.exe'
$env:HEARTS2LINE_PYTHON = $python
$env:HEARTS2LINE_PLAYWRIGHT = Join-Path $runtime 'dependencies\node\node_modules\playwright'
$env:HEARTS2LINE_BROWSER_SMOKE = '1'

& $python -B -m unittest discover -q
& $node --test test_hearts2line_browser.mjs test_hearts2line_backfill.mjs test_hearts2line_sync_round.mjs
& $node test_hearts2line_web.mjs
& $node test_hearts2line_web_sync.mjs
```

Python **39 项通过**（原 35 项、新增 4 项），Node／Chrome **16 项通过、0 跳过**（原 12 项、新增 4 项），两套网页验收均通过。复测现有库时，可从资源管理器双击入口，再运行 `& $node test_hearts2line_web.mjs (Join-Path $env:LOCALAPPDATA 'Hearts2Line\timeline.sqlite') http://127.0.0.1:8765/ --exit`。

## 真实在线与后续事项

真实在线按钮本轮执行 **0 次**。本机专用 Chrome 会话在后台模式下的实际复用，以及真实 Weverse 响应、计数和暂停行为，留待用户主动检查时实测。现有库验证仅覆盖离线阅读。

- Stella 评论重跑仍是独立验收项。
- 2026-11-01（UTC+8，含当天）历史回填仍是独立任务。
- GitHub 归档仍是独立任务。

阶段 3B 到此交付审查。
