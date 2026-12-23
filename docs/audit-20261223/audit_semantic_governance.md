# 语义治理层代码审计报告

**项目**: /Users/fangjian/sql-query（轻量级 ChatBI 平台）
**审计日期**: 2026-12-23
**审计范围**: src/semantic_model.py、semantic_bootstrap.py、semantic_health.py、governed_answer.py、approval_store.py、cross_query.py、caliber_display.py、knowledge/*.yaml、相关测试
**审计方法**: 逐文件细读 + 关键链路接线追踪（/ask 主链路）+ 实测 governed 覆盖率（对 tests/eval_set.json 90 题实跑 `try_governed_sql`）+ 生产审批库实查（data/approvals.sqlite3）

**总体结论先行**：治理闭环的**骨架是真实接线的**（发现→体检→审批→放行四步都有生产代码路径，fail-closed 设计意识到位，在同类开源 ChatBI 中属少见的认真程度），但**闭环的"环"有三处断点**：① 放行覆盖率实测仅 ~23%（评测集），且多事实 join 审批**没有任何写入入口**（join_choices 表生产为空、无 API/UI），多事实治理路径实际不可达；② 审批与模型版本的绑定是装饰性的（记录了 version 但运行时不校验，且记录的值本身就是错的）；③ 口径双时态版本化（effective_from/to）是纯死字段。"比商业产品更完整"的说法**不成立**——商业产品（dbt/Cube/Looker）的语义层表达能力、版本治理、审批流深度都远超此处；但本项目的"审批门禁 + 运行时体检降级 + 词项覆盖兜底"组合作为轻量方案有真实价值。

---

## 1. governed_answer 放行逻辑

### 现状 + 代码证据

**放行判定链**（`src/governed_answer.py:54-171` `try_governed_sql`），任一门不过即返回 None 回退 LLM：

| 门 | 代码位置 | 逻辑 |
|---|---|---|
| 多轮上下文 | governed_answer.py:67-69 | `conversation_context` 非空直接 bypass（追问不走治理） |
| 语义模型存在 | :73-77 | `load_semantic_layer(datasource)` status=missing → bypass |
| 计划歧义 | :79-82 | `_BYPASS_AMBIGUITIES`（:32-49）含 unresolved_metric / cross_datasource_* / ranking_order_not_supported 等 |
| 无指标 | :83-84 | `plan.get("metrics")` 空 → bypass |
| 时间粒度聚合 | :86-88 | `plan.get("grain")`（按月/周/季…）→ bypass（编译器不支持表达式维度分组） |
| TOP-N | :51, :89-90 | 正则 `前N名/top N/倒数N` → bypass（编译器无 LIMIT） |
| 未注册名词 | :96-101 | `term_coverage.find_unregistered_nouns`：问题里有模型词汇表解释不了的 ≥2 字名词 → bypass |
| 分组锚点未解析 | :104-108 | "按X/各X/每X" 的 X 没解析成维度 → bypass |
| 时间约束 | :112-131 | 有时间表达但解析不安全/无唯一 temporal 维度 → bypass；可解析则生成半开区间过滤 |
| 蓝图阻断 | :133-135 | `build_aggregation_recipe` blockers 非空 → bypass |
| **全指标已审批** | :137-140 | `approved = store.approved_metrics(datasource)`；`metric_names = [fact.get("metric") for fact in recipe.get("facts", [])]`；`any(metric not in approved)` → bypass |
| 多事实 join 选择 | :142-148 | 多 fact 时需 `store.latest_join_choice(datasource, signature)`，无记录 → bypass |
| 编译 | :150-160 | `compile_recipe(..., approval_check=lambda ds, metric: metric in approved)` 二次门禁 |

**指标集合来源**：`build_query_plan`（src/query_plan.py:93-213）对问题做**词项匹配**——指标的 display_name/name/synonyms/aliases 逐词在问题中查找（:100-104），带嵌入词抑制（:112-124）。不是 LLM 识别，是纯字符串匹配。

**SQL 生成方式**：**模板编译，非 LLM**。`compile_recipe`（src/query_compiler.py:53-210）按蓝图生成 `WITH agg_0 AS (...), agg_1 AS (...) SELECT ...` 结构，再过 `validate_readonly_sql`（:203-208）。这是本模块最扎实的部分。

**接线**：web_main.py:1670-1685——`/ask` 先 `runtime_semantic_health` 取 verdict，blocked 则强制 LLM；否则 `try_governed_sql`，成功则 `sql_source="governed"`。缓存命中时还会重验审批（web_main.py:1524-1529，撤销审批后缓存立即失效）。

**覆盖率实测**（本次审计对 tests/eval_set.json 90 题实跑，生产审批库状态）：

```
total=90  governed=21  llm=69  coverage=23%
```

bypass 原因分布（插桩统计）：

```
21 unresolved_metric          11 grain_time（按月/周聚合）
 9 unregistered_noun           7 ranking_order_not_supported（最高/最低/排序）
 7 missing_or_ambiguous_relationship_path
 4 ranking_order_not_supported + unresolved_metric
 3 dimension_not_allowed_by_all_metrics
 2 group_anchor / 2 ranking_direction_unspecified / 1 unresolved_expression
```

生产审批库现状：practice 7 指标 + supplier 4 指标已批（admin，2026-12-22），**join_choices 表 0 条**。

### 业界对照

- **dbt Semantic Layer / Cube**：指标定义即查询契约，任何引用该指标的 BI 请求都走同一编译路径，覆盖率接近 100%（因为指标目录就是查询入口）。
- **Looker**：LookML 定义的 measure/dimension 覆盖所有经 Looker 的查询；未建模字段走 native SQL 是显式的"第二公民"路径。
- 本项目模式接近"灰度放量"：治理路径是升级而非依赖（docstring 自述准确）。fail-closed + 词项覆盖兜底（term_coverage.py）防止"静默丢约束"，这个设计**优于多数开源 Text2SQL 项目**（它们通常直接信 LLM）。
- 但 23% 覆盖率意味着：**治理闭环在生产中更多是"装饰性存在"**——多数问题仍由 LLM 生成 SQL，治理只覆盖简单聚合问句。且追问（conversation_context）一律 bypass，真实使用中追问占比通常 >30%。

### 结论：⚠️

机制真实、方向正确、编译路径扎实；但**覆盖率 ~23%（评测集口径）+ 多事实路径不可达（见 §8）+ 追问全 bypass**，"闭环"在生产中是窄门而非主路。声称"全指标已审批才放行"属实（:137-140 确实是 all 语义），但"闭环"的含金量取决于覆盖率，而覆盖率没有监控指标（metrics.py/monitoring.py 无 sql_source 统计）。

---

## 2. 语义模型表达能力

### 现状 + 代码证据

**有的**（knowledge/practice_semantic.yaml、supplier_semantic.yaml；校验在 semantic_validation.py:181-237）：

- metric：name/display_name/aliases/datasource/fact_table/expression/grain/**allowed_dimensions**/**default_filters**/verification_status/UNVERIFIED 占位标记
- dimension：table/column/key（全局键）/temporal 标记
- relationship：from/to/type（4 种基数）/join_sql/datasource
- 结构校验：重复定义、契约缺字段、维度表不匹配、关系同表等（semantic_validation.py:181-237）

