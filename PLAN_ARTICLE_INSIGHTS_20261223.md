# 文章启示吸收实现计划（objects / time_dimension / Validation）

> 上游：grilling 需求确认稿（R1=D / R2=C / R3=B / R4=验收标准已确认）
> 范围基线：三项工作 + 语义模型扩展；明确不做 Action/Rule、评测埋点、多 Agent
> 约束：63 API 端点契约不破坏（只新增）、468 测试零回归、/ask 响应只增字段

---

## 1. 当前状态（事实基线）

| 事实 | 证据 |
|---|---|
| 语义模型只有 metrics/dimensions/relationships，无 objects/time_dimension/hierarchy | `src/semantic_model.py:29-34`；`knowledge/practice_semantic.yaml`（9 指标/18 维度/14 关系） |
| grain 硬 bypass：plan 带 grain 就放弃治理路径 | `src/governed_answer.py:85-86` `if plan.get("grain"): return None` |
| grain 从问题文本解析（每月/按月/各月…→month） | `src/query_plan.py:192-193` |
| 时间表达式基建已存在（month/week/quarter/day，多方言） | `src/sql_dialect.py:157` `time_dim_expr(db_type, dim, column)` |
| drill 纯 LLM，无层级推导 | `src/web_main.py:2146-2168`（`generate_sql_with_knowledge` + `execute_with_retry`） |
| cross_query entity 定位走 cross_ds_relationships.yaml entity 绑定 | `src/cross_query.py:103` `_locate_entity`；`knowledge/cross_ds_relationships.yaml` |
| 口径校验依据已存在：calibers.yaml 每条带 `sql_patterns` | `knowledge/calibers.yaml`（如 sales_caliber: `\bstatus\s*=\s*2\b`） |
| 自纠错模式可复用：错误喂回 LLM + 知识回灌 | `src/sql_generation.py:371` `regenerate_sql_with_error`；`src/execution.py:85` `execute_with_retry` |
| /ask 主链路：生成 SQL → 执行 | `src/web_main.py:1807`（generate_sql_with_knowledge）→ `1813`（execute_with_retry） |
| prompt 构建点：PROMPT_TEMPLATE.format(table_structure, business_rules, question, dialect) | `src/sql_generation.py:128` `build_prompt` |
| 468 测试基线 | `pytest --co` 确认 |

**必须兼容**：现有 YAML（无 objects/time_dimension/hierarchy）保持有效；drill/cross_query/ask 现有行为不退化。

---

## 2. 推荐实现路径（5 个阶段，按执行顺序）

### Phase 0：语义模型扩展（共享地基，三项工作的共同前置）

**0.1 loader 扩展** — `src/semantic_model.py`
- `load_semantic_model` 的 key 循环（:29）增加 `"objects"`；`model.setdefault("objects", [])`。
- metric 归一化：补 `time_dimension`（可选 dict：`{field, default_grain}`，缺省 None）。
- dimension 归一化：补 `hierarchy`（可选：`parent` 父维度名，或 `level` 层级序号，缺省 None）。
- **为什么**：三项工作都消费这些字段；loader 统一扩展避免各自解析。
- **衔接**：Phase 1/2 直接读 `model["objects"]`、`metric["time_dimension"]`、`dimension["hierarchy"]`。

**0.2 practice_semantic.yaml 填充** — `knowledge/practice_semantic.yaml`
- 新增 `objects` 段：customer / order / product / store，每个含 `name/display_name/properties/links/source_mapping`。
  - links 示例：`order --belongs_to--> customer`（via `orders.customer_id = customers.id`）。
  - source_mapping 示例：`{practice: orders, supplier: purchase_orders}`（跨库映射，为 Phase 2.2 服务）。
- metric 补 `time_dimension`：sales_amount 等交易类指标加 `{field: order_date, default_grain: month}`。
- dimension 补 `hierarchy`：store.parent=region、region.parent=city（地理层级，drill 用；具体方向以真实数据模型为准）。
- **为什么**：objects/time_dimension/hierarchy 需要真实数据填充才能被消费。

