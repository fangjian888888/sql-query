# sql-query 技术说明书

> **Agentic Analytics / ChatBI / NL2SQL 平台**
> 版本：4.0.0 ｜ 编制日期：2026-12-22 ｜ 修订：2026-12-23 ｜ 用途：技术交流
>
> v4.0.0 变更：吸收 2026-12-23 审计修复（Tier 1-3，20/21 步）与文章启示（objects / time_dimension / 语义校验）；新增 VQR 已验证查询库、值 grounding、时间解析注入、SQL 语义校验、国产数据库方言层；澄清状态机改同步 + 惰性超时；意图层改 fail-open；口径双时态字段删除。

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

sql-query 是一个 **Agentic Analytics 平台**，让业务用户用自然语言查询异构数据库（MySQL/PostgreSQL/Oracle/金仓/达梦），核心解决三个问题：

| 问题 | 传统方案 | 本项目方案 |
|---|---|---|
| **准确性** | LLM 直写 SQL（幻觉、口径漂移） | 三级确定性：VQR 精确复用 > governed 审批放行 > LLM 生成兜底 |
| **跨源** | 单库绑定 | 异构跨库组合查询（聚合下推 + MDM 键域探针） |
| **体验** | 单轮问答 | 多轮对话 + 指代消解 + 主动澄清 + 对话流 |

### 1.2 规模

| 维度 | 数值 |
|---|---|
| 代码量 | 13,364 行（src，59 模块）+ 6,702 行（tests） |
| API 端点 | 71 个 HTTP（web_main 67 + auth 4）+ MCP 3 工具 |
| 测试 | 504 个（单元 62 文件 / 集成 9 / e2e 1） |
| 评测集 | 90 条（SQL 生成 50 + 图表推荐 20 + 追问理解 12 + 澄清触发 8），总体 94.4% |
| 已验证查询库 | 50 条 approved（VQR 种子，源自评测集 golden SQL） |
| Git 提交 | 36 次 |

### 1.3 设计哲学