**缺的**（逐项对照）：

| 能力 | dbt metrics | Cube | LookML | Wren MDL | 本项目 |
|---|---|---|---|---|---|
| 派生/复合指标（指标引用指标） | ✅ `metrics[].expr` 引用其他 metric | ✅ `measure` 组合 | ✅ | ✅ | ❌ net_sales/refund_rate 是 UNVERIFIED 占位（practice_semantic.yaml:60-64, 108-121），无组合机制 |
| 时间维度自动展开 | ✅ `time_granularity` | ✅ `timeDimension` + interval | ✅ `timeframe` | ✅ | ❌ month/week/quarter/day 是手写表达式维度（practice_semantic.yaml:264-292）；且 grain 触发 governed bypass（query_plan.py:186-193 → governed_answer.py:86-88） |
| 维度层级 drill path | ⚠️ 靠 join graph | ✅ `hierarchies` | ✅ `dimension_group` + 层级 | ⚠️ | ❌ store/region/city 平铺，无层级声明；drill 靠 LLM 猜 |
| 访问策略 policy | ✅ access_grants | ✅ `required_accessors`/rowLevel | ✅ `access_grant` + tag | ⚠️ | ❌ `access_tags` 只 setdefault 从不读（semantic_model.py:31）；行/列权限在 SQL 层（permissions.py），与语义层脱钩 |
| 指标间引用/口径继承 | ✅ | ✅ | ✅ | ✅ | ❌ caliber 字段只是字符串标签（practice_semantic.yaml:29），指向 calibers.yaml 但无强制关联 |
| 半累加度量 semi-additive | ⚠️ 靠 SQL 写 | ✅ `agg_type` + 窗口 | ✅ | ⚠️ | ❌ stock_quantity 声明 SUM(inventory.stock_quantity)（practice_semantic.yaml:158-160）——库存快照按 store 求和跨时间累加是经典半累加错误，模型无表达手段 |
| 窗口计算 | ⚠️ | ✅ `window` | ✅ | ⚠️ | ❌ 编译器无 ORDER BY/LIMIT（query_compiler.py 全文），governed 路径显式 bypass 排序类问题 |
| fan-out 桥接表 | ✅ fanout detection | ✅ `relationship` + fanout | ✅ | ⚠️ | ⚠️ 关系声明了 many_to_many（order_items_to_suppliers，practice_semantic.yaml:301-307），但编译器只支持单跳（query_recipe.py:38-41 多跳直接 blocker），桥接表 join 无法编译 |

