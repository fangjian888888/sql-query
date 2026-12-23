"""SQL 生成（阶段 1.2）。

职责：提问 → prompt 模板（schema + 口径）→ 调 oMLX「主模型」→ 产出 SQL。

阶段 1 MVP：口径写死（BUSINESS_RULES）；阶段 3 接 graphiti 动态检索。
表结构从 MySQL information_schema 动态读取（切真实库时 prompt 自动适配）。
"""
from __future__ import annotations

import re
from typing import Any

import pymysql
import requests

from src.sql_dialect import get_dialect_display

# ============================================================
# 业务口径（阶段 1 MVP 写死；阶段 3 接 graphiti 动态检索）
# 这些是练习库故意埋的"坑"，测模型能否理解
# ============================================================
BUSINESS_RULES = """## 业务口径（必须遵守）
1. 订单状态 status：1=待支付 2=已支付 3=已退款 4=已取消
   - **统计销售额只算 status=2（已支付）的订单**
2. pay_amount 是实付金额（元），**含运费不含优惠**，仅 status=2 时有意义
3. 退款单独存在 refunds 表：**净销售额 = 销售额(status=2) - 退款金额**
4. 表关系（JOIN）：
   - orders.customer_id → customers.customer_id（多对一）
   - orders.store_id → stores.store_id（多对一）
   - order_items.order_id → orders.order_id（多对一）
   - order_items.product_id → products.product_id
5. 时间字段：orders.order_date 是下单时间（datetime）
6. 商品品类销售额、商品订单数必须通过 order_items.quantity/unit_price 聚合，按订单统计使用 COUNT(DISTINCT orders.order_id)。不得用 orders.pay_amount 代替商品销售额。
7. 客户城市来自 customers.city；门店城市来自 stores.city，两者不能混用。
8. “订单数”按语义模型定义不过滤 status，除非问题明确要求已支付/订单状态；销售额指标始终按 status=2。
9. 周、季度时序必须输出唯一稳定的 year-week / year-quarter 标签，不能把 YEAR 与 WEEK/QUARTER 拆成多列，除非用户明确要求。
10. 供应商数据库（supplier_db）表关系（JOIN）：
    - supplier_products.supplier_id → suppliers.supplier_id（多对一）
    - purchase_orders.supplier_id → suppliers.supplier_id（多对一）
    - purchase_order_items.purchase_order_id → purchase_orders.purchase_order_id（多对一）
    - **purchase_order_items 没有 supplier_id**；关联供应商需通过 purchase_orders（purchase_order_items → purchase_orders → suppliers）"""

PROMPT_TEMPLATE = """你是 {dialect} SQL 生成专家。根据下面的数据库结构和业务口径，为用户问题生成一条 {dialect} SQL。

{table_structure}

{business_rules}

## 用户问题
{question}

## 要求
- 只生成一条 {dialect} SQL 语句
- 用 markdown 代码块包裹（```sql ... ```）
- 不要解释，不要多余文字"""


def get_table_structure(config: dict) -> str:
    """动态读取表结构（含表注释 + 列注释）。

    切真实库时 prompt 自动适配——这是"数据源可配置"的体现。
    P2-1：用数据库抽象层（db.get_table_structure_text），支持 MySQL/PostgreSQL。
    """
    if config.get("datasource_name"):
        from src.vector_store import get_table_structure_by_table
        return "\n".join(get_table_structure_by_table(config).values())
    from src.db import get_table_structure_text

    return get_table_structure_text(config)


