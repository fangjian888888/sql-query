# 实施状态与未完成项


## Web 登录与外部数据源（多用户）

主流程：先访问 http://127.0.0.1:8032/login 登录（所有角色），登录后进入主检索界面（`/`）。主界面左上角 ⚙️ 齿轮仅管理员可用，点击进入维护界面分两页：数据管理（`/admin`）与人员维护（`/users`）。

首次启动时若 `data/auth.sqlite3` 的 users 表为空，从 config/config.yaml 的 admin 段播种一个初始 admin 账号（默认密码 `1234`，仅限本机直连，首次登录强制改密）。改密后以 `data/auth.sqlite3` 的 scrypt 哈希为准，改 YAML 不重置密码；保护、备份该库。生产请在开放访问前注入稳定的 `SQL_QUERY_SESSION_SECRET`，启用 HTTPS 和 `SQL_QUERY_COOKIE_SECURE=1`。未配置会话密钥时只适合本地单进程，重启会话失效。

Web 业务 API（含问数和指标）现需登录。POST /auth/login 提交 username、password，保留 Cookie；写请求带 X-CSRF-Token（值来自登录响应或 GET /auth/me 的 csrf_token）。must_change_password 为真时先 POST /auth/password 提交 password。POST /auth/logout 撤销会话。角色与授权范围由服务端会话用户记录派生，请求体自报的 `role`/`user_context` 被忽略；审计日志记录真实登录身份。

管理员在人员维护页（`/users`）创建账号、设置角色（admin/management/business）与授权范围（门店/大区列表）。business 仅能看授权范围内的事实数据（语义模型 `scope_columns` 声明驱动的范围谓词下推）；management 看全部数据但无后台管理权限；`/admin/*` 与 `/admin/users/*` 仅系统管理员可访问（中间件层角色校验）。

管理台新增或编辑连接时先验证，再禁用并重置表范围；使用只读账号，密码通过 SQL_QUERY_DB_ 前缀环境变量或 SQL_QUERY_CREDENTIAL_KEY（Fernet）加密存储。选择 MySQL 当前库或 PostgreSQL public 中的表，保存后检查索引状态并启用。清空表会禁用。外部源仅接入 /ask，不复用练习库业务口径、答案缓存和多轮上下文。真实外部库、索引发布和浏览器联调仍需部署验收。

更新日期：2026-12-29

## 多用户生产化改造（v5.0.0，2026-12-29）

- 单管理员 → 多用户账号体系：`users`/`sessions` 表，登录失败 5 次锁 15 分钟、初始密码强制改密、密码 ≥8 位；管理员在人员维护页（`/users`）创建账号、设置角色与授权范围。
- 身份派生：角色与授权范围取自服务端会话用户记录，请求体自报的 `role`/`user_context` 被忽略；`/admin/*` 中间件层仅系统管理员可访问。
- 统一权限组件 `permission_enforcer`：business 按语义模型 `scope_columns` 声明下推范围谓词（并集 + 动态展开）；治理路径编译时注入事实 CTE；跨库分库聚合注入；权限拒绝立即返回不重试。
- MCP 改为专用服务账号执行；方言执行层修复（Oracle/达梦/金仓游标分发）；新增登录页与独立人员维护页，主界面齿轮仅管理员可用。
- 测试 520 个全绿（基线 496，新增 24 个验收测试）。

## 本地已实施并验证

- 统一 SQLGlot 只读 AST 校验与结果行数上限；所有 `execute_sql` 调用通过执行层校验。
- SQL 生成补入语义规则和 schema 约束；固定练习集最新实跑 50/50（100%，快照值，稳态约 92%–100%），仅作回归基准，不代表生产准确率。
- 角色/范围 fail-closed、缓存隔离、重试重新授权和列级脱敏有首轮实现。
- SQLite 追加存储已覆盖审计、反馈、使用记录、推理轨迹、监控规则/告警；技能反馈保留为候选。
- Prometheus 新增策略拒绝、SQL 重试和查询结果行数指标。
- Web middleware 自动生成/回传 `X-Request-ID` 和 HTTP 总耗时；`/ask` 在成功路径记录生成、执行和总耗时，并写入解释/推理轨迹元数据。
- 版本化向量索引发布已接入 Chroma 样例与表结构 ingest：共同 staging，成功后原子切换 active pointer；失败保留旧版本，旧目录兼容读取。真实 embedding/Chroma 环境及并发发布仍需目标环境验收。
- `/ask` 缓存命中、不可回答与正常成功路径都写入 request_trace；生成/执行/总耗时按路径记录。其它 API 路径尚未具备同等阶段追踪。前端解释内容使用 DOM textContent 输出。
- 向量 active-pointer 切换在单进程内串行；跨进程发布仍需单发布者约束，不能宣称多实例协调已完成。
- 修订 README、用户指南、贡献指南和历史计划中过期的 100% 评测声明。

## 智能查询报表（2026-12-21）

