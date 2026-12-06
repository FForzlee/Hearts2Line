# Hearts2Line 前端改版执行方案（GPT 执行用）

> 范围：仅前端呈现与交互。**不改**采集逻辑、归档格式、凭据处理、GitHub 写回、运行方式、状态机与文案语义。
> 说明：本仓库已按此方案实施过一次。若在当前工作区执行，请先 `git status` / `git diff` 确认现状，避免重复或冲突。

---

## 0. 任务

1. 报头从 412px 靛蓝色块瘦身为 64px 细条；页面改为「左状态栏 + 右阅读列」。
2. 条目改为左轨语法：彩色 3px 左轨＝成员自己的话，中性虚线轨＝别人的话（原评论/原帖）。成员名不再出现在引文上方。
3. 成员/类型筛选由下拉框改为胶囊单选（URL 参数不变）；"共 N 组"改为"共 N 条动态 · N 个讨论"。
4. 折叠/展开改为位置稳定：先按变更前的文档坐标算出位移，用绝对 `scrollTo` 补偿，可见条目像素位置不变，其余条目用 transform 平滑归位。
5. 云端页补上悬浮「搜索正文」与阅读位置恢复（原来只有本地页有）；检查结束重载前先保存位置。

---

## 1. 先读这些文件（渲染链路）

```
Hearts2Line.cmd
  └─ src/hearts2line_cloud.py --checks      # CloudServer，端口 8767
       └─ CloudState.page()                 # src/hearts2line_cloud.py 约 552 行
            └─ 复用 src/hearts2line_web.py 的 layout() / render_timeline() / sync_panel()
```

静态资源只有四条固定路由（不要新增）：`/reading.css`、`/reading.js`、`/sync-status.js`、`/check-selection.js`

| 文件 | 作用 |
|---|---|
| `src/hearts2line_web.py` | 页面骨架、筛选表单、时间线与条目 HTML、检查面板 |
| `src/hearts2line_cloud.py` | 云端状态面板、加载/上传/退出页面 |
| `src/hearts2line_web.css` | 全部样式 |
| `src/hearts2line_web_reading.js` | 按天折叠、悬浮搜索、阅读位置恢复 |
| `src/hearts2line_web_status.js` | 检查进度轮询与完成重载 |

本地只读入口 `src/hearts2line_web.py --database` 已退役，但仍被测试使用，不要破坏。

---

## 2. 硬约束（违反即失败）

| 约束 | 事实 | 含义 |
|---|---|---|
| CSP | `default-src 'none'; style-src 'self'; img-src 'self'; script-src 'self'` | 禁止内联 `<style>`、`style=""`、外链字体/图片、`data:` URI。视觉只能用 CSS + 服务端内联 `<svg>`；**不要新增静态资源路由** |
| 运行时指纹 | `hearts2line_cloud.py` 对 `src/` 下所有 `.py/.mjs/.js/.sql/.css/.json` 求哈希 | 改任何前端文件，**正在运行的服务会被判定为旧版**，下次双击拒绝启动。动手前必须先在页面点「退出服务」；若当时有待上传内容，退出会释放它 |
| 仅回环 | 监听 `127.0.0.1`，且校验 Host | 手机布局只能靠视口仿真验证，不要为真机改网络 |
| 服务端渲染 | 内容不依赖 JS | 阅读内容、筛选、分页在无 JS 时必须仍可用；JS 只做增强 |
| 无依赖 | Python 标准库 + 既有 Node/Playwright | 不引入构建步骤、框架或新运行时 |
| 不可破坏 | 采集、归档、凭据、写回、运行方式、状态机 | 一律不动 |

---

## 3. 必须保留的契约（测试与功能依赖）