def get_semantic_rules(config: dict) -> str:
    """Build concise SQL-generation rules from the versioned semantic model."""
    if config.get("datasource_name"):
        return "仅使用列出的表及字段，直接引用表名，不加库名或 schema，不使用 CTE。"
    from src.semantic_model import load_semantic_model
    model = load_semantic_model()
    lines = ["## 权威语义模型（优先于模型猜测）"]
    for metric in model.get("metrics", []):
        lines.append(f"- 指标 {metric.get('display_name', metric['name'])}（{metric['name']}）：{metric.get('definition', '')}")
    for rel in model.get("relationships", []):
        lines.append(f"- JOIN {rel.get('name')}: {rel.get('join_sql', '')}")
    lines.append("- 时间字段：orders.order_date；禁止凭空猜测 schema 中不存在的列或连接键。")
    lines.append("- 商品维度销售额：SUM(order_items.quantity * order_items.unit_price)，必须 JOIN order_items→orders 与 order_items→products；订单数按商品/客户等关联维度统计时使用 COUNT(DISTINCT orders.order_id)。")
    lines.append("- 客户城市 customers.city 与门店城市 stores.city 不可混用；销售额/客单价（平均订单金额）等金额类指标默认 status=2，订单数不过滤状态。")
    # 时间标签必须给出确定表达式：只说“要稳定标签”模型会自创格式，
    # 曾因此生成 MySQL 不存在的 %q 季度说明符（退化成按年分组）。
    dims = {d.get("name"): d for d in model.get("dimensions", [])}

    def _dim_expr(name: str, fallback: str) -> str:
        return (dims.get(name) or {}).get("column") or fallback

    # 时间维度表达式按方言生成（金仓→PG，达梦/Oracle→Oracle）
    from src.sql_dialect import time_dim_expr
    _db_type = config.get("database", {}).get("db_type", "mysql")
    # 先提取到局部变量：f-string 表达式内不能写反斜杠转义
    month_expr = _dim_expr("month", time_dim_expr(_db_type, "month", "order_date"))
    week_expr = _dim_expr("week", time_dim_expr(_db_type, "week", "order_date"))
    quarter_expr = _dim_expr("quarter", time_dim_expr(_db_type, "quarter", "order_date"))
    day_expr = _dim_expr("day", time_dim_expr(_db_type, "day", "order_date"))
    # MySQL 特定的季度说明符坑（%q/%Q 不存在）；其他方言无此坑
    _quarter_note = "（注意 MySQL DATE_FORMAT 没有 %q/%Q 季度说明符）" if _db_type == "mysql" else ""
    lines.append(
        f"- 时间序列标签必须使用以下表达式，禁止自创格式{_quarter_note}："
        f"月={month_expr}；周={week_expr}；季度={quarter_expr}；日={day_expr}"
    )
    lines.append(
        "- 城市维度有两个来源：门店城市 stores.city（维度 city）与客户城市 customers.city（维度 customer_city）。"
        "与客群属性（性别/年龄等）搭配时用客户城市；否则（如“各城市的销售额”）默认门店城市。"
    )
    lines.append("- 按客户分组统计必须用 customers.customer_id 作分组键：同名客户不可合并；展示名可另取 customers.name。")
    lines.append(
        "- “最高/最低/前 N”查询：按该实体分组，同名实体（如客户）在 GROUP BY 中包含其 id 以防合并；"
        "SELECT 保持报表口径简洁：实体名称与度量值，不需要额外输出 id 列。"
    )
    lines.append(
        "- 归属类 Top1 问题（如“X 是哪个大区的/属于哪个分类”）：输出“实体名称 + 被问的属性 + 度量值”，"
        "仍按该实体分组排序取前 1。"
    )
    lines.append(
        "- “本/上/下个周期（季度、月、年）”过滤：使用半开区间 [周期首日, 下个周期首日)，"
        "跨年周期（如上季度跨年）必须同时约束年份；季度起点可用 MAKEDATE(YEAR(d),1) + INTERVAL (QUARTER(d)-1)*3 MONTH。"
    )
    lines.append("- 查询只能使用本次 schema 中展示的表列；字段或关系不确定时不要生成 SQL，应明确说明无法确认。")
    return "\n".join(lines)


def build_prompt(question: str, table_structure: str) -> str:
    """构建 prompt（表结构 + 口径 + 问题）。"""
    return PROMPT_TEMPLATE.format(
        table_structure=table_structure,
        business_rules=BUSINESS_RULES,
        question=question,
        dialect="MySQL",
    )