**0.3 supplier_semantic.yaml 同步** — `knowledge/supplier_semantic.yaml`
- 同 0.2 扩展（objects + time_dimension + hierarchy），保持双数据源一致。

**0.4 向后兼容验证**
- 所有新字段可选；无这些字段的旧 YAML 仍有效（loader 缺省空）。
- **验证**：`pytest -q` 468 全过；新增 loader 单测（objects/time_dimension/hierarchy 解析 + 缺省兼容）。

### Phase 1：time_dimension（根治 grain bypass，双消费点）

**1.1 治理编译器时间粒度展开** — `src/query_compiler.py`
- 新增时间粒度聚合编译：当 `plan.grain` 存在且 metric 有 `time_dimension` 时，SELECT 加 `time_dim_expr(dialect, grain, time_dimension.field)` 表达式，GROUP BY 同表达式。
- 复用 `src/sql_dialect.time_dim_expr`（已支持 month/week/quarter/day 多方言）。
- **为什么**：当前 grain 一律 bypass；有 time_dimension 就能确定性编译，根治 bypass。
- **衔接**：1.2 解除 bypass 后由 compiler 接管。

**1.2 解除 grain 硬 bypass** — `src/governed_answer.py:85-86`
- 改条件：`if plan.get("grain") and not metric_has_time_dimension(plan): return None`。
  - 即：metric 有 time_dimension → 不 bypass，交给 compiler（1.1）；无 → 保持 bypass（兜底）。
- **为什么**：只对有显式时间契约的指标解除 bypass，避免误编译。
- **衔接**：governed 覆盖率提升（数字参考，非硬门禁）。

**1.3 LLM prompt 注入 time_dimension** — `src/sql_generation.py:128` `build_prompt`
- 在 business_rules 或新增 prompt 段注入：「指标 X 的时间字段是 Y，默认聚合粒度 Z（按月/周/季）」。
- 数据源：遍历 model metrics，取有 time_dimension 者。
- **为什么**：LLM 路径也受益（R2=C 双消费点）；与治理路径共用同一份契约。
- **衔接**：无下游依赖，独立生效。

**Phase 1 验证**：
- 单测：「每月销售额」→ governed 编译成功（不 bypass），SQL 含 `GROUP BY <month 表达式>`。
- 单测：build_prompt 输出含 time_dimension 提示。
- 数字参考：`/metrics` sql_source 计数器，governed 覆盖率较基线（23%）可观测提升。

### Phase 2：objects 层（drill 层级推导 + cross_query source_mapping）

**2.1 drill 层级推导** — `src/web_main.py:2146` `/drill`
- 从 kpi_question 解析当前分组维度（复用 query_plan 的 dimensions 提取）。
- 若该维度在 semantic model 声明了 `hierarchy`（parent），推导下一层级，构造显式 drill 问题（如「各门店销售额」→「region=X 下各 store 销售额」），走确定性路径。
- 无 hierarchy 声明 → 回退现有 LLM 路径（兜底，不退化）。
- **为什么**：根治「drill 靠 LLM 猜层级」（审计实锤）。
- **衔接**：消费 Phase 0.2 的 dimension.hierarchy。

**2.2 cross_query source_mapping entity 定位** — `src/cross_query.py:103` `_locate_entity`
- 扩展 entity 定位：除现有 cross_ds_relationships entity 绑定外，增加 objects 的 `source_mapping` 作为 entity→table 映射来源。
- object 名（如 customer）→ 各 datasource 的物理表（practice.customers / supplier.customers）。
- **为什么**：跨库实体映射声明化（B 辅轴），减少手写 cross_ds_relationships 依赖。
- **衔接**：消费 Phase 0.2 的 objects.source_mapping。

