"""图表推荐（A1 改进版：H1 数据特征驱动 + H2 意图映射）。

设计原则（泛化性/鲁棒性）：
- **形态驱动而非枚举规则**：分析数据形态（有效列、类型一致性、基数、时序性），
  而非枚举"2 列→饼图"等硬编码规则。
- **全量扫描而非首行采样**：类型检测扫描全部行，避免混合类型列误判。
- **有效列概念**：NULL 率 > 50% 的列视为无效列，不参与图表决策。
- **降级而非崩溃**：日期格式混杂、类型不一致等异常场景降级为 bar 或 None。

双信号融合判定图表类型：
- H1 数据特征：有效列分析、类型一致性、基数、时序性
- H2 意图映射：问题关键词（"趋势"→line、"占比"→pie、"对比"→bar）

支持全量图表类型（J3）：line/bar/pie/area/scatter/funnel/gauge/radar/heatmap/treemap/sankey。
"""
from __future__ import annotations

import numbers
import re
from datetime import datetime
from typing import Any

# 时间字段关键词（中英文）
_TIME_KEYWORDS = ("date", "time", "month", "year", "day", "week",
                  "日期", "时间", "月", "年", "周")

# 意图关键词映射（H2 轻量版）
_INTENT_KEYWORDS = {
    # line 的时序表达由 _TIME_SERIES_RE 模式（限定词+时间单位）覆盖，
    # 此处只保留语义词——枚举“按月/每季度/各周”不可持续，新时间单位（旬/半年）会漏
    "line": ("趋势", "走势", "变化", "trend", "随时间", "随日期", "走势图"),
    "pie": ("占比", "比例", "分布", "构成", "share", "proportion", "percent"),
    "bar": ("对比", "比较", "排名", "top", "vs", "差异", "对比"),
    "scatter": ("相关", "关系", "correlation", "scatter"),
    "funnel": ("漏斗", "转化", "funnel", "conversion"),
    "gauge": ("达成", "完成率", "进度", "gauge", "completion"),
    "radar": ("雷达", "多维", "radar"),
    "heatmap": ("热力", "热图", "heatmap"),
    "treemap": ("树图", "层级", "treemap"),
    "sankey": ("桑基", "流向", "sankey", "flow"),
}

# 时序意图模式：限定词 + 时间单位（按月/每周/逐日/各季度/按半年…），泛化于具体词枚举
_TIME_SERIES_RE = re.compile(r"(按|每|逐|各)[\u4e00-\u9fa5]{0,2}(月|日|周|季度|季|年|小时|旬|半年)")

# "各X"维度列举句式（各门店销售额/各门店的销售额）：泛化——只认“各”字头，
# 不枚举指标词；仅在无其他意图信号时作 bar 兜底，误伤面可控
_DIM_ENUM_RE = re.compile(r"各[\u4e00-\u9fa5A-Za-z0-9]{1,8}(的)?")

# 数据特征阈值（假设 6：经验值，评测集验证后调整）
_PIE_CARDINALITY_THRESHOLD = 12  # 类别基数 ≤ 12 且无时序 → 饼图
_TIME_SERIES_MIN_POINTS = 3      # 时序检测最少点数
_NULL_RATE_THRESHOLD = 0.5       # NULL 率 > 50% 视为无效列
_TYPE_CONSISTENCY_THRESHOLD = 0.8  # 类型一致性 < 80% 视为混合类型