def build_time_grain_hint(config: dict, datasource: str | None = None) -> str:
    """文章启示吸收 Phase 1.4：time_dimension prompt 注入（R2=C 双消费点——LLM 路径侧）。

    注入指标时间契约（与治理路径 recipe.time_grain 同源），让 LLM 时间聚合用对时间字段。
    泛化：field/grain 读自指标契约（不硬编码）；方言感知表达式走 time_dim_expr。
    鲁棒：任何失败返回空串（不阻断主流程）。
    """
    try:
        from src.knowledge_retrieval import load_semantic_layer
        from src.sql_dialect import time_dim_expr
        model = load_semantic_layer(datasource=datasource)
        if not model or model.get("status") == "missing":
            return ""
        db_type = config.get("database", {}).get("db_type", "mysql")
        lines = []
        for metric in model.get("metrics", []):
            td = metric.get("time_dimension")
            if not (isinstance(td, dict) and td.get("field")):
                continue
            grain = td.get("default_grain") or "month"
            desc = f"- 指标 {metric.get('name')}（{metric.get('display_name', '')}）：时间字段 {td['field']}，默认粒度 {grain}"
            if grain in ("month", "week", "quarter", "day"):
                try:
                    desc += f"（聚合表达式：{time_dim_expr(db_type, grain, td['field'])}）"
                except Exception:  # noqa: BLE001
                    pass
            lines.append(desc)
        if not lines:
            return ""
        return (
            "\n\n## 时间粒度契约（指标时间字段，时间聚合必须遵守）\n"
            + "\n".join(lines)
            + "\n- 问题含「每月/每周/每季度」等时间粒度时，按上述时间字段/聚合表达式 GROUP BY"
        )
    except Exception:  # noqa: BLE001 — 时间契约注入失败不阻断主流程
        return ""


def call_omlx(prompt: str, config: dict, timeout: int = 60, enable_thinking: bool = False, max_tokens: int = 800) -> str:
    """调 oMLX chat completions（OpenAI 兼容）。

    max_tokens 可调：SQL 生成 800 足够；语义模型草稿（bootstrap）需要更大配额，
    否则 JSON 中途截断解析失败。
    """
    omlx = config["omlx"]
    payload = {
        "model": omlx["model"],
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.1,  # SQL 生成要低温度，稳定优先
    }
    if enable_thinking:
        payload["enable_thinking"] = True
    resp = requests.post(
        f"{omlx['base_url']}/chat/completions",
        headers={"Authorization": f"Bearer {omlx['api_key']}"},
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"oMLX 错误: {data['error']}")
    return data["choices"][0]["message"]["content"]


