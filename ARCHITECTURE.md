# sql-query 架构设计

> 版本：v5.0 ｜ 更新：2026-12-29  
> 定位：轻量级开源 Agentic Analytics / ChatBI / NL2SQL。  
> 原则：FastAPI + 静态前端 + OpenAI 兼容模型 + 关系数据库 + YAML/Chroma；不依赖 graphiti、Neo4j 或 LangGraph。

## 1. 当前架构

```text
Web / CLI / MCP
       │
       ▼
API 与身份/数据源上下文（服务端会话派生角色与授权范围）
       │
       ▼
查询编排
 ├─ 意图与可回答性判定
 ├─ 口径、术语、语义模型、样例和表结构检索
 ├─ SQL 生成 / 多步查询
 ├─ 跨库组合查询（分库聚合下推 + 应用层合并）
 ├─ SQL AST 只读策略、统一权限组件（scope_columns 范围谓词下推）与行数限制
 ├─ 执行和有限错误重试（每次重试重新校验）
 ├─ 列脱敏、结果图表与解释
 └─ 审计、反馈与版本化评测
       │
       ├─ YAML 语义定义与已验证查询
       ├─ Chroma 样例/表结构向量索引
       ├─ MySQL / PostgreSQL
       └─ OpenAI 兼容模型服务
```

## 2. 设计原则

1. **轻量优先**：保留可维护的单体服务，不为了分层而引入大型工作流框架或图数据库。
2. **安全 fail-closed**：所有 SQL 执行入口必须经过同一策略；不支持或无法判断的查询拒绝。
3. **语义版本化**：指标、维度、关系、口径和已验证查询均能关联语义版本。
4. **可解释且可复现**：解释信息来自最终查询计划和定义，不由模型臆造；记录执行和策略元数据。
5. **自进化受治理**：用户反馈只产生候选；经离线评测和审核后发布。

## 3. 模块职责

| 模块 | 职责 |
|---|---|
| `src/web_main.py` | HTTP API 和请求编排；逐步将稳定业务逻辑委托给服务模块 |
| `src/sql_generation.py` | 单步、多步 SQL 及洞察生成 |
| `src/cross_query.py` | 跨库组合查询：分库聚合下推 + 应用层合并（异构数据库兼容） |
| `src/knowledge_retrieval.py` | 口径、术语、语义定义、样例和表结构检索 |
| `src/semantic_model.py` | 版本化语义模型和已验证查询的加载、校验、匹配 |
| `src/sql_semantic_validation.py` | SQL 语义校验：拦截「能跑但错」（口径/时间不符），LLM 路径触发一次重生成 |
| `src/sql_policy.py` | 方言感知 SQL 解析、只读校验、危险操作拒绝和行数上限 |
| `src/permissions.py` | 角色校验、业务范围约束和列脱敏 |
| `src/execution.py` | 安全闸门后的数据库执行与有限重试 |
| `src/clarification.py` | 显式时间/粒度假设解析与答案解释数据构造 |
| `src/evaluation.py` | 分层评测报告、版本信息及发布门禁辅助函数 |
| `src/reasoning_trace.py` | 结构化查询轨迹记录和查询 |

## 4. SQL 执行安全边界

- `execute_sql()` 在数据库连接前调用 `enforce_row_limit()`；当前仅接受解析成功的单条只读查询，并应用最大行数限制。
- `execute_with_retry()` 每次尝试都走 `execute_sql()`；SQL 修复不会绕过执行校验。
- Web `/ask`、`/ask-multi` 和 MCP 问数入口将角色范围变换传入执行重试流程。
- 业务角色缺少门店/大区范围、角色未知、或当前无法安全覆盖多张物理表的行级策略时拒绝。
- 连接层配置连接/语句超时；生产部署还必须使用数据库只读账号、独立网络与凭据管理。
- 注意：只读 AST 策略不等于完整数据库安全治理。生产启用前仍需在目标数据库完成只读账号、对象授权、行级策略、超时和负例渗透验证。

## 5. 语义知识与评测

- `knowledge/semantic_layer.yaml` 是当前版本化语义模型来源，定义指标、维度与关系；旧 `semantic_layer` 读取格式由加载逻辑兼容。
- `knowledge/calibers.yaml` 与 `knowledge/terms.yaml` 继续保存口径与术语，逐步与语义模型建立明确引用。
- `knowledge/verified_queries.yaml` 保存已验证查询候选；新条目默认为 `draft`。设为 `approved` 前必须有审核人、审核时间及验证证据。
- `tests/eval_set.json` 与 `tests/run_eval.py` 提供评测基线；评测报告包含语义模型、策略和评测集版本，并可按类别统计。
- 向量检索仍是辅助证据，不应覆盖已批准的确定性定义。索引构建、发布及回滚需与语义版本绑定。
- **文章启示吸收（2026-12）**：语义模型新增 `objects` 层（Object/Property/Link + source_mapping 跨库映射，无 Action/Rule）、`time_dimension` 指标时间契约（field + default_grain，治理 compiler 展开 + LLM prompt 注入双消费）、维度 `hierarchy` 层级声明（drill 确定性推导下一层级）。
- **SQL 语义校验**（`src/sql_semantic_validation.py`）：LLM 路径高精度校验（口径 sql_patterns / temporal_parse 绝对区间），拦截「能跑但错」触发一次重生成；governed/verified 确定性生成不重复校验。

## 6. 重要限制与后续工作

1. 业务角色的多事实查询已由治理路径编译时注入范围谓词支持；LLM 路径仍只支持单事实直接范围列（间接范围列/多事实拒绝，引导走治理路径）。
2. 应用层 SQL AST 检查无法替代数据库只读账号、RLS/视图和最小权限授权。
3. 现有 `/ask` 缓存需包含完整权限上下文；其他缓存位置也需在部署前检查隔离键。
4. 语义模型当前采用本地 YAML；多编辑者协作、审批工作流和原子索引发布还需增强。
5. 会话、审计、反馈部分仍为本地 JSON；并发部署时应迁移到事务存储并制定保留/备份规则。
6. `/ask-multi`、MCP、监控、预测、下钻等非同一调用路径需持续补充端到端策略覆盖测试。
7. 公开评测样本有限；生产质量阈值需要以目标业务真实、去标识问题集校准。

## 7. 历史方案说明

项目早期曾讨论将 graphiti/Neo4j 作为知识层。该方案已被 v2.0 决策废止；以下历史架构图、调用映射和计划均不再是当前设计或实施依据。本文件以第 1–6 节为当前架构口径。