# ChatBI / NL2SQL / Agentic Analytics 核心最佳实践调研报告

> 调研日期：2026-12-23 · 方法：官方文档全文抓取（ThoughtSpot / Databricks / Snowflake / Wren AI / vanna / Tableau / Cube）+ 多角度网络检索（Tavily 本地网关，23 组查询）
> 用途：审计一个开源 ChatBI 项目（1.2 万行 Python、单管理员、SQLite+YAML+Chroma、本地 LLM）是否真正吸收了业界精华机制
> 检索说明：Exa 无额度，全部走 Tavily 本地网关 + 官方文档直抓；所有关键机制均有一手文档佐证，营销类论断已单独标注置信度

---

## 0. 执行摘要（一页看懂）

业界所有成功产品收敛到同一个架构共识：

**「LLM 直写 SQL」是原型，不是产品。产品的本质是把自然语言翻译到一个受治理的中间表示（语义层 / search token / semantic model），再确定性地编译成 SQL。**

准确率不是靠换更强的模型得来的，而是靠四层工程机制：

1. **语义层**（指标口径、join 路径、同义词、列描述）——消灭口径漂移
2. **验证资产库**（verified query / trusted asset / reference question）——高频问题走确定性路径
3. **反馈闭环**（thumbs up/down → 人工审核 → 沉淀为资产 + benchmark 回归）——准确率随使用单调上升
4. **评测体系**（benchmark 问题集 + LLM judge + 结果级比对）——让「准确率」可度量、可回归

Databricks 官方数据点：加 ontology/语义上下文后业务问题准确率从 ~50% 提到 80%+；Genie One 内部 28 题 benchmark 首答正确率 84.5%。Snowflake 宣称 Cortex Analyst 比单发 SQL 生成准确率高约 2 倍。这些提升全部来自上下文工程，不是模型升级。

---

## 1. ThoughtSpot Spotter / Spotter Model

### 精华机制清单

1. **Search tokens 而非裸 SQL**：Spotter 把自然语言编译成受治理的 search token（可追溯、可审计的中间查询表示），再由平台确定性编译成 SQL。为什么有效：搜索 token 空间远小于 SQL 空间，LLM 出错面大幅收窄，且每次运行编译出相同 SQL（"returns the same number every time"），可审计可复现。
2. **语义模型即护栏（model as guardrail）**：agent 只能在建模过的 semantic model 内工作，不能绕过模型直查底表。为什么有效：口径、join、聚合方式由数据团队一次性定义，杜绝「同一个指标每次算法不同」。
3. **四层知识分离**：instructions（agent 行为，Org 级 system prompt）/ AI context + synonyms（列含义）/ memory（业务规则与解题步骤）/ data model metadata（结构元数据），各有明确归属和优先级（instructions > memory > 默认）。为什么有效：职责分离让知识可维护、可冲突检测（保存时 UI 会标记与基础 prompt 的冲突）。
4. **Memory 双格式沉淀**：对话中的纠正自动存为 **Rules**（"Revenue always excludes returns"）和 **Recipes**（分步解题流程：过滤哪些列、用哪个公式、按什么分组），下次相关问题自动套用，且聊天中显示 "Memory updated" 卡片让用户可见可控。为什么有效：把一次性纠错变成永久资产，用户能看见系统学到了什么，建立信任。
5. **Coaching 工作流（reference questions + business terms）**：管理员按「目标用户 → 问题组 → 逐题纠正」流程教练系统；纠正时把业务术语映射到带过滤条件的 search token（如 revenue = status=booked）；复杂指标拆成简单公式组合让 LLM 更好泛化。为什么有效：以真实用户问题为锚点做针对性训练，而非盲目灌元数据。
6. **AI Context 自动生成 + 人工审校**：基于列名、描述、索引值自动生成列级 AI 提示（消歧、优先级、值解释），人工可改写；26.9 起建模型时自动生成。为什么有效：降低语义标注的人力成本，同时保留人工把关。
7. **索引 = 值级 grounding**：对属性列建索引让 LLM 看到真实值样本，把用户口语（"Florida"）映射到库内值（'FL'）；PII 列强制不索引，重叠值列避免多列同索引。为什么有效：值映射错误是 NL2SQL 高频错误源，值样本是最低成本的消歧手段。
8. **模型瘦身硬规则**：模型 <50 列、宽表优于长表（拒绝 metric/value 竖表）、列名避免相似/缩写/与搜索关键词冲突、日期列尽量少、列描述 ≤400 字符。为什么有效：列选择错误是 agent 最大错误来源之一，收窄候选空间直接提准确率。