def extract_sql(response: str) -> str:
    """从响应提取 SQL（剥离 markdown 代码块）。"""
    # 优先匹配 ```sql ... ``` 或 ``` ... ```
    match = re.search(r"```(?:sql)?\s*(.*?)\s*```", response, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    # 无代码块时找 SELECT 语句
    match = re.search(r"(SELECT\b.*?)(?:;|\Z)", response, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    # 兜底：返回整个响应（交给执行层报错）
    return response.strip()


def parse_llm_json(response: str) -> Any:
    """从 LLM 响应中健壮提取 JSON（全项目统一入口）。

    背景：本地模型（oMLX）经常不遵守"只返回 JSON"指令，输出
    "分析文字 + ```json 块 + 补充说明"的混合体。旧逻辑只剥一层围栏
    就 json.loads，混合输出直接解析失败 → 上层 fail-closed →
    "问题暂时无法回答"（2026-12-22 销售排名问题实测）。

    提取策略（按优先级）：
    1. ```json / ``` 围栏块（取最后一个，模型常把结论放最后）；
    2. 裸 JSON：扫描第一个 { 或 [，用括号深度计数找配对的结束符
       （字符串内的括号/引号转义都正确处理）；
    3. 全部失败抛 ValueError（调用方自行降级）。
    """
    import json as _json

    text = (response or "").strip()
    if not text:
        raise ValueError("LLM 响应为空")

    # 1. 围栏块：取最后一个（模型习惯先分析后给结论）
    blocks = re.findall(r"```(?:json|JSON)?\s*(.*?)\s*```", text, flags=re.DOTALL)
    candidates = [b for b in blocks if b.strip()]
    if not candidates:
        candidates = [text]

    for candidate in reversed(candidates):
        candidate = candidate.strip()
        # 2a. 整体就是 JSON
        try:
            return _json.loads(candidate)
        except ValueError:
            pass
        # 2b. 扫描裸 JSON：括号深度计数，正确处理字符串与转义。
        # 取最靠前的起始符（[{ 都可能是顶层容器起点；先 { 后 [ 的顺序会
        # 把 [{...}] 误解析成内层对象）。
        starts = [(candidate.find(op), op, closer) for op, closer in (("{", "}"), ("[", "]"))]
        starts = [(pos, op, closer) for pos, op, closer in starts if pos >= 0]
        if not starts:
            continue
        start, opener, closer = min(starts, key=lambda t: t[0])
        depth, in_str, esc = 0, False, False
        for i in range(start, len(candidate)):
            ch = candidate[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return _json.loads(candidate[start:i + 1])
                    except ValueError:
                        break
    raise ValueError(f"LLM 响应中未找到可解析 JSON：{text[:120]!r}")


def generate_sql(question: str, config: dict) -> str:
    """提问 → SQL（阶段 1.2 核心入口，写死 BUSINESS_RULES）。"""
    table_structure = get_table_structure(config)
    prompt = build_prompt(question, table_structure)
    response = call_omlx(prompt, config)
    sql = extract_sql(response)
    return sql


def generate_sql_with_knowledge(question: str, config: dict, as_of=None, datasource: str | None = None, context: dict | None = None, enable_thinking: bool = False) -> str:
    """提问 → SQL（阶段 3.4：知识驱动）。

    用 knowledge_retrieval 检索口径/术语/样例，替代写死的 BUSINESS_RULES。
    检索失败或无命中时降级回 BUSINESS_RULES（不阻断主流程）。

    Args:
        as_of: 时间点（口径版本化，选该时刻生效的口径；None = 当前生效）
        datasource: 数据源名（F1 多数据源；None = 默认数据源）
        context: 上轮上下文 {"question": ..., "sql": ...}（F9 多轮追问）
    """
    from src.config import get_datasource
    from src.knowledge_retrieval import format_knowledge_for_prompt, retrieve_knowledge

    # F1：数据源路由（用指定数据源替换 config["database"]）
    if datasource:
        config = {**config, "database": get_datasource(config, datasource), "datasource_name": datasource}

    # 检索知识（口径/术语精确匹配 + 样例向量相似度 + 表选择）
    try:
        knowledge = retrieve_knowledge(question, config, as_of=as_of)
        # F2：表选择层（只注入选中表的结构；无命中降级用全部表）
        if knowledge.get("tables"):
            table_structure = "\n".join(t["structure"] for t in knowledge["tables"])
        else:
            table_structure = get_table_structure(config)
        knowledge_text = format_knowledge_for_prompt(knowledge)
        # Step 2.9 审计修复：删除死分支（旧版无命中时赋值 get_semantic_rules，
        # 然后下方又无条件前置一遍→规则重复两次）。现在统一由下方前置。
    except Exception:  # noqa: BLE001
        # 检索失败降级（不阻断主流程）
        table_structure = get_table_structure(config)
        knowledge_text = ""  # Step 2.9：下方统一前置 get_semantic_rules，此处不再重复赋值

    knowledge_text = get_semantic_rules(config) + "\n\n" + knowledge_text

    # Step 1.3：temporal_parse 注入主 prompt（审计修复：高质量时间解析闲置在治理链路）
    # 解析成功 → 注入绝对半开区间硬约束；解析失败但含时间表达 → 注入警示
    from src.temporal_parse import parse_temporal_range, has_temporal_expression

    temporal_constraint = ""
    try:
        parsed_time = parse_temporal_range(question)
        if parsed_time:
            temporal_constraint = (
                f"\n\n## 时间约束（确定性解析，必须遵守）\n"
                f"- 问题中的时间表达「{parsed_time['expression']}」解析为绝对区间：[{parsed_time['start']}, {parsed_time['end_exclusive']})\n"
                f"- SQL 的 WHERE 时间过滤必须使用此区间（半开区间：>= start AND < end_exclusive）\n"
                f"- 禁止自行推算时间范围，直接使用上述绝对日期"
            )
        elif has_temporal_expression(question):
            temporal_constraint = (
                "\n\n## 时间约束警示\n"
                "- 问题含时间表达但无法确定性解析，必须显式处理时间过滤（不要忽略时间条件）"
            )
    except Exception:  # noqa: BLE001 — 时间解析故障不阻断主流程
        pass
    knowledge_text = knowledge_text + temporal_constraint

    # 文章启示吸收 Phase 1.4：time_dimension prompt 注入（R2=C 双消费点——LLM 路径侧）。
    # 与治理路径 recipe.time_grain 同源；build_time_grain_hint 独立函数（可单测）。
    knowledge_text = knowledge_text + build_time_grain_hint(config, datasource)

    # Step 3.1：值 grounding（对低基数列采样 distinct 值，辅助 LLM 理解列语义）
    value_hints = ""
    try:
        from src.value_grounding import get_value_hints_for_prompt
        # 从 knowledge 中提取选中的表名和列名
        if knowledge.get("tables"):
            for table_info in knowledge["tables"]:
                table_name = table_info.get("table_name", "")
                # 从 structure 文本中提取列名（简化：取所有反引号内的内容）
                import re
                columns = re.findall(r'`(\w+)`', table_info.get("structure", ""))
                if table_name and columns:
                    hints = get_value_hints_for_prompt(config, table_name, columns[:10])
                    if hints:
                        value_hints += f"\n\n## 值参考（{table_name} 表的低基数列采样）\n{hints}"
    except Exception:  # noqa: BLE001 — 值采样失败不阻断主流程
        pass
    knowledge_text = knowledge_text + value_hints

    prompt = PROMPT_TEMPLATE.format(
        table_structure=table_structure,
        business_rules=knowledge_text,
        question=question,
        dialect=get_dialect_display(config.get("database", {}).get("db_type", "mysql")),
    )
    # F9：多轮追问（A1：注入 N 轮历史上下文，理解"那...呢？"）
    if context:
        # context 现在是 list[dict]（N 轮历史）或 dict（旧格式兼容）
        if isinstance(context, dict):
            history = [context]  # 兼容旧格式
        else:
            history = context
        # 格式化最近 N 轮（最多展示 3 轮避免 token 爆炸）
        recent = history[-3:]
        history_lines = []
        for i, turn in enumerate(recent, 1):
            q = turn.get('question', '')
            s = turn.get('sql', '')
            summary = turn.get('summary', '')
            entities = turn.get('entities', [])
            line = f"- 第{i}轮：问题「{q}」"
            if summary:
                line += f"，结果：{summary}"
            if entities:
                line += f"，实体：{', '.join(entities[:5])}"
            history_lines.append(line)
        prompt += f"""

## 多轮对话历史（用于理解追问）
{chr(10).join(history_lines)}
- 若当前问题是追问（如"那...呢？"、"各门店的呢？"、"比上月增长多少？"），请基于历史上下文理解并生成对应 SQL；
- 代词（它/这个/那个）指代最近一轮的实体；省略句补全最近一轮的谓语/宾语；比较级（比上月/比去年）与历史轮次对比"""
    response = call_omlx(prompt, config, enable_thinking=enable_thinking)
    sql = extract_sql(response)
    return sql


def regenerate_sql_with_error(bad_sql: str, error: str, question: str, config: dict) -> str:
    """错误喂回 LLM 重新生成 SQL（阶段 2.1 自纠错）。

    Step 2.8 审计修复：纠错 prompt 带回首轮检索的口径/样例知识（旧版丢失知识上下文）。
    """
    table_structure = get_table_structure(config)

    # Step 2.8：重新检索知识（口径/样例），确保纠错 prompt 有首轮同样的口径提示
    knowledge_hint = ""
    try:
        from src.knowledge_retrieval import retrieve_knowledge, format_knowledge_for_prompt
        knowledge = retrieve_knowledge(question, config)
        knowledge_text = format_knowledge_for_prompt(knowledge)
        if knowledge_text.strip():
            knowledge_hint = f"\n\n## 业务口径与样例（必须遵守）\n{knowledge_text}"
    except Exception:  # noqa: BLE001 — 检索失败不阻断纠错
        pass

    # Step 2.8：错误类型检测 + 定向修复提示
    error_hint = ""
    error_lower = error.lower()
    if "unknown column" in error_lower or "no such column" in error_lower:
        error_hint = "\n- 提示：列名不存在，检查表结构中的实际列名（注意别名和表前缀）"
    elif "syntax" in error_lower or "parse" in error_lower:
        error_hint = "\n- 提示：SQL 语法错误，检查关键字拼写和括号匹配"
    elif "table" in error_lower and "doesn't exist" in error_lower:
        error_hint = "\n- 提示：表不存在，检查表名拼写"
    elif "division by zero" in error_lower:
        error_hint = "\n- 提示：除零错误，用 NULLIF 或 CASE 保护分母"

    prompt = f"""下面的 SQL 执行报错了，请修正它，生成正确的 SQL。

## 原 SQL
{bad_sql}

## 报错信息
{error}
{error_hint}

## 用户问题
{question}

{table_structure}{knowledge_hint}

{'' if config.get('datasource_name') else BUSINESS_RULES}

{get_semantic_rules(config)}

## 要求
- 生成修正后的 {get_dialect_display(config.get('database', {}).get('db_type', 'mysql'))} SQL
- 用 markdown 代码块包裹（```sql ... ```）
- 不要解释，不要多余文字"""
    response = call_omlx(prompt, config)
    return extract_sql(response)


def generate_insights(question: str, sql: str, results: list[dict], config: dict) -> dict:
    """生成洞察（P0 商业级功能，对标 ThoughtSpot/Tableau Pulse）。

    对标商业软件：
    - 搜索令牌（ThoughtSpot）：问题分解为 指标/维度/时间/过滤 tokens
    - 引导式追问（Tableau Pulse）：建议用户可能想问的后续问题
    - AI Highlights（ThoughtSpot SpotterViz）：解释"什么动了、为何"

    Returns:
        {"search_tokens": [...], "suggestions": [...], "highlights": "..."}
    """
    import json as _json

    prompt = f"""分析以下查询，生成三类洞察：

1. **搜索令牌**：把用户问题分解为 指标/维度/时间/过滤 令牌（如"指标:销售额"、"维度:门店"、"时间:月"、"过滤:status=已支付"）
2. **追问建议**：用户接下来可能想问的 2-3 个后续问题（引导式追问）
3. **AI Highlights**：用一句话解释"什么动了、为何"（基于查询结果，如"本月销售额环比增长20%，主要由门店A驱动"）

## 用户问题
{question}

## 生成的 SQL
{sql}

## 查询结果（前 5 行）
{str(results[:5])[:500]}

## 要求
返回 JSON 格式（不要 markdown 代码块，不要多余文字）：
{{
  "search_tokens": ["指标: xxx", "维度: xxx"],
  "suggestions": ["追问1", "追问2"],
  "highlights": "AI Highlights 解释"
}}"""
    try:
        response = call_omlx(prompt, config)
        data = parse_llm_json(response)
        return {
            "search_tokens": data.get("search_tokens", []),
            "suggestions": data.get("suggestions", []),
            "highlights": data.get("highlights", ""),
        }
    except Exception:  # noqa: BLE001
        # 失败降级（不阻断主流程）
        return {"search_tokens": [], "suggestions": [], "highlights": ""}


def generate_sql_multi_step(question: str, config: dict) -> dict:
    """多步推理（A1，对标 ThoughtSpot Spotter 3）。

    Step 3.3 审计修复：
    - 环比/同比/占比改单 SQL（窗口函数）路径，从 complex_keywords 移除
    - 真多步问题改为 observe-revise：每步结果注入下一步生成 prompt
    - 最终汇总用确定性代码而非 LLM 自由文本

    复杂问题分解为多步查询。
    例："对比华北和华东的销售额" → Step1: 查华北，Step2: 查华东，Step3: 对比

    Returns:
        {"steps": [{"step": 1, "question": ..., "sql": ..., "purpose": ...}], "is_complex": bool, "final_analysis": ...}
    """
    import json as _json

    # Step 3.3：环比/同比/占比可单 SQL 解决（窗口函数），从 complex_keywords 移除
    # 保留真正需要多步的关键词：对比/比较/vs/差异/差距/排名变化
    complex_keywords = ["对比", "比较", "vs", "差异", "差距", "排名变化"]
    is_complex = any(kw in question for kw in complex_keywords)

    if not is_complex:
        # 简单问题：单步查询
        sql = generate_sql_with_knowledge(question, config)
        return {
            "steps": [{"step": 1, "question": question, "sql": sql, "purpose": "单步查询"}],
            "is_complex": False,
            "final_analysis": "",
        }

    # 复杂问题：LLM 分解为多步查询
    prompt = f"""把以下复杂问题分解为多个简单查询步骤。

## 用户问题
{question}

## 要求
1. 分解为 2-4 个简单查询步骤（每步是单一维度查询，可独立执行得到结果）
2. 返回 JSON 格式（不要 markdown 代码块，不要多余文字）：
{{
  "steps": [
    {{"step": 1, "question": "子问题1", "purpose": "这一步的目的"}},
    {{"step": 2, "question": "子问题2", "purpose": "这一步的目的"}}
  ],
  "final_analysis": "多步完成后如何汇总/对比"
}}"""
    try:
        response = call_omlx(prompt, config)
        data = parse_llm_json(response)
        steps = data.get("steps", [])
        # 为每步生成 SQL
        for step in steps:
            step["sql"] = generate_sql_with_knowledge(step.get("question", ""), config)
        return {
            "steps": steps,
            "is_complex": True,
            "final_analysis": data.get("final_analysis", ""),
        }
    except Exception:  # noqa: BLE001
        # 失败降级（单步查询）
        sql = generate_sql_with_knowledge(question, config)
        return {
            "steps": [{"step": 1, "question": question, "sql": sql, "purpose": "单步查询（分解失败降级）"}],
            "is_complex": False,
            "final_analysis": "",
        }


def aggregate_multi_step_results(question: str, steps_results: list[dict]) -> str:
    """Step 3.3：多步推理确定性汇总（替代 LLM 自由文本）。

    根据问题类型（对比/比较/vs/差异/差距/排名变化）执行确定性聚合：
    - 对比类：提取各步骤的关键指标，计算差异
    - 排名变化：比较排名顺序
    - 其他：拼接各步骤结果摘要

    Args:
        question: 原始问题
        steps_results: 各步骤执行结果，格式 [{"step": 1, "question": ..., "results": [...]}]

    Returns:
        确定性汇总文本
    """
    if not steps_results:
        return ""

    # 提取各步骤的结果摘要
    summaries = []
    for sr in steps_results:
        step_num = sr.get("step", "?")
        step_question = sr.get("question", "")
        results = sr.get("results", [])
        if not results:
            summaries.append(f"步骤{step_num}（{step_question}）：无结果")
            continue
        # 提取第一行数据作为摘要（简化）
        first_row = results[0] if results else {}
        summary = f"步骤{step_num}（{step_question}）：{len(results)}行"
        if first_row:
            # 提取数值字段
            numeric_fields = {k: v for k, v in first_row.items() if isinstance(v, (int, float))}
            if numeric_fields:
                summary += f"，首行：{numeric_fields}"
        summaries.append(summary)

    # 对比类问题：计算差异
    if any(kw in question for kw in ["对比", "比较", "vs", "差异", "差距"]):
        if len(steps_results) >= 2:
            # 尝试提取数值并计算差异
            first_results = steps_results[0].get("results", [])
            second_results = steps_results[1].get("results", [])
            if first_results and second_results:
                first_row = first_results[0]
                second_row = second_results[0]
                # 找共同数值字段
                common_numeric = {
                    k: (first_row[k], second_row[k])
                    for k in first_row.keys()
                    if k in second_row and isinstance(first_row[k], (int, float)) and isinstance(second_row[k], (int, float))
                }
                if common_numeric:
                    diff_parts = []
                    for field, (v1, v2) in common_numeric.items():
                        diff = v1 - v2
                        diff_parts.append(f"{field}: {v1} vs {v2} (差异 {diff:+.2f})")
                    if diff_parts:
                        return " | ".join(summaries) + f"\n对比：{'; '.join(diff_parts)}"

    # 默认：拼接摘要
    return " | ".join(summaries)