- `data-*`：`data-total`、`data-groups`、`data-event-id`、`data-kind`、`data-member`、`data-sync-list`、`data-check-outcome`、`data-sync-state`
- `id="entry-N"`、`rel="prev"` / `rel="next"`、`第 N / M 页`
- 官方链接：`<a class="official" href="…" target="_blank" rel="noopener noreferrer">`，属性顺序保持 `href … target … rel …`
- 路由：`/reading.css`、`/reading.js`、`/sync-status.js`、`/check-selection.js`
- 中文文案：`被回复的原评论`、`原帖上文`、`仅存部分原文`、`作者未知`、`时间未知`、`本地暂无…`、`重试上传`、`放弃未上传内容并退出`、`继续阅读`、`清空搜索`、`搜索正文`、`应用筛选`、`更多筛选`、`收起 Ian` / `展开 Ian`、`检查新动态`、`退出服务`、`在 Weverse 查看…` 系列
- `.body-copy` 的 `white-space: pre-wrap`（忠实呈现换行与 emoji）
- 浏览过程：**0 个外部请求、0 次 `/sync` POST**

---

## 4. 改动一：报头与页面框架

### 现状
`<header class="top">` 在左栏内，桌面是 381×412 的靛蓝方块（含 wordmark、三个旋转椭圆、退出服务），手机是 130px 通栏。实测首张卡片位置：桌面 307px、手机 480px。

### 目标
- 报头：全宽细条，桌面 64px、手机 56px，靛蓝底、白字；左 wordmark（"2" 保持粉色）+ `Ian & Stella`；右「退出服务」。
- 保留 `<h1 class="sr-only">动态手记</h1>` 在报头内（测试按 heading 名称查找）。
- 报头移出网格，作为 `main.workspace` 的兄弟节点。
- `main.workspace` 桌面（≥61rem）两列：`minmax(260px, 320px) minmax(0, 1fr)`，间距 `clamp(2rem, 4.5vw, 4rem)`；手机单列，状态栏在上、阅读列在下。
- 状态面板放入新的 `.side-column`，阅读列保持 `#reading.reading-column`。

### 结构（`layout()`）

```html
<header class="top">
  <div class="identity">
    <a class="wordmark" href="/">Hearts<span>2</span>Line</a>
    <h1 class="sr-only">动态手记</h1>
    <p>Ian &amp; Stella</p>
  </div>
  <span class="site-graphic" aria-hidden="true"><i></i><i></i><i></i></span>
  <form class="exit-form" method="post" action="{quit_action}">
    <input type="hidden" name="token" value="{token}">
    <button class="quiet" type="submit">退出服务</button>
  </form>
</header>
<main class="workspace">
  <div class="side-column">{panel}</div>
  <div id="reading" class="reading-column" tabindex="-1">{inner}</div>
</main>
```

### 关键 CSS

```css
.top { display: flex; align-items: center; gap: .9rem; min-height: 64px;
       padding: .55rem 1.1rem; background: var(--brand); color: #fff; }
.exit-form { margin-inline-start: auto; }
.workspace, .foot { width: min(1180px, 100% - 8vw); margin-inline: auto; }
.workspace { display: grid; gap: 1.25rem; padding-block: 1.25rem 2rem; align-items: start; }
@media (min-width: 61rem) {
  .workspace { grid-template-columns: minmax(260px, 320px) minmax(0, 1fr);
               gap: clamp(2rem, 4.5vw, 4rem); padding-top: 1.75rem; }
}
@media (max-width: 40rem) { .workspace, .foot { width: calc(100% - 2rem); } .top { padding-inline: 1rem; } }
```

### 验证
- 1320 / 390 / 320 三种宽度：`document.documentElement.scrollWidth <= clientWidth`。
- 首张卡片位置：桌面 ≤300px、手机 ≤350px（改前 307 / 480）。
- `.top` 内仍能按名称找到「动态手记」与「退出服务」。

---

## 5. 改动二：条目左轨语法

