"""自纠错结果合理性检查测试（空结果触发一次语义复核）。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src import execution


def test_empty_result_triggers_review():
    """执行成功但结果为空 → 复核重生成一次，返回复核结果。"""
    calls = {"n": 0}

    def fake_execute_sql(sql, config):
        calls["n"] += 1
        if calls["n"] == 1:
            return []  # 首次空结果
        return [{"store_name": "A", "sales": 100}]  # 复核后有结果

    with patch.object(execution, "execute_sql", side_effect=fake_execute_sql), \
         patch("src.sql_generation.regenerate_sql_with_error", return_value="SELECT 2"):
        results, final_sql, retry_count = execution.execute_with_retry(
            "SELECT 1", {}, "各门店的销售额")

    assert results == [{"store_name": "A", "sales": 100}]
    assert final_sql == "SELECT 2"
    assert retry_count == 1


def test_non_empty_result_no_review():
    """结果非空 → 不触发复核，直接返回。"""
    with patch.object(execution, "execute_sql", return_value=[{"x": 1}]), \
         patch("src.sql_generation.regenerate_sql_with_error") as mock_regen:
        results, final_sql, retry_count = execution.execute_with_retry(
            "SELECT 1", {}, "总销售额")

    assert results == [{"x": 1}]
    assert retry_count == 0
    mock_regen.assert_not_called()


def test_review_failure_returns_original_empty():
    """复核重生成抛异常 → 返回原空结果，不抛错。"""
    with patch.object(execution, "execute_sql", return_value=[]), \
         patch("src.sql_generation.regenerate_sql_with_error", side_effect=RuntimeError("LLM 故障")):
        results, final_sql, retry_count = execution.execute_with_retry(
            "SELECT 1", {}, "各门店的销售额")

    assert results == []
    assert final_sql == "SELECT 1"
    assert retry_count == 0


def test_review_same_sql_no_double_execute():
    """复核返回相同 SQL → 不重复执行，直接返回原空结果。"""
    with patch.object(execution, "execute_sql", return_value=[]), \
         patch("src.sql_generation.regenerate_sql_with_error", return_value="SELECT 1"):
        results, final_sql, retry_count = execution.execute_with_retry(
            "SELECT 1", {}, "各门店的销售额")

    assert results == []
    assert retry_count == 0
