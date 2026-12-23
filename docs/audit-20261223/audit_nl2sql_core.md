# NL2SQL 核心生成管线审计报告

- 审计对象：`/Users/fangjian/sql-query`（FastAPI + oMLX + Chroma + YAML 语义层）
- 审计方式：逐文件细读 src/ 核心管线 + knowledge/ 语义资产 + tests/ 评测
- 结论速览：**骨架是业界精华的"目录级复刻"，但多处关键机制未接线或形似神不似**。最严重的三个问题：① 评测脚本对当前 eval_set 直接崩溃（40/90 条无 golden_sql）；② VQR 整个模块零调用（死代码）；③ 高质量确定性时间解析（temporal_parse）只接在被审批门禁锁死的治理链路上，主 LLM 链路完全用不到。

---

## 1. Prompt 工程

### 现状（代码证据）

**Prompt 结构**：单条 user message，无 system 角色分离。模板在 `src/sql_generation.py:43`：

```python
PROMPT_TEMPLATE = """你是 {dialect} SQL 生成专家。根据下面的数据库结构和业务口径，为用户问题生成一条 {dialect} SQL。
{table_structure}
{business_rules}
## 用户问题
{question}
..."""
```

**真实 DDL + 注释**：✅ 有。`src/db.py:fetch_schema_rows`（db.py:117）从 `information_schema` 读表注释 + 列注释，`get_table_structure_text`（db.py:246）拼成 `### 表名（表注释）\n  列名 类型 -- 列注释` 文本。支持 MySQL/PG/Oracle/金仓/达梦。这一点是真吸收。

**口径注入**：`generate_sql_with_knowledge`（sql_generation.py:255）里：

```python
# sql_generation.py:283-290
if not knowledge_text.strip():
    knowledge_text = get_semantic_rules(config)
...
knowledge_text = get_semantic_rules(config) + "\n\n" + knowledge_text
```

检索到的口径/术语/样例（calibers/terms/samples/metrics/dimensions）由 `format_knowledge_for_prompt`（knowledge_retrieval.py:196）格式化注入。**但注意两个问题**：

- **Bug（规则重复注入）**：无检索命中时 283-284 行先把 `knowledge_text` 赋值为 `get_semantic_rules(config)`，290 行又无条件前置一遍 `get_semantic_rules(config)` → 语义规则在 prompt 里**出现两次**，白白烧 token 且"无命中降级回 BUSINESS_RULES"分支实际是死逻辑（BUSINESS_RULES 在 with_knowledge 路径永远不出现）。
- **规则代码化**：`get_semantic_rules`（sql_generation.py:81-135）是 **~15 条硬编码在 Python 源码里的中文业务规则**（商品维度销售额算法、客户城市 vs 门店城市、Top1 归属类问题、半开区间、MySQL `%q` 坑……）。加上文件头部 `BUSINESS_RULES`（sql_generation.py:22-41）也是写死的。这些本该是语义层 YAML 里的 governed 资产，现在却是"prompt 即代码"——改一条口径要改代码发版，与项目自己宣称的"YAML 语义层 + 版本化"自相矛盾。

**few-shot**：样例以 `## 相似样例（参考 SQL 写法）` 注入（knowledge_retrieval.py:212-216），最多 3 条（见第 2 节）。

**多轮历史**：注入的是"问题 + 结果摘要 + 实体"文本行（sql_generation.py:305-318），**历史轮次的 SQL 本身不进 prompt**（turn 里存了 `sql` 字段但格式化时丢弃）——追问"那按门店拆呢"时模型看不到上一轮 SQL，只能靠摘要猜。

**调用参数**：`call_omlx`（sql_generation.py:138）temperature=0.1、max_tokens=800、默认 `enable_thinking=False`、单次调用无 self-consistency。

### 业界精华对照

| 维度 | vanna | Cortex Analyst | 本项目 |
|---|---|---|---|
| DDL+注释进 prompt | ✅（向量检索） | ✅（semantic model） | ✅ 全量 DDL+注释（或表选择后子集） |
| documentation/口径 | ✅ 向量检索 | ✅ custom instructions + semantic model | ⚠️ YAML 口径关键词匹配 + **大量硬编码规则** |
| few-shot | ✅ 向量检索 question-SQL 对 | ✅ verified queries | ⚠️ 有但无阈值、仅 12 条（见第 2 节） |
| verified query 注入 | — | ✅ 核心机制 | ❌ 检索了但没进 prompt（见第 3 节） |
| system/user 分离、thinking | — | ✅ | ❌ 单 user message |