### 业界对照

dbt/Cube/Looker 的语义层核心差异不在这张表里，而在：**指标定义是查询的唯一入口**（BI 工具只能查建模过的指标），而本项目语义模型只是 LLM 路径的"参考知识"（knowledge_retrieval.py:219-231 注入 prompt）+ 治理路径的"白名单"。语义模型的约束力完全不同。

### 结论：⚠️

作为"治理白名单"够用的最小契约层（allowed_dimensions/default_filters/grain/UNVERIFIED 是真实有用的设计），但距 dbt/Cube 级表达能力差一个数量级：无派生指标、无时间展开、无层级、无 policy、无半累加、无窗口。

---

## 3. 口径版本化（双时态 effective_from/to）

### 现状 + 代码证据

- calibers.yaml 每条口径带 `effective_from: "2026-01-01"` / `effective_to: null`（knowledge/calibers.yaml:19-20 等，**全部 5 条都是同一日期、null 失效**——没有历史版本存在）。
- 读取侧：`match_calibers(question, as_of)`（src/knowledge_retrieval.py:83-115）确实实现了 `effective_from <= as_of < effective_to` 过滤（:101-107）。
- **但 as_of 永远是 None**：`generate_sql_with_knowledge(question, config, as_of=None, ...)`（src/sql_generation.py:255）的所有调用方都不传 as_of——web_main.py:638, 1685, 2009；mcp_server.py:73；monitoring.py:115；sql_generation.py:425, 454, 462。全代码库 grep `as_of=` 无一处传值。
- 语义模型自身的 effective_from/to 更惨：只在 `load_semantic_model` 里 setdefault（src/semantic_model.py:25-26），**全代码库无任何读取点**。
- README.md:104 还把它列为"技术亮点：口径版本化（effective_from/to，借鉴双时态）"。

### 业界对照

- **dbt**：版本化靠 git + ref() 图，指标变更走 PR review；
- **Cube**：模型即代码，版本化靠 VCS + API 版本；
- **Looker**：LookML 有 develop/production 双分支 + content validation；
- 真正的双时态（bi-temporal）需要：事务时间 + 有效时间的完整建模、as_of 查询入口、历史口径回溯计算。本项目只有"字段存在"，没有"机制存在"。

### 结论：❌

**纯死字段**。YAML 里写了、loader 里 setdefault 了、匹配函数支持了，但没有任何调用方传 as_of，也没有任何历史版本数据。"借鉴双时态思想"是文档话术，不是代码现实。

---

## 4. 基数探针

### 现状 + 代码证据

**实现**：`_probe_relationship`（src/semantic_bootstrap.py:174-231）+ `validate_relationship_cardinality`（src/semantic_validation.py:114-176）。

