# Hearts2Line V1.0

在 Windows 上阅读 Hearts2Hearts 成员 **Ian** 的 Weverse 帖子、评论和回复。支持原文搜索、按日期和类型筛选、按天折叠，以及浅色、深色和跟随系统三种主题。

**[下载单文件版 Hearts2Line.exe](https://github.com/FForzlee/Hearts2Line/releases/download/v1.0/Hearts2Line.exe)** · [查看发布说明和 SHA-256](https://github.com/FForzlee/Hearts2Line/releases/tag/v1.0)

## 快速开始

1. 在 Windows 10 或 11 x64 上双击 `Hearts2Line.exe`。首次运行会自动展开依赖，后续启动复用缓存。无需安装 Python、Node.js 或 Playwright。程序尚未签名，建议从本仓库的 Releases 下载并核对校验值。
2. 启动后程序从 GitHub 加载归档到内存。只阅读无需登录或令牌。加载失败时检查网络，再点「重试加载」。
3. 需要检查新动态时，先点「账号登录」。在专用 Chrome 或 Edge 窗口完成登录，看到 Ian 动态后保持窗口打开，回到程序点确定保存会话。
4. 展开「检查新动态」，勾选帖子和评论（含回复），手动开始检查。两项默认全选，依次执行。按日期或关键词浏览已保存内容不会触发采集。

运行需要 .NET Framework 4.8、Microsoft Edge WebView2 运行时。登录和检查还需 Chrome 或 Edge。窗口跟随显示器的 DPI 缩放。

## 数据保存与隐私

- **云端归档** 默认读取 [FForzlee/Hearts2Line 的 main 分支](https://github.com/FForzlee/Hearts2Line/tree/main/archive)。只展示 Ian 动态，历史记录和关联上文保留。主要保存文字和官方链接，图片及视频可到原页面查看。
- **写入权限** 只有具备目标仓库写权限的用户才能保存云端变更。请在「设置」填写仅授权目标仓库、具有 Contents 读写权限的 GitHub 令牌并重启。环境变量 `HEARTS2LINE_GITHUB_TOKEN` 优先。桌面版保存的令牌由当前 Windows 用户加密保护。请勿分享令牌或浏览器资料。
- **自动写回** 手动检查发现变化时，程序会尝试把归档提交到该仓库。内容按仓库可见性对外提供。没有写入权限时请勿依赖云端保存。上传失败请保留窗口并点「重试上传」，放弃并退出会丢失未上传的变更。
- **检查进度** 默认从 2026 年 12 月 1 日零点（UTC+8）开始，最早日期和浏览器可在「设置」修改，重启生效。再次检查会复用已确认的覆盖区间。遇到限流、登录过期或验证要求时会暂停，请按页面提示处理。

## 更新与故障排查

先确认没有待上传内容并退出旧程序，再替换单文件 EXE。沿用原电脑、Windows 用户和浏览器即可复用本机登录资料与检查进度。网站会话过期时需要重新登录。复制 EXE 到其他电脑不会携带个人数据。

| 位置 | 用途 |
| --- | --- |
| `%LOCALAPPDATA%\Hearts2Line` | 默认个人数据目录，包含设置、浏览器会话、检查摘要、进度和限流记录。请保留 |
| `%LOCALAPPDATA%\Hearts2Line-Cache` | 单文件运行缓存。退出后可清理，下次启动自动重建 |

若设置了 `HEARTS2LINE_HOME`，个人数据将使用指定目录。桌面版与浏览器版默认共用本地端口 8767。若提示端口占用，先退出旧版服务。单独关闭浏览器标签页不会停止服务。

## 从源码运行与构建

本机项目根目录有两个快捷方式。它们包含本机路径，不随源码分发。移动项目后可重新指定目标。每次只需打开其中一个。

| 快捷方式 | 启动目标 | 用途 |
| --- | --- | --- |
| Hearts2Line 桌面版 | `dist/Hearts2Line.exe` | 直接运行单文件版 |
| Hearts2Line 网页版 | `scripts/reader.cmd` | 直接在默认浏览器中打开阅读页，需要本机 Python 环境 |

备用脚本 `scripts/Hearts2Line.cmd` 优先启动单文件版，文件缺失时依次尝试文件夹版、网页版。网页版可用 `scripts/账号登录.cmd` 登录。

程序和网页资源位于 [src](./src/)，测试位于 [tests](./tests/)，Windows 打包工具位于 [packaging](./packaging/)。

构建需要 .NET Framework 4.8 的 x64 C# 编译器、Python 3.12 x64、Pillow 以及与 Python 目录同级的 Node.js 24.24.0 和 Playwright 1.62.1。下列 PowerShell 示例使用本项目的 Codex 运行时目录布局。首次构建会下载并校验 WebView2 SDK 和 Node.js 许可证。构建前请退出桌面版。

```powershell
$runtime = (Get-AppxPackage '*CodexPrimaryRuntime*' | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$env:HEARTS2LINE_PYTHON = Join-Path $runtime 'dependencies\python\python.exe'
$env:HEARTS2LINE_PLAYWRIGHT = Join-Path $runtime 'dependencies\node\node_modules\playwright'
$env:HEARTS2LINE_BROWSER_SMOKE = '1'
& $env:HEARTS2LINE_PYTHON -B -m unittest discover -q
& "$runtime\dependencies\node\bin\node.exe" --test "tests/*.mjs"
& $env:HEARTS2LINE_PYTHON -B packaging/build.py
& $env:HEARTS2LINE_PYTHON -B packaging/verify.py
```

构建输出位于 `dist/`。离线验收使用临时资料模拟登录、检查和写回，覆盖高 DPI、首次展开、缓存复用、损坏修复和退出。请勿将个人配置、令牌或本机登录资料加入发布文件。

本项目为非官方工具，请遵守平台使用规则并尊重内容权利。
