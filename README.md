# sql-query · 智能问数（Agentic Analytics 平台）

面向业务人员的对话式数据分析（ChatBI / NL2SQL）：自然语言提问 → 自动生成 SQL → 查询数据库 → 返回结果与图表。

> **定位**：最好的轻量级开源 Agentic Analytics 平台
> **对标**：ThoughtSpot Spotter 3（agentic analytics）+ SQLBot（ChatBI 产品）+ vanna（轻量开箱即用）
> **差异化**：轻量（零构建）+ Agentic Analytics（2026 趋势）+ 开箱即用

## 功能矩阵

### F1-F10（追平 SQLBot）

| # | 功能 | 说明 |
|---|---|---|
| F1 | 多数据源 | config.yaml datasources + 路由 |
| F2 | 三层语义 RAG | 数据源→表选择→业务知识（表选择层） |
| F3 | 向量预计算+异步更新 | startup 预计算 + /admin/refresh-vectors |
| F4 | 术语库+SQL 示例 | terms.yaml + samples.json（Chroma） |
| F5 | 工作空间隔离 | workspaces 配置 + workspace→datasource |
| F6 | 细粒度权限 | 三角色 + 行级过滤 + 列级脱敏 |
| F7 | Canvas 仪表盘 | 拖拽构建器 + AI 生成 |
| F8 | 开箱即用 | FastAPI + 单文件 HTML（零构建） |
| F9 | 对话式分析（多轮） | conversation_id + 上下文注入 |
| F10 | 图表+智能分析 | 自动推荐（折线/柱状/饼图）+ 口径展示 |

### P0 商业级（对标 ThoughtSpot）

- **搜索令牌**（问题分解：指标/维度/时间/过滤）
- **引导式追问**（答案后建议 2-3 个后续问题）
- **AI Highlights**（解释"什么动了、为何"）

### P1 企业级

- **审计日志**（每查询结构化日志：用户/时间/SQL/行数/角色）
- **语义缓存**（97x 提速，1.456s → 0.015s）
- **查询历史** + 收藏
- **MCP server**（Claude/Cursor 可调用）
- **数据集目录**（owner/描述/新鲜度）

### A1-A5 Agentic Analytics（对标 ThoughtSpot Spotter 3 / Sigma / Looker BI Agents）

- **A1 多步推理**（复杂问题分解为多步查询）
- **A2 主动监控**（定时监控 + 异常检测 + 告警）
- **A3 仪表盘生成 agent**（AI 生成仪表盘，对标 SpotterViz）
- **A4 KPI 下钻**（KPI 下钻到行级）
- **A5 行动触发**（notify/approve/writeback）

### 跨库组合查询（Cross-Database Query）

- **分库聚合下推**：每个库先 GROUP BY 聚合到维度粒度，只返回聚合行（小数据集），千万级数据不 OOM
- **应用层合并**：按关联键 join 各库聚合结果，执行最终 SUM（异构数据库兼容）
- **语义层关系建模**：跨库关系绑定语义实体（entity），物理映射在 semantic_model（泛化）
- **全局唯一 ID 关联**：基于主数据管理（MDM）的全局唯一 ID（如 supplier_id）跨库关联，即使别名不一致
- **治理门禁**：跨库关系需审批（approved=true）才生效；且运行时三道校验（entity 定位 / 键域一致 / 真实 schema 探针）全部通过才放行，fail-closed
- **优雅降级**：维度路径不一致时回退到全量聚合（不报错），并明确提示哪些库支持维度分组

### 语义治理闭环（Semantic Governance Loop）

规则文件不是"调试期手写的遗产"，而是"发现 → 校验 → 审批 → 放行"闭环产出的治理产物——接上真实数据库后规则失效会立刻暴露，而非静默生成错误 SQL：

- **发现入口（UI + API）**：数据源管理页（`/admin`）每个数据源详情面板有「生成语义模型」按钮（含 loading 提示、结果弹窗展示发现过程/剔除明细/下一步），等价于 API 调用；页面同时显示语义模型体检状态
- **多轮对话/澄清优化（2026-12-22）**：
  - A 线：多轮上下文累积（N 轮可配置默认 10，问题+SQL+摘要+实体）+ 指代消解（代词/省略句/比较级，规则引擎）+ 追问意图识别（显式+隐式+意图分类）
  - C 线：澄清状态机（自实现轻量状态机，asyncio 超时取消）+ 对话流嵌入（ChatGPT 式消息气泡 + 会话切换 + SQLite 持久化）
  - B 线：分析步骤追踪（步骤栈默认 10 步 + "← 上一步"回退按钮）
  - 评测：追问理解准确率 91.7%（≥85%）、澄清触发准确率 100%（≥80%）
