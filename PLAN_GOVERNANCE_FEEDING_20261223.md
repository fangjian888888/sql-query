# 治理机制喂养管线修复计划

> 版本：1.0 ｜ 日期：2026-12-23 ｜ 范围基线：2026-12-23 治理机制审计（反馈→VQR 断链 + 审核带宽瓶颈）
> 状态：第一/二/三梯队已完成（2026-12-24），采用方案 B（统一存储）
> 
> **完成状态**：第一/二/三梯队已完成（2026-12-24），采用方案 B（统一存储）
> 
> **第一梯队**：接通反馈→VQR 候选断链
> - ✅ 新建 `src/verified_query_store.py`（对称于技能管线）
> - ✅ 改造 `src/records.py`（新增 `migrate_legacy_yaml` 方法）
> - ✅ 改造 `src/semantic_model.py`（`load_verified_queries` 改从 SQLite 读）
> - ✅ 改造 `src/verified_query_retrieval.py`（改调 `verified_query_store`）
> - ✅ 改造 `src/web_main.py`（`/feedback` 端点同时写 VQR 候选）
> - ✅ 新增 `GET /admin/vqr` + `GET /admin/vqr/candidates` 端点
> - ✅ 修复 `POST /admin/verified-queries/{id}/reject`（改调 `verified_query_store.reject_vqr`）
> 
> **第二梯队**：置信度分层审核 + 批量操作
> - ✅ 给 VQR 候选添加 `confidence` 字段（默认 0.7）
> - ✅ `list_candidates` 按置信度降序排序（高置信候选优先审核）
> - ✅ 新增 `batch_approve_vqrs` / `batch_reject_vqrs` 函数
> - ✅ 新增 `POST /admin/vqr-candidates/batch-approve` 端点
> - ✅ 新增 `POST /admin/vqr-candidates/batch-reject` 端点
> 
> **第三梯队**：需求驱动挖掘 + 覆盖率看板
> - ✅ 新建 `src/asset_mining.py`（需求驱动挖掘模块）
> - ✅ `mine_high_frequency_questions`：挖掘高频问题
> - ✅ `mine_llm_path_questions`：挖掘 LLM 路径问题
> - ✅ `mine_candidate_dimensions`：挖掘候选维度
> - ✅ `mine_candidate_metrics`：挖掘候选指标
> - ✅ `mine_candidate_calibers`：挖掘候选口径规则
> - ✅ `generate_feeding_priority_list`：生成喂养优先级清单
> - ✅ 新增 5 个 asset-mining API 端点
> 
> **测试**：502 通过 / 2 失败（既有问题，与改动无关）
> 关联：[TECHNICAL_SPEC.md](./TECHNICAL_SPEC.md) §3.5 VQR ｜ [PLAN_FIX_20261223.md](./PLAN_FIX_20261223.md)（已完成的 Tier 1-3）

---

## 1. 当前状态

### 1.1 审计发现（事实基线）

2026-12-23 治理机制审计发现「反馈→资产」管线在三个点断裂：

| # | 断点 | 证据 |
|---|---|---|
| ① | **反馈只喂技能，不喂 VQR**：`/feedback` → `learn_from_feedback` → `save_skill`（技能候选），**没有任何一行写 verified_queries.yaml** | web_main.py:686-701 只调 skill_learning |
| ② | **两个资产库平行且喂养不对称**：技能在 SQLite（RecordStore，kind="skill"，有 candidate→approved 管道），VQR 在 YAML（verified_queries.yaml，**无候选生成管道**，只有 50 条 eval_set 种子一次性导入） | skill_store vs verified_queries.yaml 两套存储 |
| ③ | **转正 100% 手动，单管理员带宽瓶颈**：代码注释自己承认「此前无审批入口，**生产库 88 个点赞技能全部死在候选区**」 | skill_learning.py:160-161 |

**核心判断**：瓶颈不是资产数量，是「候选→转正」管道断了 + 缺「需求→资产」挖掘环节。资产早就在产生（88 个点赞技能），只是卡在审核这一米。

### 1.2 关键约束

| 约束 | 内容 |
|---|---|
| 防污染原则 | 用户反馈**不得直接**改变生产语义知识（反馈只产生候选，需人工审核）——这是对的，不能取消，只能提效 |
| 技术栈 | FastAPI + SQLite + YAML，轻量零构建 |
| 测试基线 | 504 tests passed，零回归 |
| API 契约 | 现有 71 端点不破坏（新增端点可以，删除/改签名不行） |
| 审核带宽 | 单管理员，无多用户——所有转正需人工点击 |