### 结论：⚠️ 形似神不似

DDL+注释是真吸收；但"语义层"的一半灵魂（口径规则）实际硬编码在 Python 里，且存在规则重复注入 bug、历史 SQL 不进 prompt、verified query 不进 prompt 三处断线。

---

## 2. few-shot / 样例检索质量

### 现状（代码证据）

- 样例库仅 **12 条**（`knowledge/samples/samples.json`），向量化文档 = `question + explanation`，SQL 存 metadata（vector_store.py:89-95）。
- 检索：`VectorStore.search`（vector_store.py:97-116）Chroma top_k=3，**没有任何距离阈值**：

```python
# vector_store.py:97-116
def search(self, query: str, top_k: int = 3) -> list[dict]:
    results = self.collection.query(query_texts=[query], n_results=min(top_k, count))
    ...
    samples.append({..., "distance": round(dist, 4)})  # distance 算了，但没人用
```

`retrieve_knowledge`（knowledge_retrieval.py:160-165）直接取 top_k=3 全量注入，`format_knowledge_for_prompt` 不筛 distance。**distance 字段被计算、被返回、被丢弃**——全代码库无任何阈值判断（grep `distance` 仅 vector_store 与 query_plan 的 BFS 变量）。

- **ID 按位置生成**：`ids = [f"sample-{i:04d}" for i in range(len(samples))]`（vector_store.py:93）。samples.json 重排/中间插入一条，upsert 会把旧 ID 的 SQL 静默错配到新问题上——幂等是假幂等。
- **Reranker 配置了但没用**：config.yaml 有 `reranker_model: Qwen3-Reranker-0.6B-mxfp8`，全 src/ 无引用（死配置）。

### 业界精华对照

vanna 同样无阈值（这是 vanna 的已知弱点，靠样例库质量兜底）；Cortex Analyst 的 verified queries 有审核门禁 + 语义等价判定。本项目 12 条样例、无阈值、无 rerank、ID 错位风险，**选错样例误导模型的概率不低**：例如问"退款率"时 top-3 可能全是销售额样例，模型会照抄 `status=2` 口径。

### 结论：⚠️ 形似神不似

有 Chroma few-shot 的"形"，缺质量控制的"神"：无阈值、无 rerank、样例库太小、ID 不稳定。

---

## 3. 已验证查询（Verified Query）机制

### 现状（代码证据）

**这是全项目"对标声明 vs 真实状态"落差最大的一块。**

- `knowledge/verified_queries.yaml`：**仅 1 条，status: draft**（"当前禁止复用"）。
- `retrieve_verified_query`（verified_query_retrieval.py:24）：只复用 approved 条目；47-50 行只允许**逐字精确匹配**（casefold+空白归一后全等），53 行起的 token 相似度逻辑在 `return` 之后——**不可达死代码**（注释自认："kept unreachable until semantic-equivalence evaluation exists"）。
- **整个模块零调用**：`grep -rn "retrieve_verified_query|approve_verified_query" src/ tests/` 只命中模块自身。web_main.py:1663 有明确注释：

```python
# VQR 暂不在在线路径复用：当前条目没有经数据源/业务口径独立审核，
# 且简单词项匹配无法证明问题语义等价。待治理与评测完成后再启用。
```

`approve_verified_query`（draft→approved 审核流）也没有任何 API 路由——**审核流程本身也是死代码**。

- 更隐蔽的断线：`retrieve_knowledge` 确实调了 `match_verified_queries`（knowledge_retrieval.py:182）并把结果放进 `knowledge["verified_queries"]`，**但 `format_knowledge_for_prompt` 根本不处理这个 key**——检索了、丢弃了。
- 且 `match_verified_queries`（semantic_model.py:77-90）用 `question.split()` 分词——**中文问题没有空格，整句变成单个 token**，`token in text` 几乎永不命中。即使接上也是坏的。

### 业界精华对照

