"""预测数学边界：lr 保真、区间恒不倒挂、NaN 输入安全（修复 E 组报告的 P0）。"""
from __future__ import annotations

import math

from src.forecasting import forecast, linear_regression_forecast, moving_average_forecast


def test_lr_preserves_downtrend_information():
    """lr 函数本身数学保真（不截断）；趋势检测依赖原始值。
    forecast() 业务输出层统一非负（销售额不存在负值）。"""
    out = linear_regression_forecast([2000, 1500, 1000, 500], periods=3)
    assert out[0] <= 0  # lr 保真：真实外推不被掩盖
    result = forecast([2000, 1500, 1000, 500], periods=3)
    assert all(f >= 0 for f in result["forecasts"])  # 业务输出层非负


def test_confidence_interval_never_inverts():
    """任意数据（含负值/截断边界）下恒有 lower ≤ forecast ≤ upper 且 lower ≥ 0。"""
    cases = [
        [2000, 1500, 1000, 500],          # 稳定下滑（复现场景）
        [10, -5, 8, -3, 12],              # 含负值波动
        [0, 0, 0, 0],                     # 全零
        [100],                            # 单点
        [-100, -200, -300],               # 全负下滑
        [5, 3, 8, 2, 9, 1, 7],            # 噪声
    ]
    for data in cases:
        result = forecast(data, periods=3)
        for lo, f, up in zip(result["confidence_lower"], result["forecasts"], result["confidence_upper"]):
            assert lo <= f <= up, (data, lo, f, up)
            assert lo >= 0, (data, lo)


def test_nan_inf_inputs_filtered_not_zero_filled():
    """NaN/inf 输入被过滤而不是污染统计量产生全 0/NaN 预测。"""
    result = forecast([100, float("nan"), 120, float("inf"), 110], periods=3)
    assert result["forecasts"], "过滤后仍有 3 个有效点"
    for f in result["forecasts"]:
        assert math.isfinite(f)
        for lo in result["confidence_lower"]:
            assert math.isfinite(lo)
    assert all(100 <= v <= 130 for v in result["forecasts"]), result["forecasts"]


def test_all_invalid_input_returns_empty():
    result = forecast([float("nan"), float("inf")], periods=3)
    assert result["forecasts"] == [] and result["method"] == "empty"


def test_moving_average_rebinding_unchanged():
    """移动平均滚动语义保留（data+[avg] 重绑定，期数正确）。"""
    out = moving_average_forecast([10, 10, 10, 10], periods=3)
    assert out == [10.0, 10.0, 10.0]
