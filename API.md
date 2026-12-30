# sql-query API 文档

> 覆盖全部 90 个 HTTP 端点（`src/web_main.py` 78 个 + `src/auth_routes.py` 12 个）。
> 端点清单由代码自动核对，与实现保持同步。

## Web 登录与外部数据源（多用户）

主流程：先访问 http://127.0.0.1:8032/login 登录（所有角色），登录后进入主检索界面（`/`）。主界面左上角 ⚙️ 齿轮仅管理员可用，点击进入维护界面分两页：数据管理（`/admin`）与人员维护（`/users`）。

首次启动时若 `data/auth.sqlite3` 的 users 表为空，从 config/config.yaml 的 admin 段播种一个初始 admin 账号（默认密码 `1234`，仅限本机直连，首次登录强制改密）。改密后以 `data/auth.sqlite3` 的 scrypt 哈希为准，改 YAML 不重置密码；保护、备份该库。生产请在开放访问前注入稳定的 `SQL_QUERY_SESSION_SECRET`，启用 HTTPS 和 `SQL_QUERY_COOKIE_SECURE=1`。未配置会话密钥时只适合本地单进程，重启会话失效。

Web 业务 API（含问数和指标）现需登录。POST /auth/login 提交 username、password，保留 Cookie；写请求带 X-CSRF-Token（值来自登录响应或 GET /auth/me 的 csrf_token）。must_change_password 为真时先 POST /auth/password 提交 password。POST /auth/logout 撤销会话。角色与授权范围由服务端会话用户记录派生，请求体自报的 `role`/`user_context` 被忽略；审计日志记录真实登录身份。

管理员在人员维护页（`/users`）创建账号、设置角色（admin/management/business）与授权范围（门店/大区列表）。business 仅能看授权范围内的事实数据（语义模型 `scope_columns` 声明驱动的范围谓词下推）；management 看全部数据但无后台管理权限；`/admin/*` 与 `/admin/users/*` 仅系统管理员可访问（中间件层角色校验）。

管理台新增或编辑连接时先验证，再禁用并重置表范围；使用只读账号，密码通过 SQL_QUERY_DB_ 前缀环境变量或 SQL_QUERY_CREDENTIAL_KEY（Fernet）加密存储。选择 MySQL 当前库或 PostgreSQL public 中的表，保存后检查索引状态并启用。清空表会禁用。外部源仅接入 /ask，不复用练习库业务口径、答案缓存和多轮上下文。真实外部库、索引发布和浏览器联调仍需部署验收。

## Base URL

```
http://localhost:8032
```

## 认证与通用约定

| 项 | 说明 |
|---|---|
| 免认证路径 | `/`、`/admin`、`/canvas`、`/health`、`/auth/login`、`/auth/me`、`/static/*` |
| 其余全部端点 | 需登录会话（Cookie） |
| 写请求（POST/PUT/PATCH/DELETE） | 额外要求 `X-CSRF-Token` 头，值取自登录响应或 `GET /auth/me` 的 `csrf_token` |
| 请求追踪 | 中间件自动生成/回传 `X-Request-ID`；响应含 `X-Process-Time-Ms` |
| 缓存策略 | 所有响应 `Cache-Control: no-store`、`X-Frame-Options: DENY` |

> **角色语义**：`role` / `user_context` 由服务端会话用户记录派生，请求体自报的值被忽略；审计日志记录真实登录身份（`users.sub`）。

## 认证 API

| 端点 | 方法 | 说明 |
|---|---|---|
| /auth/login | POST | 登录，提交 `username` / `password`；返回 `csrf_token`、`must_change_password` |
| /auth/me | GET | 当前会话信息（免认证）；含 `authenticated`、`csrf_token` |
| /auth/password | POST | 修改初始密码（≥8 字符）；改密后 `must_change_password` 转 false |
| /auth/logout | POST | 撤销当前会话 |

## 核心问数 API

### POST /ask —— 提问 → SQL → 结果

请求：
```json
{
  "question": "总销售额是多少",
  "datasource": "practice",
  "conversation_id": "conv-001",
  "workspace": "default"
}
```

响应：
```json
{
  "question": "总销售额是多少",
  "sql": "SELECT SUM(pay_amount) FROM orders WHERE status = 2",
  "results": [{"total_sales": 1010518.17}],
  "row_count": 1,
  "retry_count": 0,
  "chart": {"type": "metric", "x_field": null, "y_field": "total_sales", "title": "..."},
  "caliber": {"tables": ["orders"], "calibers": ["销售额口径"], "sql": "..."},
  "search_tokens": ["指标: 销售额", "维度: 无"],
  "suggestions": ["追问1", "追问2"],
  "highlights": "AI Highlights 解释",
  "report": {"id": "...", "status": "ready", "source": "rules", "view": {...}, "layouts": [...]},
  "explanation": {"request_id": "...", "cache_hit": false, "timings_ms": {...}}
}
```