Cortex Analyst VQR：verified queries 是**一等公民**——语义相似命中即直接复用 SQL（或作为最高优先级约束），仓库随审核持续增长，是准确率的核心来源。本项目：机制骨架（draft/approved/retired 状态机、审核字段、版本绑定 model_version 校验 semantic_model.py:52-74）设计得相当认真，但**在线路径 0 复用、0 注入、仓库 1 条 draft**。

### 结论：❌ 缺失（在线意义上）

治理设计过度、落地为零。讽刺的是这是**性价比最高的改进点**：把 eval_set 里 50 条有 golden_sql 的题审核成 approved VQR 条目 + 精确匹配复用，几乎零风险地锁住这 50 题的准确率。

---

## 4. 自纠错循环

### 现状（代码证据）

`execute_with_retry`（execution.py:85-118）：

```python
def execute_with_retry(sql, config, question, max_retries: int = 2, sql_transform=None):
    for attempt in range(max_retries + 1):
        try:
            ... execute_sql(effective_sql, config) ...
        except Exception as e:
            if attempt >= max_retries or _is_non_retryable(e): break
            current_sql = regenerate_sql_with_error(current_sql, str(e), question, config)
```

- **最多重试 2 次**（共 3 次生成）。基础设施类错误（连接/超时）不重试（`_is_non_retryable`，execution.py:64-83）——这个区分是好的。
- 喂回内容（`regenerate_sql_with_error`，sql_generation.py:329-357）：原 SQL + 报错信息 + 用户问题 + **全量表结构** + BUSINESS_RULES + 语义规则。
- **关键缺陷**：
  1. **只纠"执行报错"，不纠"语义错误"**。SQL 能跑但答案错（口径用错、JOIN 错、时间边界错）永远不会触发修正——没有结果合理性检查（空结果、行数异常、与问题量级不符）、没有 EXPLAIN、没有二次校验。而 NL2SQL 的主要错误恰恰是"能跑但错"。
  2. 纠错 prompt 用 `get_table_structure(config)` **全量表结构**，丢掉了首轮检索到的口径/样例知识——第一轮踩的口径坑，第二轮没有对应的口径提示去修。
  3. 无错误分类知识库（如"MySQL 没有 %q"这类教训只写在 get_semantic_rules 的注释里，不进纠错 prompt）。

### 业界精华对照

vanna self-correction 同样是"报错喂回重试"（本项目持平）；但业界最佳实践（含 Cortex Analyst 内部、各类 agent 式 NL2SQL）普遍加：结果校验触发修正、错误类型→修复策略映射、多候选生成+执行验证选优（self-consistency + execution-guided selection）。本项目只有最基础的一档。

### 结论：⚠️ 形似神不似

有重试循环的形，缺"语义级纠错"的神；且纠错时知识注入反而降级。

---

## 5. Schema Linking（表选择）

### 现状（代码证据）

- `TableVectorStore`（vector_store.py:119-170）：每表把**完整 DDL 文本**（表名+注释+全部列）作为一个文档向量化，collection "tables"。
- `select_tables`（knowledge_retrieval.py:130-143）：top_k=5，**无距离阈值**，失败降级全量表。
- 注入：`generate_sql_with_knowledge`（sql_generation.py:270-273）只注入选中表的结构。
- **无 JOIN 闭包扩展**：`db.fetch_declared_foreign_keys`（db.py:196）实现了外键发现，但只被 semantic_bootstrap 用，**表选择路径不做"选中表 + 其 FK 邻居"扩展**。问"各品类销售额"若只选中 orders，漏掉 order_items/products，JOIN 就断了——而表选择是硬注入（不选中的表模型看不见），漏表即错表。
- **无列级裁剪**：选中表的全列进 prompt；几百列大表会稀释注意力。
- **大库（几百张表）时的真实表现**：top_k=5 召回率不足 + 无阈值误召回 + 无 FK 扩展 + 无 rerank，schema linking 质量会显著劣化。当前练习库 15 张表掩盖了这个问题。

### 业界精华对照

Cortex Analyst 靠 semantic model 的逻辑表/关系声明做确定性 linking；大库实践（如 WrenAI、各企业 ChatBI）普遍是：表分类/域 → 候选表召回 → FK/关系图扩展 → 列级裁剪 → rerank。本项目只有"单级向量召回"这一层。

### 结论：⚠️ 形似神不似（小库可用，大库会崩）

---

## 6. 评测方法学

### 现状（代码证据）