- **采样量**：`sample_limit=1000`（semantic_bootstrap.py:178, semantic_health.py:63），SQL 为 `SELECT * FROM t LIMIT 1000`（semantic_bootstrap.py:197-203）——**无 ORDER BY**，InnoDB 下≈插入顺序的前 1000 行（最老数据），非随机采样。
- **覆盖率阈值 0.5**：硬编码于 semantic_bootstrap.py:137（LLM 关系裁决）和 :323（命名推断裁决），**无任何文档说明依据**。cross-domain 探针的 0.5/0.8 阈值同样硬编码（cross_query.py:646-648）。
- **覆盖率计算**：`coverage = joined_distinct / left_distinct`（semantic_bootstrap.py:222），两侧都先 `WHERE col IS NOT NULL` 再各自 `LIMIT 1000` 后 join（:205-210）。
- **NULL 处理**：`left_unique = left_n == left_d + left_null`（:218-219），COUNT(DISTINCT) 天然忽略 NULL，覆盖率分子分母都排除 NULL——这部分是对的。
- **基数观测**：采样窗口内唯一性 → 1:1/1:N/N:N（:218-221），semantic_validation 同逻辑（:154-157）。

**误判风险（实测推理）**：

1. **大表假阴性（最严重）**：右表采样也 LIMIT 1000。若右表百万行，采样键域只覆盖全表键域的极小子集，左表 1000 行采样的键大概率不在右表 1000 行采样里 → coverage 被严重低估 → **正确的外键被当错配剔除**。两个独立 LIMIT 子查询 join（:205-210）在大数据量下覆盖率天然趋近 0。
2. **采样偏差**：LIMIT 无 ORDER BY = 插入顺序，老数据代表性差；新外键关系（近期才建立的关联）可能完全采不到。
3. **NULL 多的键**：覆盖率分母是左键非空 distinct——NULL 多本身不直接压低覆盖率，但 `left_unique` 判定在 NULL 多 + 采样小时容易把 many_to_one 误判为 1:1（采样内恰好唯一）。
4. **方言 bug**：semantic_validation.py:139-140 用 `COALESCE(SUM(col IS NULL), 0)`——**MySQL 特有布尔 SUM，PG 直接报错**；而 semantic_bootstrap.py:185 注释声称"MySQL/PG 兼容写法（NULL 计数用 COUNT(*)-COUNT(col)，避免布尔 SUM）"——两个探针实现不一致，semantic_validation 的版本在 PG 上会炸。另外两处都用反引号包标识符（semantic_validation.py:135, semantic_bootstrap.py:164-166），PG/Oracle 同样不兼容。

### 业界对照

- **Great Expectations / GSchema / dbt tests**：全表或分层 profile 统计，阈值可配置、有假设检验（如唯一性用全表 COUNT vs COUNT DISTINCT）；
- **Snowflake/Databricks schema discovery**：基于元数据 + 全列 profile，置信度分级；
- **MDM 工具（Tamr/Informatica RDM）**：实体解析用多特征匹配分数 + 人工裁决队列，不是单阈值。
- 本项目的优点：证据落盘（evidence 字段带 source/coverage/样本量）、fail-closed、"snapshot 语义"的自觉声明（semantic_bootstrap.py:181-183）。缺点：单阈值、有偏采样、无置信区间、大表下统计上不可靠。

### 结论：⚠️

"有数据证据"优于纯 LLM 猜 join，方向对；但 0.5 阈值是拍脑袋、1000 行有偏采样在大表上会系统性误杀正确关系、两个探针实现的方言兼容性自相矛盾。作为 bootstrap 辅助证据可用，作为"裁决"（剔除关系）太粗暴——被剔除的关系没有复核队列，直接消失。

---

## 5. 审批流

### 现状 + 代码证据

**有的**（src/approval_store.py）：

- SQLite 持久化，记录 datasource/metric/**model_version**/decided_by/decision(approved|**revoked**)/evidence/created_at（:29-40）；
- 撤销支持：`approved_metrics` 取每指标**最新**决定（:81-99），revoked 即失效；
- 匿名审批拒绝：`decided_by` 必填（:70-72）；
- 审批前置体检门禁：verdict=blocked/no_model/schema_error 拒绝审批（web_main.py:1126-1132，409）；
- 审批依据自动生成：`_suggest_metric_evidence`（web_main.py:815-844）拼口径定义+表达式+calibers 规则，管理员只核对；
- 审计留痕：`_audit_store.append("semantic_approval", ...)`（web_main.py:1143-1145）；
- 缓存联动：governed 缓存命中重验审批（web_main.py:1524-1529）。

**缺的 / 坏的**：

