# 多轮对话/澄清优化实施计划（A/B/C 线）

> 范围基线：grilling 需求确认稿（A 线 E1-E3/G3/H3 + C 线 J3/K2/L3/M3/N2/O3/P2/Q1/R2 + B 线 T1/U2/V1；D2 排期先 A 后 C 后 B；X2 助手决策；Y1 无 deadline）

## 1. 当前状态

**多轮上下文**（`src/web_main.py`）：
- `_conversation_context: dict[str, dict]`（1312 行）：conversation_id → {question, sql}，**仅 1 轮**。
- `_bounded_put`（261 行）：FIFO 有界写入，`_CONVERSATION_CONTEXT_MAX = 128`（258 行）。
- 上下文注入 prompt（`src/sql_generation.py:291-298`）：仅上轮问题+SQL。
- 上下文更新（1519 行）：每轮覆盖写入。

**澄清模块**（`src/clarification.py`，31 行）：
- `parse_query_assumptions`：正则提取时间/粒度；`clarification_needed` = 模糊词（最近/当前/增长/下降/最好/最多）且无明确时间。
- `build_answer_explanation`：组装解释（含 clarification_needed 标志）。
- **无状态机、无主动追问、无对话流**。

**前端**（`static/index.html`）：
- `conversationId`（287 行）：页面加载时生成，随 `/ask` 请求发送。
- 引导式追问按钮（705 行）：suggestions 渲染为按钮，点击填入问题框。
- 澄清文案（658 行）：`clarification_needed` 时显示提示文字。
- **无对话历史 UI、无消息列表**。

**配置**（`config/config.yaml`）：无 `clarification` 节、无多轮上下文配置。

**测试**：`test_clarification.py`（3 用例）、`test_intent_understanding.py`；eval_set 70 条（含 20 条 chart_recommendation）。

**关键约束**：
- 前端无构建工具（纯 HTML + 内联 JS），所有改动在 index.html 内完成。
- 服务端存储复用 C1 的 SQLite 策略（`data/canvas.sqlite3`，WAL 模式）。
- `conversation_id` 机制已存在（前端生成 + 后端存储），扩展而非重建。

## 2. 推荐实现路径

### 步骤 A1：多轮上下文累积（E1/F3）

**改什么**：
1. `src/web_main.py`：
   - `_conversation_context` 值结构扩展：`{question, sql, summary, entities, timestamp}`（新增结果摘要+实体+时间戳）。
   - 新增 `_extract_result_summary(results)`：从查询结果提炼摘要（如"总销售额 492 万"、"30 个门店"）。
   - 新增 `_extract_entities(question, sql)`：从问题/SQL 提取实体（如"华北区"/"销售额"/"门店"）。
   - 上下文存储改为**列表**（N 轮历史）：`conversation_id → [{question, sql, summary, entities, timestamp}, ...]`，N 可配置（默认 10）。
   - `_bounded_put` 改为 `_bounded_append`（追加到列表尾部，超 N 轮丢弃最旧）。
2. `config/config.yaml`：新增 `conversation: {max_turns: 10}` 配置节。
3. `src/sql_generation.py`：prompt 注入改为 N 轮历史（格式化最近 N 轮的问题/SQL/摘要/实体）。

**为什么**：E1/F3 是需求确认稿确定的范围；N 轮历史支持复杂分析链路（"对比第 1 轮和第 3 轮"）。

**衔接**：A1 的 N 轮历史是 A2（指代消解）和 A3（追问意图）的数据基础。

**验证**：
- 单元测试：3 轮对话后上下文含 3 轮历史；超 N 轮丢弃最旧。
- 摘要/实体提取测试：构造结果集验证摘要正确。

### 步骤 A2：指代消解（E2/G3）

**改什么**：
1. 新增 `src/coreference.py`（或扩展 `clarification.py`）：
   - `resolve_pronouns(question, context_history)`：代词（它/这个/那个/上述/该）→上轮实体。
   - `complete_ellipsis(question, context_history)`：省略句（"各门店的呢？"）→补全谓语/宾语（"各门店的销售额是多少？"）。
   - `resolve_comparison(question, context_history)`：比较级（"比上月增长多少？"）→推断比较对象=上轮结果。
2. `src/web_main.py`：`/ask` 处理前调用指代消解，消解后的问题用于 SQL 生成。
3. 消解失败降级：返回原问题（不阻断）。