### 现状问题（实测）
真实归档 54 条中 41 条是回复；一个讨论串 39 张卡全是 Ian；成员正文**中位 11 字符**（32/54 ≤12 字符）；页面出现 **81 处「仅存部分原文」**、**40 处「作者未知」**、**96 个官方链接**。一张回复卡高 232px，其中成员正文只有 25px（约 11%）。成员名在引文**上方**，扫读时容易把引文误读成成员的话。

### 目标结构（`event_card()`）

```html
<article id="entry-N" class="entry card" data-event-id data-kind data-member [data-continuation]>
  <header class="entry-head">
    <h3 class="entry-name">Ian</h3><span class="kind">回复</span>
    <!-- 跨天时：<span class="event-date">2026-12-02</span> -->
  </header>
  <section class="context-quote" data-member="">…</section>
  <div class="artist-copy">
    <div class="entry-text"><div class="body-copy" lang="ko">나 오늘 먹었어!</div></div>
    <div class="entry-side"><span class="note">仅存部分原文</span><span class="event-time">19:08</span></div>
  </div>
  <div class="official-links">…</div>
</article>
```

规则：

1. **左轨**：`border-inline-start: 3px solid var(--member)`；`--member` 由 `data-member` 决定（Ian 蓝 `#2f5fbf`、Stella 玫红 `#c2416b`，其他用墨色）。**取消整卡满底色**。
2. **引文**：中性 `1px dashed` 左轨 + 被引用作者的淡底（粉丝/未知用中性灰 `#f4f2ee`）。引文**永远在正文上方**，成员名**永远不在引文上方**。
3. **引文说明行**：标签、作者、时间、「仅存部分原文」合并到一行；未知作者用 `<span class="context-author is-unknown">作者未知</span>`（不要用 `<strong>`）。
4. **时间与提示**：放进正文右侧的 `.entry-side`（`grid-template-columns: minmax(0, max-content) auto; justify-content: start`），短句时时间紧跟正文，长文时在正文块右上。
5. **连续同成员条目**：同一讨论串内与上一条同成员时加 `data-continuation`，`.entry-head` 视觉隐藏但保留在无障碍树中（`position:absolute; width:1px; height:1px; clip-path: inset(50%)`）。仅媒体帖不参与。
6. **链接**：原评论链接从引文内部移到条目末尾的链接行（`parent_quote()` 不再输出链接，返回 URL 由 `event_card()` 追加）。原帖上文的链接仍留在引文内。
7. **长引文**：默认 3 行截断（`-webkit-line-clamp: 3`），JS 检测到被截断时追加「展开/收起」按钮；无 JS 时不截断。
8. **缺上文**：云端模式下若本地没有原帖上文，渲染一行静态说明，**不要**渲染"展开后什么都没有"的 `<details>`。
9. 保留 `lang="ko"` 于 `.body-copy`；字体栈韩文优先。

### 关键 CSS

```css
.card { --member: var(--ink); min-width: 0; padding: .65rem 0 .65rem .9rem;
        border-inline-start: 3px solid var(--member); }
.card[data-member="ian"] { --member: var(--ian); }
.card[data-member="stella"] { --member: var(--stella); }
.card > * { max-inline-size: 46em; }
.card[data-continuation] > .entry-head { position: absolute; width: 1px; height: 1px;
        overflow: hidden; clip-path: inset(50%); white-space: nowrap; margin: 0; }
.artist-copy { display: grid; grid-template-columns: minmax(0, max-content) auto;
        justify-content: start; gap: .15rem .9rem; align-items: start; font-size: 1.0625rem; }
.entry-side { display: flex; flex-direction: column; align-items: flex-end; gap: .15rem;
        font-size: .75rem; color: var(--ink-3); }
.context-quote { display: flex; flex-wrap: wrap; align-items: baseline; column-gap: .5rem;
        margin: .45rem 0 .55rem; padding: .5rem .75rem .55rem;
        background: var(--member-tint); border-inline-start: 1px dashed var(--control); }
.context-quote > blockquote, .context-quote > p, .context-quote > .official { flex: 1 1 100%; }
.context-quote .body-copy { display: -webkit-box; -webkit-box-orient: vertical;
        -webkit-line-clamp: 3; overflow: hidden; }
.context-quote.is-open .body-copy, .context-quote.is-measuring .body-copy {
        display: block; -webkit-line-clamp: unset; overflow: visible; }
```

