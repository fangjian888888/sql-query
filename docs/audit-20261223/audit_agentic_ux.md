# sql-query Agentic & 交互能力代码审计报告

审计日期：2026-12-23 · 审计范围：`/Users/fangjian/sql-query/src/` + `static/`
方法：逐文件细读 + 主链路调用关系追踪（grep 交叉验证）+ 前端交互完成度核查。

**总体判断**：这是一个「架构设计认真、单点实现尚可、但闭环普遍断链」的项目。
Agentic 五要素（多步推理/主动监控/行动触发/自进化/自主分析）每个都有独立模块且可单独运行，
但**模块之间的接线大面积缺失**：技能检索不进主链路、澄清状态机无人回答、自进化只产报告不改状态、
多个 Agentic 端点没有任何前端入口。属于「功能堆砌 + 局部精华」而非「吸收业界精华后的有机整体」。

---

## 1. 意图理解层：纯 LLM 单点门禁，误杀风险高

### 现状 + 代码证据

- `understand_intent()` 是**纯 LLM 调用**（`call_omlx`），每个 `/ask` 请求额外消耗一次 LLM 往返：
  `src/intent_understanding.py:76-135`（prompt 构造）、`src/web_main.py:1556-1558`（主链路接入）。
- **数据库背景写死为电商库**：prompt 硬编码「这是一个电商销售数据库（customers/products/...）」
  （`src/intent_understanding.py:96-104`）。而 `config/config.yaml:45-50` 配置了 `supplier_db` 数据源——
  供应商类问题（采购单、供应商评估）会被这个 prompt 判为 out_of_scope，**误杀是结构性的**。
  外部数据源（external）倒是绕过了意图层（`web_main.py:1558` 三元判断），但 config 内多数据源没有豁免。
- **fail-closed 方向反了**：LLM 调用异常时返回 `answerable=False`（`src/intent_understanding.py:138-148`）。
  注释称「避免模型故障导致无约束 SQL 生成」，但实际效果是 **oMLX 一挂，全部问数瘫痪**——
  把可用性问题当成了安全问题。SQL 生成层本身有 sqlglot 只读 AST 校验（`sql_policy.py`）兜底，
  意图层 fail-closed 的「安全」收益几乎为零。
- 追问检测/意图分类是规则（`detect_followup` `intent_understanding.py:20-47`、
  `classify_followup_intent` `:50-73`），但分类结果 `followup_intent` **只回传前端展示，不参与任何处理分支**
  （`web_main.py:1630-1632` 赋值后仅在响应里透传）——注释声称「意图分类触发不同处理策略」，实际没有策略分派。
- 缓存命中路径在意图层**之前**返回（`web_main.py:1541-1570`），重复问题跳过意图判定——行为不一致但影响小。

### 业界对照

- **ThoughtSpot Spotter / Databricks Genie**：意图处理靠语义层（verified assets、trusted metrics）做约束，
  LLM 只做「问题→语义对象」的映射，不做「可回答性」的一票否决门禁。可回答性判断错了用户能立刻看到 SQL 并纠正。
- 本项目把「可回答性」做成前置硬门禁且 fail-closed，是**比业界更激进但更脆弱**的设计。

### 结论：⚠️

规则+LLM 混合的骨架是对的，但（a）背景 prompt 写死电商库导致多数据源误杀；（b）fail-closed 把 LLM 故障放大成全站不可用；（c）意图分类结果无消费方，是装饰性字段。

---

## 2. 指代消解：规则引擎三类模式，比较级只改文本不取数

### 现状 + 代码证据

- 规则引擎覆盖三类（`src/coreference.py`）：
  - 代词（它/这个/那个/上述/该/此 → 上轮最后一个业务实体）：`:33-53`，`replace(pronoun, target, 1)` **只替换首个出现**；
  - 省略句（「各门店的呢？」→ 补全固定谓语「的销售额是多少」）：`:56-68`，`_DEFAULT_PREDICATE` 写死销售额（`:30`）——问「各门店的订单数呢？」会被补成销售额；
  - 比较级（「比上月增长多少」）：`:71-90`。
