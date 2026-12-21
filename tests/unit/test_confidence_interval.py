"""置信区间：基于历史残差 σ（替换硬编码 ±10%）。"""
from __future__ import annotations

import math

from src.forecasting import _confidence_interval, forecast


def test_interval_widens_with_volatility():
    """高波动序列的区间应显著宽于平稳序列（宽度反映数据，不再固定 10%）。"""
    flat = [100.0, 101.0, 100.0, 99.0, 100.0, 100.5, 99.5, 100.0]  # σ 极小
    wild = [100.0, 160.0, 70.0, 150.0, 60.0, 170.0, 80.0, 140.0]    # σ 极大
    f_flat = forecast(flat, periods=3)
    f_wild = forecast(wild, periods=3)
    width_flat = f_flat["confidence_upper"][0] - f_flat["confidence_lower"][0]
    width_wild = f_wild["confidence_upper"][0] - f_wild["confidence_lower"][0]
    assert width_wild > width_flat * 5


def test_lower_bound_never_negative():
    wild = [5.0, 60.0, 2.0, 55.0, 1.0, 58.0, 3.0, 50.0]
    f = forecast(wild, periods=3)
    assert all(lo >= 0 for lo in f["confidence_lower"])


def test_fallback_small_data_uses_10pct():
    """数据不足 3 期时回退 ±10%（与旧行为一致）。"""
    lower, upper = _confidence_interval([100.0], [100.0])
    assert lower == [90.0] and upper == [110.0]


def test_constant_series_degenerates():
    """恒定序列 σ=0：回退 ±10%，不产生除零/NaN。"""
    lower, upper = _confidence_interval([100.0] * 8, [100.0, 100.0])
    assert lower == [90.0, 90.0] and upper == [110.0, 110.0]


def test_all_results_contain_valid_interval():
    data = [math.sin(i) * 500 + 2000 for i in range(12)]
    f = forecast(data, periods=3, model="auto")
    assert len(f["confidence_lower"]) == len(f["forecasts"])
    assert all(lo <= up for lo, up in zip(f["confidence_lower"], f["confidence_upper"]))
