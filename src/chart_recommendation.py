"""图表推荐（阶段 2.2）。

按数据特征自动推荐图表类型：
- 时序 → 折线图（有时间字段 + 数值字段）
- 占比 → 饼图（仅 2 列：名称 + 数值）
- 对比 → 柱状图（有类别字段 + 数值字段）
"""
from __future__ import annotations

# 时间字段关键词（中英文）
_TIME_KEYWORDS = ("date", "time", "month", "year", "day", "week",
                  "日期", "时间", "月", "年", "周")


def recommend_chart(results: list[dict]) -> dict | None:
    """按数据特征推荐图表类型。

    Returns:
        {"type": "line"|"bar"|"pie", "x_field": str, "y_field": str,
         "title": str} 或 None（数据不适合图表）
    """
    if not results or len(results) < 2:
        return None

    columns = list(results[0].keys())

    # 时间字段
    time_fields = [c for c in columns
                   if any(kw in c.lower() for kw in _TIME_KEYWORDS)]

    # 数值字段（排除 bool）
    numeric_fields = [c for c in columns
                      if isinstance(results[0][c], (int, float))
                      and not isinstance(results[0][c], bool)]

    if not numeric_fields:
        return None  # 无数值字段，不画图

    # 指标字段：排除 ID 列（字段名含 'id'，如 store_id 是维度不是指标）
    metric_fields = [c for c in numeric_fields if "id" not in c.lower()]
    y_pool = metric_fields if metric_fields else numeric_fields

    # x_field：优先时间字段，其次非数值字段（维度），最后首列
    if time_fields:
        x_field = time_fields[0]
        # 时序 → 折线图
        y_candidates = [c for c in y_pool if c != x_field]
        y_field = y_candidates[0] if y_candidates else y_pool[0]
        return {"type": "line", "x_field": x_field, "y_field": y_field,
                "title": f"{y_field} 随 {x_field} 变化"}

    # 非时序：x_field = 非数值字段（维度，如 store_name）
    non_numeric = [c for c in columns if c not in numeric_fields]
    x_field = non_numeric[0] if non_numeric else columns[0]

    # y_field：非 x_field 的数值字段（指标，如 sales_amount）
    y_candidates = [c for c in y_pool if c != x_field]
    y_field = y_candidates[0] if y_candidates else y_pool[0]

    if y_field == x_field:
        # 唯一数值列被当成 x 又被当成 y（如单列 [amount]）——"amount vs amount" 无意义，不画图
        return None

    # 占比 → 饼图（仅 2 列）
    if len(columns) == 2:
        return {"type": "pie", "x_field": x_field, "y_field": y_field,
                "title": f"{y_field} 占比"}

    # 对比 → 柱状图
    return {"type": "bar", "x_field": x_field, "y_field": y_field,
            "title": f"{x_field} vs {y_field}"}