1. **单人审批，无复核**：无 four-eyes、无审批队列、无会签。decided_by 来自登录 claims（web_main.py:1140），一个 admin 可以批一切。
2. **模型版本绑定是装饰性的（双重失效）**：
   - 记录侧 bug：审批端点写 `model_version = semantic_version(load_semantic_model())`（web_main.py:1137-1138）——`load_semantic_model()` **永远加载 practice 模型**，与 payload 的 datasource 无关。实查生产库：`supplier|purchase_amount|1.1.0`，而 supplier_semantic.yaml 版本是 **1.0.0**——记录的值就是错的。
   - 消费侧不校验：`governed_answer.py:141` 调 `store.approved_metrics(datasource)` **不传 model_version**；带版本作用的 `approval_provider`（approval_store.py:152-165）**全代码库零调用**——死代码。
   - 净效果：**模型改了（表达式/过滤/粒度全改），审批照样有效**。改一个已批指标的 expression（POST /admin/semantic-metrics，web_main.py:971-1023）不会撤销审批、不会要求重批。
3. **无回滚**：YAML 模型文件原地编辑（web_main.py:988-1015），无版本历史、无 diff、无回滚端点；审批记录里的 model_version 因上述 bug 也无法用于定位"批的是哪个版本"。
4. **join choice 审批无入口**：`record_join_choice`（approval_store.py:112-129）**只有测试调用**——无 HTTP 端点、无 UI 按钮（admin.html grep 无 join-choice）。多事实治理放行在生产中不可达（详见 §8）。

### 业界对照

- **dbt**：PR review + CODEOWNERS + `--select state` 变更检测，模型 diff 即审批对象；
- **Cube Cloud**：API + SSO 角色，模型变更走 Git 流程；
- **Looker**：develop/production 分支 + content validation + 部署审批；
- **MDM 治理平台**：steward 队列 + 复核流 + 生效时间调度。
- 本项目 = "单人 + 无版本强制 + 无回滚"，是审批流的最简形态。审计留痕（who/when/why/evidence）是亮点，但"记录与模型版本的关联"实际断裂。

### 结论：⚠️（版本关联部分 ❌）

留痕和门禁意识到位；但"审批记录与语义模型版本关联"名存实亡（记录值错误 + 运行时不校验 + 编辑不失效），单人无复核，无回滚。模型改了审批还有效——这正是任务问的场景，答案是"还有效，且这是 bug 不是设计"。

---

## 6. 跨库查询

### 现状 + 代码证据

**架构**：分库聚合下推（`execute_aggregation`，cross_query.py:408-505）→ 应用层合并（`join_aggregations`，:537-580）。治理门禁 `validate_cross_relationships`（:144-238）三道校验 fail-closed（entity 定位/键域一致/真实 schema 探针）——这部分设计是好的。

**聚合下推正确性风险**：

1. **AVG / COUNT DISTINCT 不可加但被盲目相加**：`join_aggregations` 对所有数值列做 `+=`（cross_query.py:562-565），`final_aggregation="SUM"` 硬编码（:798, :889）。若两库都有 AVG 型指标（如 avg_order_amount），跨库合并 = 均值的均值（错）；COUNT(DISTINCT) 跨库合并会双计共享实体（错）。**没有任何按聚合类型分派合并策略的机制**——语义模型里有 expression（SUM/COUNT DISTINCT/AVG），但合并层不读它。
2. **BFS join 链无基数检查**：`_build_join_chain`（:294-348）/`_find_join_condition`（:350-406）BFS 最短路后直接拼 `LEFT JOIN`，**不检查路径上关系的 cardinality**——经过 many_to_many 关系（如 order_items_to_suppliers，practice_semantic.yaml:301-307）会 fan-out 扩增事实行，SUM 被放大。对比：单库治理路径的 `query_plan._grain_findings`（query_plan.py:66-90）**有** fanout 检查——跨库路径没有复用这个意识。
3. **维度对齐脆弱**：合并按 `{dim}_key` 值元组（:556-558）；某库维度路径不可达时该维度被降级跳过（:444-455, degraded_dims），该库的行就没有 `{dim}_key` → 落进 None 键桶 → 与另一库的行**错误合并或静默分裂**。无 grain 对齐校验。
4. **user_filters 直接拼接**：`:471-472` `f"({f.get('column')} {f.get('op')} {f.get('value')})"`——注释自认"生产应走 query_filter 白名单"。当前规划器从不设置 user_filters（死代码），但这是个上膛的枪。
5. **每问一次多付一次 LLM**：`plan_cross_datasource_query` 在**每个 /ask** 上调用（web_main.py:1639），有有效跨库关系时触发 `_llm_understand_question` 的 LLM 调用（cross_query.py:758，timeout=30s）——单库问题也付这个钱（LLM 返回无步骤才回退词项匹配）。加上后续 SQL 生成，一次 /ask 最多 3 次 LLM 调用。
6. **硬编码数据源**：`execute_cross_query` 写死 `("practice", "supplier")`（:903-905），`_lexical_match_plan` 同样（:838-840）——与"泛化：不写死表名"的自述矛盾。