**判定方式**：Execution Accuracy（结果集比对），`tests/run_eval.py:30-48`：

```python
def normalize_results(results):
    ...
    values = tuple(sorted(str(v) for v in row.values()))  # 行内值排序+字符串化
    rows.sort()  # 忽略行序
```

**归一化的四个弱点**：

1. **行内值排序摧毁列对应关系**：`{门店: A, 销售额: 100}` 与 `{门店: B, 销售额: 100}` 排序后都是 `('100','B')`？不——是 `('100', 'B')` vs `('100','A')` 能区分；但 `{a:1, b:2}` 与 `{a:2, b:1}`（两列值互换）**判等**，列错位类错误漏检。
2. **`str(v)` 类型脆弱**：MySQL DECIMAL 100.0 vs 100、日期 datetime vs date 字符串化差异，会造成**假阴性**（结果对但判错）。
3. **双空集恒判对**：`if not results: return []`——golden 与生成都空时 trivially correct。对"无数据/负例"类问题，评测恒过。
4. **LIMIT 截断掩盖差异**：`execute_sql` 强制 `enforce_row_limit`（execution.py:24-31，默认 1000 行），两侧同截断，超限行集差异被吞。

**评测集与脚本脱节（严重）**：`tests/eval_set.json` 现有 **90 条，其中 40 条没有 `golden_sql` 字段**（chart_recommendation 20 + followup_understanding 12 + clarification_trigger 8，它们标的是 `expected_chart` 等）。而 run_eval.py:64 `golden_sql = item["golden_sql"]` 在 try 块**之外**——**当前评测脚本对当前评测集直接 KeyError 崩溃**。磁盘上的 `tests/eval_report.json` 是旧 50 条集的过期报告（96% accuracy，2026-12-22）。

**覆盖面**（有 golden_sql 的 50 条）：simple_aggregation 5 / time_series 5 / time_filter 6 / join_* 20+ / having 2 / complex_caliber 2。**缺**：负例（不可回答/口径歧义应澄清）、supplier_db、跨库、模糊时间（"上季度"跨年）、NULL/边界值、大结果集。

**口径差**：run_eval 直接调 `generate_sql_with_knowledge` + `execute_sql`，**绕过** /ask 链路的意图门禁（understand_intent）、澄清、指代消解、治理路径（try_governed_sql）、权限（apply_permission/apply_column_permission）、自纠错（execute_with_retry）。测出的是"裸生成+裸执行"的准确率，**既不代表用户实际体验，也不代表管线能力上限**（治理路径的确定性 SQL 完全没被评测）。

### 业界精华对照（BIRD/Spider）

- BIRD：execution accuracy + **VES（效率分）** + 外部知识证据覆盖 + 多候选；Spider：exact match + test-suite accuracy（用测试数据库变体防"猜对"）。
- 本项目缺：VES/效率维度、test-suite 式防猜对、负例集、全链路口径、按类别的回归门禁（`check_release_gate` 在 evaluation.py:37 实现了 min_category_accuracy，但 run_eval 主流程没用它做门禁）。

### 结论：❌ 缺失（评测基础设施当前是坏的）+ ⚠️（方法学本身）

96% 的旧报告是在"50 条简单题 + 无治理/权限/纠错链路"口径下测出来的，不能外推。

---

## 7. 多步推理

### 现状（代码证据）

`generate_sql_multi_step`（sql_generation.py:408-467）+ `/ask-multi`（web_main.py:1868-1918）：

```python
# sql_generation.py:420
complex_keywords = ["对比", "比较", "vs", "差异", "差距", "环比", "同比", "占比", "排名变化"]
is_complex = any(kw in question for kw in complex_keywords)
```

- 触发：**关键词硬编码**。"环比/同比/占比"这类**单条 SQL（窗口函数/子查询）就能答**的问题也被拆成多步——分解反而比单 SQL 更差。
- 分解：一次 LLM 调用产出 2-4 个子问题 JSON；然后**每个子问题独立调 `generate_sql_with_knowledge`，互相看不到对方结果**（开环，无 observe-revise）。
- 汇总：`final_analysis` 只是 LLM 写的一段自由文本，**没有汇总 SQL、没有代码计算**，"对比华北和华东"的最终数字靠用户自己看两步结果。
- 子问题生成不传多轮 context，也不带上一轮口径知识。