**Phase 2 验证**：
- 单测：drill 路径从 hierarchy 推导（断言下一层级来自声明，非 LLM）。
- Playwright E2E：drill 交互（region→store 下钻）。
- 单测：跨库 entity 定位走 source_mapping（断言映射来自 objects）。

### Phase 3：Validation（语义校验 + 重生成一次）

**3.1 新建校验模块** — `src/semantic_validation.py`（新文件）
- `check_caliber(sql, question, config)`：question 命中 caliber keywords → 检查该 caliber 的 `sql_patterns` 是否出现在 SQL；缺失 → 返回发现（「口径可能不符：未过滤 status=2」）。
- `check_time(sql, question)`：`parse_temporal_range(question)` 得绝对区间 → 检查 SQL 时间范围是否一致；不一致 → 返回发现。
- **高精度约束**（R3=B）：只校验强信号——calibers.sql_patterns 明确匹配、temporal_parse 已解析绝对区间；弱信号（模糊时间、可选过滤）不触发。
- **为什么**：拦截「能跑但错」（审计最大软肋）；高精度控误报。

**3.2 挂接 /ask 主链路** — `src/web_main.py:1807-1813`
- 在 `generate_sql_with_knowledge`（:1807）后、`execute_with_retry`（:1813）前插入：
  - 跑 check_caliber + check_time；
  - 有发现 → 复用 `regenerate_sql_with_error` 模式重生成一次（把校验发现作为「error」喂回，带知识回灌）；
  - 重生成后不再校验（只一次，R3=B）；仍失败走既有错误处理。
- **为什么**：对齐既有自纠错模式（execute_with_retry），认知一致；只重生成一次避免循环。
- **衔接**：消费 Phase 3.1 校验函数 + 既有 regenerate_sql_with_error。

**Phase 3 验证**：
- 单测正例：「销售额」问题 + SQL 无 status=2 → 触发重生成。
- 单测正例：时间范围不符 → 触发重生成。
- 单测负例：合法查询（用户确实想查全部订单）→ 不误触发。

### Phase 4：清理 + 文档 + 全量验证

**4.1 残留清理** — `knowledge/practice_semantic.yaml`
- 删除顶层 `effective_from` / `effective_to` 残留字段（Step 3.7 只清了 calibers 侧）。

**4.2 文档同步**
- `API.md`：新增 objects/time_dimension/hierarchy 字段说明；/drill 层级推导行为。
- `ARCHITECTURE.md`：time_dimension 双消费点、Validation 重生成、objects 层。

**4.3 全量验证**
- `pytest -q`：468 + 新增测试全过。
- `python3 tests/run_eval.py --min-acc 0.9`：评测准确率不退化（数字参考）。

---

## 3. 验证与验收（逐条映射上游验收标准）

| 上游验收标准 | 技术验证项 | 覆盖阶段 |
|---|---|---|
| objects ① drill 路径从对象 Link/hierarchy 推导 | 单测：drill 下一层级来自声明 | Phase 2.1 |
| objects ② cross_query entity 定位走 source_mapping | 单测：映射来自 objects.source_mapping | Phase 2.2 |
| objects ③ 468 测试零回归 | `pytest -q` 全过 | 每阶段 + Phase 4.3 |
| time_dimension ① 治理路径 grain 聚合不再 bypass | 单测：「每月销售额」governed 编译成功 | Phase 1.1/1.2 |
| time_dimension ② LLM prompt 含 time_dimension 提示 | 单测：build_prompt 输出断言 | Phase 1.3 |
| time_dimension ③ governed 覆盖率可观测提升 | /metrics sql_source 计数器对比（数字参考） | Phase 1 |
| Validation ① 口径不符触发重生成 | 单测正例 | Phase 3.1/3.2 |
| Validation ② 时间不符触发重生成 | 单测正例 | Phase 3.1/3.2 |
| Validation ③ 弱信号不误触发 | 单测负例 | Phase 3.1 |
| Playwright E2E：drill 交互 | E2E：region→store 下钻 | Phase 2 |