- **比较级是纯文本改写，不跨轮取数**：`resolve_comparison` 只是在问题尾部追加
  `（比较对象：上轮结果 {summary}）`（`coreference.py:88`）。而 `summary` 来自 `_extract_result_summary`
  （`web_main.py:300-317`），多行结果时就是 **「N 行记录」**——LLM 拿到「比较对象：上轮结果 2 行记录」毫无信息量。
  真正的跨轮对比完全依赖 LLM 自己读 prompt 里的 3 轮历史（`sql_generation.py:340-355`）重新生成 SQL，
  消解层没有把上轮的**数值/SQL/时间范围**结构化地喂进去。
- **消解错了没有兜底**：`resolve_reference` 返回 `(resolved, actions)`（`coreference.py:93-125`），
  无置信度、无验证、无「消解结果回显给用户确认」的交互。前端只在响应里透传 `reference_actions`
  （`web_main.py:1804-1806`），index.html **根本不渲染这个字段**（grep 无 `reference_actions`）。
- 消解失败降级为原问题（设计合理），但「降级」和「消解成功」在用户侧不可区分。

### 业界对照

- LLM-based coreference（Spotter/Genie 的多轮改写）会把历史轮次的**结构化槽位**（指标、维度、时间、过滤）
  带入下一轮，而不是拼字符串。本项目 A1 历史里明明存了 `entities`/`sql`/`summary`
  （`web_main.py:1750-1758`），消解层却只用了 `entities[-1]` 和 `summary` 字符串——**数据在手里没用对**。
- 规则引擎的取舍本身合理（零延迟、可测试），但当前实现停留在「改写问题文本」，没有发挥规则引擎
  「能精确注入槽位」的优势。

### 结论：⚠️

代词/省略句消解可用但覆盖窄（默认谓语写死、只替换首个）；比较级消解是**伪消解**——只改文本，
「比上月增长多少」能否算对全看 LLM 心情。消解错误无兜底、前端不可见。

---

## 3. 澄清机制：触发激进 + 状态机死链 + 选项按钮死循环（最严重的断链）

### 现状 + 代码证据

- **触发条件**：模糊词（最近/当前/增长/下降/最好/最多/环比/同比）OR 缺关键实体
  （`src/clarification.py:24-32`）。缺实体即触发——「退款率是多少」「客单价多少」这类
  无时间/区域/门店/品类的简单指标问题**全部触发澄清**（只有「总/合计/全部」等聚合词豁免，`:62-66`）。
  前端永远带 `conversation_id`（`index.html` ask() 固定传），所以 Web 用户几乎每问必澄清。
  好在澄清是**非阻塞**的（查询照常执行，`web_main.py:1579-1613` 之后继续走主链路），
  但「每问都弹澄清」本身就是骚扰——比 Spotter 的按需澄清激进一个数量级。
- **选项是硬编码枚举**，不来自数据库真实枚举值：时间选项 `["最近 7 天","最近 30 天","本月","上月","今年"]`
  （`clarification.py:57`）、维度选项 `["按门店","按区域",...]`（`:67`）。用户数据里没有「华东区」也照样给。
- **状态机是死链（三重断点）**：
  1. `sm.answer()` **全项目零调用**（grep 证实只有 clarification_state.py 自己的 docstring 提到）——
     没有任何端点接收「用户回答了澄清」这个事件；
  2. `/ask` 是同步端点，`asyncio.run(sm.start(...))`（`web_main.py:1599`）会在 start 返回后
     **取消所有未完成任务**——`sm.start` 里 `asyncio.create_task(self._timeout_after(...))`
     （`clarification_state.py:87`）创建的超时定时器**立即被杀**，300 秒超时永不生效；
  3. 状态永远停在 `pending` → `is_pending()` 永远为 True（`web_main.py:1586`）→
     **同一会话第一次澄清之后，后续所有澄清都被「不重复启动」逻辑吞掉**。
     即：每个会话生命周期内澄清只可能出现一次。`cleanup()` 也零调用，`_states` 字典泄漏。