- **治理前置**：语义模型是"治理资产"不是"配置"——发现 → 体检 → 审批 → 放行四步闭环
- **三级确定性**：VQR 精确复用 > governed 确定性编译 > LLM 生成兜底——LLM 是最后手段而非第一选择；`sql_source`（verified/governed/llm）全链路可观测（Prometheus 计数 + trace 元数据）
- **数据驱动验证**：关系发现用基数探针裁决（值域覆盖率 ≥0.5），不靠 LLM 猜
- **降级而非崩溃**：指代消解失败返回原问题、澄清超时自动取消、LLM 故障降级规则引擎、意图层异常 fail-open 放行（安全交 sql_policy 闸门）
- **泛化性优先**：形态驱动而非枚举规则（全量扫描列分析 vs 首行采样）；逻辑层数据驱动（从语义模型契约读取，不硬编码表名/指标名/数据源名）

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
│  API 层（FastAPI + Pydantic，71 个 HTTP 端点）             │
│  ├─ /ask          提问 → SQL → 执行 → 结果                 │
│  ├─ /admin/*      管理端点（数据源/语义模型/审批/VQR/对话）    │
│  └─ /canvas/*     仪表盘端点                               │
├─────────────────────────────────────────────────────────┤
│  智能层（oMLX 本地 LLM + 规则引擎）                         │
│  ├─ intent_understanding      意图理解（fail-open：异常放行）│
│  ├─ verified_query_retrieval  VQR 精确复用（sql_source=verified）│
│  ├─ sql_generation            SQL 生成（知识驱动 + 自纠错）   │
│  │    ├─ temporal_parse       时间解析（绝对半开区间注入）     │
│  │    └─ value_grounding      值 grounding（低基数列采样注入） │
│  ├─ sql_semantic_validation   语义校验（口径/时间一致，一次重生成）│
│  ├─ coreference               指代消解（代词/省略句/比较级）   │
│  ├─ clarification             澄清触发（意图词 + 缺时间）      │
│  └─ chart_recommendation      图表推荐（形态驱动 + 意图映射）  │
├─────────────────────────────────────────────────────────┤
│  治理层（语义模型 + 审批 + 体检 + 确定性编译）                │
│  ├─ semantic_model            语义模型（指标/维度/关系/口径/时间维度）│
│  ├─ semantic_health           体检（结构→物理映射→基数探针）   │
│  ├─ approval_store            审批记录（SQLite，版本绑定）     │
│  ├─ governed_answer           治理 SQL 放行（全指标已审批）    │
│  ├─ query_compiler            确定性编译（CTE/时间展开/ORDER BY/LIMIT）│
│  └─ semantic_bootstrap        自动发现（FK→命名推断→探针→LLM） │
├─────────────────────────────────────────────────────────┤
│  执行层（异构数据库 + 跨库合并）                              │
│  ├─ db.py                     连接管理（只读账号）           │
│  ├─ sql_dialect               方言抽象（MySQL/PG/Oracle/金仓/达梦）│
│  ├─ sql_policy                只读 AST 闸门（单 SELECT/函数白名单/行数上限）│
│  ├─ execution.py              SQL 执行（超时/行数限制）        │
│  ├─ cross_query.py            跨库查询（聚合下推 + BFS join + 基数检查）│
│  └─ permissions.py            权限过滤（行级/列级脱敏）        │
├─────────────────────────────────────────────────────────┤
│  存储层（SQLite + YAML + 向量库）                           │
│  ├─ data/*.sqlite3            审批/审计/对话/步骤栈/仪表盘/监控/VQR │
│  ├─ knowledge/*.yaml          语义模型/口径/术语               │
│  └─ chromadb                  向量索引（知识检索）            │
└─────────────────────────────────────────────────────────┘
```

### 2.2 核心请求链路（/ask）

```
用户提问
  │
  ├─ 0. 缓存检查（sha256(question+role+datasource+user_context+workspace)）
  │     └─ 命中 → 重跑角色校验 + 写审计（不重新生成）
  │
  ├─ 1. 意图理解（intent_understanding，fail-open）
  │     ├─ answerable=false → 友好提示（换说法建议），不生成 SQL
  │     └─ LLM 异常 → 放行 + intent_degraded 标记（安全交 sql_policy 闸门）
  │
  ├─ 2. 澄清触发检测（clarification，规则 R8：意图词 + 缺时间）
  │     └─ 触发 → 澄清状态机（同步 + 惰性超时）+ /ask/clarify-answer 接收回答
  │
  ├─ 3. 多轮上下文（conversation_context，SQLite 持久化，N 轮历史）
  │
  ├─ 4. 指代消解（coreference.resolve_reference）
  │     └─ 代词/省略句/比较级 → 消解后问题（失败降级原问题）
  │
  ├─ 5. 跨库查询检测（cross_query.plan_cross_datasource_query）
  │     └─ 多数据源 → 分库聚合下推 + 应用层合并
  │
  ├─ 6. VQR 精确匹配（verified_query_retrieval）
  │     └─ approved 条目逐字命中 → 直接复用 SQL（sql_source=verified，不生成）
  │
  ├─ 7. 语义体检（semantic_health.runtime_semantic_health）
  │     └─ verdict=blocked → 治理链路停用（LLM 兜底）
  │
  ├─ 8. 治理 SQL 放行（governed_answer + query_compiler）
  │     └─ 全指标已审批 → 确定性编译（口径/时间维度展开/ORDER BY/LIMIT）
  │     └─ 运行时校验 model_version（不一致 → 审批失效）
  │
  ├─ 9. SQL 生成（sql_generation.generate_sql_with_knowledge，LLM 兜底路径）
  │     ├─ 知识驱动（口径/术语/样例检索 + few-shot 距离阈值 0.6）
  │     ├─ temporal_parse 成功 → 注入绝对半开区间硬约束
  │     └─ value_grounding → 注入低基数列代表值
  │
  ├─ 10. SQL 语义校验（sql_semantic_validation，仅 LLM 路径）
  │     └─ 口径 sql_patterns / 时间区间不符 → 触发一次重生成（无循环）
  │
  ├─ 11. 权限过滤（permissions）
  │     └─ 行级过滤（business 角色）+ 列级脱敏
  │
  ├─ 12. 执行（sql_policy 只读 AST 闸门 → execution.execute_sql）
  │     └─ 错误 → 自纠错（错误类型检测 + 知识重检索注入，限轮次）
  │
  ├─ 13. 后处理
  │     ├─ 图表推荐（chart_recommendation，形态+意图双信号）
  │     ├─ 口径展示（caliber_display）
  │     ├─ 智能洞察（generate_insights：搜索令牌+追问建议+Highlights）
  │     ├─ 报表规划（report_planner：detail/pivot/rank/trend/…）
  │     └─ 多步结果 → 确定性汇总（aggregate_multi_step_results）
  │
  └─ 14. 持久化与可观测
        ├─ 对话历史（conversations 表）/ 步骤栈（step_stack 表）/ 审计（audit_store）
        └─ sql_source（verified/governed/llm）→ Prometheus SQL_SOURCE_TOTAL + trace
```

---

## 3. 核心能力

### 3.1 语义层治理（差异化能力）

**问题**：LLM 直写 SQL 的"看起来很合理的错数"比明显计算偏差更危险。

**方案**：语义模型 = 治理资产，四步闭环：

```
发现（bootstrap）→ 体检（health）→ 审批（approval）→ 放行（governed + compiler）
```

| 环节 | 模块 | 机制 |
|---|---|---|
| **发现** | `semantic_bootstrap.py` | 声明 FK 采信 → 命名推断候选 → **基数探针裁决**（值域覆盖率 ≥0.5）→ LLM 增量补充（同样过探针） |
| **体检** | `semantic_health.py` | 结构校验 → 物理映射校验 → 基数探针；verdict ∈ {blocked, needs_data_review, ready_for_review, no_model, schema_error} |
| **审批** | `approval_store.py` | SQLite 持久化（谁批的/依据/模型版本）；体检不过审批无效（409）；**版本绑定**：记录侧按数据源加载对应模型取版本，运行时校验 model_version，指标关键变更（expression/default_filters/grain）自动写 revoked |
| **放行** | `governed_answer.py` + `query_compiler.py` | 全指标已审批才放行 governed SQL；**确定性编译**：CTE per fact + time_dim_expr 时间粒度展开 + ORDER BY/LIMIT；任一指标未审批 → LLM 兜底 |

**关键设计**：
- **UNVERIFIED 指标级隔离**：未确认口径的指标只排除该指标，不停用整个模型
- **草稿隔离**：bootstrap 写 `*_semantic_draft.yaml`，绝不覆盖生产模型
- **审批门禁**：体检 verdict 必须 ready_for_review/needs_data_review 才允许审批
- **time_dimension 覆盖 6/9**（v4）：sales_amount / order_count / avg_order_amount / review_count / avg_rating / payment_count 声明时间维度，compiler 自动展开月度分组（`DATE_FORMAT(order_date,'%Y-%m')`）；刻意排除 net_sales / refund_rate（派生指标需时间感知子查询重写）与 stock_quantity（快照更新时间，非自然时间维度）
- **派生指标释放**（v4）：net_sales / refund_rate 从 UNVERIFIED 升级为 approved（已验证 SQL 子查询表达式，参考 vqr-eval-008/009）

### 3.2 跨库组合查询（稀缺能力）

**问题**：商业产品（Snowflake/Databricks）绑定自家生态，跨源是短板。

**方案**（`cross_query.py`）：

```
问题 → 跨库检测（语义模型匹配多数据源）
  → 分库聚合下推（每库只拉聚合结果，不拉明细）
  → BFS join 链（应用层合并，带基数检查）
  → MDM 键域探针（probe_key_domain_overlap：值域重叠率 + 自增假象检测）
```

**关键设计**：
- **聚合下推**：千万级行表只拉聚合结果（SUM/COUNT），不拉明细
- **自增假象检测**：两库独立自增主键（1..N 密集）必然高重叠但非同域 → 降级 weak_signal
- **MDM 决策人做**：探针只给证据和候选，"两键是否同一业务实体域"是业务判断
- **合并数学正确性**（v4）：AVG 存 sum/count 对再重算（不盲平均均值）；COUNT DISTINCT 跨库合并显式报错（不静默错算）；BFS join 链带基数检查

### 3.3 多轮对话与澄清

**问题**：单轮问答无法支撑探索式分析；模糊问题（"最近销售额"）需要主动澄清。

**方案**：

| 能力 | 模块 | 机制 |
|---|---|---|
| **多轮上下文** | `web_main._conversation_context` | N 轮可配置（默认 10），问题+SQL+摘要+实体，SQLite 持久化 |
| **指代消解** | `coreference.py` | 代词（它/这个→上轮实体）+ 省略句（"各门店的呢？"→补全）+ 比较级（"比上月增长多少？"→跨轮对比） |
| **追问意图** | `intent_understanding.detect_followup` | 显式（"那...呢？"）+ 隐式（"华北区呢？"）+ 意图分类（对比/趋势/归因/明细） |
| **澄清触发** | `clarification.detect_clarification_trigger` | 规则 R8=A：意图词（最近/当前/增长）+ 缺时间实体才触发（避免过度澄清） |
| **澄清状态机** | `clarification_state.py` | 自实现轻量状态机（pending/answered/cancelled）+ **同步 + 惰性超时**（读取时检查 started_at+timeout，无后台任务；默认 5 分钟可配置） |
| **对话流** | `index.html` + `conversations` 表 | ChatGPT 式消息气泡（user/assistant/system）+ 会话切换 + SQLite 持久化 |

**关键设计**：
- **规则引擎而非 LLM**：指代消解/追问识别用正则+关键词（可测试、零延迟）
- **降级而非崩溃**：消解失败返回原问题、澄清超时自动取消
- **自实现状态机**：不引入 LangGraph（复杂度不匹配，代码量 <150 行）
- **惰性超时**（v4 审计修复）：旧版 asyncio.create_task 定时器被 /ask 同步端点的 asyncio.run 杀死 → 超时永不生效；改为读取时惰性检查
- **回答端点**（v4）：`/ask/clarify-answer`（选项 + 原问题组合提交，前端选项按钮）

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
- **时序检测**（v4）：可解析率 ≥80% 即判定（去掉单调性要求，修复未排序时序 → 饼图误判）
- **评测验证**：20 条用例，准确率 100%

### 3.5 VQR 已验证查询库（v4 新增，对标 Snowflake Cortex Analyst；v4.1 统一存储重构）
**问题**：同类问题每次重新生成，即使曾生成过正确 SQL 也不沉淀为资产。
**方案**（`verified_query_store.py` + SQLite，对称于技能管线）：
- **50 条 approved 种子**：从评测集 golden SQL 批量导入（reviewer=system_seed），支持逐条 revoke
- **逐字精确匹配** → 直接复用 SQL（`sql_source=verified`，confidence=1.0），不重新生成
- **保守策略**：相似度匹配（token 重叠）代码保留但**故意不可达**——"相似不等于语义等价"，在线复用只开精确路径，待语义等价评测建立后再放开
- **审核流**：新增条目默认 candidate → `/admin/vqr/candidates` 列出候选 → `/admin/verified-queries/{id}/approve|reject` 审核后才生效
- **反馈学习**：`feedback=like` 时同时写 VQR 候选（对称于技能管线），`feedback=dislike` 时不生成 VQR 候选
- **回退**：未命中 → 走 governed/LLM 生成路径

### 3.6 知识注入三件套（v4 新增，文章启示吸收）

| 机制 | 模块 | 作用 |
|---|---|---|
| **时间解析注入** | `temporal_parse.py` | 中文时间表达 → 绝对半开区间（exclusive end 防 DATETIME 末日截断）；歧义拒绝而非猜测；成功注入 prompt 硬约束，失败但含时间表达注入警示 |
| **值 grounding** | `value_grounding.py` | 低基数列（distinct <100）采样代表值注入 prompt（LLM 得知 region 实际值是「华东」还是「East China」）；PII/高基数列排除；1 小时缓存 |
| **SQL 语义校验** | `sql_semantic_validation.py` | 生成后高精度校验：口径 sql_patterns 明确匹配 + 时间绝对区间一致；「能跑但错」触发一次重生成（R3=B，无循环）；governed/verified 路径确定性生成，不重复校验 |

### 3.7 国产数据库方言抽象层（v4 新增）

**方案**（`sql_dialect.py`）：

- **支持**：MySQL / PostgreSQL / **Oracle / 金仓 KingbaseES / 达梦 DM8**
- **方言复用策略**（关键决策）：金仓基于 PG 内核 → 复用 postgres 方言 + psycopg2 驱动；达梦兼容 Oracle 语法 → 复用 oracle 方言 + dmPython 驱动；Oracle 用 oracledb thin 模式（pip 即装，免客户端）
- **成本压缩**：sqlglot 30.x 原生支持 oracle/postgres，无 kingbase/dameng——复用现有方言把改造成本从"新增 3 个方言"降到"映射 2 个别名"
- **集中管理**：默认端口 / 方言显示名（LLM 提示词用）/ 时间粒度表达式（time_dim_expr）

### 3.8 可视化体系

| 能力 | 实现 |
|---|---|
| **图表类型** | 12 种（bar/pie/line/area/scatter/funnel/gauge/radar/heatmap/treemap/sankey）+ 下拉选择器 + 智能推荐默认 |
| **主题** | ECharts 自定义主题 sqlquery-dark（统一配色/字体/间距/动画）+ 深色/浅色切换 |
| **导出** | PNG 导出（getDataURL）+ 复制图片（ClipboardItem）+ 复制数据（Markdown 表格） |
| **仪表盘** | Canvas 网格拖拽（卡片位置交换）+ KPI 卡（趋势箭头+环比）+ 服务端持久化 |

---

### 3.9 资产挖掘（v4.1 新增，需求驱动挖掘 + 覆盖率看板）
**问题**：盲目喂资产（不知道「该喂什么」），导致资产库与实际需求脱节。
**方案**（`asset_mining.py`，需求驱动而非盲目喂）：
- **高频问题挖掘**：从 feedback / usage 记录统计问题出现次数，生成高频问题列表
- **LLM 路径问题挖掘**：统计走 LLM 兜底的高频问题（`SQL_SOURCE_TOTAL` 已在测 verified/governed/llm 占比），生成喂养优先级清单
- **候选维度挖掘**：统计 WHERE/GROUP BY 高频列 → 候选维度
- **候选指标挖掘**：统计高频聚合（SUM/COUNT/AVG/MIN/MAX）→ 候选指标
- **候选口径规则挖掘**：统计被反复纠正的口径 → 候选口径规则
- **喂养优先级清单**：综合所有挖掘结果，生成「该喂什么」的优先级清单

**关键设计**：
- **需求驱动而非盲目喂**：先挖「该喂什么」，再决定喂什么
- **`SQL_SOURCE_TOTAL` 定位喂养优先级**：用它定位「哪些高频问题还在走 LLM 兜底」，那就是喂养优先级清单

**API 端点**：
- `GET /admin/asset-mining/high-frequency-questions` — 挖掘高频问题
- `GET /admin/asset-mining/llm-path-questions` — 挖掘 LLM 路径问题
- `GET /admin/asset-mining/candidate-dimensions` — 挖掘候选维度
- `GET /admin/asset-mining/candidate-metrics` — 挖掘候选指标
- `GET /admin/asset-mining/feeding-priority-list` — 生成喂养优先级清单

## 4. 技术栈

### 4.1 后端

| 组件 | 选型 | 理由 |
|---|---|---|
| Web 框架 | FastAPI + Pydantic | 异步友好、类型安全、自动文档 |
| ASGI 服务器 | uvicorn | 标准选择 |
| LLM | oMLX（本地，OpenAI 兼容） | 零成本、隐私可控、Qwen4-35B |
| SQL 解析 | sqlglot | AST 级安全策略校验（只读 SQL）+ 方言抽象 |
| 数据库驱动 | pymysql / psycopg2-binary / oracledb / dmPython | MySQL/PG/Oracle/金仓/达梦（后两者可选安装） |
| 向量库 | chromadb（嵌入式） | 知识检索（口径/术语/样例） |
| MCP | fastmcp | 工具生态集成 |
| 加密 | cryptography | 数据库凭据加密保存（Fernet） |

### 4.2 前端

| 组件 | 选型 | 理由 |
|---|---|---|
| 图表 | ECharts 5.6.1 | 全量图表类型、主题系统、getDataURL |
| 构建 | **无**（纯 HTML + 内联 JS） | 零构建复杂度、单文件部署 |
| 样式 | CSS 变量 + 内联 | 主题切换（深色/浅色） |

### 4.3 存储

| 存储 | 用途 |
|---|---|
| SQLite（WAL） | 审批/审计/对话/步骤栈/仪表盘/数据源注册/监控/技能 |
| YAML | 语义模型/口径/术语（版本化、可 diff） |
| SQLite | 已验证查询（VQR）、审批/审计/对话/步骤栈/仪表盘/监控 |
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
      expression: SUM(orders.pay_amount)
      grain: order
      time_dimension: {field: order_date, default_grain: month}  # v4：时间维度声明
      allowed_dimensions: [store, region, city, customer, gender, month]
      default_filters: [orders.status = 2]  # 业务规则
      verification_status: draft | approved  # v4：审批状态（派生指标可释放为 approved）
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
    display: "销售额只算 status=2（已支付）"
    sql_patterns: ["\\bstatus\\s*=\\s*2\\b"]   # 供 SQL 语义校验做明确匹配
    priority: 1
    # v4（Step 3.7）：删除 effective_from/to 双时态字段
    # （字段在、机制不在、文档吹着是最差形态——as_of 无调用方传值）
```

### 5.3 已验证查询库（SQLite，v4.1 统一存储重构）
**存储**：`data/operations.sqlite3` 的 `state_records` 表，kind=`"verified_query"`。

**数据结构**（JSON 序列化存储）：
```json
{
  "id": "vqr-eval-001",
  "question": "总销售额是多少",
  "sql": "SELECT SUM(pay_amount) AS total_sales FROM orders WHERE status = 2",
  "model_version": "1.1.0",
  "status": "approved",
  "reviewer": "system_seed",
  "reviewed_at": "2026-12-23T06:40:04+00:00",
  "verification": "seeded from eval set (golden SQL reviewed)",
  "tags": ["simple_aggregation", "总销售额是多少"]
}
```

**状态流转**：
- `candidate`：新增条目默认（反馈学习产生）
- `approved`：审核通过（进入线上复用池）
- `archived`：拒绝/下线（退出候选区）

**API 端点**：
- `GET /admin/vqr` — 列出已验证查询
- `GET /admin/vqr/candidates` — 列出待审批候选
- `POST /admin/verified-queries/{id}/approve` — 审核通过
- `POST /admin/verified-queries/{id}/reject` — 拒绝/下线

### 5.4 SQLite 表结构

| 库 | 表 | 用途 |
|---|---|---|
| approvals.sqlite3 | metric_approvals | 指标审批（datasource/metric/decision/evidence/model_version） |
| | join_choices | join 类型决策（审批入口 POST /admin/join-choices） |
| canvas.sqlite3 | dashboards | 仪表盘配置 |
| | conversations | 对话历史（conversation_id/role/content） |
| | step_stack | 分析步骤栈（持久化） |
| | conversation_context | 多轮上下文（v4：内存字典 → SQLite 持久化） |
| auth.sqlite3 | sessions | 管理员会话（scrypt 密码哈希） |
| datasources.sqlite3 | datasources | 数据源注册（加密凭据） |
| operations.sqlite3 | monitors/alerts/actions/skills/evolve | 监控/告警/行动/技能/自进化记录 |
| audit_store | audit | 审计日志 |

---

## 6. API 设计

### 6.1 核心端点（71 个 HTTP + MCP 3 工具）

| 类别 | 端点 | 说明 |
|---|---|---|
| **问数** | `POST /ask` | 提问 → SQL → 执行 → 结果（含澄清/指代消解/图表/洞察/语义校验） |
| | `POST /ask/clarify-answer` | 澄清回答（选项 + 原问题组合提交，v4） |
| | `POST /ask/step-back` | 回退上一步分析 |
| | `POST /ask-multi` | 多步查询（确定性汇总） |
| | `POST /drill` | KPI 下钻（hierarchy 声明时确定性推导层级） |
| | `POST /forecast` / `POST /whatif` | 趋势预测 / 情景分析 |
| **语义治理** | `GET /admin/semantic-health` | 体检（verdict + usable/unresolved metrics） |
| | `POST /admin/semantic-bootstrap` | 自动发现（草稿） |
| | `GET/POST /admin/semantic-metrics` | 指标清单/编辑（关键变更自动写 revoked） |
| | `POST /admin/semantic-metrics/confirm` | 确认 UNVERIFIED 口径 |
| | `GET/POST /admin/semantic-approvals` | 审批列表/记录（版本绑定） |
| | `GET/POST /admin/semantic-relationships` | 关系清单/编辑 |
| | `POST /admin/join-choices` | join 类型决策审批入口（v4） |
| **VQR** | `GET /admin/vqr` | 已验证查询列表（v4.1 统一存储） |
| | `GET /admin/vqr/candidates` | 待审批候选队列（v4.1） |
| | `POST /admin/verified-queries/{id}/approve` | 审核通过（v4） |
| | `POST /admin/verified-queries/{id}/reject` | 拒绝/下线（v4） |
| | `POST /admin/verified-queries/{id}/approve\|reject` | 审核流（draft → approved，v4） |
| **数据源** | `GET/POST /admin/datasources` | 列表/新增（先验证再保存，凭据加密） |
| | `POST /admin/datasources/{name}/test` | 连接测试 |
| | `GET/PUT /admin/datasources/{name}/tables` | 授权表范围 |
| **对话** | `GET /admin/conversations` | 会话列表 |
| | `GET /admin/conversations/{id}/messages` | 会话消息 |
| **仪表盘** | `GET/PUT/DELETE /admin/canvas-dashboards` | 仪表盘 CRUD |
| **跨库** | `GET /admin/cross-domain-candidates` | MDM 键域候选 |
| **认证** | `POST /auth/login` / `GET /auth/me` / `POST /auth/password` / `POST /auth/logout` | 单管理员会话（CSRF） |
| **监控** | `GET /metrics` / `GET /health` | Prometheus 指标 / 健康检查 |

### 6.2 认证与安全

- **单管理员**：cookie session（`sql_query_session`），CSRF token（`X-CSRF-Token`）；审计记录真实登录身份（非请求体角色）
- **角色**：admin / business（行级过滤）/ management（页面角色仅用于模拟）
- **SQL 安全**：sqlglot AST 校验（只读 SQL，禁 DDL/DML，函数白名单，行数/OFFSET 上限）；所有执行入口（含重试）同一闸门
- **凭据加密**：cryptography（Fernet），`SQL_QUERY_CREDENTIAL_KEY` / `SQL_QUERY_DB_*` 环境变量
- **sql_source 三级**（v4）：verified（VQR 精确复用）/ governed（审批放行确定性编译）/ llm（生成兜底）——Prometheus `SQL_SOURCE_TOTAL` 计数 + trace 元数据，治理覆盖率可观测
- **语义校验**（v4）：LLM 路径生成后做口径/时间高精度校验，「能跑但错」触发一次重生成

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
  LLM增量补充     基数探针         版本绑定         SQL（确定性编译）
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

### 7.3 审批门禁与版本绑定（v4 加固）

- 体检 verdict 必须 `ready_for_review`/`needs_data_review` 才允许审批（否则 409）
- 指标必须在 `usable_metrics` 中（UNVERIFIED 指标不可审批）
- 审批记录：谁批的（decided_by）/ 依据（evidence）/ 模型版本（model_version）
- **版本绑定**（v4 修复双重失效）：记录侧按数据源加载对应模型取版本（修 supplier 记成 practice 版本 bug）；governed_answer 运行时校验 model_version（不一致 → 审批失效）；指标关键变更（expression/default_filters/grain）自动写 revoked

### 7.4 VQR 审核流（v4.1 统一存储重构）
```
反馈学习（feedback=like）
  → 生成 VQR 候选（status=candidate，/admin/vqr/candidates 列出）
  → 人工审核（/admin/verified-queries/{id}/approve|reject）
  → approved 后在线精确匹配复用（sql_source=verified）
  → 支持逐条 revoke（口径变化时下线，status=archived）
```
**反馈学习规则**：
- `feedback=like`：同时写技能候选 + VQR 候选（正面信号→沉淀"答对了"）
- `feedback=dislike`：只写技能候选，不生成 VQR 候选（负面信号→学"怎么答"）

**存储**：SQLite（`data/operations.sqlite3`，kind=`"verified_query"`），对称于技能管线。