### 常见误区（官方文档明确点名的坑）

- 列名相似（Product Line vs Product Type）或缩写（plc_date/crt_date）→ LLM 选错列
- 列名与数据类型/值不匹配（名为 weeks 的列存 "Week 1" 文本）
- 列名与系统搜索关键词重叠（列名 "Sales growth" 吃掉 growth 关键词意图）
- 多列同值且都索引（"Washington" 同时在 District 和 State）→ 无法判断查哪列
- 长表（竖表）结构 → 语义上下文稀薄
- 指令互相冲突、指令过多 → 长对话中优先级混乱（Databricks 同样警告）

### 关于「92% accuracy」的口径说明

- 官方营销页长期宣传高准确率，但**未找到 92% 的官方一手出处**（低置信度，疑为渠道转述）。
- 可核实的透明数据：ThoughtSpot 在 BIRD 公开题集（1,533 题）上报告 **82.8%**，自述用 rubric judge 代替官方 scorer、误差约 ±2 分（中置信度，第三方转述官方口径）。
- 结论：其准确率的真实来源是「语义模型 + search token + coaching/memory 闭环」，而非模型本身；引用任何百分比时注意 benchmark 口径。

### 来源

- https://docs.thoughtspot.com/cloud/latest/spotter-model （模型优化官方文档，全文抓取）
- https://docs.thoughtspot.com/cloud/latest/spotter-instructions （instructions 体系）
- https://docs.thoughtspot.com/cloud/26.10.0.cl/spotter-memory.md 等（memory/coaching/AI context，经 llms.txt 索引抓取）
- https://www.thoughtspot.com/product/conversational-analytics
- https://www.thoughtspot.com/blog/spotter-semantics
- https://zandigital.in/text-to-sql-tools-governance-compared （82.8% BIRD 口径）
- https://www.analytics8.com/blog/thoughtspot-best-practices-how-to-maximize-roi-from-thoughtspot

---

## 2. Databricks Genie（Genie Spaces / Genie Agents）

### 精华机制清单

1. **Trusted assets（可信资产）双形态**：① 参数化示例 SQL——用户问题精确命中时直接复用该 SQL 并标记 **verified answer**，用户可改参数重跑；② Unity Catalog SQL 函数——复杂逻辑封装成 UC function，Genie 按函数名和参数注释决定调用，函数体对用户不可见不可改。为什么有效：高频问题走 100% 确定性路径，复杂逻辑集中封装，两者都给用户「这个数是验证过的」信号。
2. **指令类型优先级铁律**：SQL expressions（结构化定义 KPI/filter/field，带同义词）> example SQL queries（教复杂问法怎么解）> 纯文本 instructions（最后手段，只放全局性规则）。官方明说「结构化 SQL 定义比自然语言指令更可靠、更可维护」，因为 Genie 按字面执行 SQL 而不是「理解」文字。为什么有效：把口径从「LLM 理解」变成「代码执行」。
3. **Knowledge store（200 条配额）**：agent 级表/列描述、同义词、join 关系（含基数标注 many-to-one 等）、SQL expressions（measure/filter/field 三类，各带同义词和使用说明）。为什么有效：join 基数标注直接决定 JOIN 正确性；配额制逼迫管理员保持精简。
4. **Prompt matching（值级匹配）**：format assistance（自动采样代表值帮 LLM 理解格式）+ entity matching（人工维护 ≤120 列 × 1024 个 distinct 值的字典，如 state 码表），把 "Florida" 正确映射为 'FL'；row filter/column mask 自动排除敏感列的采样。为什么有效：值映射错误是实测最高频错误之一；采样权限感知避免泄露。
5. **Benchmark 问题集 + LLM judge**：每个 agent 最多 500 道 benchmark 题，每题带 **evaluation note**（自然语言判分标准）和/或 **SQL Answer**（金标准 SQL 及其结果集）；LLM judge 按「语义正确」判 Good/Bad（容忍别名、行列序、舍入差异），judge 分析可解释、人工可 override、可一键把生成 SQL 存为新 ground truth；每次 run 留档追踪准确率随时间变化。为什么有效：把「感觉变准了」变成可回归的数值指标。
6. **反馈闭环三件套**：用户 thumbs up/down + "Fix it"（带原因重生成）+ "Request review"（转人工）；管理员在 Monitor 页看全部问答、按评分/用户过滤；**Add as instruction** 一键把（纠正后的）问答对存为示例；knowledge mining 自动分析被点赞/下载的查询，建议新的 SQL expression 和 join 关系。为什么有效：纠错成本一步到位（问答对→资产），系统主动挖知识。
7. **小步启动 + 领域专家策展**：官方建议 ≤5 张表起步（上限 50，超出的先 prejoin 成 view/metric view）、隐藏干扰列、由懂 SQL 的分析师策展、先自己当第一个用户测到可靠再放给业务用户测试。为什么有效：候选空间小 = 错误率低；策展人角色明确。
8. **澄清式提问指令模板**：结构化四要素（触发条件 + 缺失信息 + 必须动作 + 示例问法），如「用户问销售表现但没说时间范围/渠道/KPI 时，必须先反问」。为什么有效：把「何时该问」从玄学变成可执行的显式规则。
9. **配置即代码**：Declarative Automation Bundles 把 agent 配置版本化、可跨环境晋升。为什么有效：语义资产和代码同等对待。

