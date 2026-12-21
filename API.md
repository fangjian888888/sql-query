# sql-query API 文档


## Web 登录与外部数据源（单管理员）

首次只监听本机，访问 http://127.0.0.1:8032/admin 。初始账号读取 config/config.yaml 的 admin 段；默认密码仅限本机直连，必须改为至少 12 字符的新密码，再重新登录。改密后以 data/auth.sqlite3 的 scrypt 哈希为准，改 YAML 不重置密码；保护、备份该库，避免丢库后重新进入初始化。生产请在开放访问前移除默认密码并注入稳定的 SQL_QUERY_SESSION_SECRET，启用 HTTPS 和 SQL_QUERY_COOKIE_SECURE=1。未配置会话密钥时只适合本地单进程，重启会话失效。

Web 业务 API（含问数和指标）现需登录。POST /auth/login 提交 username、password，保留 Cookie；写请求带 X-CSRF-Token（值来自登录响应或 GET /auth/me 的 csrf_token）。must_change_password 为真时先 POST /auth/password 提交 password。POST /auth/logout 撤销会话。页面角色只用于管理员模拟，不代表多用户权限体系。

管理台新增或编辑连接时先验证，再禁用并重置表范围；使用只读账号，密码通过 SQL_QUERY_DB_ 前缀环境变量或 SQL_QUERY_CREDENTIAL_KEY（Fernet）加密存储。选择 MySQL 当前库或 PostgreSQL public 中的表，保存后检查索引状态并启用。清空表会禁用。外部源仅接入 /ask，不复用练习库业务口径、答案缓存和多轮上下文。真实外部库、索引发布和浏览器联调仍需部署验收。

## Base URL

```
http://localhost:8032
```

## 核心 API

### POST /ask —— 提问 → SQL → 结果

请求：
```json
{
  "question": "总销售额是多少",
  "role": "admin",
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
  "highlights": "AI Highlights 解释"
}
```

**意图理解**：answerable=false 时返回 `sql=""` + `highlights="⚠️ 无法回答...💡 换说法建议"`。

### POST /ask-multi —— 多步推理（A1）

请求：同 /ask。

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
  "kpi_question": "总销售额是多少",
  "drill_question": "总销售额是多少 的明细（列出前 20 行）",
  "sql": "SELECT ...",
  "results": [...],
  "row_count": 20
}
```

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

### POST /generate-dashboard —— AI 生成仪表盘（A3）

请求：
```json
{"topic": "销售分析仪表盘"}
```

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

## 管理 API

| 端点 | 方法 | 说明 |
|---|---|---|
| /health | GET | 健康检查 |
| /stats | GET | 使用统计 + 反馈统计 |
| /admin/audit | GET | 审计日志（P0-1） |
| /history | GET | 查询历史（P0-3） |
| /datasets | GET | 数据集目录（P1-5） |
| /admin/refresh-vectors | POST | 刷新向量（F3） |
| /monitor/list | GET | 监控列表（A2） |
| /monitor/alerts | GET | 告警列表（A2） |
| /actions/list | GET | 行动列表（A5） |
| /feedback | POST | 提交反馈（点赞/点踩） |

## MCP Server（P1-4）

```bash
python3 -m src.mcp_server          # stdio 模式（Claude/Cursor 连接）
python3 -m src.mcp_server --http   # HTTP 模式（端口 8001）
```

工具：
- `ask(question, role, datasource)` —— 提问 → SQL → 结果
- `list_datasources()` —— 列出数据源
- `list_datasets()` —— 列出数据集目录