### 业界精华对照

ThoughtSpot Spotter / agent 式 BI：plan → execute → **observe result → revise** 的闭环，步骤间传递数据（上一步结果作为下一步过滤条件），最终有确定性的汇总计算。本项目是"一次性分解 + 并行独立执行 + 文字总结"，是**多步查询的形，不是 agentic 多步的神**。

### 结论：⚠️ 形似神不似（接近 ❌）

开环分解，无结果反馈，无确定性汇总；关键词触发器还会把简单题复杂化。

---

## 8. 死代码 / 未接线清单

| 模块/代码 | 状态 | 证据 |
|---|---|---|
| `verified_query_retrieval.py` 整模块 | ❌ 零调用（含审核流 `approve_verified_query` 无路由） | grep 全 src/tests 仅模块自身；web_main.py:1663 注释自认 |
| verified_query_retrieval.py:53-77 token 相似度 | ❌ `return` 后不可达 | 代码注释 "kept unreachable" |
| `knowledge["verified_queries"]` | ❌ 检索了但 `format_knowledge_for_prompt` 不消费 | knowledge_retrieval.py:192 vs 196-235 |
| `match_verified_queries` 中文分词 | ❌ `question.split()` 对中文失效 | semantic_model.py:79 |
| `sql_generation.generate_sql`（旧入口） | ❌ 无调用方 | grep 无引用 |
| graphiti（config.yaml `enabled: true`） | ❌ 未接入生成链路，仅注释提及"阶段 3 接" | grep src/ 仅注释 |
| `reranker_model` 配置 | ❌ 无代码引用 | grep 无引用 |
| `as_of` 口径版本化参数 | ❌ web 层从不传，仅离线/测试用 | grep web_main.py 无 as_of |
| `temporal_parse.py` / `term_coverage.py`（高质量确定性解析） | ⚠️ 只接在治理链路（governed_answer.py），而治理链路被审批门禁锁死（ApprovalStore 空 → 全部 bypass，governed_answer.py:12-14 docstring 自认）→ **主 LLM 链路实际用不到** | governed_answer.py:104-127 |
| `query_plan/query_recipe/query_compiler` 治理三件套 | ⚠️ 已接线（web_main.py:1680）但运行时大概率全 bypass：无 ORDER BY/LIMIT 支持（query_plan.py:170-176 自认）、时间粒度聚合 bypass（governed_answer.py:88-92）、审批门禁 | 多处 |
| sql_generation.py:283-284 降级分支 | ❌ 死逻辑（290 行无条件覆盖，且导致规则重复注入） | 见第 1 节 |
| `evaluation.check_release_gate` | ⚠️ 实现了但 run_eval 主流程未用作门禁 | evaluation.py:37 vs run_eval.py |

---

## 9. 改进建议 Top 10（按准确率提升性价比排序）