- **仪表盘增强（C 线，2026-12-22）**：
  - C1 服务端持久化：4 端点（GET/PUT/DELETE canvas-dashboards）+ SQLite 存储 + localStorage 降级
  - C2 KPI 卡增强：趋势箭头（↑↓→）+ 环比 % + 颜色编码（绿涨/红跌/灰平）
  - C4 布局主题：E1 深色/浅色切换（CSS 变量 + ECharts 双主题）+ F2 网格拖拽排序（卡片位置交换）
- **可视化改进（A 线，2026-12-22）**：
  - A1 图表推荐更准：形态驱动（全量扫描列分析：NULL率/类型一致性/基数/时序性）+ 意图映射（"趋势"→line/"占比"→pie/"对比"→bar），双信号融合，评测准确率 100%
  - A2 图表样式更专业：ECharts 自定义主题 sqlquery-dark（统一配色/字体/间距/动画）
  - A3 图表类型更全：12 种类型（bar/pie/line/area/scatter/funnel/gauge/radar/heatmap/treemap/sankey）+ 下拉选择器 + 智能推荐默认
  - A4 导出/分享更顺：PNG 导出 + 复制图片（ClipboardItem）+ 复制数据（Markdown 表格）
- **治理操作入口（UI）**：「语义模型」按钮打开指标治理工作台——每个指标显示表达式/状态（可用/待确认/阻塞）/审批标记；「编辑」按钮打开完整编辑弹窗（表达式/口径定义/说明/单位/口径规则/默认过滤/允许维度/别名，保存后自动失效体检缓存）；「审批」按钮口径依据系统自动生成（口径定义+说明+表达式+calibers.yaml 规则），管理员只核对不撰写；「确认口径」按钮把 UNVERIFIED 占位指标转为可用。关系清单显示每条关系的来源（声明FK/命名推断+探针/LLM+探针/人工）与覆盖率，关系也可编辑（name/from/to/type/description/join_sql）。配套 API：`GET /admin/semantic-metrics`、`POST /admin/semantic-metrics`（编辑）、`POST /admin/semantic-metrics/confirm`、`GET /admin/semantic-relationships`、`POST /admin/semantic-relationships`（编辑）
- **发现（含关系管线）**：`POST /admin/semantic-bootstrap`——新数据源自动读真实 schema，**关系发现管线**先于 LLM 运行：①声明外键（information_schema/pg_constraint）直接采信 + 探针确认基数；②命名约定推断（`*_id` → 目标表）生成候选，**基数探针裁决**（观测 1:1/1:N/N:N + 值域覆盖率 ≥ 0.5）；③LLM 只做增量补充且同样必须过探针——**杜绝"LLM 猜 join 进生产"**，每条关系带数据证据（来源/覆盖率/约束名）。草稿写独立文件 `*_semantic_draft.yaml`，**绝不覆盖生产模型**，人工审核后晋级
- **体检**：`GET /admin/semantic-health`——语义模型 vs 真实库 schema 的运行时校验（结构 → 物理映射 → 基数探针），返回分级 verdict：`blocked`（物理映射错误，治理链路自动停用）/ `needs_data_review` / `ready_for_review` / `no_model` / `schema_error`
- **跨库键域探针**：`GET /admin/cross-domain-candidates`——数据源两两配对 × 同名键列，采样值域算重叠率；**自增假象检测**（两库独立自增键 1..N 必然高重叠但非同域）自动降级为弱信号；只给证据和候选，MDM 决策由人做
- **审批**：`POST /admin/semantic-approvals`——人工审批指标（approved/revoked，审计留痕）；体检不过（blocked）或指标 UNVERIFIED 则拒绝审批（409）
- **放行**：治理链路只使用已审批指标；`/ask` 响应带 `semantic_verdict`，verdict=blocked 时自动降级为 LLM+真实 schema 路径
- **分层语义**：物理映射错误 → 停用整个模型；未确认指标（UNVERIFIED）→ 仅该指标不可用，不停用模型

### 意图理解层（对标 nadeem4/nl2sql control-plane）

- **意图识别**（query/compare/trend/attribution/forecast/detail/out_of_scope）
- **可回答性判定**（超范围问题提示换说法）
- **换说法建议**

## 技术亮点