- **前端选项按钮是死循环**：index.html 的澄清选项按钮点击后只是把选项文本填进输入框再 `ask()`
  （`index.html` renderConversationStream 内 `clarify-option-btn` 绑定）。点「最近 30 天」→
  新问题含模糊词「最近」且无年份 → `detect_clarification_trigger` **再次命中同一澄清**
  （「最近 30 天」也不匹配任何 `_ENTITY_PATTERNS`，「天」不在粒度词表里，`clarification.py:26-32`）
  → 用户被反复问同一个问题。
- IMPLEMENTATION_STATUS.md 自己承认：「前端澄清交互尚未实现」（第 4 条未完成项）——代码里的按钮是半成品。

### 业界对照

- Spotter/Genie：澄清发生在**语义歧义无法消解时**（同名指标多口径、缺必填过滤），选项来自语义层真实枚举，
  且回答会**回填槽位重新执行**。本项目澄清既不回填槽位（回答=重新提问），选项也不来自数据。

### 结论：❌

触发太激进（缺实体即问）、选项是摆设、状态机三个断点（answer 无调用 / 超时任务被 asyncio.run 杀死 /
pending 永驻吞掉后续澄清）、前端按钮造成重复澄清循环。这是全项目**设计意图最好、落地断得最彻底**的功能。

---

## 4. 多轮上下文：内存态、3 轮硬截断、规则摘要（非 LLM 摘要）

### 现状 + 代码证据

- 历史存内存 dict `_conversation_context`（`web_main.py:1526`），**重启即丢**。
  对话消息持久化到了 SQLite（`conversations` 表，`web_main.py:2205-2213`），步骤栈也持久化了
  （`step_stack` 表，`:2160-2168`），**唯独消解/生成要用的上下文没有持久化**——重启后多轮能力静默降级。
- 注入 prompt：取最近 **3 轮**（`sql_generation.py:345` `recent = history[-3:]`），每轮拼
  问题+SQL+摘要+实体（`:346-355`）。会话级存 10 轮（`_conversation_max_turns`，`web_main.py:262-269`），
  但 prompt 只用 3 轮——存储与使用不一致（可接受，但没解释）。
- **token 膨胀无控制**：历史里的 `sql` 字段原样拼入 prompt，没有长度截断；一条 500 字的 SQL × 3 轮
  加上全量 schema，prompt 可以轻松膨胀数倍。没有 token 预算计算。
- **摘要是规则提取不是 LLM 摘要**：`_extract_result_summary`（`web_main.py:300-317`）——
  单行取聚合字段值，多行就是「N 行记录」。声称的「摘要机制」实为字符串模板，多行场景信息量为零
  （这也是第 2 节比较级消解失效的根因）。

### 业界对照

- ChatGPT 式产品：滑动窗口 + 摘要压缩（summarization）是标配；BI 产品（Genie）则把历史转成结构化槽位。
  本项目两者皆无，只有「最近 3 轮原文拼接」。

### 结论：⚠️

能用，但（a）重启丢上下文；（b）无 token 预算；（c）摘要是假摘要。属于「多轮对话」的及格线实现。

---

## 5. 主动监控：阈值+环比基线，无统计异常检测、无归因；webhook 推送是真的

### 现状 + 代码证据

- 异常检测算法只有三种：`gt` / `lt` 固定阈值 + `pct_change` 环比（`src/monitoring.py:110-190`）。
  环比基线 = **同监控上一次检查值**（`_latest_check_value`，`:96-104`），不是「上月同期」——
  每小时检查的监控，「环比」实际是「比上一小时」，语义与用户预期的同比/环比不符。
  首次检查只建基线不告警、除零保护，这些细节做得对（`:150-160`）。
- **无统计异常检测**：没有 z-score / ETS / 季节性分解，阈值全靠用户手填（`/monitor/create`，
  `web_main.py:1965-1990`）。
- 调度器是真的：daemon 线程 + tick 轮询 + `is_due` 纯函数 + 冷却防双触发
  （`src/scheduler.py:24-36, 50-73`；`monitoring.py:215-224` `_in_cooldown`），startup 接线
  （`web_main.py:158-166`）。fail-safe 处理（单条失败不中断循环）到位。