### 验证
- 卡片子元素顺序：`entry-head` → `context-quote` → `artist-copy` → `official-links`。
- 同一讨论串内同成员连续条目：`data-continuation` 数量 = 连续同成员条目数 − 1（含"帖子→同成员评论"）。
- 回复卡高度 ≤190px，正文占比 ≥15%（改前 232px / 11%）。
- 长引文出现「展开」，点击后高度变大，再点回到原高度。
- `.body-copy` 的 `white-space` 仍为 `pre-wrap`；多行韩文与 emoji 不丢字符。

---

## 6. 改动三：筛选胶囊与计数文案

### 现状
`<select name="member">`、`<select name="kind">`；计数文案 `共 N 组 · M 条动态`；每页选项 `N 组`。

### 目标
- `member`、`kind` 改为**单选胶囊组**（`input type="radio"`，**name 与 value 完全不变**：`member` ∈ `{"", "ian", "stella"}`，`kind` ∈ `{"", "post", "comment", "reply"}`）。
- 保留两个提交按钮：`搜索`（主）与 `应用筛选`（筛选区内）；保留 `重置筛选`、`清空搜索` 链接与 `更多筛选 · N 项已启用` 摘要。
- 计数文案：`共 <b>M</b> 条动态 · <b>N</b> 个讨论`，**保留** `data-total` / `data-groups` 属性。
- 每页选项文案：`N 个讨论`。

### 结构

```html
<div class="chip-group" role="radiogroup" aria-label="成员">
  <label class="chip"><input type="radio" name="member" value="" checked><span>全部</span></label>
  <label class="chip"><input type="radio" name="member" value="ian"><span>Ian</span></label>
  <label class="chip"><input type="radio" name="member" value="stella"><span>Stella</span></label>
</div>
```

```css
.chip-group { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 2px; min-height: 44px;
        padding: 3px; border: 1px solid var(--control); border-radius: 999px; background: var(--surface); }
.chip { position: relative; display: inline-flex; min-width: 0; }
.chip input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
.chip span { display: inline-flex; align-items: center; min-height: 36px; padding: .2rem .8rem;
        border-radius: 999px; font-size: .8125rem; font-weight: 600; color: var(--ink-2); white-space: nowrap; }
.chip input:checked + span { background: var(--ink); color: var(--paper); }
.chip input:focus-visible + span { outline: 2px solid var(--focus); outline-offset: 2px; }
```

### 验证
- URL 参数与行为不变：`?member=ian&kind=comment&start=…&end=…&size=3&page=2` 结果与改前一致。
- 选中态可读回：`[name="member"]:checked` 的 `inputValue()`。
- 键盘可达：Tab 进入单选组、方向键切换、焦点环可见。

---

## 7. 改动四：折叠/展开位置稳定

### 现状问题
`hearts2line_web_reading.js` 用 `card.hidden = true` 瞬时隐藏，被隐藏内容在视口上方时，可见条目会整段跳出视口。

### 目标算法（务必按此实现，已验证可行）