### 常见误区

- 把 Genie 当 chatbot demo 用，不做策展（官方：uncurated = 不可信）
- 指令过多/互相冲突（100 条 instructions 上限就是为此；长对话中优先级混乱）
- 用文本指令定义本可用 SQL expression 表达的指标（口径漂移主因）
- 示例查询贪多求全（实践共识：10 条覆盖高频问法的好例子 > 50 条泛例）
- 表一股脑全塞（>50 表上限；应先 prejoin/去列/metric view 收敛）
- 忽略 UC 列注释质量（Genie 直接读 UC comments，AI 生成的描述不审就用 = 埋雷）

### 来源

- https://docs.gcp.databricks.com/en/genie-agents/tune-quality.md （全文抓取，核心机制文档）
- https://docs.gcp.databricks.com/en/genie-agents/best-practices.md （全文抓取）
- https://docs.gcp.databricks.com/en/genie-agents/monitor.md （benchmark/judge/反馈闭环，全文抓取）
- https://docs.gcp.databricks.com/en/genie-agents/set-up.md （全文抓取）
- https://www.analytics8.com/blog/databricks-genie-ontology-giving-ai-business-context （50%→80%+ 数据点）
- https://gildhq.com/research/databricks-genie-practitioner-record （84.5%/28 题口径）
- https://www.momentaanalytics.com/content/how-to-make-databricks-genie-more-accurate

---

## 3. Snowflake Cortex Analyst

### 精华机制清单

1. **Semantic model / Semantic View（YAML 语义模型）**：逻辑表、维度、事实、指标（含聚合公式）、预定义关系（join 路径）、同义词、描述、sample_values、time_dimensions。官方定位：「只给 schema 的通用 AI 做 text-to-SQL 必然失败，因为 schema 缺业务流程定义和指标口径」。为什么有效：把口径/ join/聚合公式变成声明式资产，LLM 只做选择不做发明。
2. **Verified Query Repository（VQR）**：semantic model YAML 内的 `verified_queries` 段，存 (question, sql, verified_at, verified_by) 元组；相似问题命中时直接复用/参考已验证 SQL。为什么有效：与 Genie trusted assets 同构——高频问题确定性化 + 可追溯验证人/时间。
3. **Custom instructions**：模型级自定义指令，指导 SQL 生成和问题分类（如「问 X 类问题时用 Y 表」）。为什么有效：兜住结构化资产表达不了的规则。
4. **多模型路由**：运行时自动挑选最优模型组合（Claude Sonnet 4.6/4.5、GPT-4.1、Arctic Text2SQL R1.5、Mistral+Llama 组合），并警告「不同模型结果不同，要一致结果就固定区域和配置」。为什么有效：准确率工程化到路由层；同时诚实暴露了非确定性风险。
5. **官方宣称的准确率机制**：「比 SoTA LLM 单发 text-to-SQL 准确率高约 2 倍、比市面另一 text-to-SQL 方案高 ~14%」（厂商口径，中置信度）——提升来源即上述语义模型 + VQR + 指令，而非单一模型。
6. **治理内建**：RBAC 全链路生效（生成的 SQL 在用户权限下执行）、semantic view 可跨账号共享、public/private 访问修饰符控制指标可见性、多轮对话显式传全量历史（无状态）。为什么有效：权限下推到执行层而非提示层。
7. **迭代评估工作流**：官方建议用 VQR 里的验证查询反复跑 Cortex Analyst、观察表现、迭代精化 semantic view（配套开源 Streamlit app 辅助添加验证查询）。为什么有效：语义模型本身有回归测试。
8. **建模约束显式化**：最佳实践建议从 5-10 张表起步、路由不跨 semantic view join、多对多关系用桥接表建模。为什么有效：与 ThoughtSpot/Genie 的「小步启动」同构。

