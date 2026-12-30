# sql-query 用户指南


## Web 登录与外部数据源（多用户）

主流程：先访问 http://127.0.0.1:8032/login 登录（所有角色），登录后进入主检索界面（`/`）。主界面左上角 ⚙️ 齿轮仅管理员可用，点击进入维护界面分两页：数据管理（`/admin`）与人员维护（`/users`）。

首次启动时若 `data/auth.sqlite3` 的 users 表为空，从 config/config.yaml 的 admin 段播种一个初始 admin 账号（默认密码 `1234`，仅限本机直连，首次登录强制改密）。改密后以 `data/auth.sqlite3` 的 scrypt 哈希为准，改 YAML 不重置密码；保护、备份该库。生产请在开放访问前注入稳定的 `SQL_QUERY_SESSION_SECRET`，启用 HTTPS 和 `SQL_QUERY_COOKIE_SECURE=1`。未配置会话密钥时只适合本地单进程，重启会话失效。

Web 业务 API（含问数和指标）现需登录。POST /auth/login 提交 username、password，保留 Cookie；写请求带 X-CSRF-Token（值来自登录响应或 GET /auth/me 的 csrf_token）。must_change_password 为真时先 POST /auth/password 提交 password。POST /auth/logout 撤销会话。角色与授权范围由服务端会话用户记录派生，请求体自报的 `role`/`user_context` 被忽略；审计日志记录真实登录身份。

管理员在人员维护页（`/users`）创建账号、设置角色（admin/management/business）与授权范围（门店/大区列表）。business 仅能看授权范围内的事实数据（语义模型 `scope_columns` 声明驱动的范围谓词下推）；management 看全部数据但无后台管理权限；`/admin/*` 与 `/admin/users/*` 仅系统管理员可访问（中间件层角色校验）。

管理台新增或编辑连接时先验证，再禁用并重置表范围；使用只读账号，密码通过 SQL_QUERY_DB_ 前缀环境变量或 SQL_QUERY_CREDENTIAL_KEY（Fernet）加密存储。选择 MySQL 当前库或 PostgreSQL public 中的表，保存后检查索引状态并启用。清空表会禁用。外部源仅接入 /ask，不复用练习库业务口径、答案缓存和多轮上下文。真实外部库、索引发布和浏览器联调仍需部署验收。

## 快速开始

1. 打开 http://localhost:8032/login 登录（所有角色）
2. 登录后进入主检索界面，输入问题（如"总销售额是多少"）
3. 点「查询」
4. 查看 SQL + 结果 + 图表 + 洞察

主界面左上角 ⚙️ 齿轮仅管理员可用：点击进入维护界面，分两页——数据管理（`/admin`）与人员维护（`/users`）。

## 功能指南

### 基础查询
- 输入自然语言问题（如"总销售额是多少"）
- 系统自动生成 SQL + 执行 + 返回结果 + 图表

### 多轮追问（F9）
- 先问"总销售额是多少"
- 再问"那各门店的呢？"（系统理解上下文，继承上轮指标）

### 角色权限（F6）
- 角色由管理员在人员维护页（`/users`）分配：admin（全部数据 + 后台管理）、management（全部数据，无后台管理）、business（仅授权范围）
- business 角色：按语义模型 `scope_columns` 声明做行级范围过滤 + 列级脱敏（手机号 → 131****4523）；授权范围由管理员配置门店/大区列表

### 数据源选择（F1）
- 选择数据源（默认/practice）
- 系统路由到对应库

### 智能洞察（P0）
- **搜索令牌**：问题分解（指标/维度/时间/过滤）
- **引导式追问**：点击建议直接提问
- **AI Highlights**：解释"什么动了、为何"

### Agentic Actions（A4/A5）
- **KPI 下钻**：点「🔍 KPI 下钻」查看明细
- **触发通知**：点「📢 触发通知」
- **触发审批**：点「✅ 触发审批」

### Canvas 仪表盘（F7/A3）
- 打开 http://localhost:8032/canvas
- 拖拽组件建仪表盘
- 点「✨ AI 生成仪表盘」自动生成

### 意图理解
- 超范围问题（如"今天天气怎么样"）会提示换说法
- 可回答问题正常生成 SQL

## 常见问题

**Q：为什么系统提示"这个问题暂时无法回答"？**
A：问题超范围（如天气/股票/未来预测）。试试换说法，如"本月销售额是多少"。

**Q：如何查看审计日志？**
A：GET /admin/audit

**Q：如何查看使用统计？**
A：GET /stats

**Q：如何跑评测？**
A：`python3 tests/run_eval.py`。结果以当次生成的 `tests/eval_report.json` 为准；固定练习库评测不代表生产准确率。