- **推送是真的**：`notify_alert` → webhook POST（`src/notify.py:41-47`），未配置则 log 兜底（`:44-45`）；
  行动通知 handler 可插拔注册（`notify.py:50-64`，`web_main.py:150-156`）。
  但 **owner 字段只记录不路由**——所有告警推同一个 webhook，没有「推给负责人」的按人分发
  （Sigma Agents 的核心卖点之一）。
- 告警只能查（`/monitor/alerts`，`web_main.py:2010-2016`），**前端零入口**（grep 证实三个 html 都不调 /monitor）。

### 业界对照

- **Tableau Pulse**：指标级自动异常检测（统计基线）+ 自动归因（哪个维度驱动了变化）+ 自然语言叙述 + 按订阅推送。
  本项目 = Pulse 的「定时跑 SQL + 比阈值」骨架，缺检测智能、缺归因、缺叙述、缺按人推送、缺 UI。

### 结论：⚠️

工程骨架（调度/冷却/fail-safe/webhook）扎实，是五个 Agentic 模块里**工程质量最高**的；
但分析智能停留在阈值比较，与 Pulse 差「automated insights」的整个上半层。

---

## 6. 自进化闭环：反馈→候选→审批通了，审批→复用断了（环没闭上）

### 现状 + 代码证据

- 反馈→候选 ✅：`/feedback` → `learn_from_feedback`（`web_main.py:690-700`；`skill_learning.py:68-95`），
  反馈只产生 `candidate`，防污染设计正确。
- 候选→审批 ✅（API 层）：`/admin/skills/candidates`、`/admin/skills/{id}/approve|reject`
  （`web_main.py:497-533`；`skill_learning.py:167-197`），且注释坦承修过「88 个点赞技能死在候选区」的断点。
  **但 admin.html 里 grep "skill" 计数为 0——审批 API 没有任何管理界面**，只能 curl。
- **审批→复用 ❌（环的最后一米断裂）**：`retrieve_skills`（`skill_learning.py:114-150`）
  全项目**零调用**（grep 证实只在自己文件的 `__main__` 里出现）。/ask 主链路、
  `generate_sql_with_knowledge`、governed 路径都不检索技能库——**approved 技能永远不会被复用**，
  审批通过也只是换个状态躺着。自进化的「进化」没有作用于生成质量的路径。
- `self_evolve()`（`src/self_evolve.py:105-135`）：三步 workflow 产出的 `optimizations`
  （mark_for_improvement / promote_to_core，`:60-85`）**只是报告里的字典列表，没有任何执行器**——
  不改技能状态、不写知识库、不触发任何动作。「Meta-Harness」实为「Meta-Report」。
- `autonomous_analysis.py`：仅 `/admin/autonomous-report` 手动触发（`web_main.py:550-557`），
  无调度、无主链路接入；洞察 SQL **写死电商 schema**（`autonomous_analysis.py:38-46, 52-56, 62-66`
  硬编码 orders/refunds/stores），换数据源即失效。
- 对照项：`verified_query_retrieval.py` 明确注释「暂不在在线路径复用」（`web_main.py:1653-1655`）——
  至少是**诚实的**未接线。

### 业界对照

- **Genie trusted assets / feedback loop**：用户纠正 → 沉淀为 verified answer/asset → **下次同类问题直接命中**，
  闭环的「复用」是自动的。本项目复用环节整个缺失，且技能检索用 2-gram 覆盖率匹配（`skill_learning.py:100-112`），
  即使接上也弱于向量检索（代码注释自己承认「L5 进化方向：向量检索」）。

### 结论：❌

链路前三环（反馈→候选→审批）真实存在且设计谨慎，但第四环（复用）零接线、自进化无执行器、
自主分析是手动+硬编码——「自进化」目前是**只进不出的日志系统**。

---

## 7. 图表推荐：融合逻辑有真实漏洞；12 种图表实际可用 3-4 种

### 现状 + 代码证据