- **练习库回归评测：最近一次实跑 50/50 = 100%**（快照值，LLM 输出有波动，稳态约 92%–100%；根因修复后已知系统性失败清零。固定评测集不代表生产准确率，见 [tests/eval_report.json](./tests/eval_report.json)）
- **语义缓存**：启用问句缓存以减少重复生成；性能收益取决于部署环境与缓存命中率，未作为当前通用基准承诺。
- **轻量**：零构建 / 零 graphiti / 零 Neo4j / 零 LangGraph
- **口径版本化**（effective_from/to，借鉴双时态）

## 快速开始

### 1. 环境依赖

| 组件 | 地址 | 说明 |
|---|---|---|
| MySQL（练习库） | `localhost:3307` | root/password，库 smart_query |
| oMLX（模型） | `127.0.0.1:8099` | 主模型 + Qwen3-Embedding-4B，OpenAI 兼容 |

### 2. 安装依赖

```bash
pip3 install pymysql requests fastapi uvicorn pyyaml chromadb
```

### 3. 启动服务

推荐用 `main.sh` 起停（与 deepq 项目用法一致，后台运行 + 日志落盘）：

```bash
cd /Users/fangjian/sql-query
./main.sh start     # 启动（已在运行则跳过）
./main.sh stop      # 停止
./main.sh restart   # 重启
./main.sh status    # 查看状态
```

日志写入 `web.log`，PID 记录在 `web.pid`。也可前台直接起：

```bash
python3 -m uvicorn src.web_main:app --host 0.0.0.0 --port 8032
```

### 4. 访问

- 主界面：http://localhost:8032
- Canvas 仪表盘：http://localhost:8032/canvas
- 局域网：http://192.168.51.33:8032

### 5. CLI 使用

```bash
python3 -m src.main "总销售额是多少"
```

## 目录结构

```
sql-query/
├── config/config.yaml           # 唯一配置入口（database/omlx/workspaces/datasets）
├── knowledge/
│   ├── calibers.yaml            # 口径规则（版本化 effective_from/to）
│   ├── terms.yaml               # 业务术语
│   ├── cross_ds_relationships.yaml  # 跨库关系定义（语义实体绑定 + 审批门禁）
│   └── samples/                 # Chroma 向量库（12 条样例）
├── src/
│   ├── config.py                # 配置加载 + get_datasource
│   ├── sql_generation.py        # SQL 生成（知识驱动 + 多步推理 + 洞察）
│   ├── cross_query.py           # 跨库组合查询（分库聚合下推 + 应用层合并）
│   ├── execution.py             # 执行 + 自纠错重试
│   ├── knowledge_retrieval.py   # 知识检索（精确匹配 + 向量相似度 + 表选择）
│   ├── vector_store.py          # Chroma 封装（samples + tables）
│   ├── permissions.py           # 权限（三角色 + 行级 + 列级脱敏）
│   ├── chart_recommendation.py  # 图表推荐
│   ├── caliber_display.py       # 口径展示
│   ├── presentation.py          # 表格渲染
│   ├── intent_understanding.py  # 意图理解层（意图识别 + 可回答性）
│   ├── monitoring.py            # 主动监控（A2）
│   ├── actions.py               # 行动触发（A5）
│   ├── mcp_server.py            # MCP server（P1）
│   ├── web_main.py              # FastAPI（/ask /ask-multi /drill /monitor /actions /canvas...）
│   └── main.py                  # CLI
├── static/
│   ├── index.html               # 主界面（单文件，零构建）
│   └── canvas.html              # Canvas 仪表盘（拖拽 + AI 生成）
├── tests/
│   ├── eval_set.json            # 评测集（50 case）
│   ├── run_eval.py              # Execution Accuracy 测量
│   └── eval_report.json         # 最近一次固定练习集评测报告
├── data/                        # 反馈/使用/审计/监控/行动存储
└── 文档: ARCHITECTURE / REQUIREMENTS / PLAN / PLAN_SQLBOT / DEPLOYMENT / USER_GUIDE / API
```

## 文档

- [ARCHITECTURE.md](./ARCHITECTURE.md) —— 架构设计文档
- [REQUIREMENTS.md](./REQUIREMENTS.md) —— 需求确认稿（9 项决策）
- [PLAN.md](./PLAN.md) —— 实现计划（四阶段）
- [PLAN_SQLBOT.md](./PLAN_SQLBOT.md) —— SQLBot 追平计划（档位 C）
- [DEPLOYMENT.md](./DEPLOYMENT.md) —— 部署文档
- [USER_GUIDE.md](./USER_GUIDE.md) —— 用户指南
- [API.md](./API.md) —— API 文档

## 关联项目

- **smart-query**（`/Users/fangjian/smart-query`）：MySQL 练习库脚本（schema.sql / gen_data.py）