**MDM 键域探针**（`probe_key_domain_overlap`，:586-654）：

- 重叠率分母 `min(len(a), len(b))`（:620）——不对称值域会虚高重叠率；
- **自增假象检测**（`_auto_increment_like`，:634-638）：判据 `vals[0]==1 and vals[-1]==len(vals)`。但采样是 `SELECT DISTINCT col ... LIMIT 5000` **无 ORDER BY**（:611-613）——表超过 5000 行时采样是任意子集，`vals[-1]==len(vals)` 几乎必然不成立 → **自增键检测不出来**，假象漏判；有删除空洞的自增段同样漏判。它只是 hint（人工裁决兜底，web_main.py:1151-1247 只出候选不做决定），所以危害有限，但"自动降级为弱信号"的声称在真实数据规模下基本不触发。
- 反引号标识符（:607-609）——又是 MySQL-only。

### 业界对照

- **Trino/Presto**：联邦查询下推谓词/聚合到源库，类型强制转换层，代价感知，分布式执行；COUNT DISTINCT/AVG 在源库算、上层只做可加合并或精确重算。
- **Denodo**：虚拟化语义层 + 查询改写 + 跨源 join 优化（Bloom trap、广播）。
- 本项目 = "pull-and-merge" ETL-lite：下推只有 GROUP BY 聚合（且合并层不懂聚合语义），无谓词下推、无类型协调、无 fan-out 防护。两个库、小结果集场景够用；与专业方案的差距是架构级的，不是补丁级的。
- 值得肯定：跨库关系目录绑定语义实体 + approved 门禁 + 运行时三道校验（:144-238）+ MDM 全局键思想（global_key），这个治理框架比"直接让 LLM 猜跨库 join"好一个时代。

### 结论：⚠️

治理门禁（fail-closed、schema 探针、MDM 键域声明）是真实亮点；但**合并数学是 naive 的**（AVG/COUNT DISTINCT 盲加、BFS 无基数检查、维度降级致键错位），自增假象检测在真实规模下失效，且每问多付一次 LLM。正确性靠"问题恰好简单"兜底，不靠机制。

---

## 7. semantic_health 体检

### 现状 + 代码证据

**verdict=blocked 时 /ask 真的降级了**——接线确认：

```python
# web_main.py:1673-1683
semantic_verdict = runtime_semantic_health(datasource, config).get("verdict", "unknown")
semantic_blocked = semantic_verdict == "blocked"
governed = None if semantic_blocked else try_governed_sql(...)   # blocked → 强制 LLM
sql_source = "governed" if governed else "llm"
```

verdict 还暴露在每个 /ask 响应的 explanation 里（web_main.py:1830），"规则失效立刻可见"属实。审批端点同样消费 verdict（web_main.py:1126-1132：blocked 拒绝审批，409）。

**needs_data_review vs ready_for_review 的区别处理**：

- 审批门禁：两者**都放行**（web_main.py:1130 `verdict not in {"ready_for_review", "needs_data_review"}`）；
- /ask 运行时：两者**都放行**治理路径（只有 blocked 触发降级，web_main.py:1678）；
- 唯一区别在管理端提示文案（semantic_health.py:88-92 的 verdict 分级 + web_main.py:739-744 的文档）。
- 即：**needs_data_review（基数与声明不符）在运行时与 ready_for_review 完全同权**——基数探针发现问题不拦截治理查询，只拦审批入口的"blocked"。分级是展示性的。

**其他**：