- 后端推荐只产出 **line / pie / bar** 三种（`src/chart_recommendation.py:283-296` 数据形态判定 +
  `:299-340` 双信号融合）。H1（全量扫描、NULL 率、基数、时序单调性）+ H2（意图关键词优先级）的融合
  规则写得比多数开源实现认真，冲突消解有注释有理由（`:299-338`）。
- **真实漏洞：未排序时序 → 饼图**。`is_time_series` 要求时间字段值**单调有序**（`:167-173`
  `parsed == sorted_parsed or parsed == sorted_parsed[::-1]`）。SQL 结果未按时间排序时
  （很常见），时序检测失败 → 落入「2 列低基数 → pie」分支（`:286-288`）——
  「每月销售额」若返回 6 个月且未排序、月份基数 ≤8，**时间序列被推荐成饼图**。
  融合层「时序优先 line」的保护（`:305-309`）依赖同一个坏掉的检测。
- 前端下拉框提供 **12 种图表**（`index.html` chart-type-select），但：
  - 后端只会推荐 3 种，其余全靠用户手选；
  - `CHART_TYPE_ADAPTERS`（index.html）里 radar/heatmap/treemap/sankey 的 build 是**语义错误的简化**——
    sankey 把所有节点连到一个叫「值」的单一目标（`links: x.map(... target: '值' ...)`），
    不是流向图；radar 把类别轴当指标轴；heatmap 压成单行。这些是「能画出来」不是「画得对」。
  - gauge 需要单值，但数据管道只传 xy 双字段（`needs: 'single_value'` 的适配器实际拿到的还是 x/y 数组）。
- 数据需求满足率：line/bar/pie/area/funnel 5 种对 xy 数据真实可用；scatter 需双数值列（少）；
  其余 6 种是装饰。

### 业界对照

- SpotterViz / Pulse 的图表推荐基于**角色标注**（时间角色/维度角色/度量角色）而非形态猜测，
  且推荐结果可解释。本项目的「reason」字段（`:341-352`）做到了可解释，这点值得肯定。

### 结论：⚠️

核心三图的融合逻辑是认真做的（✅ 部分），但时序检测的单调性假设是硬伤，
前端 12 图里 8 种是半成品装饰。

---

## 8. 行动触发 writeback：fail-safe 是真的，但闭环没有下半段

### 现状 + 代码证据

- **fail-safe 属实**：`trigger_action` 中 writeback 分支只落库存档，
  `execution_note = "写回 SQL 仅存档，需人工放行后执行，agent 不自动写库"`（`src/actions.py:236-238`）；
  全文件无任何 `execute_sql` 写调用；行动类型/状态双白名单（`:33-36`）；SQLite WAL + 旧 JSON 迁移（`:57-130`）。
  这是全项目**安全设计最诚实**的模块。
- 但「人工放行后另行执行」的**执行器不存在**：`set_action_status`（`actions.py:264-278`）只改状态字符串，
  没有任何端点会把 approved 的 writeback SQL 真正执行；`/actions/trigger` 也没有对应的放行端点。
- 前端只有 notify/approve 两个按钮（`index.html` renderAgenticActions），**writeback 无 UI 入口**；
  approve 触发后也只是 `execution_note="待人工审批"`（`actions.py:233-234`），没有审批队列消费方。
- 行动记录无认证依赖声明（靠 middleware 兜底，`web_main.py:100-107`），target/reason 由前端写死
  「销售团队 / Agentic 行动触发」（index.html triggerAction）——演示痕迹重。

### 业界对照

- Looker Actions / Sigma：action 有完整的「触发→审批→执行→回执」状态机和本地执行器。
  本项目做到了「触发+存档+不自动写」，缺「审批→执行」后半段。

### 结论：⚠️

「LLM 链路写操作必须人工确认」的 fail-safe **实现为真**（✅），但整个行动闭环是「只存档不执行」的
单向记录本，approve/writeback 都没有消费方。

---

## 9. 前端完成度：对话流可用，澄清/角色/数据源三处半成品，Agentic 端点大面积无 UI

### 现状 + 代码证据

