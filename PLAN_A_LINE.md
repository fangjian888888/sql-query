# A 线实施计划：问数即时可视化改进

> 范围基线：grilling 需求确认稿（A1-A4 全量，先 A 后 C，N1 完成即确认，O2 助手决策，P1 无 deadline）

## 1. 当前状态

**后端**：
- `src/chart_recommendation.py`（71 行）：关键词规则推荐，仅支持 line/bar/pie 三种类型。判定逻辑：时间字段关键词→折线；2 列→饼图；其他→柱状。**无数据特征分析**（基数/分布/时序性），**无意图信号**。
- `src/web_main.py:1524`：`chart = recommend_chart(results)` —— 只传结果集，**不传问题文本**（H2 意图映射需要问题）。
- `src/intent_understanding.py`：已有意图分类（query/compare/trend/attribution/forecast/detail/out_of_scope），**可复用**（H2 轻量版）。

**前端**：
- `static/index.html:205-215`：图表区只有 2 个切换按钮（柱状/饼图）+ 存入画布按钮。
- `static/index.html:334-380`：`renderChart`/`renderChartAs` 用 ECharts 5.6.1，`echarts.init(chartContainer, 'dark')` 硬编码 dark 主题；`CHART_PALETTE` 自定义 10 色。
- `static/vendor/echarts.min.js`：ECharts 5.6.1（1009 KB），**含 registerTheme + getDataURL**（A2 主题 + A4 PNG 导出能力已具备）。

**测试**：
- `tests/eval_set.json`：50 条 SQL 评测用例（question/golden_sql/category），**无图表推荐用例**（M2 需扩展）。
- 无 chart_recommendation 专项测试。

**关键约束**：
- ECharts 5.6.1 已内置主题系统（registerTheme），无需额外依赖。
- 前端无构建工具（纯 HTML + 内联 JS），所有改动在 index.html 内完成。
- 后端推荐接口需保持向后兼容（`recommend_chart(results)` 签名可扩展但默认值兼容）。

## 2. 推荐实现路径

### 步骤 A1：图表推荐更准（H1 数据特征 + H2 意图映射）

**改什么**：
1. `src/chart_recommendation.py` 重写 `recommend_chart`：
   - 新增 `_analyze_data_features(results)`：计算类别字段基数（distinct count）、数值分布（是否偏态）、时序性（时间字段是否连续递增）。
   - 新增 `_map_intent_to_chart(question)`：关键词意图映射（"趋势"→line、"占比"→pie、"对比"→bar、"分布"→pie、"排名"→bar），**复用 intent_understanding 的意图类型**（trend→line、compare→bar）。
   - 双信号融合：数据特征为主（基数≤8 且无时序→pie；时序连续→line），意图信号为辅（用户说"趋势"但数据无时序→降级 bar + 提示）。
   - 扩展返回类型：line/bar/pie/area/scatter/funnel/gauge/radar/heatmap/treemap/sankey（J3 全量）。
2. `src/web_main.py:1524`：`recommend_chart(results)` → `recommend_chart(results, question=req.question)`（传入问题文本）。

**为什么**：H1+H2 双信号是需求确认稿确定的方案；传问题文本是 H2 意图映射的前提。

**衔接**：A1 产出的推荐类型是 A3 下拉选择器的默认值（K3 智能推荐默认）。

**验证**：
- 单元测试：构造 10+ 组数据特征（时序/占比/对比/分布），验证推荐类型正确。
- 意图映射测试："每个月的销售额趋势"→line、"各品类占比"→pie、"对比华北华东"→bar。

### 步骤 A2：图表样式更专业（I1 ECharts 主题 + 微调配色）

**改什么**：
1. `static/index.html`：新增 ECharts 主题注册（`echarts.registerTheme('sqlquery-dark', {...})`），基于 dark 主题微调：
   - 配色板：保留现有 CHART_PALETTE 但调整饱和度/亮度（更专业）。
   - 字体：统一 fontFamily、fontSize、fontWeight。
   - 间距：grid/padding 统一规范。
   - 动画：animationDuration/animationEasing 统一。
2. `renderChartAs` 中 `echarts.init(chartContainer, 'dark')` → `echarts.init(chartContainer, 'sqlquery-dark')`。

**为什么**：I1 是需求确认稿确定的方案（零设计成本）；微调配色让图表"看起来像商业产品"。

**衔接**：A2 主题被 A3 全量图表类型复用（所有类型用同一主题）。

**验证**：
- 视觉检查：截图对比改前/改后（Playwright）。
- 主题注册测试：`echarts.getInstanceByDom` 验证主题生效。

### 步骤 A3：图表类型更全（J3 全量 + K2 下拉 + K3 推荐默认）

**改什么**：
1. `static/index.html:205-215`：图表类型切换区改为下拉选择器：
   ```html
   <select id="chart-type-select">
     <option value="auto">智能推荐</option>
     <option value="bar">柱状图</option>
     <option value="pie">饼图</option>
     <option value="line">折线图</option>
     <option value="area">面积图</option>
     <option value="scatter">散点图</option>
     <option value="funnel">漏斗图</option>
     <option value="gauge">仪表盘</option>
     <option value="radar">雷达图</option>
     <option value="heatmap">热力图</option>
     <option value="treemap">树图</option>
     <option value="sankey">桑基图</option>
   </select>
   ```
