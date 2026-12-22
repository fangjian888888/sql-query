# sql-query 技术说明书

> **Agentic Analytics / ChatBI / NL2SQL 平台**
> 版本：3.0.0 ｜ 编制日期：2026-12-22 ｜ 用途：技术交流

---

## 目录

1. [项目概述](#1-项目概述)
2. [系统架构](#2-系统架构)
3. [核心能力](#3-核心能力)
4. [技术栈](#4-技术栈)
5. [数据模型](#5-数据模型)
6. [API 设计](#6-api-设计)
7. [治理体系](#7-治理体系)
8. [多轮对话与澄清](#8-多轮对话与澄清)
9. [可视化体系](#9-可视化体系)
10. [质量保障](#10-质量保障)
11. [部署运维](#11-部署运维)
12. [业界对标](#12-业界对标)

---

## 1. 项目概述

### 1.1 定位

sql-query 是一个 **Agentic Analytics 平台**，让业务用户用自然语言查询异构数据库（MySQL/PostgreSQL），核心解决三个问题：

| 问题 | 传统方案 | 本项目方案 |
|---|---|---|
| **准确性** | LLM 直写 SQL（幻觉、口径漂移） | 语义层 + 治理链路（审批放行 governed SQL） |
| **跨源** | 单库绑定 | 异构跨库组合查询（聚合下推 + MDM 键域探针） |
| **体验** | 单轮问答 | 多轮对话 + 指代消解 + 主动澄清 + 对话流 |

### 1.2 规模

| 维度 | 数值 |
|---|---|
| 代码量 | 11,978 行（src）+ 5,575 行（tests） |
| 模块数 | 55 个 Python 模块 |
| API 端点 | 60+ 个（REST） |
| 测试 | 426 个（单元 + 集成） |
| 评测集 | 90 条（SQL 生成 50 + 图表推荐 20 + 追问理解 12 + 澄清触发 8） |
| Git 提交 | 32 次 |

### 1.3 设计哲学

- **治理前置**：语义模型是"治理资产"不是"配置"——发现 → 体检 → 审批 → 放行四步闭环
- **数据驱动验证**：关系发现用基数探针裁决（值域覆盖率 ≥0.5），不靠 LLM 猜
- **降级而非崩溃**：指代消解失败返回原问题、澄清超时自动取消、LLM 故障降级规则引擎
- **泛化性优先**：形态驱动而非枚举规则（全量扫描列分析 vs 首行采样）

---

## 2. 系统架构

### 2.1 分层架构

```
┌─────────────────────────────────────────────────────────┐
│  前端层（纯 HTML + 内联 JS，无构建工具）                    │
│  ├─ index.html    问数页（对话流 + 图表 + 报表）            │
│  ├─ admin.html    管理页（数据源 + 语义模型治理工作台）       │
│  └─ canvas.html   仪表盘页（网格拖拽 + KPI 卡 + 主题切换）    │
├─────────────────────────────────────────────────────────┤
│  API 层（FastAPI + Pydantic）                             │
│  ├─ /ask          提问 → SQL → 执行 → 结果                 │
│  ├─ /admin/*      管理端点（数据源/语义模型/审批/对话）        │
│  └─ /canvas/*     仪表盘端点                               │
├─────────────────────────────────────────────────────────┤
│  智能层（oMLX 本地 LLM + 规则引擎）                         │
│  ├─ intent_understanding   意图理解（query/compare/trend/…）│
│  ├─ sql_generation         SQL 生成（知识驱动 + 自纠错）      │
│  ├─ coreference            指代消解（代词/省略句/比较级）      │
│  ├─ clarification          澄清触发（模糊词 OR 缺实体）       │
│  └─ chart_recommendation   图表推荐（形态驱动 + 意图映射）     │
├─────────────────────────────────────────────────────────┤
│  治理层（语义模型 + 审批 + 体检）                            │
│  ├─ semantic_model         语义模型（指标/维度/关系/口径）     │
│  ├─ semantic_health        体检（结构→物理映射→基数探针）      │
│  ├─ approval_store         审批记录（SQLite，谁批的/依据/版本）│
│  ├─ governed_answer        治理 SQL 放行（全指标已审批才放行）  │
│  └─ semantic_bootstrap     自动发现（FK→命名推断→探针→LLM）   │
├─────────────────────────────────────────────────────────┤
│  执行层（异构数据库 + 跨库合并）                              │
│  ├─ db.py                  连接管理（MySQL/PG，只读账号）     │
│  ├─ execution.py           SQL 执行（超时/行数限制）          │
│  ├─ cross_query.py         跨库查询（聚合下推 + BFS join）    │
│  └─ permissions.py         权限过滤（行级/列级脱敏）          │
├─────────────────────────────────────────────────────────┤
│  存储层（SQLite + YAML + 向量库）                           │
│  ├─ data/*.sqlite3         审批/审计/对话/步骤栈/仪表盘       │
│  ├─ knowledge/*.yaml       语义模型/口径/术语/已验证查询       │
│  └─ chromadb               向量索引（知识检索）              │
└─────────────────────────────────────────────────────────┘
```

### 2.2 核心请求链路（/ask）

```
用户提问
  │
  ├─ 1. 意图理解（intent_understanding）
  │     └─ answerable=false → 友好提示（换说法建议），不生成 SQL
  │
  ├─ 2. 澄清触发检测（clarification.detect_clarification_trigger）
  │     └─ 模糊词 OR 缺实体 → 启动澄清状态机 + 返回澄清问题+选项
  │
  ├─ 3. 多轮上下文（_conversation_context，N 轮历史）
  │     └─ 取上 N 轮问题/SQL/摘要/实体
  │
  ├─ 4. 指代消解（coreference.resolve_reference）
  │     └─ 代词/省略句/比较级 → 消解后问题（失败降级原问题）
  │
  ├─ 5. 跨库查询检测（cross_query.plan_cross_datasource_query）
  │     └─ 多数据源 → 分库聚合下推 + 应用层合并
  │
  ├─ 6. 语义体检（semantic_health.runtime_semantic_health）
  │     └─ verdict=blocked → 治理链路停用（LLM 兜底）
  │
  ├─ 7. 治理 SQL 放行（governed_answer.try_governed_sql）
  │     └─ 全指标已审批 → governed SQL（否则 LLM 生成）
  │
  ├─ 8. SQL 生成（sql_generation.generate_sql_with_knowledge）
  │     └─ 知识驱动（口径/术语/样例检索）+ 自纠错重试
  │
  ├─ 9. 权限过滤（permissions.apply_column_permission）
  │     └─ 行级过滤（business 角色）+ 列级脱敏
  │
  ├─ 10. 执行（execution.execute_sql）
  │
  ├─ 11. 后处理
  │     ├─ 图表推荐（chart_recommendation，形态+意图双信号）
  │     ├─ 口径展示（caliber_display）
  │     ├─ 智能洞察（generate_insights：搜索令牌+追问建议+Highlights）
  │     └─ 报表规划（report_planner：detail/pivot/rank/trend/…）
  │
  └─ 12. 持久化
        ├─ 对话历史（conversations 表）
        ├─ 步骤栈（step_stack 表）
        └─ 审计日志（audit_store）
```

---

## 3. 核心能力

### 3.1 语义层治理（差异化能力）

**问题**：LLM 直写 SQL 的"看起来很合理的错数"比明显计算偏差更危险。

**方案**：语义模型 = 治理资产，四步闭环：

```
发现（bootstrap）→ 体检（health）→ 审批（approval）→ 放行（governed）
```

| 环节 | 模块 | 机制 |
|---|---|---|
| **发现** | `semantic_bootstrap.py`（510 行） | 声明 FK 采信 → 命名推断候选 → **基数探针裁决**（值域覆盖率 ≥0.5）→ LLM 增量补充（同样过探针） |
| **体检** | `semantic_health.py`（254 行） | 结构校验 → 物理映射校验 → 基数探针；verdict ∈ {blocked, needs_data_review, ready_for_review, no_model, schema_error} |
| **审批** | `approval_store.py`（165 行） | SQLite 持久化（谁批的/依据/模型版本）；体检不过审批无效（409） |
| **放行** | `governed_answer.py`（171 行） | 全指标已审批才放行 governed SQL；任一指标未审批 → LLM 兜底 |

**关键设计**：
- **UNVERIFIED 指标级隔离**：未确认口径的指标只排除该指标，不停用整个模型
- **草稿隔离**：bootstrap 写 `*_semantic_draft.yaml`，绝不覆盖生产模型
- **审批门禁**：体检 verdict 必须 ready_for_review/needs_data_review 才允许审批

### 3.2 跨库组合查询（稀缺能力）

**问题**：商业产品（Snowflake/Databricks）绑定自家生态，跨源是短板。

**方案**（`cross_query.py`，943 行）：

```
问题 → 跨库检测（语义模型匹配多数据源）
  → 分库聚合下推（每库只拉聚合结果，不拉明细）
  → BFS join 链（应用层合并）
  → MDM 键域探针（probe_key_domain_overlap：值域重叠率 + 自增假象检测）
```

**关键设计**：
- **聚合下推**：千万级行表只拉聚合结果（SUM/COUNT），不拉明细
- **自增假象检测**：两库独立自增主键（1..N 密集）必然高重叠但非同域 → 降级 weak_signal
- **MDM 决策人做**：探针只给证据和候选，"两键是否同一业务实体域"是业务判断

### 3.3 多轮对话与澄清

**问题**：单轮问答无法支撑探索式分析；模糊问题（"最近销售额"）需要主动澄清。

**方案**：

| 能力 | 模块 | 机制 |
|---|---|---|
| **多轮上下文** | `web_main._conversation_context` | N 轮可配置（默认 10），问题+SQL+摘要+实体 |
| **指代消解** | `coreference.py`（127 行） | 代词（它/这个→上轮实体）+ 省略句（"各门店的呢？"→补全）+ 比较级（"比上月增长多少？"→跨轮对比） |
| **追问意图** | `intent_understanding.detect_followup` | 显式（"那...呢？"）+ 隐式（"华北区呢？"）+ 意图分类（对比/趋势/归因/明细） |
| **澄清触发** | `clarification.detect_clarification_trigger` | 模糊词（最近/当前/增长）OR 缺关键实体（时间/区域/门店/品类） |
| **澄清状态机** | `clarification_state.py`（157 行） | 自实现轻量状态机（pending/answered/cancelled）+ asyncio 超时取消（默认 5 分钟可配置） |
| **对话流** | `index.html` + `conversations` 表 | ChatGPT 式消息气泡（user/assistant/system）+ 会话切换 + SQLite 持久化 |

**关键设计**：
- **规则引擎而非 LLM**：指代消解/追问识别用正则+关键词（可测试、零延迟）
- **降级而非崩溃**：消解失败返回原问题、澄清超时自动取消
- **自实现状态机**：不引入 LangGraph（复杂度不匹配，代码量 <150 行）

### 3.4 图表推荐（形态驱动）

**问题**：关键词规则推荐误判多（"各门店销售额"被推荐饼图）。

**方案**（`chart_recommendation.py`）：

```
H1 数据特征驱动：全量扫描列分析（NULL率/类型一致性/基数/时序性）
  + H2 意图映射："趋势"→line、"占比"→pie、"对比"→bar
  = 双信号融合（时序优先、意图覆盖规则、冲突降级）
```

**关键设计**：
- **形态驱动而非枚举规则**：全量扫描 vs 首行采样（混合类型列不误判）
- **有效列概念**：NULL 率 >50% 的列视为无效列
- **评测验证**：20 条用例，准确率 100%

### 3.5 可视化体系

| 能力 | 实现 |
|---|---|
| **图表类型** | 12 种（bar/pie/line/area/scatter/funnel/gauge/radar/heatmap/treemap/sankey）+ 下拉选择器 + 智能推荐默认 |
| **主题** | ECharts 自定义主题 sqlquery-dark（统一配色/字体/间距/动画）+ 深色/浅色切换 |
| **导出** | PNG 导出（getDataURL）+ 复制图片（ClipboardItem）+ 复制数据（Markdown 表格） |
| **仪表盘** | Canvas 网格拖拽（卡片位置交换）+ KPI 卡（趋势箭头+环比）+ 服务端持久化 |

---

## 4. 技术栈

### 4.1 后端

| 组件 | 选型 | 理由 |
|---|---|---|
| Web 框架 | FastAPI + Pydantic | 异步友好、类型安全、自动文档 |
| ASGI 服务器 | uvicorn | 标准选择 |
| LLM | oMLX（本地，OpenAI 兼容） | 零成本、隐私可控、Qwen4-35B |
| SQL 解析 | sqlglot | AST 级安全策略校验（只读 SQL） |
| 数据库驱动 | pymysql / psycopg2-binary | MySQL/PG 双支持 |
| 向量库 | chromadb（嵌入式） | 知识检索（口径/术语/样例） |
| MCP | fastmcp | 工具生态集成 |
| 加密 | cryptography | 数据库凭据加密保存 |

### 4.2 前端

| 组件 | 选型 | 理由 |
|---|---|---|
| 图表 | ECharts 5.6.1 | 全量图表类型、主题系统、getDataURL |
| 构建 | **无**（纯 HTML + 内联 JS） | 零构建复杂度、单文件部署 |
| 样式 | CSS 变量 + 内联 | 主题切换（深色/浅色） |

### 4.3 存储

| 存储 | 用途 |
|---|---|
| SQLite（WAL） | 审批/审计/对话/步骤栈/仪表盘/数据源注册 |
| YAML | 语义模型/口径/术语/已验证查询（版本化、可 diff） |
| chromadb | 向量索引（知识检索） |

---

## 5. 数据模型

### 5.1 语义模型（knowledge/*_semantic.yaml）

```yaml
semantic_model:
  version: 1.1.0
  datasource: practice
  status: draft | approved
  owner: 数据团队
  metrics:                    # 指标
    - name: sales_amount
      display_name: 销售额
      fact_table: orders
      expression: SUM(orders.pay_amount)   # UNVERIFIED: 前缀 = 未确认口径
      grain: order
      allowed_dimensions: [store, region, ...]
      default_filters: [orders.status = 2]  # 业务规则
      definition: SUM(pay_amount) WHERE status=2
      caliber: sales_caliber               # 关联口径规则
  dimensions:                 # 维度
    - name: month
      column: DATE_FORMAT(order_date, '%Y-%m')
  relationships:              # 关系（带证据）
    - name: orders_to_stores
      from: orders.store_id
      to: stores.store_id
      type: many_to_one
      evidence:
        source: declared_fk | name_inference_probe | llm_probe | manual
        coverage: 1.0          # 值域覆盖率（探针裁决）
        constraint: orders_ibfk_2
```

### 5.2 口径规则（knowledge/calibers.yaml）

```yaml
calibers:
  - id: sales_caliber
    name: 销售额口径
    rule: "统计销售额只算 status=2（已支付）的订单"
    keywords: [销售额, GMV, 营收]
    sql_patterns: ["\\bstatus\\s*=\\s*2\\b"]
    effective_from: "2026-01-01"   # 双时态（版本化）
    effective_to: null
```

### 5.3 SQLite 表结构

| 库 | 表 | 用途 |
|---|---|---|
| approvals.sqlite3 | metric_approvals | 指标审批（datasource/metric/decision/evidence） |
| | join_choices | join 类型决策 |
| canvas.sqlite3 | dashboards | 仪表盘配置 |
| | conversations | 对话历史（conversation_id/role/content） |
| | step_stack | 分析步骤栈（持久化） |
| auth.sqlite3 | sessions | 管理员会话 |
| datasources.sqlite3 | datasources | 数据源注册（加密凭据） |
| audit_store | audit | 审计日志 |

---

## 6. API 设计

### 6.1 核心端点（60+）

| 类别 | 端点 | 说明 |
|---|---|---|
| **问数** | `POST /ask` | 提问 → SQL → 执行 → 结果（含澄清/指代消解/图表/洞察） |
| | `POST /ask/step-back` | 回退上一步分析 |
| | `POST /ask-multi` | 多步查询 |
| **语义治理** | `GET /admin/semantic-health` | 体检（verdict + usable/unresolved metrics） |
| | `POST /admin/semantic-bootstrap` | 自动发现（草稿） |
| | `GET /admin/semantic-metrics` | 指标清单（含 suggested_evidence） |
| | `POST /admin/semantic-metrics` | 编辑指标 |
| | `POST /admin/semantic-metrics/confirm` | 确认 UNVERIFIED 口径 |
| | `GET/POST /admin/semantic-approvals` | 审批列表/记录 |
| | `GET/POST /admin/semantic-relationships` | 关系清单/编辑 |
| **数据源** | `GET/POST /admin/datasources` | 列表/新增 |
| | `POST /admin/datasources/{name}/test` | 连接测试 |
| **对话** | `GET /admin/conversations` | 会话列表 |
| | `GET /admin/conversations/{id}/messages` | 会话消息 |
| **仪表盘** | `GET/PUT/DELETE /admin/canvas-dashboards` | 仪表盘 CRUD |
| **跨库** | `GET /admin/cross-domain-candidates` | MDM 键域候选 |
| **监控** | `GET /metrics` / `GET /health` | 指标/健康 |

### 6.2 认证与安全

- **单管理员**：cookie session（`sql_query_session`），CSRF token（`X-CSRF-Token`）
- **角色**：admin / business（行级过滤）/ management
- **SQL 安全**：sqlglot AST 校验（只读 SQL，禁 DDL/DML）
- **凭据加密**：cryptography（Fernet）

---

## 7. 治理体系

### 7.1 治理闭环

```
┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐
│  发现     │ →  │  体检     │ →  │  审批     │ →  │  放行     │
│ bootstrap│    │  health  │    │ approval │    │ governed │
└──────────┘    └──────────┘    └──────────┘    └──────────┘
  声明FK采信      结构校验         体检门禁         全指标已审批
  命名推断+探针    物理映射校验      依据必填         才放行 governed
  LLM增量补充     基数探针         审计日志          SQL
```

### 7.2 关系发现管线（数据驱动验证）

```
真实 schema
  → ① 声明外键（information_schema.KEY_COLUMN_USAGE）直接采信
  → ② 命名推断候选（*_id → 单/复数表名匹配）
  → ③ 基数探针裁决（观测 1:1/1:N/N:N + 值域覆盖率 ≥0.5）
  → ④ LLM 增量补充（同样必须过探针）
  → 草稿落盘（独立文件，不碰生产）
```

**实战验证**：LLM 猜的 11 条跨表错配（覆盖率 2%~35%）全部被探针自动剔除。

### 7.3 审批门禁

- 体检 verdict 必须 `ready_for_review`/`needs_data_review` 才允许审批（否则 409）
- 指标必须在 `usable_metrics` 中（UNVERIFIED 指标不可审批）
- 审批记录：谁批的（decided_by）/ 依据（evidence）/ 模型版本（model_version）

---

## 8. 多轮对话与澄清

### 8.1 指代消解（规则引擎）

| 类型 | 示例 | 机制 |
|---|---|---|
| **代词** | "它的销售额是多少？" | 它/这个/那个 → 上轮业务实体（优先非表名） |
| **省略句** | "各门店的呢？" | 补全谓语/宾语 → "各门店的销售额是多少？" |
| **比较级** | "比上月增长多少？" | 推断比较对象 = 上轮结果（跨轮对比） |

**降级**：消解失败返回原问题（不阻断）。

### 8.2 澄清状态机（自实现）

```python
# 三态：pending / answered / cancelled
sm = ClarificationStateMachine()
await sm.start("conv-1", "您想查哪个门店？", ["华北店", "华东店"])  # pending + 超时任务
sm.answer("conv-1", "华北店")   # answered + 取消超时
sm.cancel("conv-1")             # cancelled + 取消超时
# 超时：asyncio.sleep(300) + CancelledError（默认 5 分钟可配置）
```

**为什么不用 LangGraph**：复杂度不匹配（3 状态简单状态机）、依赖成本（零 LangChain 依赖）、自实现更轻（<150 行）。

### 8.3 对话流（ChatGPT 式）

```
┌─────────────────────────────────────┐
│  [会话选择器] [＋ 新对话]              │
├─────────────────────────────────────┤
│                    [你：最近销售额]   │  ← user（右侧蓝色）
│  [助手：SQL: ... 1 行结果]            │  ← assistant（左侧深色）
│  ┌─ 系统：❓ 您想查询哪个时间范围？─┐  │
│  │ [最近 7 天][最近 30 天][本月]... │  │  ← system（居中虚线）+ 选项按钮
│  └────────────────────────────────┘  │
└─────────────────────────────────────┘
```

---

## 9. 可视化体系

### 9.1 图表推荐（双信号融合）

```
H1 数据特征：全量扫描列分析
  ├─ NULL 率（>50% 视为无效列）
  ├─ 类型一致性（<80% 视为混合类型）
  ├─ 基数（distinct count）
  └─ 时序性（时间字段单调，≥3 点）

H2 意图映射："趋势"→line、"占比"→pie、"对比"→bar

融合规则：
  1. 时序 + 趋势意图 → line（强一致）
  2. 时序 + 其他意图 → line（时序优先）
  3. 2 列低基数 + 占比意图 → pie
  4. 2 列低基数 + 对比意图 → bar（意图覆盖）
  5. 其他冲突 → 数据特征优先
```

### 9.2 图表类型适配（12 种）

| 类型 | 数据需求 | 适配规则 |
|---|---|---|
| bar/pie/line/area | x/y 双字段 | 标准 |
| scatter | x/y 双数值 | 散点坐标 |
| funnel | name/value | 漏斗层级 |
| gauge | 单值 | 仪表盘指针 |
| radar | 多维（≥3 数值） | 雷达轴 |
| heatmap | 矩阵 | 热力格 |
| treemap | 层级 | 树图块 |
| sankey | 流向 | 桑基边 |

---

## 10. 质量保障

### 10.1 测试体系

| 层级 | 数量 | 覆盖 |
|---|---|---|
| 单元测试 | ~380 | 各模块纯函数（推荐/消解/状态机/解析器） |
| 集成测试 | ~46 | API 端点 + 数据库交互 |
| **总计** | **426** | 全过 |

### 10.2 评测体系

| 评测集 | 用例数 | 准确率 | 验收标准 |
|---|---|---|---|
| SQL 生成 | 50 | 96% | — |
| 图表推荐 | 20 | 100% | ≥90% |
| 追问理解 | 12 | 91.7% | ≥85% |
| 澄清触发 | 8 | 100% | ≥80% |

### 10.3 关键测试用例

- `test_parse_llm_json.py`：LLM 混合输出解析（9 用例）
- `test_chart_recommendation.py`：图表推荐准确率（2 用例）
- `test_multiturn_evaluation.py`：追问理解 + 澄清触发（2 用例）
- `test_semantic_bootstrap.py`：关系发现管线（9 用例）
- `test_cross_query.py`：跨库查询 + 键域探针（15 用例）

---

## 11. 部署运维

### 11.1 部署方式

```bash
# 一键启动
./main.sh start    # 启动服务（端口 8032）
./main.sh restart  # 重启
./main.sh stop     # 停止

# 访问
open http://localhost:8032/        # 问数页
open http://localhost:8032/admin   # 管理页
open http://localhost:8032/canvas  # 仪表盘页
```

### 11.2 配置（config/config.yaml）

```yaml
admin:
  username: admin
  password: "1234"
  session_ttl_seconds: 3600

database:
  db_type: mysql
  host: localhost
  port: 3307
  datasources:
    practice: {host: localhost, port: 3307, ...}

conversation:
  max_turns: 10          # 多轮上下文轮数

clarification:
  timeout_seconds: 300   # 澄清超时（5 分钟）

omlx:
  base_url: http://127.0.0.1:8099
  model: 主模型
  api_key: "1234"
```

### 11.3 监控

- `GET /health`：健康检查（status/version）
- `GET /metrics`：Prometheus 指标
- `GET /admin/perf`：性能统计
- `GET /admin/errors`：错误日志
- `web.log`：结构化日志（JSON）

---

## 12. 业界对标

### 12.1 对标产品

| 产品 | 定位 | 本项目差异 |
|---|---|---|
| **ThoughtSpot** | 搜索驱动分析（92%+ 准确率） | 本项目治理闭环更完整（审批放行机制） |
| **Snowflake Cortex Analyst** | Semantic Views + NL2SQL | 本项目跨库能力更强（异构跨源） |
| **Databricks Genie** | Unity Catalog + NL2SQL | 本项目自包含（无生态绑定） |
| **Tableau Pulse** | 自动洞察 + 追问 | 本项目澄清交互更主动（状态机） |
| **Wren AI** | MDL 语义层 + 开源 | 本项目治理能力领先（探针裁决） |
| **观远/网易数帆** | 国内 ChatBI | 本项目跨库 + 治理闭环差异化 |

### 12.2 差异化能力（商业产品都没有或很弱）

1. **显式治理闭环**：发现 → 体检 → 审批 → 放行 + fail-closed 门禁 + 审批审计
2. **数据驱动关系验证**：基数探针自动裁决 join 对错（商业产品靠人工建模）
3. **异构跨库组合查询**：聚合下推 + MDM 键域探针（商业产品绑定自家生态）
4. **主动澄清状态机**：自实现轻量状态机（商业产品是被动提示）

### 12.3 诚实差距

| 维度 | 本项目 | 商业产品 |
|---|---|---|
| 规模 | 12K 行 / 1 人 | 数十万行 / 数百人团队 |
| 评测 | 90 条 | 数千条持续评测 + 生产 feedback loop |
| 企业级 | 单管理员 / SQLite | SSO / 行级权限 / 高可用 |
| 生态 | 无插件市场 | SDK / 社区 / 网络效应 |

**一句话总结**：*架构理念领先业界半代（治理前置 + 数据驱动验证），工程实现是个人项目的天花板，距离商业产品差的是企业级成熟度（评测/权限/运维/生态），不是架构。*

---

## 附录 A：模块清单（55 个）

<details>
<summary>展开查看</summary>

| 模块 | 行数 | 职责 |
|---|---|---|
| web_main.py | ~2300 | FastAPI 应用 + 60+ 端点 |
| cross_query.py | 943 | 跨库查询执行器 |
| semantic_bootstrap.py | 510 | 语义模型自动发现 |
| sql_generation.py | ~400 | SQL 生成（知识驱动） |
| semantic_health.py | 254 | 语义体检 |
| governed_answer.py | 171 | 治理 SQL 放行 |
| approval_store.py | 165 | 审批记录 |
| clarification_state.py | 157 | 澄清状态机 |
| coreference.py | 127 | 指代消解 |
| intent_understanding.py | 112 | 意图理解 |
| chart_recommendation.py | ~300 | 图表推荐 |
| clarification.py | ~100 | 澄清触发 |
| ... | ... | 其余 43 个模块 |

</details>

## 附录 B：关键设计决策记录

| 决策 | 选择 | 理由 |
|---|---|---|
| 语义层 vs 直写 SQL | 语义层 + 治理 | 准确性（"看起来很合理的错数"更危险） |
| LangGraph vs 自实现状态机 | 自实现 | 复杂度不匹配（3 状态）、依赖成本、代码量 <150 行 |
| LLM 指代消解 vs 规则引擎 | 规则引擎 | 可测试、零延迟、降级可控 |
| 探针裁决 vs LLM 猜 join | 探针裁决 | 数据驱动验证（LLM 猜的 11 条错配全被剔除） |
| 服务端存储 vs localStorage | 服务端 + 降级 | 持久化可靠（换浏览器/清缓存不丢） |
| ECharts 主题 vs 设计系统 | ECharts 主题 + 微调 | 零设计成本、效果立竿见影 |

---

*本说明书基于代码真实状态编制（2026-12-22），所有数据可验证。*