### 常见误区

- 只上传 schema 不做语义模型（官方明确说这样准确率崩）
- verified query 里用底表名而非语义模型逻辑表名（文档特别警告）
- semantic view 塞太多表、跨 view join（官方 best practice 明令避免）
- 忽略 sample_values / synonyms（值映射错误高发）
- 期望多轮对话记住上一轮 SQL 结果（明确 limitation：无状态，历史全量重放，成本随轮次涨）

### 来源

- https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst （全文抓取）
- https://docs.snowflake.com/en/user-guide/views-semantic/verified-query-repository （全文抓取，YAML 规范）
- https://docs.snowflake.com/en/user-guide/views-semantic/overview
- https://www.phdata.io/blog/snowflake-cortex-analyst-semantic-model-generator-and-verified-query-repository
- https://querio.ai/articles/snowflake-semantic-layer （5-10 表、不跨 view join 等最佳实践转述）
- https://www.linkedin.com/posts/vivek-sunny-vs_... （2x 准确率厂商口径）

---

## 4. Wren AI

### 精华机制清单

1. **MDL（Modeling Definition Language）语义契约**：模型、关系、计算字段、枚举、单位、canonical table 全部写成 Git 友好的 YAML/Markdown 文件；agent 查询先过 MDL 解析（逻辑模型 → 物理表映射，未声明的列对 agent 不可见）。为什么有效：业务定义可 review、可 diff、可 PR、可 CI，「指标变更像代码变更一样被审」。
2. **五层上下文模型**（其官方框架，值得直接借用为审计清单）：Structural（表/列/键）→ Semantic（模型/指标/枚举含义）→ Business（公司口径：active customer、revenue 定义）→ Operational（批准的 join 路径、禁算清单，开发中）→ Behavioral（历史问答对、反馈、记忆，开发中）。为什么有效：明确指出「agent 失败在上下文不在智能」，且前三层是当下可落地的。
3. **执行护栏链**：schema-aware retrieval → MDL planning → dry-plan validation（先干跑验证再执行）→ row limits → value profiling → 带提示的结构化报错。为什么有效：把「自信地错」拦在执行前，报错可被 agent 自修复。
4. **知识文件化**：`knowledge/` 目录存业务定义和示例、memory 存历史成功 SQL，全部是仓库里的可审文件而非黑盒。为什么有效：知识资产可迁移、不锁厂商。
5. **MCP 优先架构**：语义层通过 MCP server 暴露给 Claude Code/Cursor 等任意外部 agent，而非绑定自家 chat UI。为什么有效：语义层成为组织级基础设施。

### 常见误区

- 「schema 即上下文」：agent 读得到表 ≠ 理解 status=4 是退款、loyalty_v3 才是团队在用的表
- 业务定义锁在某个 BI 产品里（工具会死，定义要活）
- 基于错误 SQL 的仪表盘比没有仪表盘更糟（看起来权威）

### 来源

- https://github.com/Canner/WrenAI （README 全文抓取）
- https://docs.getwren.ai/oss/concepts/what_is_context （五层上下文框架，全文抓取）
- https://docs.getwren.ai/oss/introduction
- https://www.getwren.ai/post/wren-ai-vs-vanna-the-enterprise-guide-to-choosing-a-text-to-sql-solution

---

## 5. vanna

### 精华机制清单

1. **四类训练数据入向量库**：`train(ddl=...)`（表结构）、`train(documentation=...)`（业务口径文档，如「我们定义 XYZ 为 ABC」）、`train(sql=...)`（组织常用 SQL）、`train(question=..., sql=...)`（问答对）。全部 embedding 后存 ChromaDB/Qdrant 等。为什么有效：不微调模型，纯 RAG 就能把口径和惯例注入提示。
2. **问答对是准确率第一杠杆**（官方 Training Advice 原话）：「输出准确率的首要决定因素是训练数据质量，最有价值的是已知正确的 question-SQL 对」；检索到相近的已验证 SQL 后，「即使很小的 LLM 也能通过微调 SQL 适配新问题」。为什么有效：few-shot 示例检索是本地小模型时代性价比最高的准确率手段。
3. **训练数据质量细则**：`SELECT *` 是坏示例（无上下文），要训练带具体列名的 SQL；初期用「nudge/hint」（问题里带表名）辅助。为什么有效：示例的信息密度决定检索增强效果。
4. **自纠错（self-correction）**：执行报错时把错误信息回喂 LLM 重新生成（vanna 及 DIN-SQL 一系的标准做法）。为什么有效：语法/方言错误机器可自检，不消耗人工。
5. **2.0 企业化**：用户感知权限（身份贯穿 system prompt、工具执行、SQL 过滤三层）、行级安全、审计日志、限流。为什么有效：NL2SQL 上线的真正门槛是权限而非准确率。