**为什么**：E2/G3 是需求确认稿确定的范围；指代消解是"理解追问"的核心。

**衔接**：A2 的消解结果依赖 A1 的 N 轮历史（实体/摘要）。

**验证**：
- 单元测试：代词消解（"那华北区的呢？"→"那"=上轮查询）、省略句补全、比较级解析。
- 降级测试：消解失败返回原问题。

### 步骤 A3：追问意图识别（E3/H3）

**改什么**：
1. 扩展 `src/intent_understanding.py`：
   - `detect_followup(question)`：显式追问（"那...呢？"/"...怎么样？"/"为什么..."）+ 隐式追问（"华北区呢？"无"那"字）。
   - `classify_followup_intent(question)`：意图分类（对比/趋势/归因/明细）。
2. `src/web_main.py`：追问意图触发不同处理策略（对比→跨轮对比，趋势→时序分析）。
3. 意图分类结果可指导 C 线澄清方向（联动）。

**为什么**：E3/H3 是需求确认稿确定的范围；意图分类触发不同处理策略。

**衔接**：A3 的意图分类结果供 C 线澄清使用（如"对比"意图→澄清"对比对象是什么？"）。

**验证**：
- 单元测试：显式/隐式追问识别、意图分类（对比/趋势/归因/明细）。

### 步骤 C1：澄清状态机（J3/L3/M3/N2）

**改什么**：
1. 新增 `src/clarification_state.py`：
   - `ClarificationState` 类：dict 存状态（pending/answered/cancelled）+ `threading.Timer` 超时取消。
   - `start_clarification(conversation_id, question, options)`：启动澄清（pending + 定时器）。
   - `answer_clarification(conversation_id, answer)`：用户回答（answered + 取消定时器）。
   - `cancel_clarification(conversation_id)`：取消（cancelled + 取消定时器）。
   - 超时回调：5 分钟（可配置）未回答自动 cancelled。
2. `config/config.yaml`：新增 `clarification: {timeout_seconds: 300}` 配置节。
3. `src/web_main.py`：`/ask` 检测澄清触发（K2：模糊词 OR 缺实体）→启动澄清状态机→返回澄清问题。

**为什么**：J3/L3 是需求确认稿确定的范围；自实现轻量状态机（不引入 LangGraph）。

**衔接**：C1 的状态机供 C2（对话流嵌入）使用。

**验证**：
- 单元测试：状态转换（pending→answered/cancelled）、超时取消、中断恢复。

### 步骤 C2：对话流嵌入（O3/P2/Q1/R2）

**改什么**：
1. `src/web_main.py`：
   - 新增对话历史表（`data/canvas.sqlite3` 新表 `conversations`：conversation_id/role/content/timestamp）。
   - `/ask` 响应新增 `messages` 字段（对话历史：系统消息+用户消息）。
   - 新增端点 `GET /admin/conversations`（会话列表）、`GET /admin/conversations/{id}/messages`（会话消息）。
2. `static/index.html`：
   - 问数页改造为对话流 UI（消息列表：系统消息/用户消息区分）。
   - 澄清问题作为系统消息嵌入，用户回答作为用户消息。
   - 会话列表 UI（侧边栏/下拉框切换会话）。
   - 消息持久化（服务端 SQLite）。

**为什么**：O3/P2 是需求确认稿确定的范围；对话流嵌入是"主动澄清"的自然交互。

**衔接**：C2 的对话流 UI 供 B 线（分析步骤回退）复用。

**验证**：
- 端点测试：会话列表/消息查询往返一致。
- 浏览器测试：对话流渲染、澄清嵌入、会话切换。

### 步骤 B1：分析步骤追踪（T1/U2/V1）

**改什么**：
1. `src/web_main.py`：
   - 步骤栈存储：`conversation_id → [{question, sql, summary, timestamp}, ...]`（默认 10 步，可配置）。
   - `/ask` 响应新增 `step_back_available` 标志 + `previous_step` 数据。
   - 新增端点 `POST /ask/step-back`（回退上一步）。
2. `static/index.html`：
   - 结果区上方加"← 上一步"按钮（`step_back_available` 时显示）。
   - 点击回退：恢复上一步的问题/SQL/结果。

**为什么**：T1/U2/V1 是需求确认稿确定的范围；分析步骤追踪支持探索式分析。