**映射说明**：全部验收标准均有对应技术验证项，无遗漏。

---

## 3.5 泛化性与鲁棒性（硬约束，用户确认 2026-12-23）

**约束**：泛化性 + 鲁棒性是贯穿所有 Phase 的硬验收维度。

### 泛化性（数据驱动，不硬编码）
- 逻辑层从语义模型契约（objects/time_dimension/hierarchy/source_mapping）读取，不硬编码表名/指标名/数据源名。
- 数据源枚举 = `models.keys() ∪ list_datasources(config)`（并集），新增数据源零代码改动。
- 时间表达式走 `sql_dialect.time_dim_expr`（mysql/postgres/kingbase/oracle/dameng 五方言）。
- **已落地**：cross_query.py 三处 `("practice","supplier")` 硬编码清除；semantic_model.py loader 纯数据驱动。

### 鲁棒性（降级兑底 + fail loudly）
- 缺省（None）= 合法「未配置」→ 消费点降级兑底（grain 仍 bypass / drill 回退 LLM / cross_query 回退 entity 绑定）。
- 畸形（非 dict / 缺必填子键）= 配置 bug → loader ValueError（fail loudly，避免消费点 AttributeError）。
- `list_datasources` 对缺失 config 段防御性返回空列表。
- **已落地**：semantic_model.py loader 类型校验 + 7 个鲁棒性单测（test_semantic_model.py）。

### Phase 1-3 消费点要求
- Phase 1（compiler）：time_dimension.field 不在事实表 → 不编译（bypass 兑底）。
- Phase 2.1（drill）：hierarchy.parent 引用不存在维度 → 回退 LLM。
- Phase 2.2（cross_query）：source_mapping 缺该数据源 → 回退既有 entity 绑定。
- Phase 3（Validation）：高精度规则 + 负例；重生成仍失败 → 既有错误处理兑底。

---

## 4. 风险、兼容性与假设

### 最可能失败/回归的位置
1. **grain bypass 解除后误编译**：time_dimension.field 配错 → SQL 时间聚合错。缓解：只对有显式 time_dimension 的指标解除 bypass；单测覆盖。
2. **Validation 误报**：caliber 校验过激 → 误杀合法查询。缓解：高精度规则（只强信号）+ 负例测试。
3. **drill 层级推导改变现有行为**：hierarchy 配错 → drill 下钻错层。缓解：无 hierarchy 回退 LLM；现有 drill 测试不退化。
4. **objects schema 破坏现有 YAML**：缓解：全字段可选 + loader 缺省空 + 向后兼容单测。

### 兼容性影响
- 63 API 端点：只新增字段（objects/time_dimension/hierarchy），契约不破坏。
- /ask 响应：只增字段（Validation 触发标记可选）。
- 现有 YAML：无新字段仍有效（向后兼容）。

### 回滚思路
- 每阶段独立提交；grain bypass 解除（1.2）可单独回退（恢复 `if plan.get("grain"): return None`）。
- Validation（Phase 3）可独立摘除（不挂接即无效）。

### 默认假设（承接上游，标注执行期状态）
| 假设 | 状态 | 若错影响 |
|---|---|---|
| objects 数据模型 = per-datasource + cross_ds_relationships 扩展（非全局 objects.yaml） | 沿用（执行期待转正） | YAML 结构调整，中等返工 |
| 新字段（objects/time_dimension/hierarchy）可选，现有 YAML 有效 | 沿用 | 需强制迁移 |
| effective_from/to 残留随本次清理 | 沿用 | 无影响（小清理） |
| hierarchy 方向（store.parent=region）以真实数据模型为准 | 沿用（执行期校准） | drill 层级错，单测可捕获 |

### 明确不做（范围排除，承接上游）
- Action/Rule（Ontology 五元素之 C）
- 评测埋点（原 P3）
- 多 Agent 架构