**意图理解**：answerable=false 时返回 `sql=""` + `highlights="⚠️ 无法回答...💡 换说法建议"`。

**安全闸门**：所有 SQL 经 `sql_policy` 只读 AST 校验（单条 SELECT、函数白名单、行数上限、OFFSET 上界）；外部数据源额外要求表在授权范围内且不带库名前缀。

**缓存**：key = `sha256(question + role + datasource + user_context + workspace)`，权限上下文已入 key；命中路径重跑角色校验并写审计。

**语义校验**（文章启示吸收 Phase 3）：LLM 路径生成 SQL 后做高精度校验（口径 `sql_patterns` 明确匹配 / `temporal_parse` 绝对区间一致），发现「能跑但错」触发一次重生成（R3=B，无循环）；governed/verified 路径是确定性生成（口径/时间已由 compiler/VQR 处理），不重复校验。

### POST /ask-multi —— 多步推理（A1）

请求：同 /ask（**不支持** `datasource` / `workspace`，传入返回 400）。

响应：
```json
{
  "question": "对比华北和华东的销售额",
  "is_complex": true,
  "steps": [
    {"step": 1, "question": "华北地区的销售额是多少？", "sql": "...", "results": [...], "purpose": "..."},
    {"step": 2, "question": "华东地区的销售额是多少？", "sql": "...", "results": [...], "purpose": "..."}
  ],
  "final_analysis": "对比分析..."
}
```

### POST /drill —— KPI 下钻（A4）

请求：
```json
{"kpi_question": "总销售额是多少", "limit": 20}
```

响应：
```json
{
  "kpi_question": "各区域销售额",
  "drill_question": "各区域销售额 按门店城市细分（列出前 20 行）",
  "drill_level": {"from": "region", "to": "city"},
  "sql": "SELECT ...",
  "results": [...],
  "row_count": 20
}
```

**层级推导**（文章启示吸收 Phase 2.1）：维度在语义模型声明 `hierarchy`（如 region→city→store）时，drill 确定性推导下一层级（`drill_level` 非空）；无 hierarchy 声明（或已是最细粒度）回退「KPI → 明细」LLM 路径（`drill_level=null`），不退化。

### POST /forecast —— 趋势预测

请求：`{"question": "月度销售额"}`。
算法：移动平均 / 最小二乘线性回归 / 指数平滑，`auto` 按趋势强度选模型。
> 已知限制：置信区间为固定比例估算，非统计推断；`forecast_from_question` 当前绑定月度销售额口径。

### POST /whatif —— 情景分析

请求（二选一提供基线）：
- 显式基线：`{"baseline_value": 100000, "scenarios": [{"name": "增长", "change_pct": 15}]}`
- 真实基线：`{"question": "总销售额是多少", "scenarios": [...]}` —— 执行真实查询（带权限过滤）取首行首列作基线

响应含 `report.baseline_source`（`manual` / `query`）。基线查询失败或无数据返回 400。

### POST /feedback —— 提交反馈

请求：`{"question": "...", "sql": "...", "feedback": "like" | "dislike", "comment": "..."}`。
反馈只产生**待审候选**（`status=candidate`），不直接复用。

## 智能报表 API

| 端点 | 方法 | 说明 |
|---|---|---|
| /reports/{report_id} | GET | 轮询报表规划结果（`status`: pending/ready/fallback）；LLM 规划在后台线程完成 |
| /reports/{report_id}/export | GET | 导出：`?format=xlsx`（视图，防公式注入）或 `?format=csv`（原始行） |

报表任务保存在**单进程内存**（上限 100 份），重启或多 worker 间不共享。

## 监控与行动 API（A2 / A5）

> **调度与通知**：后台调度线程按 `monitor.interval_minutes`（创建时可选，默认 60）自动检查启用监控，
> 告警推送到 `actions.notify.webhook_url`（未配置则仅日志兜底）。开关见 config.yaml `monitoring.scheduler`。
> 存储：监控/告警/行动/技能/自进化记录均已 SQLite 化（operations.sqlite3）。

### POST /monitor/create —— 创建监控（A2）

请求：
```json
{
  "name": "日销售额监控",
  "question": "总销售额是多少",
  "threshold_type": "gt",
  "threshold_value": 500000,
  "owner": "销售团队"
}
```

### POST /monitor/check —— 检查监控（A2）

无请求体。响应：
```json
{"total": 1, "alert_count": 1, "results": [...]}
```