**衔接**：B1 复用 C2 的对话流 UI（步骤回退在对话流中体现）。

**验证**：
- 单元测试：步骤栈 push/pop、回退恢复。
- 浏览器测试："← 上一步"按钮显示与点击回退。

### 步骤 M2/I2/S2：评测集扩展

**改什么**：
1. `tests/eval_set.json` 扩展：
   - A 线：追问理解用例（20+ 条：显式追问/隐式追问/指代消解/比较级）。
   - C 线：澄清触发用例（20+ 条：模糊词/缺实体/不触发）。
2. `tests/unit/test_followup_understanding.py`：追问理解准确率验证（≥85%）。
3. `tests/unit/test_clarification_trigger.py`：澄清触发准确率验证（≥80%）。

**为什么**：I2/S2 轻量版是需求确认稿确定的验收标准（准确率量化）。

**衔接**：评测集验证 A/C 线的理解与触发准确性。

**验证**：`pytest tests/unit/test_followup_understanding.py tests/unit/test_clarification_trigger.py` 通过率达标。

## 3. 验证与验收

| 改动 | 验证方式 | 验收标准 |
|---|---|---|
| A1 多轮上下文 | 单元测试 | N 轮历史正确、摘要/实体提取正确 |
| A2 指代消解 | 单元测试 | 代词/省略句/比较级消解正确、降级不阻断 |
| A3 追问意图 | 单元测试 | 显式/隐式识别、意图分类正确 |
| C1 澄清状态机 | 单元测试 | 状态转换/超时取消/中断恢复正确 |
| C2 对话流嵌入 | 端点测试 + 浏览器测试 | 对话流渲染/澄清嵌入/会话切换正确 |
| B1 分析步骤 | 单元测试 + 浏览器测试 | 步骤栈/回退按钮/状态恢复正确 |
| M2/I2/S2 评测集 | pytest | 追问理解 ≥85%、澄清触发 ≥80% |

**上游验收标准映射**：
- A 线 I1+I2 → A1/A2/A3 单元测试 + 追问理解评测
- C 线 S1+S2 → C1/C2 测试 + 澄清触发评测
- B 线 W1 → B1 测试

## 4. 风险、兼容性与假设

**最可能失败的位置**：
1. **A2 指代消解准确率**：省略句补全/比较级解析规则复杂，可能误判。*缓解*：降级为原问题（不阻断）+ 评测集验证。
2. **C2 对话流 UI 改造**：问数页布局重构影响面大（现有结果区/洞察区/图表区）。*缓解*：渐进式改造（先加消息列表，保留现有区域）。
3. **C1 超时取消**：`threading.Timer` 在 FastAPI 异步环境可能不可靠。*缓解*：用 `asyncio.sleep` + 任务取消替代。

**兼容性影响**：
- `_conversation_context` 值结构扩展（dict → list），旧数据需迁移或兼容。
- `/ask` 响应新增字段（messages/step_back_available），前端需适配。
- 问数页布局改造（对话流），现有用户习惯可能变化。

**回滚思路**：
- A1/A2/A3/C1/C2/B1 各自独立 commit，可单独回滚。
- 前端改动集中在 index.html，回滚只需还原该文件。

**默认假设（承接需求确认稿）**：
- 假设 1：自实现轻量状态机足以支撑 L3。*状态*：沿用（C1 实施时验证）。
- 假设 2：SQLite 复用 C1 策略适合对话历史存储。*状态*：沿用（C2 实施时验证）。
- 假设 3：N=10 轮上下文 + 10 步分析栈是合理默认值。*状态*：沿用（A1/B1 实施时可调）。
- 假设 4：O3 对话流嵌入与现有问数页 UI 兼容。*状态*：待验证（C2 实施时确认，不兼容则渐进式改造）。

**新增假设（实施中由助手决策，X2 授权）**：
- 假设 5：A2 指代消解用规则引擎（正则+关键词），不用 LLM。*错误时影响*：需引入 LLM 消解（+1 天）。
- 假设 6：C1 超时取消用 `asyncio.sleep` + 任务取消（非 `threading.Timer`）。*错误时影响*：需换回 Timer（+0.5 天）。
- 假设 7：C2 对话流 UI 渐进式改造（先加消息列表，保留现有区域）。*错误时影响*：需完全重构问数页（+2 天）。