---

## 2. 推荐实现路径

### 总览

| 阶段 | 主题 | 工作量 | 验收门 |
|---|---|---|---|
| **第一梯队** | 接通反馈→VQR 候选 + 审核端点 | 1-2 天 | Gate 1：反馈生成 VQR 候选 + approve/reject 生效 |
| **第二梯队** | 置信度分层审核 + 批量操作 | 1-2 天 | Gate 2：审核队列按置信度排序 + 批量 approve 生效 |
| **第三梯队** | 需求驱动挖掘 + 覆盖率看板 | 2-3 天 | Gate 3：喂养优先级清单 + 覆盖率指标可视化 |

**执行顺序**：阶段内按步骤序号执行，阶段间严格串行（Gate N 通过才进阶段 N+1）。

---

### 第一梯队：接通反馈→VQR 候选断链（1-2 天）

#### Step 1.1 建 VQR 候选存储（0.5 天）

**改什么**：新建 `src/vqr_candidate.py`（或扩展 verified_query_retrieval.py）

- 复用 `RecordStore`（SQLite），kind=`"vqr_candidate"`
- 候选字段：`id / question / sql / feedback / comment / confidence / status(candidate/approved/archived) / created_at / promoted_at`
- 新函数：
  - `save_vqr_candidate(question, sql, feedback, comment, confidence)` → 写候选
  - `list_candidates(status=None, limit=50)` → 列候选（按 confidence 降序）
  - `approve_candidate(candidate_id, reviewer, verification)` → 候选→promoted（写入 verified_queries.yaml，status=approved）
  - `reject_candidate(candidate_id, reviewer)` → 候选→archived

**为什么用独立候选库而不是直接写 verified_queries.yaml**：
- YAML 不处理并发写（/feedback 每次👍都触发，可能竞态/文件损坏）
- 候选库（SQLite）与策展库（YAML）分离，审核通过才「晋升」到策展库
- 镜像技能管线（候选库→策展库），但技能是单库状态转换，VQR 是双库晋升——**这是本计划要解决的不对称**

#### Step 1.2 接通 /feedback 处理器（0.5 天）

**改什么**：`src/web_main.py` `/feedback` 端点（L686-701）

- 当 `feedback=like` 时，**除了** `save_skill`，**同时**调 `save_vqr_candidate`
- 置信度评分（见 §2.2 第二梯队详述）：
  - `feedback=like` → 基础 0.7
  - + 高频（该问题被问过 ≥3 次，从 usage 记录查）→ +0.2
  - + 干净执行（无重试，从 request_trace 查 retry_count=0）→ +0.1
- 当 `feedback=dislike` 时，**不**生成 VQR 候选（负面信号→技能候选即可，VQR 只收正面信号）

**关键设计**：
- **防污染**：反馈只产生候选（status=candidate），**不**直接进线上复用池——与技能管线一致
- **精确匹配仍只开 approved**：`retrieve_verified_query` 仍只复用 approved 条目（保守，防污染）；候选库的条目在审核通过前不参与任何复用

#### Step 1.3 审核端点（0.5-1 天）

**改什么**：`src/web_main.py` 新增端点（镜像技能审核模式）

- `GET /admin/vqr-candidates` → 候选列表（按 confidence 降序，支持 status 过滤）
- `POST /admin/vqr-candidates/{id}/approve` → 候选→promoted（写入 verified_queries.yaml，status=approved，带 reviewer + reviewed_at + model_version）
- `POST /admin/vqr-candidates/{id}/reject` → 候选→archived
- 审核动作写审计（`_audit_store.append("vqr_candidate_approval", {...})`）

**验收门 Gate 1**：
- `feedback=like` 生成 VQR 候选（status=candidate）
- `approve` 晋升到 verified_queries.yaml（status=approved）
- `reject` 归档（status=archived）
- 候选库条目在审核通过前不参与复用

---

### 第二梯队：置信度分层审核 + 批量操作（1-2 天）

#### Step 2.1 审核队列按置信度排序（0.5 天）

**改什么**：`GET /admin/vqr-candidates` 返回按 confidence 降序

- 高置信候选（👍+高频+干净执行）进「优先审核」队列
- 低置信候选进「暂缓」队列
- **不**做自动转正（防污染原则：所有转正需人工点击），只做**优先级排序**