1. **变更前**读取所有卡片的文档坐标（`getBoundingClientRect().top + window.scrollY`）与受影响卡片的高度。
2. 应用 `hidden`（受影响的卡片，以及全部卡片都被隐藏的 `.thread`）。
3. 展开时（`hide === false`）在变更后补测受影响卡片的高度与坐标。
4. 选锚点：第一个**不受影响、仍可见、且变更前位于视口内**的卡片。
5. `shift(card)` = 位置在 `card` 之上的受影响卡片高度之和；`scrollTo(0, startScroll ± shift(anchor))`（收起取减、展开取加）。
6. 对其余仍可见且在视口附近的卡片，用 `transform: translateY(shift(card) - shift(anchor))` 钉在原位，下一帧过渡到 `none`。
7. `prefers-reduced-motion: reduce` 时只做第 5 步的滚动补偿，不加 transform。
8. 找不到锚点（视口内全是被折叠的卡片）时不做补偿。

### 参考实现

```js
function toggle(entries, groups, ownCards, hide) {
    const cards = [...entries.querySelectorAll(".card")];
    const affected = new Set(ownCards);
    const startScroll = window.scrollY;
    const tops = new Map();
    for (const card of cards) {
        if (!card.hidden) tops.set(card, card.getBoundingClientRect().top + startScroll);
    }
    const heights = new Map();
    if (hide) for (const card of ownCards) heights.set(card, card.getBoundingClientRect().height);
    for (const card of ownCards) card.hidden = hide;
    for (const { thread, cards: threadCards } of groups) thread.hidden = threadCards.every(card => card.hidden);
    if (!hide) {
        for (const card of ownCards) {
            const rect = card.getBoundingClientRect();
            tops.set(card, rect.top + window.scrollY);
            heights.set(card, rect.height);
        }
    }
    const anchor = cards.find(card => !affected.has(card) && !card.hidden
        && tops.get(card) > startScroll && tops.get(card) < startScroll + window.innerHeight);
    if (!anchor) return;
    const shiftOf = card => {
        let shift = 0;
        for (const [other, height] of heights) if (tops.get(other) < tops.get(card)) shift += height;
        return shift;
    };
    const anchorShift = shiftOf(anchor);
    window.scrollTo(0, startScroll + (hide ? -anchorShift : anchorShift));
    if (reduced.matches) return;
    const moved = [];
    for (const card of cards) {
        if (card.hidden || affected.has(card)) continue;
        const delta = shiftOf(card) - anchorShift;
        if (!delta) continue;
        const rect = card.getBoundingClientRect();
        if (rect.bottom < -200 || rect.top > window.innerHeight + 200) continue;
        card.style.transform = `translateY(${delta}px)`;
        moved.push(card);
    }
    if (!moved.length) return;
    requestAnimationFrame(() => {
        for (const card of moved) {
            card.style.transition = "transform 200ms var(--ease)";
            card.style.transform = "";
        }
    });
    window.setTimeout(() => { for (const card of moved) card.style.transition = ""; }, 260);
}
```

### 必须同时做
- `html { overflow-anchor: none; }`（否则浏览器滚动锚定会与手动补偿叠加）。
- 折叠按钮保持 `aria-expanded` / `aria-controls`，文案 `收起 Ian` ↔ `展开 Ian`。

### 五个已踩过的坑
1. **不要在隐藏之后再读位置**：文档变矮时浏览器会同步钳制 `scrollY`，读到的位置已被改写。必须用变更前的文档坐标算位移。
2. **不要用 `scrollBy` 做补偿**：钳制后再相对滚动会叠加出错。用绝对 `scrollTo(0, startScroll ± shift)`。
3. **必须关掉滚动锚定**，否则手动补偿会被抵消或叠加。
4. **Playwright 的 `.click()` 会先滚动页面**，导致 `startScroll` 与真实点击不同。测位置稳定性时用 `page.evaluate(() => button.click())` 触发。
5. 补偿量需要滚动到负值时浏览器会钳制到 0，此时可见内容会有小幅上移（不会跳出视口），这是可接受的边界。

### 验证
- 滚动到某天中间（视口内有非该成员条目）→ 点「收起 X」→ 该条目 `getBoundingClientRect().top` 变化 ≤2px；再点「展开 X」同样 ≤2px。
- 减少动态效果下同样成立，且没有任何元素带 `style.transform`。
- 折叠/展开过程不产生新的网络请求。