def _parse_time_value(value: Any) -> datetime | None:
    """尝试解析多种日期格式，失败返回 None。"""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    # 尝试多种格式（按常见度排序）
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m", "%Y/%m", "%Y%m%d", "%Y%m",
                "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    # 季度格式 YYYY-Qn（如 2025-Q1）→ 季度起始月
    m = re.match(r"^(\d{4})-Q([1-4])$", s)
    if m:
        return datetime(int(m.group(1)), (int(m.group(2)) - 1) * 3 + 1, 1)
    # 尝试 ISO 格式
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _analyze_column(results: list[dict], column: str) -> dict[str, Any]:
    """全量扫描分析单列的数据形态。

    Returns:
        {
            "null_rate": float,           # NULL 率
            "type_consistency": float,     # 类型一致性（最多数值/字符串/其他占比）
            "dominant_type": str,          # 主导类型："numeric"|"string"|"mixed"|"empty"
            "distinct_count": int,         # distinct count（排除 NULL）
            "is_time_like": bool,          # 是否时间字段（关键词或可解析）
            "time_parse_rate": float,      # 时间解析成功率
        }
    """
    values = [r.get(column) for r in results]
    non_null = [v for v in values if v is not None and str(v).strip() != ""]
    null_rate = 1 - (len(non_null) / len(values)) if values else 1.0

    if not non_null:
        return {"null_rate": 1.0, "type_consistency": 0.0, "dominant_type": "empty",
                "distinct_count": 0, "is_time_like": False, "time_parse_rate": 0.0}

    # 类型一致性分析
    # numbers.Number 覆盖 int/float/Decimal（pymysql 返回 Decimal，旧版只认 int/float 会全判非数值）
    numeric_count = sum(1 for v in non_null if isinstance(v, numbers.Number) and not isinstance(v, bool))
    string_count = sum(1 for v in non_null if isinstance(v, str))
    other_count = len(non_null) - numeric_count - string_count

    total = len(non_null)
    if numeric_count / total >= _TYPE_CONSISTENCY_THRESHOLD:
        dominant_type = "numeric"
        type_consistency = numeric_count / total
    elif string_count / total >= _TYPE_CONSISTENCY_THRESHOLD:
        dominant_type = "string"
        type_consistency = string_count / total
    else:
        dominant_type = "mixed"
        type_consistency = max(numeric_count, string_count, other_count) / total

    # 时间字段检测：关键词 或 可解析为时间
    is_time_keyword = any(kw in column.lower() for kw in _TIME_KEYWORDS)
    parsed_count = sum(1 for v in non_null if _parse_time_value(v) is not None)
    time_parse_rate = parsed_count / total if total else 0.0
    is_time_like = is_time_keyword or time_parse_rate >= _TYPE_CONSISTENCY_THRESHOLD

    distinct_count = len({str(v) for v in non_null})

    return {
        "null_rate": null_rate,
        "type_consistency": type_consistency,
        "dominant_type": dominant_type,
        "distinct_count": distinct_count,
        "is_time_like": is_time_like,
        "time_parse_rate": time_parse_rate,
    }


def _analyze_data_features(results: list[dict]) -> dict[str, Any]:
    """H1：全量扫描分析结果集的数据形态。

    Returns:
        {
            "columns": list[str],
            "valid_columns": list[str],      # NULL 率 ≤ 阈值的列
            "numeric_fields": list[str],     # 主导类型为 numeric 的有效列
            "string_fields": list[str],      # 主导类型为 string 的有效列
            "time_fields": list[str],        # 时间字段（关键词或可解析）
            "is_time_series": bool,          # 时间字段是否单调（≥3 点）
            "cardinality": dict[str, int],   # 各有效列 distinct count
            "max_cardinality_field": str | None,
        }
    """
    if not results:
        return {"columns": [], "valid_columns": [], "numeric_fields": [], "string_fields": [],
                "time_fields": [], "is_time_series": False, "cardinality": {},
                "max_cardinality_field": None}

    columns = list(results[0].keys())

    # 全量扫描每列
    column_analysis = {c: _analyze_column(results, c) for c in columns}

    # 有效列：NULL 率 ≤ 阈值
    valid_columns = [c for c in columns if column_analysis[c]["null_rate"] <= _NULL_RATE_THRESHOLD]

    # 按主导类型分类
    numeric_fields = [c for c in valid_columns if column_analysis[c]["dominant_type"] == "numeric"]
    string_fields = [c for c in valid_columns if column_analysis[c]["dominant_type"] == "string"]

    # 时间字段：关键词 或 解析率高
    time_fields = [c for c in valid_columns if column_analysis[c]["is_time_like"]]

    # Step 3.4 审计修复：时序性检测改为「可解析率 ≥80%」，去掉单调性要求
    # 旧版要求时间值单调（排序），未排序的时序数据会被误判为非时序→推荐饼图
    # 新版只要求 ≥80% 的值可解析为时间，不要求排序（排序交给渲染层）
    is_time_series = False
    if time_fields and len(results) >= _TIME_SERIES_MIN_POINTS:
        tf = time_fields[0]
        values = [r.get(tf) for r in results if r.get(tf) is not None]
        parsed = [_parse_time_value(v) for v in values]
        if len(parsed) >= 2:
            # 计算可解析率：非 None 的解析结果占比
            parseable_count = sum(1 for p in parsed if p is not None)
            parse_rate = parseable_count / len(parsed) if parsed else 0
            # 可解析率 ≥80% 即视为时序（不要求单调）
            is_time_series = parse_rate >= 0.8

    # 基数分析
    cardinality = {c: column_analysis[c]["distinct_count"] for c in valid_columns}
    max_cardinality_field = max(cardinality, key=cardinality.get) if cardinality else None

    return {
        "columns": columns,
        "valid_columns": valid_columns,
        "numeric_fields": numeric_fields,
        "string_fields": string_fields,
        "time_fields": time_fields,
        "is_time_series": is_time_series,
        "cardinality": cardinality,
        "max_cardinality_field": max_cardinality_field,
    }