### 常见误区

- 只灌 DDL 不灌问答对（官方：这是准确率的最大决定因素，只做 schema RAG 效果有限）
- 训练泛化 SQL（SELECT *）
- 把 vanna 当零样本工具用（其架构完全围绕 RAG，无训练数据 = 无准确率）
- 生产环境忽略权限层（社区反馈：RAG on DDL 在生产会崩，主要崩在权限和口径）

### 来源

- https://github.com/vanna-ai/vanna （README 全文抓取）
- https://vanna.ai/docs/ 及 archive.org 存档的 Training / Training Advice 页（全文抓取，四类训练数据 + 准确率杠杆原文）
- https://querio.ai/articles/wren-ai-vs-vanna-ai-open-source-text-to-sql-compared
- https://infinisynapse.com/en/blog/vanna-ai-alternatives （生产化坑）

---

## 6. Tableau Pulse / Tableau Next

### 精华机制清单

1. **Metrics layer 先行**：一切 insight 建立在人工定义的 metric（指标定义 + 维度 + 过滤）之上，agent 不直查底表。为什么有效：口径先于智能。
2. **统计引擎产 insight，LLM 只负责措辞**：趋势、异常、维度贡献者（contributors）、离群点全部由预计算统计算法检测（descriptive/diagnostic 问题模式：trend、outlier、dimension contribution、trend change），LLM 仅做自然语言摘要。为什么有效：数字来自确定性统计，LLM 幻觉面被压缩到措辞层——这是「可信」的关键设计。
3. **预计算 insight + 引用（citation）**：Tableau Agent 回答问题时基于 pre-computed insights，每个论断带 citation 链接回 metric source，可查看参与分析的指标集。为什么有效：可溯源 = 可信任。
4. **引导式追问（guided Q&A）**：系统为每个 insight 自动生成后续问题建议，用户点击即渐进深入（不用会提问）；Ask Q&A 模式甚至不用 AI（纯预检测）。为什么有效：follow-up 建议降低用户提问门槛，同时把探索限制在安全路径内。
5. **主动推送（digest/alert）**：指标变化主动进 Slack/Teams/email digest，而非等用户来问。为什么有效：analytics 的价值在触达，不在查询。
6. **指标自助孵化**：用户可从仪表盘保存计算到 metrics layer（bootstrapping），逐步沉淀组织指标库。为什么有效：语义层冷启动路径。

### 常见误区

- 没有干净指标定义就开 AI（官方生态位：Pulse 在 pre-modeled data 上才好用）
- 让 LLM 直接算数（Tableau 的对照设计就是统计引擎算数、LLM 说话）
- 洞察无引用（不可溯源的洞察没人敢用）

### 来源

- https://help.tableau.com/current/online/en-us/pulse_insights_platform_insight_types.htm （全文抓取）
- https://help.tableau.com/current/online/en-us/pulse_ask_discover_qa.htm （全文抓取）
- https://help.tableau.com/current/online/en-us/pulse_intro.htm （全文抓取）
- https://www.salesforceben.com/salesforce-introduces-tableau-pulse-tableau-gpt-generative-ai-for-analytics
- https://www.analyticsvidhya.com/blog/2024/05/ai-features-of-tableau （metrics bootstrapping）

---

## 7. 语义层最佳实践：Cube.dev / dbt Semantic Layer / Looker

### 精华机制清单

