"""forecasting.forecast_from_question：指标识别（不再硬编码销售额）。"""
from __future__ import annotations

import pytest

import src.forecasting as fc


def test_detect_metric_sales_default():
    tpl = fc._detect_metric("预测下个月销售额")
    assert tpl["agg"] == "SUM(o.pay_amount)" and tpl["filter"] == "o.status = 2"


def test_detect_metric_order_count():
    tpl = fc._detect_metric("预测下个月的订单数")
    assert tpl["agg"] == "COUNT(*)" and tpl["filter"] == ""


def test_detect_metric_refund():
    tpl = fc._detect_metric("预测退款金额趋势")
    assert "refund_amount" in tpl["agg"] and "refunds" in tpl["source"]


def test_forecast_from_question_uses_metric_sql(tmp_path, monkeypatch):
    """生成的时序 SQL 按问题指标变化，不再固定销售额。"""
    captured = {}

    def fake_execute(sql, cfg):
        captured["sql"] = sql
        return [{"month": "2026-01", "metric": 100.0}, {"month": "2025-12", "metric": 120.0}]

    monkeypatch.setattr("src.execution.execute_sql", fake_execute)
    monkeypatch.setattr("src.permissions.apply_permission", lambda sql, **kw: sql)

    result = fc.forecast_from_question("预测下个月的订单数", {"database": {"db_type": "mysql"}})
    assert "COUNT(*)" in captured["sql"]
    assert result["historical_data"] == [120.0, 100.0]  # 倒序转正序
    assert result["forecast"]["forecasts"]  # 数据足够，有预测值


def test_forecast_from_question_insufficient_data(tmp_path, monkeypatch):
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, cfg: [])
    monkeypatch.setattr("src.permissions.apply_permission", lambda sql, **kw: sql)
    result = fc.forecast_from_question("预测销售额", {"database": {"db_type": "mysql"}})
    assert result["forecast"]["model"] == "none"
