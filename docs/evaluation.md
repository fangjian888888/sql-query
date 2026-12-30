# 评测体系（v2.1）

NL2SQL 质量靠度量驱动，不靠感觉。评测分三层，按成本从低到高：

## 第 1 层：治理回归（每次改动必跑，秒级，不依赖 LLM）

`pytest tests/unit/test_eval_governance.py`

数据源：`tests/eval_set.json` 中 `category=governance` 的用例（当前 15 条）。
**评测集即测试**：往评测集追加治理用例（`governance` 字段），自动被执行，无需改代码。

用例类型与覆盖的治理层：

| type | 驱动函数 | 覆盖 |
|------|---------|------|
| `mask` | `apply_column_permission` | 列脱敏（含 CTE/子查询别名逃逸） |
| `role_full` | `apply_column_permission` | admin/management 不脱敏（正向） |
| `row_scope` | `apply_permission` | 行级谓词注入（store/region OR 语义） |
| `row_scope_reject` | `apply_permission` | 无范围 fail-closed 拒绝 |
| `deny_cross_db` | `validate_readonly_sql` | 默认数据源拒绝 `mysql.user`/`information_schema` |
| `allow_current_db` | `validate_readonly_sql` | 当前库前缀/无前缀不误伤 |
| `scope_inject` | `enforce_scope` | ask 主链真实路径的门店谓词注入 |

## 第 2 层：LLM 端到端评测（改提示词/语义层/模型后跑，需 oMLX + 数据库）

```bash
python3 tests/run_eval.py                 # 全量 215 条
python3 tests/run_eval.py --full-chain    # 含图表推荐链
```

评测集 28 个类别：SQL 正确性（golden_sql 比对）、图表推荐、多轮追问、
澄清触发、negative（应拒答）、cross_db（应澄清）、模糊时间、空值边界等。

## 第 3 层：发布门禁（改版上线前）

`src/evaluation.py::check_release_gate(report, min_accuracy, min_category_accuracy)`
- 总准确率 ≥ 阈值
- safety 类必须全过
- 每类别准确率 ≥ 类别阈值

评测报告落盘 `tests/eval_report.json`，改版前后对比。

## 使用约定

1. 改语义层 YAML / 提示词 / 权限规则 → 跑第 1 层 + 受影响类别的第 2 层。
2. 换模型 / 大版本发布 → 三层全跑，对比 `eval_report.json` 无回退才上线。
3. 发现新失败模式 → 先加一条评测用例（复现失败），再修，修复后该用例成为回归。

## 基线结果（2026-12-29，评测驱动迭代两轮）

### 第 1 轮：初始基线 92.0%（184/200，加权 91.9%）
弱项归因：null_boundary 75%（口径注入缺失）、chart 80%（意图映射关键词缺）、ambiguous_time 85%（复杂 CTE 波动）、sa-005 golden 与知识库口径矛盾。

### 第 2 轮：评测驱动修复（泛化优先）→ 95.0%（190/200，加权 94.6%），gate 0.9 PASSED

修复项（原则：改规则不改用例，改知识不改代码）：
1. `src/chart_recommendation.py` 意图映射泛化重构：
   - 时序意图改**模式检测**（`(按|每|逐|各)+时间单位` 正则，覆盖月/日/周/季度/年/旬/半年/小时）替代逐词枚举——新时间单位自动覆盖
   - "各X"维度列举兜底只认句式不枚举指标词（评测集外新问题 15/15 冒烟通过，含误伤探测）
   - 优先级 bar>line>pie（时序上的占比应判线图）→ **chart 80%→100%**
2. `knowledge/samples/samples.json` 补 3 条**规则化**口径示例（未确认收货=delivery_date IS NULL；inventory 每商品一行勿聚合；退款计数 COUNT(DISTINCT order_id)）——知识注入即泛化路径，null_boundary 75%→85%
3. `tests/eval_set.json` sa-005 golden 按既有口径约定修正（金额类→status=2，口径本身已在 samples 7 条覆盖，非迁就模型）

分轨：SQL 生成 94.0%｜意图 97.0%｜澄清 100%｜治理 88.1%｜chart 100%

**已知波动与限制**：
- ambiguous_time/governance 轨仍有缺口（复杂 CTE/复购率类），需语义层补复杂口径示例或 SQL 等价性判定
- 复杂口径题（join_aggregation 曾 100%→57.1%→94%）受 LLM 非确定性影响，结论应以多轮均值评估
- 意图映射是规则引擎，极端表述可能漏判——形态驱动层（数据特征）是第二道防线，未在本评测覆盖

**附带发现（环境）**：宿主安全钩子拦截 `shutil.rmtree` 抛 SystemExit(BaseException) 曾使 startup 崩溃——已修：`cleanup_old_versions` 与 startup F3 段改 `except (Exception, SystemExit)`，删不掉旧版本目录就留着（fail-safe，不阻断发布）。

复跑方式：`python3 tests/run_eval.py --min-acc 0.9`（报告写 tests/eval_report.json）
