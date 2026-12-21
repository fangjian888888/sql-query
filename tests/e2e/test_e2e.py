"""E2E 测试：完整流程（P0 测试体系）。

测试完整流程（问题 → SQL → 执行 → 结果）。
依赖 MySQL + oMLX（标记为 slow，可用 `-m "not slow"` 跳过）。
"""
import pytest

from src.config import load_config
from src.sql_generation import generate_sql_with_knowledge
from src.execution import execute_sql


@pytest.mark.slow
def test_e2e_ask_total_sales():
    """E2E：总销售额（问题 → SQL → 执行 → 结果）。"""
    config = load_config()
    question = "总销售额是多少"

    # 生成 SQL
    sql = generate_sql_with_knowledge(question, config)
    assert sql is not None
    assert "SELECT" in sql.upper()

    # 执行 SQL
    results = execute_sql(sql, config)
    assert len(results) > 0
    # 结果应包含销售额（数值）
    first_row = results[0]
    assert any(isinstance(v, (int, float)) for v in first_row.values())


@pytest.mark.slow
def test_e2e_ask_order_count():
    """E2E：订单数（问题 → SQL → 执行 → 结果）。"""
    config = load_config()
    question = "订单数是多少"

    sql = generate_sql_with_knowledge(question, config)
    assert sql is not None

    results = execute_sql(sql, config)
    assert len(results) > 0


@pytest.mark.slow
def test_e2e_forecast():
    """E2E：预测（问题 → 历史数据 → 预测）。"""
    from src.forecasting import forecast_from_question

    config = load_config()
    result = forecast_from_question("预测下个月销售额", config)
    assert "forecast" in result
    assert "historical_data" in result


@pytest.mark.slow
def test_e2e_autonomous_report():
    """E2E：自主分析（主动发现洞察）。"""
    from src.autonomous_analysis import autonomous_report

    config = load_config()
    report = autonomous_report(config)
    assert "insights" in report
    assert "gaps" in report