2. `renderChartAs` 扩展：支持全量类型的 ECharts option 构造（每种类型的数据映射规则）。
3. 数据适配规则：`_chart_type_data_adapter(type, results)` —— 每种类型从 results 提取所需字段（如 scatter 需 x/y 双数值、funnel 需 name/value、gauge 需单值）。
4. 默认行为：下拉默认"智能推荐"（显示 A1 推荐类型），用户切换后覆盖。

**为什么**：J3+K2+K3 是需求确认稿确定的方案；下拉选择器支持全量类型且节省空间。

**衔接**：A3 的全量类型渲染依赖 A2 主题（统一样式）。

**验证**：
- 每种图表类型渲染测试（Playwright 截图）。
- 数据适配测试：构造各类型所需数据格式，验证渲染正确。

### 步骤 A4：导出/分享更顺（L1 PNG + L4 一键复制）

**改什么**：
1. `static/index.html` 图表区新增按钮：
   - 「📷 导出 PNG」：`chartInstance.getDataURL({type:'png', pixelRatio:2, backgroundColor:'#fff'})` → 下载。
   - 「📋 复制图片」：`getDataURL` → `navigator.clipboard.write`（ClipboardItem）。
   - 「📋 复制数据」：results → Markdown 表格 → `navigator.clipboard.writeText`。
2. 降级处理：Clipboard API 不可用（非 HTTPS/旧浏览器）→ 提示"请手动截图"。

**为什么**：L1+L4 是需求确认稿确定的方案（纯前端零后端依赖）；覆盖"发微信/贴文档"最高频场景。

**衔接**：A4 导出/复制依赖 A2 主题（导出图片带专业样式）。

**验证**：
- PNG 导出测试：点击按钮触发下载，验证文件内容。
- 复制测试：Clipboard API mock，验证写入内容。

### 步骤 M2：评测集扩展（推荐准确率 ≥90%）

**改什么**：
1. `tests/eval_set.json` 扩展：新增 20+ 条图表推荐用例（question + expected_chart_type），覆盖：
   - 时序类（"每个月的销售额趋势"→line）
   - 占比类（"各品类占比"→pie）
   - 对比类（"对比华北华东销售额"→bar）
   - 分布类（"订单金额分布"→histogram/scatter）
   - 排名类（"销售额排名前五"→bar）
2. `tests/unit/test_chart_recommendation.py` 新增：跑评测集验证推荐准确率 ≥90%。

**为什么**：M2 轻量版是需求确认稿确定的验收标准（推荐准确率 ≥90%）。

**衔接**：M2 评测集验证 A1 推荐逻辑的正确性。

**验证**：`pytest tests/unit/test_chart_recommendation.py` 通过率 ≥90%。

## 3. 验证与验收

| 改动 | 验证方式 | 验收标准 |
|---|---|---|
| A1 推荐更准 | 单元测试 + 评测集 | 推荐准确率 ≥90%（M2） |
| A2 样式专业 | Playwright 截图对比 | 视觉检查通过（用户确认） |
| A3 类型更全 | Playwright 各类型渲染 | 12 种类型全部可渲染 |
| A4 导出复制 | 手动测试 + Clipboard mock | PNG 下载成功、复制内容正确 |
| M2 评测集 | pytest | 通过率 ≥90% |

**上游验收标准映射**：
- M1 功能验收 → A1-A4 每项验证方式覆盖
- M2 轻量版 → 评测集扩展 + pytest 通过率 ≥90%

## 4. 风险、兼容性与假设

**最可能失败的位置**：
1. **A3 全量图表类型的数据适配**：scatter/funnel/gauge/radar/heatmap/treemap/sankey 各需不同数据格式，适配规则复杂。*缓解*：先实现 6 种高频（line/bar/pie/area/scatter/gauge），其余 6 种后续迭代。
2. **A1 推荐准确率**：双信号融合规则可能误判。*缓解*：评测集扩展 + 阈值可调。
3. **A4 Clipboard API 兼容性**：非 HTTPS 环境不可用。*缓解*：降级提示"请手动截图"。

**兼容性影响**：
- `recommend_chart(results)` 签名扩展（新增 question 参数，默认 None 兼容旧调用）。
- 前端图表区 UI 变更（按钮→下拉），需测试现有"存入画布"按钮不受影响。

**回滚思路**：
- A1-A4 各自独立 commit，可单独回滚。
- 前端改动集中在 index.html 图表区，回滚只需还原该区块。

**默认假设（承接需求确认稿）**：
- 假设 1：ECharts 官方主题 + 微调配色足以达到"专业"效果。*状态*：沿用（A2 实施时验证）。
- 假设 2：无（gridstack.js 是 C 线，A 线不涉及）。
- 假设 3：eval_set 扩展后仍能代表真实场景。*状态*：沿用（M2 实施时验证）。
- 假设 4：无 deadline，5-7 天完整交付。*状态*：沿用（P1）。

**新增假设（实施中由助手决策，O2 授权）**：
- 假设 5：A3 全量图表中，6 种高频类型（line/bar/pie/area/scatter/gauge）优先实现，其余 6 种（funnel/radar/heatmap/treemap/sankey + 1）后续迭代。*错误时影响*：需补全量实现（+2 天）。
- 假设 6：A1 推荐阈值（如"基数≤8 推荐饼图"的 8）先用经验值，评测集验证后调整。*错误时影响*：推荐准确率不达标，需调阈值（+0.5 天）。
