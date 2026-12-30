# sql-query 部署文档


## Web 登录与外部数据源（多用户）

主流程：先访问 http://127.0.0.1:8032/login 登录（所有角色），登录后进入主检索界面（`/`）。主界面左上角 ⚙️ 齿轮仅管理员可用，点击进入维护界面分两页：数据管理（`/admin`）与人员维护（`/users`）。

首次启动时若 `data/auth.sqlite3` 的 users 表为空，从 config/config.yaml 的 admin 段播种一个初始 admin 账号（默认密码 `1234`，仅限本机直连，首次登录强制改密）。改密后以 `data/auth.sqlite3` 的 scrypt 哈希为准，改 YAML 不重置密码；保护、备份该库。生产请在开放访问前注入稳定的 `SQL_QUERY_SESSION_SECRET`，启用 HTTPS 和 `SQL_QUERY_COOKIE_SECURE=1`。未配置会话密钥时只适合本地单进程，重启会话失效。

Web 业务 API（含问数和指标）现需登录。POST /auth/login 提交 username、password，保留 Cookie；写请求带 X-CSRF-Token（值来自登录响应或 GET /auth/me 的 csrf_token）。must_change_password 为真时先 POST /auth/password 提交 password。POST /auth/logout 撤销会话。角色与授权范围由服务端会话用户记录派生，请求体自报的 `role`/`user_context` 被忽略；审计日志记录真实登录身份。

管理员在人员维护页（`/users`）创建账号、设置角色（admin/management/business）与授权范围（门店/大区列表）。business 仅能看授权范围内的事实数据（语义模型 `scope_columns` 声明驱动的范围谓词下推）；management 看全部数据但无后台管理权限；`/admin/*` 与 `/admin/users/*` 仅系统管理员可访问（中间件层角色校验）。

管理台新增或编辑连接时先验证，再禁用并重置表范围；使用只读账号，密码通过 SQL_QUERY_DB_ 前缀环境变量或 SQL_QUERY_CREDENTIAL_KEY（Fernet）加密存储。选择 MySQL 当前库或 PostgreSQL public 中的表，保存后检查索引状态并启用。清空表会禁用。外部源仅接入 /ask，不复用练习库业务口径、答案缓存和多轮上下文。真实外部库、索引发布和浏览器联调仍需部署验收。

## 部署架构

```
用户浏览器 → FastAPI (8032) → oMLX (8099) → MySQL (3307)
                    ↓
              Chroma（嵌入式向量库）
```

## 环境要求

| 组件 | 版本 | 说明 |
|---|---|---|
| Python | 3.10+ | 运行环境 |
| MySQL | 8.4 | 练习库（或真实库） |
| oMLX | 最新 | 模型网关（OpenAI 兼容） |

## 安装步骤

管理界面：`http://<host>:8032/admin`。默认配置的初始管理员为 `admin` / `1234`，仅限本地初次开发；部署到任何可被其他主机访问的环境前必须修改 `config/config.yaml` 中的 `admin.password`，并设置强随机 `SQL_QUERY_SESSION_SECRET`（至少 32 字符）和 `SQL_QUERY_CREDENTIAL_KEY`（Fernet key，可用 `python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` 生成）。生产须启用 HTTPS 并设置 `SQL_QUERY_COOKIE_SECURE=1`。密钥应由部署密钥系统注入，不能提交到代码库或与 SQLite 一起备份。数据库密码通过管理界面写入时使用 `SQL_QUERY_CREDENTIAL_KEY` 加密保存；也可填写密码环境变量名。

### 1. 安装 Python 依赖

```bash
pip3 install pymysql requests fastapi uvicorn pyyaml chromadb
```

### 2. 配置 MySQL

```bash
# 启动 MySQL 容器（练习库）
docker run -d --name nl2sql-mysql -p 3307:3306 \
  -e MYSQL_ROOT_PASSWORD=password \
  mysql:8.4

# 导入练习库 schema + 数据（见 /Users/fangjian/smart-query/）
mysql -h localhost -P 3307 -uroot -ppassword smart_query < schema.sql
mysql -h localhost -P 3307 -uroot -ppassword smart_query < data.sql
```

### 3. 配置 oMLX

config/config.yaml：
```yaml
omlx:
  base_url: http://127.0.0.1:8099/v1
  api_key: "1234"
  model: 主模型
  embedding_model: Qwen3-Embedding-4B-4bit-DWQ
```

### 4. 启动服务

```bash
cd /Users/fangjian/sql-query
python3 -m uvicorn src.web_main:app --host 0.0.0.0 --port 8032
```

### 5. 验证部署

```bash
curl http://localhost:8032/health
# 期望输出：{"status":"ok"}
```

## 生产部署

### systemd 服务（Linux）

```ini
[Unit]
Description=sql-query Agentic Analytics
After=network.target mysql.service

[Service]
Type=simple
User=www-data
WorkingDirectory=/path/to/sql-query
ExecStart=/usr/bin/python3 -m uvicorn src.web_main:app --host 0.0.0.0 --port 8032
Restart=always

[Install]
WantedBy=multi-user.target
```

### Docker 部署

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
EXPOSE 8032
CMD ["python3", "-m", "uvicorn", "src.web_main:app", "--host", "0.0.0.0", "--port", "8032"]
```

```bash
docker build -t sql-query .
docker run -d -p 8032:8032 sql-query
```

## 接真实库

config/config.yaml：
```yaml
database:
  datasources:
    production:
      host: 192.168.1.100
      port: 3306
      user: readonly
      password: xxx
      database: business_db
```

## 监控与运维

- 健康检查：GET /health
- 审计日志：GET /admin/audit
- 使用统计：GET /stats
- 向量刷新：POST /admin/refresh-vectors
- 监控检查：POST /monitor/check

## 故障排查

| 问题 | 原因 | 解决 |
|---|---|---|
| oMLX 内存溢出 | 模型太大 / context 太长 | 减 context / 调 memory_guard_tier |
| MySQL 连接失败 | 端口/密码错 | 检查 config.yaml |
| Chroma 向量库损坏 | 异常退出 | 删 .chroma 重新灌入 |
| 评测准确率下降 | 口径不一致 | 检查 calibers.yaml + samples.json 口径统一 |