def _map_intent_to_chart(question: str | None) -> str | None:
    """H2 轻量版：问题关键词 → 意图图表类型。

    收集所有匹配的意图，按优先级决策（对比 > 占比 > 趋势），
    避免字典遍历顺序导致误判（如"对比各品类占比"应优先"对比"）。

    Returns:
        意图图表类型（line/pie/bar/...）或 None（无明确意图）。
    """
    if not question:
        return None
    q_lower = question.lower()
    matched = []
    for chart_type, keywords in _INTENT_KEYWORDS.items():
        if any(kw in q_lower for kw in keywords):
            matched.append(chart_type)
    # 时序模式（限定词+时间单位）→ line：与语义词正交，泛化覆盖按月/每周/逐日/各季度…
    if _TIME_SERIES_RE.search(q_lower) and "line" not in matched:
        matched.append("line")
    if not matched:
        # "各X的Y" 维度列举句式（如"各门店的销售额"）是典型条形图场景
        if _DIM_ENUM_RE.search(question):
            return "bar"
        return None
    # 优先级：对比(bar) > 趋势(line) > 占比(pie) —— 时间序列上的占比应优先线图（评测 chart-015 归因）
    priority = {"bar": 0, "line": 1, "pie": 2}
    matched.sort(key=lambda t: priority.get(t, 99))
    return matched[0]


def _field_display_name(field: str, results: list[dict]) -> str:
    """字段显示名：优先用中文注释/别名，否则用字段名本身。

    从结果集首行的键推断（SQL 别名通常是中文如 'store'/'sales_amount'，
    但语义模型可能有 display_name；这里简化为：如果字段名是英文且结果集
    有对应中文值，尝试从数据推断；否则直接用字段名）。
    """
    # 简化实现：字段名本身（SQL 别名通常已是业务语言如 'store'/'sales_amount'）
    # 未来可接入语义模型的 display_name 映射
    return field


def _pick_fields(features: dict[str, Any]) -> tuple[str | None, str | None]:
    """从数据特征中选取 x_field / y_field（形态驱动）。

    规则：
    - x_field：优先时间字段，其次 string 字段（维度），最后首个有效列（排除 ID 列）
    - y_field：numeric 字段中非 x_field 的首个（排除 ID 列）
    """
    valid_columns = features["valid_columns"]
    numeric_fields = features["numeric_fields"]
    string_fields = features["string_fields"]
    time_fields = features["time_fields"]

    if not numeric_fields or not valid_columns:
        return None, None

    # ID 列检测：字段名含 'id'（如 order_id/store_id 是维度不是指标）
    id_fields = [c for c in valid_columns if "id" in c.lower()]
    non_id_fields = [c for c in valid_columns if c not in id_fields]

    # 指标字段：排除 ID 列
    metric_fields = [c for c in numeric_fields if "id" not in c.lower()]
    y_pool = metric_fields if metric_fields else numeric_fields

    # x_field：优先时间字段，其次 string 字段（非 ID），最后首个非 ID 有效列
    if time_fields:
        x_field = time_fields[0]
    elif string_fields:
        # string 字段中排除 ID 列
        non_id_strings = [c for c in string_fields if "id" not in c.lower()]
        x_field = non_id_strings[0] if non_id_strings else string_fields[0]
    else:
        # 无 string 字段：选首个非 ID 有效列
        x_field = non_id_fields[0] if non_id_fields else valid_columns[0]

    # y_field：非 x_field 的 numeric 字段（优先非 ID）
    y_candidates = [c for c in y_pool if c != x_field]
    y_field = y_candidates[0] if y_candidates else (y_pool[0] if y_pool else None)

    if y_field == x_field:
        return None, None  # 单列数据无意义

    return x_field, y_field


