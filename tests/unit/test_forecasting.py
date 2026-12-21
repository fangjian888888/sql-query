"""单元测试：forecasting 多模型预测（P0 测试体系）。

测试移动平均 / 线性回归 / 指数平滑 / 自动模型选择。
"""
from src.forecasting import (
    moving_average_forecast,
    linear_regression_forecast,
    exponential_smoothing_forecast,
    forecast,
)


def test_moving_average_forecast():
    """移动平均预测：返回指定期数。"""
    data = [100.0, 120.0, 115.0, 130.0]
    result = moving_average_forecast(data, periods=2, window=2)
    assert len(result) == 2
    assert all(isinstance(x, float) for x in result)


def test_linear_regression_forecast_uptrend():
    """线性回归预测：上升趋势，预测值应大于最后值。"""
    data = [100.0, 120.0, 140.0, 160.0]  # 明显上升趋势
    result = linear_regression_forecast(data, periods=2)
    assert len(result) == 2
    # 上升趋势：预测值应大于最后历史值
    assert result[0] > data[-1]


def test_linear_regression_forecast_downtrend():
    """线性回归预测：下降趋势，预测值应小于最后值。"""
    data = [160.0, 140.0, 120.0, 100.0]  # 明显下降趋势
    result = linear_regression_forecast(data, periods=2)
    assert len(result) == 2
    # 下降趋势：预测值应小于最后历史值（但非负）
    assert result[0] < data[-1]


def test_exponential_smoothing_forecast():
    """指数平滑预测：返回指定期数。"""
    data = [100.0, 120.0, 115.0, 130.0]
    result = exponential_smoothing_forecast(data, periods=2)
    assert len(result) == 2
    assert all(isinstance(x, float) for x in result)


def test_forecast_auto_model_selection():
    """自动模型选择：返回有效模型 + 指定期数预测。"""
    data = [100.0, 120.0, 115.0, 130.0, 125.0, 140.0]
    result = forecast(data, periods=3, model="auto")
    assert result["model"] in ["moving_average", "linear_regression"]
    assert len(result["forecasts"]) == 3
    assert "confidence_lower" in result
    assert "confidence_upper" in result


def test_forecast_empty_data():
    """空数据：返回空预测。"""
    result = forecast([], periods=3, model="auto")
    assert result["forecasts"] == []
    assert result["method"] == "empty"


def test_forecast_confidence_interval():
    """置信区间：lower < forecast < upper。"""
    data = [100.0, 120.0, 115.0, 130.0]
    result = forecast(data, periods=2, model="moving_average")
    for i, f in enumerate(result["forecasts"]):
        assert result["confidence_lower"][i] <= f <= result["confidence_upper"][i]