---

## 8. 改动五：云端页悬浮搜索与阅读位置恢复

### 现状问题
`hearts2line_web_reading.js` 中的 `if (document.body.hasAttribute("data-cloud")) return;` 提前返回，导致云端页：悬浮「搜索正文」永不出现（HTML 里有、永远 `hidden`）、sessionStorage 阅读位置恢复被跳过；而 `hearts2line_web_status.js` 在检查结束时会 `location.reload()`，直接丢失阅读位置。

### 目标
1. 删除该提前返回，让悬浮搜索与位置恢复在云端页同样生效。
2. 保留"云端不自动展开 `.sync-details`"这一差异（用 `cloud` 变量判断，而不是提前 return）。
3. 悬浮按钮改为**类名 + visibility**控制（不要用 `hidden` 属性），隐藏时不可聚焦：

```css
.search-shortcut { position: fixed; z-index: 3; inset: auto 1rem 1rem auto; min-height: 44px;
        padding-inline: 1.1rem; border-radius: 999px; background: var(--surface);
        border: 1px solid var(--control); box-shadow: 0 2px 10px #1e1c1a26;
        opacity: 0; visibility: hidden; transform: translateY(.5rem); pointer-events: none;
        transition: opacity 160ms var(--ease), transform 160ms var(--ease), visibility 0s linear 160ms; }
.search-shortcut.is-visible { opacity: 1; visibility: visible; transform: none; pointer-events: auto;
        transition: opacity 160ms var(--ease), transform 160ms var(--ease), visibility 0s; }
```
   JS：`shortcut.classList.toggle("is-visible", belowSearch)`（原来写 `shortcut.hidden = …`）。

4. 暴露保存钩子，检查结束重载前调用：

```js
// reading.js
function save(returning) {
    try { sessionStorage.setItem(key, JSON.stringify({ ...(lastVisible || position()), returning })); }
    catch { /* 存储不可用时继续浏览 */ }
}
window.hearts2lineReading = { save: () => save(true) };
```
```js
// status.js，在 location.reload() 之前
window.hearts2lineReading?.save();
window.location.reload();
```

5. `pageshow` 的恢复逻辑保持不变（`saved.returning && saved.path === location.pathname + location.search` 才恢复）。
6. 有快照时不再每秒整页刷新：`layout()` 的 meta refresh 只在**没有快照**时注入；有快照时由 `reading.js` 轮询 `/__health`（只读 `loading` 字段），`loading === false` 时保存位置并刷新一次。

### 验证
- 云端页：滚过工具条后右下角出现「搜索正文」，回到顶部后消失且不可聚焦。
- 云端页：滚动 → 搜索 → 点「清空搜索」→ URL 与滚动位置都恢复（±2px）。
- 检查结束触发的重载后阅读位置仍在。
- 浏览全程 0 外部请求、0 次 `/sync` POST。

---

## 9. 实施顺序与每步验证

| 步骤 | 涉及文件 | 验证 |
|---|---|---|
| 0 前置 | — | 确认 8765/8766/8767 空闲；已在页面「退出服务」且无待上传；跑一遍现有测试留基线 |
| 1 令牌与框架 | `hearts2line_web.css`、`hearts2line_web.py`（`layout`） | 三种宽度无横向滚动；首卡位置达标；报头内仍可按名称找到「动态手记」「退出服务」 |
| 2 条目与讨论串 | `hearts2line_web.py`（`event_card`、`thread_html`、`context_quote`、`body_html`、`root_quote`） | 结构顺序、`data-continuation`、回复卡高度、长引文展开、`pre-wrap` |
| 3 筛选与计数 | `hearts2line_web.py`（`filter_form`、`timeline_content`） | URL 参数结果不变；选中态可读回；键盘可达 |
| 4 折叠稳定性 | `hearts2line_web_reading.js`、`hearts2line_web.css` | 可见条目位移 ≤2px；减少动态下无 transform |
| 5 云端搜索与位置 | `hearts2line_web_reading.js`、`hearts2line_web_status.js`、`hearts2line_cloud.py` | 悬浮按钮出现/消失；搜索后位置恢复；重载后位置仍在 |
| 6 整体验收 | — | 全量测试 + 截图 + 列未验证项 |

