"""Multi-model forecasting 多模型预测（sql-query 3.0 P4，对标 Zoho Zia）。

Zoho Zia（Agentic Analytics）："Multi-model forecasting: ARIMA, ETS, STL, and Regression models"
—— 多模型预测（轻量版：移动平均 / 线性回归 / 指数平滑，零依赖实现）。

L5 关键：预测能力（predict future trends），从"分析历史"到"预测未来"。

职责：
- 移动平均预测（moving_average_forecast）
- 线性回归预测（linear_regression_forecast）
- 指数平滑预测（exponential_smoothing_forecast）
- 多模型预测（forecast：自动选择最优模型 + 置信区间）
- 预测 SQL 集成（forecast_from_question：从问题预测，如"预测下个月销售额"）
"""
from __future__ import annotations

import math


def moving_average_forecast(data: list[float], periods: int = 3, window: int = 3) -> list[float]:
    """移动平均预测（简单稳健，适合平稳序列）。

    Args:
        data: 历史数据
        periods: 预测期数
        window: 移动窗口
    """
    if len(data) < window:
        window = max(1, len(data))
    forecasts = []
    for _ in range(periods):
        # 用最近 window 期的均值预测
        avg = sum(data[-window:]) / window
        forecasts.append(round(avg, 2))
        data = data + [avg]  # 滚动
    return forecasts


def _clean_series(data: list[float]) -> list[float]:
    """过滤 NaN/inf（JSON 序列化不合法，且会污染 sum/avg/方差等所有统计量）。"""
    cleaned = []
    for v in data:
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            cleaned.append(f)
    return cleaned


def linear_regression_forecast(data: list[float], periods: int = 3) -> list[float]:
    """线性回归预测（适合有趋势的序列）。

    最小二乘法：y = a + b*x。**不做非负截断**：截断会丢失下滑趋势信息，
    并让预测值与基于原始数据残差算出的置信区间脱节（曾复现区间倒挂）；
    业务层的非负展示决策由调用方/展示层做。
    """
    n = len(data)
    if n < 2:
        return [data[0] if data else 0.0] * periods

    # 最小二乘法
    x_sum = sum(range(n))
    y_sum = sum(data)
    xy_sum = sum(i * y for i, y in enumerate(data))
    x2_sum = sum(i * i for i in range(n))

    denominator = n * x2_sum - x_sum * x_sum
    if denominator == 0:
        avg = y_sum / n
        return [round(avg, 2)] * periods

    b = (n * xy_sum - x_sum * y_sum) / denominator  # 斜率
    a = (y_sum - b * x_sum) / n  # 截距

    # 预测未来 periods 期（保留数学原值，不截断）
    forecasts = []
    for i in range(n, n + periods):
        y = a + b * i
        forecasts.append(round(y, 2))
    return forecasts


def exponential_smoothing_forecast(data: list[float], periods: int = 3, alpha: float = 0.3) -> list[float]:
    """指数平滑预测（适合有波动但无强趋势的序列）。

    简单指数平滑：S_t = alpha * y_t + (1-alpha) * S_{t-1}
    """
    if not data:
        return [0.0] * periods

    # 初始平滑值 = 第一个数据点
    s = data[0]
    for y in data[1:]:
        s = alpha * y + (1 - alpha) * s

    # 预测未来 periods 期（简单指数平滑：未来 = 当前平滑值）
    forecasts = [round(s, 2)] * periods
    return forecasts