- 运行时体检带 60s TTL 缓存（semantic_health.py:29-30），模型编辑/审批后主动失效（web_main.py:962, 1017, 1064, 1142）——接线完整；
- `with_data_probe` 默认 False（web_main.py:736, semantic_health.py:163）——**/ask 路径的体检不含基数探针**，只有结构+schema 映射校验；探针要管理员显式带参数才跑；
- 分层语义（物理错误停模型 vs UNVERIFIED 停单指标，semantic_health.py:37-42, 96-127）是真实有用的设计，测试覆盖（test_semantic_health.py:42-55）。

### 业界对照

- **dbt**：`dbt parse` + state 对比 + exposure 依赖检查，CI 阻断；
- **Cube**：meta API + refresh 失败告警；
- **Looker**：content validation 在部署时阻断。
- 本项目的"运行时体检 + 自动降级 + verdict 暴露"组合在开源 ChatBI 里确实少见（多数项目 schema 漂移就是静默错 SQL）。但"体检发现问题→运行时拦截"的链条只做了 blocked 一档，中间档（needs_data_review）没有行为差异。

### 结论：✅（blocked 降级）/ ⚠️（分级处理）

blocked→降级→暴露 的接线是真实且完整的，这是全项目治理层最扎实的一环。needs_data_review 与 ready_for_review 运行时同权，"分级"止于文案。

---

## 8. 死代码 / 未接线清单

| 组件 | 状态 | 证据 |
|---|---|---|
| `governed_answer.try_governed_sql` | ✅ 已接线 | web_main.py:1680（/ask 主链路）、:1527（缓存重验） |
| `semantic_health.runtime_semantic_health` | ✅ 已接线 | web_main.py:1675（/ask 门禁）、:754-758（/admin/semantic-health）、:1126（审批门禁） |
| `semantic_bootstrap.bootstrap_semantic_draft` | ✅ 已接线 | web_main.py:783（/admin/semantic-bootstrap）+ admin.html:401-407（UI 按钮） |
| `caliber_display.extract_caliber_info`（calibers.yaml sql_patterns） | ✅ 已接线（仅展示） | web_main.py:1779；只进响应 caliber 字段，不影响 SQL |
| `cross_query.execute_cross_query` / `plan_cross_datasource_query` | ✅ 已接线 | web_main.py:1639-1642（/ask 路由） |
| `probe_key_domain_overlap` | ✅ 已接线（管理端） | web_main.py:1151+（/admin/cross-domain-candidates） |
| **`verified_queries.yaml`** | ❌ **死数据** | `match_verified_queries` 在 retrieve_knowledge 里被调用（knowledge_retrieval.py:182），但 `format_knowledge_for_prompt`（:196-235）**不渲染 verified_queries 段**——检索了、丢弃了。`verified_query_retrieval.retrieve_verified_query` 无生产调用方（web_main.py:1665 注释自认"VQR 暂不在在线路径复用"）。仓库里唯一条目还是 status=draft（verified_queries.yaml:8-13）。`validate_verified_queries` 只有测试调用。 |
| **口径 `effective_from/to`** | ❌ 死字段 | 见 §3：as_of 无调用方传值；语义模型侧只 setdefault 无读取 |
| **`approval_provider`**（带版本门禁） | ❌ 死代码 | approval_store.py:152-165，全代码库零调用；运行时用的是无版本版 `approved_metrics(datasource)` |
| **`join_choices` 表 / `record_join_choice`** | ❌ **无写入入口** | approval_store.py:112-129 只有测试调用；无 HTTP 端点、admin.html 无 UI；生产库实查 `SELECT COUNT(*) FROM join_choices` = **0**。后果：多事实治理放行（governed_answer.py:142-148）在生产中**永远 bypass**——多事实治理路径不可达，除非手改 SQLite。 |
| **`access_tags`** | ❌ 死字段 | semantic_model.py:31 setdefault，无读取点 |
| **cross_query `user_filters` 拼接** | ❌ 死代码（但危险） | cross_query.py:471-472；规划器（:781, :866）从不设置该字段；一旦有人设置就是 SQL 注入面 |
| **governed 覆盖率监控** | ❌ 缺失 | sql_source 写进了 trace/响应（web_main.py:1744, 1830）但 metrics.py/monitoring.py 无聚合统计——"闭环覆盖率"不可观测 |

---

## 改进建议 Top 10（按性价比排序）