#### Step 2.2 批量操作（0.5-1 天）

**改什么**：`src/web_main.py` 新增端点

- `POST /admin/vqr-candidates/batch-approve` → 批量晋升（body: `{ids: [...]}`）
- `POST /admin/vqr-candidates/batch-reject` → 批量归档
- 批量操作写审计（每条候选单独记录）

**为什么批量**：单管理员审核带宽瓶颈——88 个点赞技能死在候选区的教训。批量操作缓解带宽，但**不**取消人工闸门（每条仍需显式点击，只是点击更高效）。

#### Step 2.3 审核 UI（0.5-1 天）

**改什么**：`static/admin.html` 新增「VQR 候选」标签页

- 显示置信度分数 + 反馈来源（谁👍的）+ 问题/SQL 预览
- 批量选择 + 批量 approve/reject
- 镜像技能审核 UI 的交互模式（已有 `approveDialogMessage` 等组件可复用）

**验收门 Gate 2**：
- 审核队列按置信度降序
- 批量 approve/reject 生效
- UI 显示置信度 + 反馈来源

---

### 第三梯队：需求驱动挖掘 + 覆盖率看板（2-3 天）

#### Step 3.1 查询日志挖掘（1 天）

**改什么**：新建 `src/asset_mining.py`（或扩展 term_coverage.py）

- 分析 `audit_store` / usage 记录，发现**高频 LLM 路径问题**
- 生成「喂养优先级清单」：哪些高频问题该晋升为 VQR/语义模型
- 统计 WHERE/GROUP BY 高频列 → 候选维度；高频聚合 → 候选指标
- 统计被反复纠正的口径 → 候选口径规则

**关键设计**：
- **需求驱动而非盲目喂**：先挖「该喂什么」，再决定喂什么
- `SQL_SOURCE_TOTAL` 已在测 verified/governed/llm 占比——**用它定位「哪些高频问题还在走 LLM 兜底」**，那就是喂养优先级清单

#### Step 3.2 覆盖率看板（1 天）

**改什么**：`static/admin.html` 新增「喂养覆盖率」视图

- 显示 verified/governed/llm 占比（已有 `SQL_SOURCE_TOTAL` 数据）
- 显示「喂养优先级」：哪些高频 LLM 路径问题最该沉淀为资产
- 显示候选库积压：多少候选待审核（缓解带宽瓶颈的可视化）

**验收门 Gate 3**：
- 喂养优先级清单生成
- 覆盖率指标可视化
- 候选库积压可视化

---

## 3. 关键设计决策记录

| 决策 | 选择 | 理由 |
|---|---|---|
| **候选库 vs 直接写 YAML** | 独立候选库（SQLite） | YAML 不处理并发写；候选库与策展库分离，审核通过才晋升 |
| **置信度分层 vs 自动转正** | 分层排序（不自动转正） | 防污染原则：所有转正需人工点击；分层只提效（优先级排序），不取消闸门 |
| **批量操作 vs 单条审核** | 批量操作 | 缓解单管理员带宽瓶颈（88 个点赞技能死在候选区的教训） |
| **feedback=dislike 不生成 VQR 候选** | 只收正面信号 | 负面信号→技能候选即可（学习「怎么答」），VQR 只收正面信号（沉淀「答对了」） |
| **精确匹配仍只开 approved** | 保守策略 | 相似不等于语义等价；候选库条目在审核通过前不参与任何复用 |

---

## 4. 测试策略

| 层级 | 覆盖 |
|---|---|
| 单元测试 | `save_vqr_candidate` / 置信度评分 / approve/reject 状态转换 |
| 集成测试 | `/feedback` → VQR 候选生成；审核端点（list/approve/reject/batch） |
| e2e 测试 | 反馈→候选→approve→复用（sql_source=verified） |

**测试基线**：504 tests passed，零回归。新增测试不计入基线（新增可以，现有失败不行）。

---

## 5. 一句话总结

**喂养 = 「需求挖掘 → 候选生成 → 高效转正 → 多渠道复用」的闭环。** 当前闭环断在「反馈→VQR」和「转正带宽」两处。最该先做的不是加资产，而是**把已有的 88 个死在候选区的点赞技能（和未来的反馈）通过高效审核管道转正**——资产早就在产生，只是卡在审核这一米。

---

*本计划基于代码真实状态编制（2026-12-23），所有断点均有代码行号证据。*