def _confidence_interval(data: list[float], forecasts: list[float], z: float = 1.96) -> tuple[list[float], list[float]]:
    """预测置信区间（95%，z=1.96）。

    方法：用滑动均值作朴素预测，历史残差的标准差 σ 衡量序列固有波动；
    区间 = 预测值 ± z·σ（下界非负）。数据不足（<3 期）时无法估计波动，
    回退 ±10%（与旧行为一致，保守且有界）。
    """
    if len(data) >= 3:
        window = min(3, len(data) - 1)
        errors = [data[i] - sum(data[i - window : i]) / window for i in range(window, len(data))]
        if errors:
            mean_e = sum(errors) / len(errors)
            if len(errors) > 1:
                sigma = math.sqrt(sum((e - mean_e) ** 2 for e in errors) / (len(errors) - 1))
            else:
                sigma = abs(errors[0])
            if sigma > 0:
                lower = [f - z * sigma for f in forecasts]
                upper = [f + z * sigma for f in forecasts]
                return _clamp_interval(lower, forecasts, upper)
    lower = [f * 0.9 for f in forecasts]
    upper = [f * 1.1 for f in forecasts]
    return _clamp_interval(lower, forecasts, upper)


def _clamp_interval(lower: list[float], forecasts: list[float], upper: list[float]) -> tuple[list[float], list[float]]:
    """统一出口：保证 0 ≤ lower ≤ forecast ≤ upper（修复区间倒挂 P0）。"""
    final_lower, final_upper = [], []
    for lo, f, up in zip(lower, forecasts, upper):
        lo = max(0.0, min(lo, f))
        up = max(up, f, lo)
        final_lower.append(round(lo, 2))
        final_upper.append(round(up, 2))
    return final_lower, final_upper


def forecast(data: list[float], periods: int = 3, model: str = "auto") -> dict:
    """多模型预测（自动选择最优模型 + 置信区间）。

    Args:
        data: 历史数据
        periods: 预测期数
        model: 模型（auto/moving_average/linear_regression/exponential_smoothing）

    Returns:
        {"model": ..., "forecasts": [...], "confidence": [...], "method": ...}
    """
    if not data:
        return {"model": model, "forecasts": [], "confidence": [], "method": "empty"}
    data = _clean_series(data)
    if not data:
        return {"model": model, "forecasts": [], "confidence": [], "method": "empty"}

    if model == "auto":
        # 自动选择：检测趋势（线性回归斜率），有趋势用线性回归，否则用移动平均
        lr_forecast = linear_regression_forecast(data, periods=1)
        if len(data) >= 2:
            trend = lr_forecast[0] - data[-1] if lr_forecast else 0
            # 趋势明显（>5%）用线性回归，否则用移动平均
            if abs(trend) > abs(data[-1]) * 0.05:
                model = "linear_regression"
            else:
                model = "moving_average"
        else:
            model = "moving_average"

    if model == "linear_regression":
        forecasts = linear_regression_forecast(data, periods)
        method = "linear_regression（最小二乘法，适合趋势序列）"
    elif model == "exponential_smoothing":
        forecasts = exponential_smoothing_forecast(data, periods)
        method = "exponential_smoothing（指数平滑，适合波动序列）"
    else:
        forecasts = moving_average_forecast(data, periods)
        model = "moving_average"
        method = "moving_average（移动平均，适合平稳序列）"

    # 业务输出层统一非负：lr 函数本身保真（趋势检测依赖原始值），
    # 但销售额等业务指标不存在负值，负预测统一压到 0；
    # 区间随后基于同一 forecasts 构造，保证 lower ≤ forecast ≤ upper。
    forecasts = [max(0.0, f) for f in forecasts]

    # 置信区间：基于历史残差标准差（朴素预测残差法，预测区间的通用做法），
    # 区间宽度由数据自身波动决定；数据不足时回退 ±10% 保守估计。
    lower, upper = _confidence_interval(data, forecasts)
    confidence = lower, upper

    return {
        "model": model,
        "forecasts": forecasts,
        "confidence_lower": confidence[0],
        "confidence_upper": confidence[1],
        "method": method,
        "historical": data[-6:],  # 最近 6 期历史（对比用）
    }