---

## 10. 测试改造清单

**保持不变（契约）**：分组与翻页顺序对照独立 SQLite 基线、0 外部请求、浏览 0 次 `/sync` POST、`pre-wrap`、链接属性、`data-*`、中文文案、退出与健康检查。

**需要更新（实现细节）**：
- `tests/test_hearts2line_web.mjs`：卡片子元素顺序、精确背景色（改为 `rgb(238,243,252)` / `rgb(252,238,243)` / `rgb(244,242,238)`，卡片改查 `border-inline-start-color`）、`.sync-panel`/`.top` 几何、`[name="member"]` 改为 `[name="member"]:checked` 与 `input[name="member"][value="…"]` 的 `check()`、原评论链接改为在卡片内按名称查找。
- `tests/test_hearts2line_web_sync.mjs`、`tests/test_hearts2line_last_check.mjs`：同上（`selectOption` → `check()`）。
- `tests/test_hearts2line_web.py`：摘录断言里的 `class="body-copy hit-excerpt"` 需与实际属性顺序一致。
- 建议新增：折叠位置稳定性、连续条目、长引文展开、云端悬浮搜索、减少动态效果的用例。

**运行方式**（项目根目录）：

```powershell
$rt = (Get-AppxPackage '*CodexPrimaryRuntime*' | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation
$env:HEARTS2LINE_PYTHON = Join-Path $rt 'dependencies\python\python.exe'
$env:HEARTS2LINE_PLAYWRIGHT = Join-Path $rt 'dependencies\node\node_modules\playwright'
$env:HEARTS2LINE_BROWSER_SMOKE = '1'
& $env:HEARTS2LINE_PYTHON -B -m unittest discover -q
node --test tests/test_hearts2line_browser.mjs tests/test_hearts2line_backfill.mjs tests/test_hearts2line_sync_round.mjs tests/test_hearts2line_history.mjs tests/test_hearts2line_increment.mjs tests/test_hearts2line_coverage.mjs tests/test_hearts2line_rendered_ingest.mjs
node tests/test_hearts2line_web.mjs
node tests/test_hearts2line_web_sync.mjs
node tests/test_hearts2line_last_check.mjs
```

---

## 11. 验收标准与实测基线

| 指标 | 改前 | 目标 |
|---|---|---|
| 报头高度（桌面 / 手机） | 412px / 130px | 64px / 56px |
| 首张卡片位置（桌面 1320 / 手机 390） | 307px / 480px | ≤300px / ≤350px |
| 回复卡高度（成员正文占比） | 232px（11%） | ≤190px（≥15%） |
| 横向滚动、内容裁切（1320/390/320） | — | 0 |
| 折叠后可见条目位移 | 会跳出视口 | ≤2px |
| 浏览外部请求 / `/sync` POST | 0 / 0 | 0 / 0 |

功能验收：阅读、搜索、筛选、折叠、翻页均可操作；连续短回复、多行韩文、emoji、带原评论与缺上文的记录排版正确；主要控件键盘可达、焦点清晰；开启 `prefers-reduced-motion` 后仍能理解状态变化；离线夹具覆盖正常阅读、搜索无结果、加载失败、待上传。

---

## 12. 交付物

1. 改动后的 `src/` 五个前端文件与更新后的测试。
2. 桌面（1320×900）与手机（390×844）实际页面截图。
3. 全量测试结果。
4. 未验证项清单（至少包含：真机不可达、待上传页面仅测试验证、可选增强未实施）。