1. **语义层 = AI 可信的前提（三家共识）**：Cube 官方原话——「直查仓库的 agent 会用你自己的数据定义出不同的指标，并绕过你的访问规则；查语义层的 agent 用你的定义，访问策略对每条查询生效」。为什么有效：权限和口径在语义层单点执行，所有消费方（BI/agent/API）继承。
2. **Semantic SQL / 受限查询语言**：Cube 让 agent 写带 `MEASURE()` 函数的 Postgres 兼容 SQL，语义层运行时先对照数据模型校验、套用访问策略，再生成仓库 SQL。为什么有效：给 agent 一个「SQL 的手感 + 语义层的约束」，比自由 SQL 安全、比 JSON DSL 灵活。
3. **Metric 定义规范（dbt MetricFlow / LookML 同构）**：metric = 名称 + 表达式/聚合 + 时间维度 + 同义词，YAML 声明式、版本控制、CI 校验；dimension/measure/entity 分离，join 路径预定义。为什么有效：指标单点定义 → 全司口径一致；Git 化 → 变更可审可回滚。
4. **Access policy 下推**：Looker access filter（Explore 级行级过滤 + user attribute）、Cube row-level security / member-level security、dbt semantic layer 继承仓库权限——全部在执行层而非提示层生效。为什么有效：提示词里的权限约束可被绕过，执行层的不能。
5. **Pre-aggregation 缓存**：Cube 在数据模型中声明 rollup 表，后台刷新存 Cube Store，查询自动匹配预聚合。为什么有效：agent 场景查询重复率高，缓存同时解决延迟和成本（本地小项目可简化为结果缓存）。
6. **AI context 作为一等公民**：Cube 数据模型有专门的 "AI context" 节点（给 agent 的提示）；Looker 靠 LookML 落地 NLQ；dbt 靠 metric 描述。为什么有效：面向人的文档和面向 AI 的提示分开写。
7. **Agent 提变更走 PR**：Cube 支持 AI agent 读数据模型、在分支上提议修改，人审后进生产。为什么有效：语义层演进有人工闸门。

### 常见误区

- 指标定义散落在各仪表盘/各 SQL 里（metric drift，AI 时代被放大）
- 权限写在 prompt 里而不是执行层
- 语义层只服务 BI 不服务 agent（口径分裂成两套）
- 无版本控制的语义定义（改了没人知道）

### 来源

- https://cube.dev/docs/product/ai-apis/llm-integration （全文抓取）
- https://cube.dev/docs/product/data-modeling/overview
- https://docs-getdbt-com.nproxy.org/docs/use-dbt-semantic-layer/dbt-sl （best practices）
- https://www.fasilytics.fr/en/what-is-looker-the-complete-guide-to-lookml-multi-source-data-joins-calculated-me
- https://kaelio.com/blog/best-ai-analytics-tool-for-preventing-metric-drift
- https://getnao.io/blog/semantic-layer-ai-agents

---

## 8. 企业级 NL2SQL 通用最佳实践

### 精华机制清单

1. **评测方法**：
   - **Execution accuracy（EX）**：生成 SQL 执行结果与金标准一致才算对——业界主指标（BIRD/Spider 均用）；**Result accuracy** 是其结果级表述。BIRD：12,751 题、95 库、37 领域，另设 **VES（Valid Efficiency Score）** 惩罚「对但慢」的全表扫描。
   - 警示：BIRD/Spider 的 gold answer 本身有错，会误导排名（多篇分析指出）；企业应建**自有 benchmark**（Databricks 模式：真实用户问题 + evaluation note + 金标准 SQL）。
   - LLM judge 按语义判分（容忍别名/顺序/舍入差）是生产可行做法（Genie 模式），但需人工可 override。
2. **Prompt 里放什么（优先级排序）**：① 已验证问答对/示例 SQL（最强）② 语义层定义（指标公式、join 路径、同义词）③ 列描述 + 代表值样本（值 grounding）④ 全量 DDL（最弱，只在无语义层时兜底）。DIN-SQL 系研究结论：schema linking + 分步分解 + 执行反馈自纠错的组合显著优于一次性生成。
3. **Schema linking**：先用检索（向量+全文混合）选出问题相关的表和列子图，再生成 SQL；「join-safe 最小子图」是学术共识（GROUND/DRL 等）。为什么有效：候选列少了，选错列的概率指数级下降。
4. **Few-shot 示例检索**：按问题相似度从问答对库检索 top-k 示例入 prompt；示例要「带具体列名、覆盖组织特有逻辑」，泛化 SQL 无效。
5. **Self-correction loop**：执行失败 → 错误信息回喂重试（1-2 轮）；结果异常（空集/全零）→ 提示检查值映射。本地小模型尤其需要，但要有轮次上限防死循环。
6. **Human-in-the-loop**：thumbs up/down → 审核队列 → 纠正后的问答对沉淀为资产（Add as instruction 模式）；用户反馈不直接改系统行为，经人工确认才入库（Genie 明确：「agent 行为不会仅因用户反馈而改变」）。为什么有效：防止恶意/错误反馈污染语义层。
7. **行级权限下推**：权限在执行层（SQL 生成时注入过滤 / 视图 / 语义层 policy）生效，绝不靠 prompt 约束；敏感列不进采样和索引（Genie 的 row filter/column mask 排除逻辑、ThoughtSpot 的 PII 不索引）。
8. **缓存策略**：验证查询命中直接复用（VQR/trusted asset 模式）；相同问题+相同语义层版本 → 结果缓存；预聚合 rollup（Cube 模式）。
9. **澄清优于瞎猜**：歧义问题显式反问（Genie 四要素模板、Wren「ambiguous 时问澄清问题」）；多轮对话要显式管理上下文（Cortex Analyst 无状态全量重放的教训）。
10. **小步启动**：所有大厂文档一致——≤5-10 张表起步、按主题分 space/agent、迭代扩。