def _detect_metric(question: str) -> dict:
    """从问题识别时序指标（关键词映射，零 LLM 依赖，确定性可测）。

    未命中关键词时默认销售额（与历史行为兼容）。"""
    q = question.lower()
    templates = [
        ("订单数", {"agg": "COUNT(*)", "filter": "", "source": "orders", "date_col": "order_date"}),
        ("退款", {"agg": "SUM(r.refund_amount)", "filter": "", "source": "refunds r", "date_col": "r.refund_date"}),
        ("退款额", {"agg": "SUM(r.refund_amount)", "filter": "", "source": "refunds r", "date_col": "r.refund_date"}),
    ]
    for keyword, tpl in templates:
        if keyword in q:
            return tpl
    # 销售额类（默认）：销售额/营收/GMV/客单价…遵循业务口径 status=2
    return {"agg": "SUM(o.pay_amount)", "filter": "o.status = 2", "source": "orders o", "date_col": "o.order_date"}


def forecast_from_question(question: str, config: dict, role: str = "admin", user_context: dict | None = None, user_id: int | None = None) -> dict:
    """从问题预测（P4 集成：如"预测下个月销售额"）。

    流程：指标识别 → 生成时序 SQL 查历史数据 → 提取时序数据 → 多模型预测。

    Args:
        question: 问题（如"预测下个月销售额""预测订单数"）
        config: 配置

    Returns:
        {"question": ..., "historical_data": [...], "forecast": {...}}
    """
    from src.execution import execute_sql

    # 时序 SQL：按指标模板生成（最近 12 个月，按时间正序）
    # 注：预测需要时序数据（多期），不是单聚合
    tpl = _detect_metric(question)
    where = f" WHERE {tpl['filter']}" if tpl["filter"] else ""
    from src.sql_dialect import time_dim_expr
    month_expr = time_dim_expr(config.get("database", {}).get("db_type", "mysql"), "month", tpl['date_col'])
    sql = f"""
        SELECT {month_expr} AS month, {tpl['agg']} AS metric
        FROM {tpl['source']}{where}
        GROUP BY month ORDER BY month DESC LIMIT 12
    """
    try:
        if user_id is not None:
            from src.permission_enforcer import enforce_scope
            sql = enforce_scope(sql, user_id, config)
        else:
            from src.permissions import apply_permission
            sql = apply_permission(sql, role=role, user_context=user_context, dialect=config["database"].get("db_type", "mysql"))
        results = execute_sql(sql, config)
    except Exception:  # noqa: BLE001
        results = []

    # 提取时序数据（倒序 → 正序）
    historical = []
    if results:
        for row in reversed(results):
            for v in row.values():
                if isinstance(v, (int, float)):
                    historical.append(float(v))
                    break

    if len(historical) < 2:
        return {
            "question": question,
            "historical_data": historical,
            "forecast": {"model": "none", "forecasts": [], "method": "数据不足（需至少 2 期历史）"},
        }

    # 多模型预测（预测未来 3 期）
    forecast_result = forecast(historical, periods=3, model="auto")

    return {
        "question": question,
        "historical_data": historical,
        "forecast": forecast_result,
    }


if __name__ == "__main__":
    # 独立测试
    print("=== P4 Multi-model forecasting 多模型预测测试 ===\n")

    # 测试数据（模拟月度销售额）
    data = [100.0, 120.0, 115.0, 130.0, 125.0, 140.0]
    print(f"历史数据: {data}")

    # 多模型预测（auto）
    result = forecast(data, periods=3, model="auto")
    print(f"\n✅ 自动选择模型: {result['model']}")
    print(f"   方法: {result['method']}")
    print(f"   预测: {result['forecasts']}")
    print(f"   置信区间: [{min(result['confidence_lower'])}, {max(result['confidence_upper'])}]")

    # 各模型对比
    print(f"\n   模型对比:")
    for m in ["moving_average", "linear_regression", "exponential_smoothing"]:
        r = forecast(data, periods=3, model=m)
        print(f"     - {m}: {r['forecasts']}")
