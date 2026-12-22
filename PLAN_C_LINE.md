# C 线实施计划：仪表盘/看板增强

> 范围基线：grilling 需求确认稿（C1 持久化 + C2 KPI 卡 + C4 布局主题：E1 视觉主题 + F2 网格拖拽 + 响应式；排除 C3 推送/C4 打印主题）

## 1. 当前状态

**前端**（`static/canvas.html`，1184 行）：
- **存储**：localStorage（`sqlquery_canvas_dashboards_v1`），`persist()`/`restore()` 函数（395-416 行）。
- **卡片类型**：COMP_TYPES 定义 5 种（line/bar/pie/table/metric，310-316 行）。
- **指标卡**：metric 类型渲染"大数字+标签+来源"（649-662 行），**无趋势箭头/环比**。
- **拖拽**：resize-handle 支持调整大小（startResize，863-890 行），**无卡片位置拖拽排序**。
- **主题**：ECharts 硬编码 `'dark'`（700 行），**无深色/浅色切换**。
- **布局**：CSS Grid（GRID_COLS 列），卡片 `gridColumn: span w` / `gridRow: span h`。

**后端**（`src/web_main.py`）：
- `/canvas` 路由（1871 行）返回 canvas.html。
- **无 canvas 数据持久化端点**（仪表盘配置仅存浏览器）。

**关键约束**：
- 前端无构建工具（纯 HTML + 内联 JS），所有改动在 canvas.html 内完成。
- 服务端存储需新增端点（SQLite 或文件，项目已有 SQLite 使用先例：approvals.sqlite3）。
- 响应式需 CSS 媒体查询 + Grid 自适应。

## 2. 推荐实现路径

### 步骤 C1：持久化存储（服务端）

**改什么**：
1. `src/web_main.py` 新增端点：
   - `GET /admin/canvas-dashboards`：列出所有仪表盘（名称+卡片数）。
   - `GET /admin/canvas-dashboards/{name}`：获取指定仪表盘配置。
   - `PUT /admin/canvas-dashboards/{name}`：保存/更新仪表盘配置。
   - `DELETE /admin/canvas-dashboards/{name}`：删除仪表盘。
2. 存储实现：SQLite（`data/canvas.sqlite3`），表 `dashboards(name TEXT PRIMARY KEY, config TEXT, updated_at TEXT)`。
3. `static/canvas.html` 改造：
   - `persist()` 改为调用 `PUT /admin/canvas-dashboards/{name}`（异步，失败降级 localStorage）。
   - `restore()` 改为调用 `GET /admin/canvas-dashboards`（失败降级 localStorage）。
   - 新增"同步状态"提示（已保存/保存中/离线）。

**为什么**：C1 是需求确认稿确定的范围；服务端存储解决"换浏览器/清缓存丢失"问题。

**衔接**：C1 存储的仪表盘配置被 C2（KPI 卡数据）和 C4（布局位置）复用。

**验证**：
- 端点测试：GET/PUT/DELETE 往返一致。
- 浏览器测试：保存后换浏览器/清缓存仍能恢复。

### 步骤 C2：KPI 指标卡增强（趋势箭头+环比）

**改什么**：
1. `static/canvas.html` metric 卡片渲染增强（649-662 行）：
   - 新增趋势箭头：↑（上升）/ ↓（下降）/ →（持平），基于环比数据。
   - 新增环比显示："+12.5%" / "-3.2%"，颜色编码（上升绿/下降红/持平灰）。
   - 数据来源：卡片配置新增 `compare_field`（环比字段名）或自动推断（如有时间字段则取最近两期对比）。
2. 卡片配置扩展：metric 类型新增 `trend` 字段（`{value: number, direction: 'up'|'down'|'flat', compare_text: string}`）。
3. 问数页"存入画布"时自动计算趋势：如果结果集有时间字段，取最近两期计算环比。

**为什么**：C2 是需求确认稿确定的范围；管理层最关心"关键指标+趋势"。

**衔接**：C2 的 KPI 卡数据格式被 C1 存储和 C4 布局复用。

**验证**：
- 渲染测试：构造上升/下降/持平三种数据，验证箭头和颜色正确。
- 环比计算测试：时间序列数据自动计算环比。