**真实可用的部分**（✅）：
- 对话流（C2）：消息渲染、会话切换、历史加载（`index.html` renderConversationStream /
  switchConversation / loadConversations），后端持久化齐全（`web_main.py:2205-2260`）。
- 图表交互：类型切换、导出 PNG、复制图片/数据、存入 Canvas（index.html A3/A4 段），ECharts 自定义主题。
- 报表工作区（report-renderer.js + report.css）：8 种布局、排序/搜索/分页，后端 LLM 规划异步回填
  （`web_main.py:47-70` `_build_report` + `/reports/{id}` 轮询）——这条链路是完整闭环。
- 反馈按钮、step-back（B1，SQLite 持久化，`web_main.py:2130-2155`）。

**半成品 / 断点**（⚠️/❌）：
- **澄清按钮**：只填输入框重新提问（见第 3 节），不回填状态机，造成重复澄清循环。
- **角色选择器是陷阱**：下拉可选 business，但 ask() 请求体**不传 user_context**
  （index.html ask() body 只有 question/role/conversation_id）→ business 角色必 403
  「business role requires store_id or region」（`web_main.py:1573-1577`）。UI 给了用户一个必错的选项。
- **数据源下拉是只读展示**：点击展开但「不可选择」（index.html 注释自认），/ask 永远用默认数据源——
  多数据源能力在 Web UI 上不可达（只能 API 传参）。
- **Agentic 端点零 UI**：`/ask-multi`（多步推理）、`/forecast`、`/whatif`、`/monitor/*`、
  `/admin/self-evolve`、`/admin/autonomous-report`、`/admin/skills/*` 在三个 html 中 grep 均无调用。
  用户能看到的 Agentic 功能只有：KPI 下钻按钮 + notify/approve 按钮（且 target 写死）。
- **canvas.html 的 mock 兜底**：MOCK_DATA（`:365`）+ 查询失败自动切示例数据（`:1021-1024`），
  有「● 示例数据 / ● 实时数据」状态标识（`:863-864`）——设计上是诚实的降级，但默认仪表盘 6 张卡
  全部预置 mock_data（`:1164-1195`），首次打开看到的全是假数据。
- 助手消息内容只有「SQL: ... + N 行结果」（index.html ask()），**查询结果不进对话流**——
  切换会话后历史只剩 SQL 文本，对话体验退化为日志。

### 结论：⚠️

主问数链路（提问→SQL→图表→报表→反馈）是真实可用的完整产品；
但「Agentic」的前端呈现集中在下钻/行动两个按钮，其余 Agentic 能力全部停留在 API 层。

---

## 10. 死代码 / 未接线清单（grep 交叉验证）

| 模块/函数 | 状态 | 证据 |
|---|---|---|
| `skill_learning.retrieve_skills` | ❌ 零调用，技能复用断链 | grep 全 src/ 仅 skill_learning.py 自身 |
| `clarification_state.answer / cleanup` | ❌ 零调用，状态机死链 | grep 仅 docstring |
| `clarification_state._timeout_after` | ❌ 被 asyncio.run 取消，超时永不生效 | web_main.py:1599 + clarification_state.py:87 |
| `self_evolve.optimize_skills` 产出动作 | ❌ 无执行器，只进报告 | self_evolve.py:60-85 |
| `autonomous_analysis` | ⚠️ 仅手动 API，SQL 写死电商 schema | web_main.py:550-557；autonomous_analysis.py:38-66 |
| `/ask-multi` 多步推理 | ⚠️ API-only，无前端入口 | grep static/ 无调用 |
| `/forecast` `/whatif` `/monitor/*` `/drill`(部分) | ⚠️ API-only（drill 有按钮） | grep static/ |
| `verified_query_retrieval` | ⚠️ 明确注释暂不启用（诚实） | web_main.py:1653-1655 |
| `reasoning_trace.verify/audit` | ⚠️ 仅 admin API，无 UI | web_main.py:562-580 |
| `followup_intent` 分类结果 | ❌ 透传展示，无处理分支 | web_main.py:1630-1632 |
| `monitor.owner` 字段 | ❌ 只记录，推送不按人路由 | monitoring.py:150-190；notify.py:41-47 |
| `_conversation_context` | ⚠️ 内存态，重启丢（消息/步骤栈却持久化了） | web_main.py:1526 |