### POST /actions/trigger —— 触发行动（A5）

请求：
```json
{
  "action_type": "notify",
  "question": "总销售额是多少",
  "sql": "SELECT ...",
  "results": [...],
  "target": "销售团队",
  "reason": "监控告警"
}
```
> 投递语义：`notify` 调用已注册投递 handler（默认日志；config 配置 `actions.notify.webhook_url` 后自动接入 webhook）；
> `approve` 待人工审批；`writeback` 仅存档写回 SQL，agent 不自动写库（fail-safe）。

### GET /monitor/list ・ GET /monitor/alerts ・ GET /actions/list

分别返回监控规则、告警记录、行动记录。

### POST /generate-dashboard —— AI 生成仪表盘（A3）

请求：`{"topic": "销售分析仪表盘"}`。

响应：
```json
{
  "status": "ok",
  "dashboard": {
    "title": "销售分析仪表盘",
    "cards": [
      {"type": "metric", "title": "总销售额", "question": "总销售额是多少"},
      {"type": "line", "title": "月度销售趋势", "question": "每个月的销售额"}
    ]
  }
}
```

## 数据源与目录 API

| 端点 | 方法 | 说明 |
|---|---|---|
| /datasources | GET | 可用数据源（config 声明 + registry 托管合并） |
| /datasets | GET | 数据集目录（owner / 描述 / 新鲜度 / 表清单） |

## 管理 API（均需登录）

| 端点 | 方法 | 说明 |
|---|---|---|
| /admin | GET | 管理台页面 |
| /admin/audit | GET | 审计日志（P0-1） |
| /admin/traces | GET | 推理轨迹列表 |
| /admin/trace/audit | POST | 轨迹核验（evidence 完整性打分） |
| /admin/skills | GET | 技能库（候选 / 已批准） |
| /admin/vqr | GET | 已验证查询列表（v4.1 统一存储） |
| /admin/vqr/candidates | GET | 待审批候选队列（v4.1） |
| /admin/verified-queries/{id}/approve | POST | 审核通过（v4） |
| /admin/verified-queries/{id}/reject | POST | 拒绝/下线（v4） |
| /admin/asset-mining/high-frequency-questions | GET | 挖掘高频问题（v4.1） |
| /admin/asset-mining/llm-path-questions | GET | 挖掘 LLM 路径问题（v4.1） |
| /admin/asset-mining/candidate-dimensions | GET | 挖掘候选维度（v4.1） |
| /admin/asset-mining/candidate-metrics | GET | 挖掘候选指标（v4.1） |
| /admin/asset-mining/feeding-priority-list | GET | 生成喂养优先级清单（v4.1） |
| /admin/semantic-model | GET | 语义模型与健康检查结论 |
| /admin/evolve-history | GET | 自进化历史 |
| /admin/self-evolve | POST | 触发自进化分析（产出建议，不自动落地） |
| /admin/autonomous-report | POST | 自主分析报告（A1） |
| /admin/errors | GET | 错误日志 |
| /admin/perf | GET | 性能指标 |
| /admin/refresh-vectors | POST | 刷新向量索引（F3，版本化原子发布） |
| /stats | GET | 使用统计 + 反馈统计 |
| /history | GET | 查询历史（P0-3） |
| /health | GET | 健康检查（免认证） |
| /metrics | GET | Prometheus 指标（免认证） |

### 外部数据源管理

| 端点 | 方法 | 说明 |
|---|---|---|
| /admin/datasources | GET | 列表（config 声明 + registry 托管，密码不回显） |
| /admin/datasources | POST | 新增/覆盖连接（先验证连通性，密码加密存储） |
| /admin/datasources/{name} | PATCH | 启用/禁用（禁用会重置表范围） |
| /admin/datasources/{name} | DELETE | 删除（默认数据源不可删） |
| /admin/datasources/{name}/test | POST | 连通性测试 |
| /admin/datasources/{name}/tables | GET | 列出可选表（MySQL 当前库 / PostgreSQL public） |
| /admin/datasources/{name}/tables | PUT | 设置授权表范围（清空即禁用） |
| /admin/datasources/{name}/refresh-index | POST | 重建该源向量索引 |

## MCP Server（P1-4）

```bash
python3 -m src.mcp_server          # stdio 模式（Claude/Cursor 连接）
python3 -m src.mcp_server --http   # HTTP 模式（端口 8001）
```

> 依赖 `fastmcp`，在 requirements.txt 中为可选注释项，需手动安装。

工具：
- `ask(question, role, datasource)` —— 提问 → SQL → 结果
- `list_datasources()` —— 列出数据源
- `list_datasets()` —— 列出数据集目录