### 步骤 C4：布局与主题（E1 视觉主题 + F2 网格拖拽 + 响应式）

**改什么**：
1. **E1 视觉主题（深色/浅色切换）**：
   - `static/canvas.html` 新增主题切换按钮（🌙/☀️）。
   - CSS 变量化：`--bg`/`--panel`/`--ink`/`--muted` 等，深色/浅色两套值。
   - ECharts 主题切换：`sqlquery-dark` / `sqlquery-light`（A2 已建 dark，需补 light）。
   - 主题偏好持久化：localStorage（`canvas_theme`）。
2. **F2 网格拖拽布局**：
   - 引入 gridstack.js（CDN 或内联，MIT 协议）或自实现拖拽排序。
   - 卡片可拖动位置（grid 单元格交换）+ 调整大小（已有 resize，保留）。
   - 位置/尺寸持久化：卡片配置新增 `x`/`y` 字段（grid 坐标）。
3. **响应式**：
   - CSS 媒体查询：移动端（<768px）单列布局，平板（768-1024px）双列，桌面（>1024px）多列。
   - Grid 自适应：`grid-template-columns: repeat(auto-fit, minmax(300px, 1fr))`。

**为什么**：C4 是需求确认稿确定的范围（E1+F2+响应式）；拖拽布局是"仪表盘产品化"标志。

**衔接**：C4 的布局位置被 C1 存储；主题切换影响 C2 KPI 卡渲染。

**验证**：
- 主题切换测试：深色/浅色切换后所有元素颜色正确。
- 拖拽测试：卡片拖动位置后刷新仍保持。
- 响应式测试：不同视口宽度布局正确。

## 3. 验证与验收

| 改动 | 验证方式 | 验收标准 |
|---|---|---|
| C1 持久化 | 端点测试 + 浏览器测试 | 换浏览器/清缓存仍能恢复 |
| C2 KPI 卡 | 渲染测试 + 环比计算测试 | 上升/下降/持平三种场景正确 |
| C4 主题 | 视觉检查 | 深色/浅色切换无遗漏元素 |
| C4 拖拽 | 交互测试 | 卡片拖动位置后刷新仍保持 |
| C4 响应式 | Playwright 多视口截图 | 移动端/平板/桌面布局正确 |

**上游验收标准映射**：
- C1 持久化 → 端点测试 + 浏览器测试
- C2 KPI 卡 → 渲染测试（趋势箭头+环比）
- C4 布局主题 → 主题切换 + 拖拽 + 响应式测试

## 4. 风险、兼容性与假设

**最可能失败的位置**：
1. **C1 服务端存储并发**：多用户同时编辑同一仪表盘可能冲突。*缓解*：最后写入 wins + updated_at 时间戳提示。
2. **C4 gridstack.js 集成**：引入外部库增加复杂度。*缓解*：优先自实现拖拽排序（卡片位置交换），gridstack 作为备选。
3. **C2 环比计算**：时间字段格式多样（"2024-01"/"2024-01-15"）。*缓解*：复用 A1 的 `_parse_time_value` 多格式解析。

**兼容性影响**：
- localStorage 数据需迁移到服务端（首次加载时自动迁移）。
- 卡片配置新增字段（x/y/trend）需向后兼容（旧配置无这些字段时用默认值）。

**回滚思路**：
- C1/C2/C4 各自独立 commit，可单独回滚。
- 前端改动集中在 canvas.html，回滚只需还原该文件。

**默认假设（承接需求确认稿）**：
- 假设 1：gridstack.js 适合网格拖拽需求。*状态*：待验证（C4 实施时确认，备选自实现）。
- 假设 2：SQLite 适合仪表盘配置存储。*状态*：沿用（项目已有先例）。
- 假设 3：响应式断点（768px/1024px）合理。*状态*：沿用（实施时可调）。

**新增假设（实施中由助手决策，O2 授权）**：
- 假设 4：C4 拖拽优先自实现（卡片位置交换），gridstack.js 作为备选。*错误时影响*：需引入外部库（+1 天）。
- 假设 5：C1 存储并发用"最后写入 wins"策略。*错误时影响*：需加乐观锁（+0.5 天）。