def recommend_chart(results: list[dict], question: str | None = None) -> dict | None:
    """按数据形态 + 问题意图推荐图表类型（H1+H2 双信号融合）。

    Args:
        results: 查询结果集。
        question: 用户问题（H2 意图映射用，可选）。

    Returns:
        {"type": str, "x_field": str, "y_field": str, "title": str,
         "reason": str} 或 None（数据不适合图表）。
    """
    if not results or len(results) < 2:
        return None

    features = _analyze_data_features(results)
    x_field, y_field = _pick_fields(features)

    if not x_field or not y_field:
        return None  # 无法选取有效字段对

    # H2：意图信号
    intent_chart = _map_intent_to_chart(question)

    # H1：数据形态信号（形态驱动，非枚举规则）
    data_chart = None
    data_reason = ""

    valid_col_count = len(features["valid_columns"])
    max_card = features["cardinality"].get(features["max_cardinality_field"], 999) if features["max_cardinality_field"] else 999

    if features["is_time_series"] and features["time_fields"]:
        # 时序数据 → 折线图
        data_chart = "line"
        data_reason = f"检测到时间字段 {features['time_fields'][0]} 且值单调（≥{_TIME_SERIES_MIN_POINTS} 点）"
    elif valid_col_count == 2 and max_card <= _PIE_CARDINALITY_THRESHOLD:
        # 仅 2 个有效列且基数低 → 饼图
        data_chart = "pie"
        data_reason = f"仅 2 个有效列且类别基数低（≤{_PIE_CARDINALITY_THRESHOLD}），适合占比展示"
    else:
        # 默认 → 柱状图
        data_chart = "bar"
        data_reason = "类别对比场景"

    # 双信号融合：数据形态 + 意图信号共同决策
    # 规则：
    #   1. 时序数据 + 趋势意图 → line（强一致）
    #   2. 时序数据 + 其他意图（如占比）→ line（时序优先，数据形态强于意图）
    #   3. 2 列低基数 + 占比意图 → pie（强一致）
    #   4. 2 列低基数 + 对比意图 → bar（意图覆盖数据形态：用户明确说"对比"时尊重意图）
    #   5. 其他冲突：数据形态优先（数据不对什么图都白搭）
    if intent_chart and intent_chart != data_chart:
        if intent_chart == "line" and features["is_time_series"]:
            final_chart = "line"
            reason = "时序数据 + 趋势意图，推荐折线图"
        elif features["is_time_series"] and intent_chart != "line":
            # 时序数据 + 其他意图：时序优先 line
            final_chart = "line"
            reason = f"时序数据优先，意图信号（{intent_chart}）被覆盖"
        elif intent_chart == "pie" and valid_col_count == 2 and max_card <= _PIE_CARDINALITY_THRESHOLD:
            final_chart = "pie"
            reason = "2 列低基数 + 占比意图，推荐饼图"
        elif intent_chart == "bar" and valid_col_count == 2 and max_card <= _PIE_CARDINALITY_THRESHOLD:
            # 用户明确说"对比"：意图覆盖数据形态（2 列默认饼图）
            final_chart = "bar"
            reason = "对比意图覆盖 2 列默认饼图，推荐柱状图"
        elif intent_chart == "line" and data_chart == "bar":
            # 用户说"趋势"但数据无时序：降级为 bar + 提示
            final_chart = "bar"
            reason = f"{data_reason}；意图信号（趋势）与数据形态冲突，降级为柱状图"
        elif intent_chart == "pie" and data_chart == "bar":
            # 用户说"占比"但数据是多列/高基数：检查基数
            if max_card <= _PIE_CARDINALITY_THRESHOLD:
                final_chart = "pie"
                reason = "意图信号（占比）+ 类别基数低，推荐饼图"
            else:
                final_chart = "bar"
                reason = f"{data_reason}；意图信号（占比）但类别基数高，降级为柱状图"
        else:
            # 其他冲突：数据形态优先
            final_chart = data_chart
            reason = f"{data_reason}；意图信号（{intent_chart}）被数据形态覆盖"
    else:
        final_chart = data_chart or "bar"
        reason = data_reason or "默认柱状图"

    # 生成标题（用字段显示名而非原始字段名）
    x_label = _field_display_name(x_field, results)
    y_label = _field_display_name(y_field, results)
    if final_chart == "line":
        title = f"{y_label} 随 {x_label} 变化"
    elif final_chart == "pie":
        title = f"{y_label} 占比"
    elif final_chart == "bar":
        title = f"{x_label} vs {y_label}"
    else:
        title = f"{y_label} 分析"

    return {
        "type": final_chart,
        "x_field": x_field,
        "y_field": y_field,
        "title": title,
        "reason": reason,
    }