- 新增结果画像、受限 LLM 报表规划、确定性转换与安全 fallback，支持 detail/pivot/rank/trend/group/multi/record/kpi；LLM 仅接收字段元数据，不接收结果值。
- `/ask` 立即返回规则生成的报表视图，LLM 后台规划通过需登录的 `/reports/{id}` 轮询；不同布局在当前查询结果上重新校验。支持 XLSX 视图导出和 CSV 原始行导出，工作簿公式注入防护。
- 首页增加自适应报表工作区，含智能报表、原始数据、图表、SQL/口径标签；新增排序、搜索、分页、冻结行列与全屏交互。
- 报表任务保存在单进程内存中，最多 100 份。服务重启或多 worker 间不共享任务；请求方需重新查询。LLM 超时/非法输出回退到规则视图。趋势增减只比较相邻返回行，不推断日历连续性。
- 本机已运行服务实例已于 2026-12-21 重启加载新代码（PID 8113）；`/health` 正常，静态资源 `/static/report.css`、`/static/report-renderer.js` 可访问，`/reports/{id}` 未登录返回 401。默认密码已不可用（用户已改密），管理员凭据未被触碰；真实登录后的完整问数端到端仍待用户正常登录后验证。
- 浏览器验证：用隔离演示页（静态资源取自运行服务）验证了 pivot 表渲染、四个标签页切换、原始数据表格与分页、SQL/口径/图表节点挂载与恢复，控制台无报错。期间修复了两个前端 bug：筛选框变量作用域错误（导致 JS 崩溃）和标签切换后原页面节点 display 残留。
- 折叠面板（2026-12-21）：SQL、口径展示、查询解释、图表四个框在工作区内改为可折叠面板（点击标题栏切换，箭头指示），默认折叠；图表框首次展开时才触发绘图（避免 ECharts 在隐藏容器上得到 0 尺寸）；切回标签时折叠状态重置为默认折叠。
- 挂载时序修复（2026-12-21）：index.html 中 ReportUI.show 移到 renderExplanation/renderChart/renderInsights 之后——原顺序下 renderExplanation 的 replaceChildren 会清掉刚挂好的折叠头；draw() 开头增加统一清理：未挂进工作区的 SQL/口径/解释/图表框一律 display:none（否则这些框在页面下方裸露展开，与标签页内容重复——这是用户反馈“显示还是原样”的根因）；静态引用版本号升级 ?v=20261221b。
- 工作区深色主题（2026-12-21）：report.css 由浅色改为与页面一致的深色主题（面板 #171d24、边框 #2a3542、文字 #e6edf3、强调 #3b82f6），直接复用 index.html 的 :root 变量风格；验证：工作区底色 rgb(23,29,36) 与页面 rgb(15,20,25) 同风格，图表展开后 canvas 876x360 正常绘制。
- 图表默认展开（2026-12-21）：切到「图表分析」标签时图表框直接展开并立即绘图（collapsible 增加 open 参数），不再需要手动点开；点击图表本体（canvas/ECharts 交互）不会误触发折叠；折叠头仍可手动收起，切走再切回重新展开；SQL/口径/解释三框保持默认折叠。静态引用版本号 ?v=20261221c。
- 真实页面全链路验证方法：拷贝 index.html 到 static/_demo_full.html（删登录门禁）+ 拦截 fetch 注入真实格式响应 + Playwright 模拟提问，验证后删除临时文件。
- 新增专项测试 33 项；`python3 -m pytest -q`：当时 134 passed（现累计 258 passed）。浏览器 CLI 已安装 Chromium，但现有服务认证跳转使当前实例的 UI flow 未完成。Python compile 和 JS syntax 检查通过。

## 当前验证

- `python3 -m compileall -q src tests`：通过。
- `python3 -m pytest -q`：258 passed；存在一条 requests 依赖版本警告。
- `python3 tests/run_eval.py`：50/50（100% 快照）。评测依赖当前练习 MySQL/oMLX；不是生产验收。

## 明确未完成 / 外部依赖

1. 目标部署 MySQL/PostgreSQL 的只读数据库账号、授权对象范围、超时和真实数据验证。应用层 SQL AST 不能代替数据库权限。
2. 固定评测集仍有 15 条结果不匹配；需审核不准确/不稳定的 golden SQL、列投影比较规则、时间边界和 JOIN 放大语义，再提高质量门槛。
3. Chroma 版本化发布原语已接入，但真实 embedding/Chroma、并发刷新与长期旧版本清理策略尚未在目标环境验证。
4. 前端澄清交互尚未实现；目前只提供解释/假设字段，需 UI 端到端验收。
5. `/ask` 已有请求 ID 和主要阶段耗时；MCP、预测、监控等 API 的阶段追踪以及完整检索证据仍待补齐。SQLite 保留期限、备份恢复与运维策略需部署决策。
6. MCP、计划任务/监控、预测等入口的真实用户身份来源和每数据源行级授权需集成环境确认。API 当前部分请求仍有 admin 默认值，部署前必须由认证中间件覆盖，不能把请求体角色当认证身份。
7. 受治理自进化缺少人工审核工作流、候选离线评测执行器、发布/灰度/回滚管理 UI/API；目前只限制反馈不得直接复用。
8. 仓库没有 Git 元数据，无法提供 Git diff/提交回滚。

在这些条件未落实前，不应宣称所有计划步骤已完成生产验收。
