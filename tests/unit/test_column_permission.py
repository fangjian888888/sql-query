"""列级脱敏别名溯源（修复 SELECT phone AS contact 绕过明文泄漏的 P0）。"""
from __future__ import annotations

import pytest

from src.permissions import apply_column_permission, PermissionError


ROWS = [{"phone": "13800001111", "email": "a@b.com", "name": "张三"}]


def test_admin_and_management_untouched():
    assert apply_column_permission(ROWS, role="admin") == ROWS
    assert apply_column_permission(ROWS, role="management") == ROWS


def test_unknown_role_rejected():
    with pytest.raises(PermissionError):
        apply_column_permission(ROWS, role="root")


def test_exact_name_still_masked():
    out = apply_column_permission([{"phone": "13800001111"}], role="business")
    assert out[0]["phone"].startswith("138****")


def test_case_insensitive_alias_with_sql():
    """SELECT phone AS CONTACT（大写别名）——溯源命中物理列 phone，脱敏。
    （无 SQL 上下文时大写别名原理上不可判定，安全依赖调用点必须传 SQL。）"""
    sql = "SELECT phone AS CONTACT FROM customers"
    out = apply_column_permission([{"CONTACT": "13800001111"}], role="business", sql=sql)
    assert out[0]["CONTACT"].startswith("138****")


def test_alias_source_traced_to_physical_column():
    """SELECT phone AS contact —— 别名溯源到物理列 phone，按 phone 规则脱敏。"""
    sql = "SELECT phone AS contact, name FROM customers"
    out = apply_column_permission([{"contact": "13800001111", "name": "张三"}], role="business", sql=sql)
    assert out[0]["contact"].startswith("138****")
    assert out[0]["name"] == "张三"


def test_expression_containing_sensitive_column_masked():
    """表达式列含敏感物理列 → 保守脱敏。"""
    sql = "SELECT UPPER(phone) AS contact_copy FROM customers"
    out = apply_column_permission([{"contact_copy": "13800001111"}], role="business", sql=sql)
    assert out[0]["contact_copy"].startswith("138****")


def test_select_star_falls_back_to_output_name():
    """SELECT * 无法静态展开：退回按输出列名判定（物理名即列名，仍可匹配）。"""
    sql = "SELECT * FROM customers"
    out = apply_column_permission([{"phone": "13800001111"}], role="business", sql=sql)
    assert out[0]["phone"].startswith("138****")


def test_unparseable_sql_falls_back_to_output_name():
    sql = "THIS IS NOT SQL"
    out = apply_column_permission([{"phone": "13800001111"}], role="business", sql=sql)
    assert out[0]["phone"].startswith("138****")


def test_non_sensitive_alias_not_masked():
    """非敏感列的别名不得误脱敏。"""
    sql = "SELECT pay_amount AS contact, name AS phone_label FROM orders"
    rows = [{"contact": 123.45, "phone_label": "张三"}]
    out = apply_column_permission(rows, role="business", sql=sql)
    assert out[0]["contact"] == 123.45
    assert out[0]["phone_label"] == "张三"