### 常见误区（业界踩坑汇总）

- **纯 LLM 直写 SQL**：demo 惊艳、生产翻车；口径漂移、权限绕过、值映射错三大杀手
- **只喂 schema 不喂口径**：schema 缺业务流程定义，通用 AI 必然失败（Snowflake 官方语）
- **把 benchmark 分数当生产准确率**：公开 benchmark 与业务分布差异巨大，且 gold 有错
- **无评测就调优**：没有回归集，改了指令不知道是好是坏
- **反馈直接生效**：用户点踩就改行为 → 语义层被噪声污染
- **权限放 prompt**：可被绕过 = 没有权限
- **指令膨胀**：几十条指令互相冲突，长对话中全部失效

### 来源

- https://byteiota.com/gemini-sql2-text-to-sql-bird-benchmark （BIRD 口径）
- https://devoured.fyi/digest-posts/devoured-july-13-2026/data-1 （benchmark gold 错误问题）
- https://aiworkflowlab.dev/article/text-to-sql-llm-production-schema-linking-guardrails-2026 （EX+VES 双指标）
- https://arxiv.org/html/2608.26172 （DRL：join-safe 子图、行级安全中间件）
- https://tunicyberlabs.com/en/blog/text-to-sql-semantic-layer-production-2026-2
- https://vietnamscience.vjst.vn/index.php/vjste/article/download/1364/603/2926 （DIN-SQL：schema linking + NatSQL + 自纠错）
- https://www.asktable.com/en-US/blog/2026-03-05/asktable-schema-linking-hybrid-retrieval （混合检索 schema linking + 历史问答对复用）
- https://runql.com/cloud/reports/conversational-analytics-technical-leaders-benchmark-2025

---

## 9. 轻量级开源 ChatBI 平台最值得吸收的 Top 10 实践

> 场景约束：1.2 万行 Python、单管理员、SQLite + YAML + Chroma、本地 LLM。
> 排序 = 性价比（对准确率/可信度的提升 ÷ 实现成本）。全部实践均可在现有栈内实现，无需新组件。