| # | 改什么 | 怎么改 | 预期收益 |
|---|---|---|---|
| 1 | **修评测脚本** `tests/run_eval.py` | ① 64 行 `item.get("golden_sql")` 缺失时跳过/分流到 chart/clarification 子评测；② normalize 改类型感知比较（数值容差、日期归一）、保留列对应（按列名对齐或 multiset of dict）、空结果单独标记；③ 用 `check_release_gate` 做类别门禁 | 没有它一切优化都是盲调。当前脚本对 90 条集直接崩溃，这是 P0 |
| 2 | **VQR 接线 + 种子库** `verified_query_retrieval.py` + `knowledge/verified_queries.yaml` | ① 把 eval_set 50 条 golden SQL 走审核流灌成 approved 条目；② 精确匹配命中→直接复用 SQL（已实现，接上即可）；③ 高相似（embedding 阈值）→作为最高优先级 few-shot 注入 prompt 而非直接复用；④ 修 `match_verified_queries` 中文分词（改字符 n-gram 或 embedding） | 50 道已验证题准确率锁死 100%，且随审核增长复利。业界验证过的最高 ROI 机制 |
| 3 | **时间解析接入主链路** `sql_generation.py` | `generate_sql_with_knowledge` 里调 `temporal_parse.parse_temporal_range`，解析成功则在 prompt 注入"时间约束=绝对半开区间 [start, end)"硬约束；解析失败但 `has_temporal_expression` 为真时注入"问题含时间表达，必须显式处理"警示 | temporal_parse 质量很高（半开区间、歧义拒绝）却闲置；时间类错误是 NL2SQL 头号错误源，确定性注入直接消灭一类错 |
| 4 | **few-shot 质量控制** `vector_store.py` + `knowledge_retrieval.py` | ① search 加 distance 阈值（按 embedding 模型标定，如 cosine>0.85 才注入）；② 样例 ID 改 question hash；③ 样例库从 12 条扩到 50+（VQR 种子可复用）；④ 启用已配置的 Qwen3-Reranker 做重排 | 减少错样例误导；扩库同时提升表选择召回 |
| 5 | **修 prompt 组装 bug + 规则入库** `sql_generation.py` | ① 删 283-284 死分支，消除 `get_semantic_rules` 重复注入；② 把 get_semantic_rules 里 ~15 条硬编码规则迁进 practice_semantic.yaml（versioned、可治理）；③ 多轮历史把上一轮 SQL 也注入（数据已有，格式化时丢弃） | 省 token、消重复、口径可治理；追问场景准确率提升 |
| 6 | **自纠错升级** `execution.py` + `sql_generation.py:regenerate_sql_with_error` | ① 纠错 prompt 改用首轮检索到的口径/样例（把 knowledge 传进去）；② 加结果合理性检查：空结果/行数=0/与问题量级明显不符时触发一次"语义复核"重生成；③ 错误消息按类型（语法/列不存在/类型）附修复提示 | 覆盖"能跑但错"的主要错误类别 |
| 7 | **表选择加固** `knowledge_retrieval.py:select_tables` + `vector_store.py` | ① 加距离阈值；② 选中表做 FK/JOIN 闭包扩展（复用 `db.fetch_declared_foreign_keys` + 语义模型 relationships）；③ top_k 提到 8-10 或两级召回；④ 大表列级裁剪（按问题词命中列优先） | 大库场景不崩；JOIN 漏表类错误显著下降 |
| 8 | **治理链路解锁** `governed_answer.py` + compiler | ① 给 compiler 加 ORDER BY/LIMIT 支持（消掉 ranking_order_not_supported / TOP_N 两个 bypass）；② 时间粒度聚合支持（expression dimension 分组）；③ 把已审核指标批量写入 ApprovalStore，让治理路径真正接管一部分确定性问题 | 确定性问题（简单聚合+过滤）走编译路径，准确率 100% 且可解释 |
| 9 | **多步推理闭环化** `sql_generation.py:generate_sql_multi_step` | ① 环比/同比/占比改单 SQL（窗口函数）路径，从 complex_keywords 移除；② 真多步问题改为 observe-revise：每步结果注入下一步生成 prompt；③ 最终汇总用确定性代码（pandas/SQL）而非 LLM 自由文本 | /ask-multi 从演示功能变成可用功能 |
| 10 | **评测口径对齐 + 扩集** `tests/run_eval.py` + `eval_set.json` | ① 增加"全链路评测"模式（走 /ask 含意图/澄清/权限/治理）；② 补负例集（不可回答/歧义应澄清，断言触发澄清而非硬答）；③ 补 supplier_db、跨库、跨年季度、NULL 边界类别；④ 报告分"生成准确率/治理接管率/澄清触发率"三个指标 | 让 96% 这类数字变得可信、可对外承诺 |

---

## 附：总体判断

- **真吸收的**：真实 DDL+注释注入、只读 AST 安全策略（sql_policy.py 的 fail-closed 白名单做得相当好）、版本化向量索引原子发布（vector_index.py）、确定性时间解析、term coverage 防静默丢约束、审计/权限/澄清等企业配套。
- **形似神不似的**：prompt 工程（规则硬编码+重复注入）、few-shot（无阈值小库）、自纠错（只纠执行错）、表选择（无闭包无阈值）、多步推理（开环）。
- **缺失/断线的**：VQR 在线复用（零调用）、评测（脚本对当前集崩溃）、graphiti/reranker/as_of（配置存在无实现）。

一句话：**这个项目把业界精华的"名词"都抄进了代码注释和模块名，但约一半的关键机制处于"写了、没接、或接了被门禁锁死"状态；而它自己的评测系统当前测不了它自己。** 先修评测（#1）、再接 VQR（#2）和时间解析（#3），是三件投入最小、准确率回报最大的事。