1. **【P0·半天】给 join_choices 加审批入口**（API + admin UI 按钮）。当前多事实治理路径因无写入入口而不可达——这是闭环上最便宜的一刀。落点：仿 `/admin/semantic-approvals` 加 `POST /admin/join-choices`，governed 多事实分支即可活。
2. **【P0·半天】修审批 model_version 绑定**：审批端点按 payload datasource 加载对应模型取版本（web_main.py:1137-1138 一行改）；`governed_answer.py:141` 改调 `approved_metrics(datasource, model_version)`（函数已支持，:81-99）；指标编辑端点（web_main.py:971）在 expression/default_filters/grain 变更时自动写一条 revoked 或标记 stale。三处小改，把"模型改了审批还有效"从 bug 变回门禁。
3. **【P1·1天】governed 覆盖率可观测**：在 metrics.py 加 `sql_source` 计数器（governed/llm/bypass_reason 维度），/admin 面板展示。没有这个数，"闭环"永远只能靠感觉；有了它，第 4-6 条的优先级才有数据支撑。
4. **【P1·1-2天】跨库合并层按聚合类型分派**：`join_aggregations`（cross_query.py:537）读语义模型 expression 的聚合函数——SUM/COUNT 可加直接合并；AVG 改存 (sum, count) 对再算加权均值；COUNT DISTINCT 标记"不可跨库合并"并显式报错而非静默错。同时 `_build_join_chain` 复用 query_plan._grain_findings 的基数检查，many_to_many 路径拒绝或要求预聚合。
5. **【P1·1天】砍掉每问一次的跨库规划 LLM 调用**：web_main.py:1639 的 `plan_cross_datasource_query` 改为先用词项匹配（_lexical_match_plan）做廉价预筛，只有问题命中 ≥2 个数据源的指标/维度词时才调 `_llm_understand_question`。单库问题不再付 30s timeout 的 LLM 税。
6. **【P2·2天】基数探针去偏 + 阈值分级**：采样改 `ORDER BY RAND()`（或主键范围分桶采样）；右表采样改为"按键域 distinct 采样"而非整行 LIMIT；0.5 阈值改为可配置 + 按表规模分档（小表全表、大表分层采样）；被剔除关系进"复核队列"而非静默消失。统一 semantic_validation 与 bootstrap 两个探针的 SQL（修 PG 布尔 SUM + 反引号方言 bug，semantic_validation.py:135-140）。
7. **【P2·2天】把 verified_queries 真正接进 LLM prompt**：`format_knowledge_for_prompt`（knowledge_retrieval.py:196）加 verified_queries 段（approved 条目作 few-shot），或按 web_main.py:1665 的计划做语义等价校验后启用精确复用。当前状态是"检索了但渲染函数不读"——要么接上要么删掉，别留半截。
8. **【P2·2-3天】governed 路径补 ORDER BY + LIMIT 编译**：query_compiler 支持排序与 Top-N（governed_answer.py:51, 86-90 的三处 bypass 即可释放）。评测集里 ranking/top-N/时间粒度三类 bypass 占 22/69——这是覆盖率从 23% 往上走的最大单块增量，且都是编译器能力问题而非语义问题。
9. **【P3·3-5天】口径双时态要么做完整要么删掉**：完整版 = /ask 加 as_of 参数 + calibers.yaml 存多版本 + 历史口径回溯；删除版 = 去掉 effective_from/to 字段与 README"技术亮点"条目。当前"字段在、机制不在、文档吹着"是最差形态。
10. **【P3·持续】语义模型表达能力补课**（按使用频率排序）：派生指标（net_sales = sales - refunds 的组合表达式机制，释放两个 UNVERIFIED 指标）→ 时间维度自动展开（grain bypass 的根治）→ 维度层级声明（drill path）。不必追平 dbt/Cube，但这三样是评测集里真实高频的问句形态。

---

## 附：审计方法说明

- governed 覆盖率实测：对 tests/eval_set.json 全部 90 题调用 `try_governed_sql(q, 'practice', config)`（生产审批库状态，无 conversation_context），21 题放行；bypass 原因用插桩脚本按门序统计。
- 审批库实查：`data/approvals.sqlite3` metric_approvals 15 条（practice 7 指标 + supplier 4 指标，含 order_count 的 revoke/re-approve 往返）、join_choices 0 条。
- 接线追踪：/ask（web_main.py:1493-1838）全链路逐段核对；admin 端点（web_main.py:735-1247）与 admin.html 按钮对照。