| # | 实践 | 吸收自 | 为什么排这里 | 预估成本 |
|---|------|--------|-------------|---------|
| 1 | **验证问答对库（VQR 模式）**：YAML 存 (question, sql, verified_by, verified_at)，问题相似命中直接复用并标「已验证」；Chroma 做相似检索 | Snowflake VQR / Genie trusted assets / vanna | 单条收益最大：高频问题 100% 确定化 + 用户信任信号；实现就是一个 YAML 段 + 已有 Chroma 检索 | ~1-2 天 |
| 2 | **自建 benchmark 回归集 + 结果级判分**：50-100 道真实问题 + 金标准 SQL，跑执行结果比对（容忍列名/顺序/舍入差），每次改 prompt/语义层后回归 | Genie Benchmarks / BIRD EX 方法论 | 没有它一切优化都是盲调；单管理员场景 100 题足够 | ~2-3 天 |
| 3 | **YAML 语义层最小集**：指标（名称+SQL 表达式+同义词）、join 关系（含基数）、列描述、canonical table；prompt 注入语义层而非裸 DDL | Cortex semantic model / Genie SQL expressions / dbt | 口径漂移的根治手段；「结构化定义 > 自然语言指令」是三家厂商的一致结论 | ~3-5 天 |
| 4 | **值 grounding（sample values）**：对低基数列定期采样 distinct 值入 prompt/索引，用户口语值映射到库内值（Florida→'FL'）；PII/高基数列排除 | Genie entity matching / ThoughtSpot indexing / Cortex sample_values | 值映射错误是本地小模型最高频错误；一条 SQL + YAML 字段即可 | ~1-2 天 |
| 5 | **反馈闭环（人工闸门版）**：每条回答 thumbs up/down + 「Add as instruction」一键把纠正后的问答对存入 #1 的验证库；反馈不自动生效 | Genie feedback + knowledge mining（简化） | 让系统随使用变准的唯一通道；复用已有 UI 组件 | ~2 天 |
| 6 | **Self-correction loop（限轮次）**：SQL 执行报错 → 错误信息回喂重试 ≤2 轮；空结果 → 提示检查值/过滤条件 | DIN-SQL / vanna / Wren 结构化报错 | 本地模型语法错误率高，自纠错白捡几个点；注意死循环防护 | ~1 天 |
| 7 | **Schema linking 前置**：生成前先用 Chroma 检索出 top-k 相关表/列子图入 prompt，而非全量 schema；配合「≤10 表」的建模纪律 | 学术共识（DRL/GROUND）/ 各家「小步启动」 | 本地 LLM 上下文有限且长 prompt 掉智商，收窄候选直接提准确率 | ~2 天 |
| 8 | **澄清式提问规则**：显式四要素模板（触发条件+缺失信息+必须动作+示例问法）写入 system prompt，歧义问题先反问 | Genie clarification instructions | 零成本规则文本，避免瞎猜口径 | <0.5 天 |
| 9 | **行级权限执行层下推**：用户→过滤条件映射在 SQL 生成/执行时注入（WHERE 拼接或视图），敏感列不进采样；绝不靠 prompt | Cube access policy / Genie row filter / vanna 2.0 RLS | 单管理员场景可简化，但这是「敢给业务用」的前提 | ~2-3 天 |
| 10 | **指令治理**：全局指令限量（如 ≤20 条）、分「rigid rule / default」两级、保存时查重冲突、口径类规则一律进语义层不进指令 | ThoughtSpot instructions 体系 / Genie「文本指令是最后手段」 | 防止 prompt 膨胀导致长对话失效；纯纪律成本 | <0.5 天 |

**次优先（有余力再做）**：结果缓存（相同问题+语义层版本哈希 → 缓存结果，~1 天）；monitor 页（全部问答可查、按评分过滤，~2 天）；语义层文件 Git 化 + 变更 diff（Wren 模式，随项目天然具备）；自动 insight 推送（Tableau Pulse 模式，超出 ChatBI 范畴）。

**明确不建议吸收的**：多模型路由（本地单模型）、pre-aggregation 引擎（SQLite 场景无意义）、MCP server 生态（除非有外部 agent 需求）、自动 knowledge mining（单管理员人工闭环足够）。

---

## 10. 信息来源与口径说明

### 一手来源（全文抓取，高置信度）

| 来源 | 状态 |
|------|------|
| docs.thoughtspot.com（spotter-model / spotter-instructions / spotter-memory / coaching / ai-context，经 llms.txt 索引） | full |
| docs.gcp.databricks.com（genie-agents tune-quality / best-practices / monitor / set-up，.md 端点） | full |
| docs.snowflake.com（cortex-analyst / verified-query-repository / semantic views） | full |
| github.com/Canner/WrenAI README + docs.getwren.ai（what_is_context / introduction） | full |
| github.com/vanna-ai/vanna README + vanna.ai/docs（archive.org 存档 Training / Training Advice 页） | full |
| help.tableau.com（pulse insight types / ask-discover-qa / intro） | full |
| cube.dev/docs（llm-integration / data-modeling，含 MDX 源码解析） | full |

### 二手来源（检索摘要，中置信度，用于数据点与横向对比）

- zandigital.in（ThoughtSpot 82.8% BIRD 口径转述）、gildhq.com（Genie 84.5%/28 题）、analytics8.com（Genie ontology 50%→80%+）、runql.com（2025 四家横评）、byteiota.com / devoured.fyi（BIRD 口径与 gold 错误）、momentaanalytics.com（Genie 实践）、querio.ai（Snowflake/Wren/vanna 对比）、phdata.io（VQR 实践）

### 口径冲突与缺口声明

- **ThoughtSpot「92% accuracy」未找到官方一手出处**，可核实的最透明口径是 BIRD 82.8%（±2，rubric judge 代评）；引用时建议用后者。
- Snowflake「2x 准确率」、Databricks「84.5%」均为厂商自报口径，benchmark 不公开或为内部题集，不可与 BIRD 分数直接对比。
- 权威源覆盖：本报告以厂商官方文档为主（L1），无政府/学术组织层来源；学术侧仅引用 DIN-SQL/BIRD 相关公开分析，未做系统文献综述——对工程审计场景影响有限，如实声明。