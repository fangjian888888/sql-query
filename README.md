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
│   └── samples/                 # Chroma 向量库（12 条样例）
├── src/
│   ├── config.py                # 配置加载 + get_datasource
│   ├── sql_generation.py        # SQL 生成（知识驱动 + 多步推理 + 洞察）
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