真正被主链路完整调用的 Agentic 模块只有：**monitoring+scheduler+notify**（后台自动）、
**actions**（手动按钮）、**coreference/clarification**（部分接线）、**chart_recommendation**（完整）。

---

## 改进建议 Top 10（按性价比排序）

| # | 建议 | 成本 | 收益 | 落点 |
|---|------|------|------|------|
| 1 | **修澄清状态机死链**：加 `/ask/clarify-answer` 端点调 `sm.answer()`；`sm.start` 改同步注册（去掉 asyncio.run 包异步任务，超时改惰性判断 `started_at+timeout`）；前端选项按钮改为「选项+原问题」组合提交并回填槽位 | 低 | 极高（把最完整的设计变成真功能） | web_main.py:1579-1613, clarification_state.py, index.html |
| 2 | **把 `retrieve_skills` 接入 /ask 主链路**：approved 技能以 few-shot 样例注入 SQL prompt（限 top-2、截断 SQL），打通「反馈→审批→复用」最后一米 | 低 | 极高（自进化闭环成立） | web_main.py /ask、sql_generation.py |
| 3 | **admin.html 补技能审批 UI**：API 全齐（candidates/approve/reject），只差一个列表+两个按钮的页面 | 低 | 高（审批从 curl 变成可用） | static/admin.html |
| 4 | **意图层去单点化**：背景 prompt 按数据源动态生成（读 semantic model 的表清单）；LLM 异常改 fail-open + `intent_degraded` 标记（安全交给 sqlglot AST 层） | 低 | 高（消除全站单点 + 多数据源误杀） | intent_understanding.py:96-148 |
| 5 | **会话上下文持久化**：`_conversation_context` 落 SQLite（复用 step_stack 模式），重启后多轮/消解不降级 | 低 | 中高 | web_main.py:1526, 1750-1764 |
| 6 | **比较级消解真取数**：消解时把上轮 `summary` 升级为结构化值（数值+时间范围），注入「上轮结果：X（2025-11）」而非「N 行记录」；`_extract_result_summary` 多行场景提取首行聚合值 | 中 | 高（「比上月增长多少」从碰运气变可靠） | coreference.py:71-90, web_main.py:300-317 |
| 7 | **澄清触发降噪**：缺实体不再一律触发——仅当问题含比较/趋势/归因意图词且缺时间时才澄清；选项从语义模型/DB 枚举动态生成 | 低 | 中高（从骚扰变有用） | clarification.py:35-70 |
| 8 | **图表时序检测修复**：`is_time_series` 改为「时间字段可解析率 ≥80% 即视为时序」（去掉单调性要求，排序交给渲染层）；前端图表下拉收敛到后端真实支持的类型+数据需求校验 | 低 | 中（消灭时序→饼图硬伤） | chart_recommendation.py:167-173, index.html |
| 9 | **business 角色补 user_context 入口**：前端角色切 business 时弹出 store_id/region 输入（或登录时绑定默认范围），消除必 403 的陷阱选项 | 低 | 中 | index.html ask(), web_main.py:1573 |
| 10 | **监控/预测/whatif 补最小 UI 或明确降级**：index.html 加「监控」标签页（列表+手动检查+告警流，API 全齐）；owner 路由到 per-owner webhook；prompt 历史注入加 token 预算截断 | 中 | 中（Agentic 能力从 API 触达用户） | static/, monitoring.py, sql_generation.py:345 |

---

## 附：一句话总评

> 这个代码库的每个 Agentic 模块单独看都有「认真设计」的痕迹（fail-safe、白名单、降级、可解释），
> 但把它们连成「Agentic Analytics」的线——澄清回答回填、技能复用注入、审批执行闭环、告警按人推送——
> **一根都没接上**。当前状态是 8 个优秀零件 + 0 条传动轴；Top 1-3 建议合计约 2-3 天工作量，
> 就能让「自进化」「澄清」「审批」三个核心叙事从 PPT 变成真的。
