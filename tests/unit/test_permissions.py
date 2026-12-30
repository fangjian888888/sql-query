import pytest

from src.permissions import (
    PermissionError,
    ROLE_ADMIN,
    ROLE_BUSINESS,
    ROLE_MANAGEMENT,
    apply_column_permission,
    apply_permission,
)


def test_admin_and_management_keep_query_without_row_predicate():
    sql = "SELECT * FROM orders"
    assert "WHERE" not in apply_permission(sql, ROLE_ADMIN, {})
    assert "WHERE" not in apply_permission(sql, ROLE_MANAGEMENT, {})


def test_business_injects_scope_with_existing_where():
    sql = "SELECT * FROM orders WHERE status = 2"
    result = apply_permission(sql, ROLE_BUSINESS, {"store_id": 1})
    assert "store_id = 1" in result
    assert "status = 2" in result


def test_business_injects_scope_before_order_by():
    result = apply_permission("SELECT * FROM orders ORDER BY id", ROLE_BUSINESS, {"region": "华东"})
    assert "WHERE region = '华东'" in result
    assert "ORDER BY" in result


@pytest.mark.parametrize("role,context", [("unknown", {"store_id": 1}), (ROLE_BUSINESS, None), (ROLE_BUSINESS, {})])
def test_fails_closed_for_unknown_role_or_missing_scope(role, context):
    with pytest.raises(PermissionError):
        apply_permission("SELECT * FROM orders", role, context)


def test_business_rejects_multi_table_query_until_table_policies_exist():
    with pytest.raises(PermissionError):
        apply_permission("SELECT * FROM orders o JOIN stores s ON o.store_id=s.id", ROLE_BUSINESS, {"store_id": 1})


def test_column_masking():
    rows = [{"phone": "13131994523", "name": "张三"}]
    assert "*" in apply_column_permission(rows, ROLE_BUSINESS)[0]["phone"]
    assert apply_column_permission(rows, ROLE_ADMIN) == rows


def test_unknown_column_role_fails_closed():
    with pytest.raises(PermissionError):
        apply_column_permission([], "unknown")


# ============================================================
# 审计修复回归：CTE/派生表别名重命名绕过脱敏
# ============================================================

def test_cte_alias_rename_is_still_masked():
    sql = "WITH m AS (SELECT phone AS n FROM customers) SELECT n FROM m"
    rows = [{"n": "13800138000"}]
    out = apply_column_permission(rows, "business", sql=sql)
    assert out[0]["n"] == "138****8000", out


def test_nested_cte_rename_chains_resolve_to_physical_column():
    sql = ("WITH a AS (SELECT id_card AS n FROM customers), "
           "b AS (SELECT n AS x FROM a) SELECT x FROM b")
    out = apply_column_permission([{"x": "310101199001011234"}], "business", sql=sql)
    assert out[0]["x"] == "3101**********1234", out


def test_subquery_in_from_alias_rename_is_still_masked():
    sql = "SELECT t.n FROM (SELECT phone AS n FROM customers) t"
    out = apply_column_permission([{"n": "13800138000"}], "business", sql=sql)
    assert out[0]["n"] == "138****8000", out


def test_literal_alias_and_aggregate_not_masked():
    sql = "SELECT COUNT(*) AS c, 1 AS one FROM customers"
    out = apply_column_permission([{"c": 5, "one": 1}], "business", sql=sql)
    assert out == [{"c": 5, "one": 1}]


def test_legacy_apply_permission_store_and_region_is_or_not_and():
    """审计修复回归：store_id + region 同时存在时 OR 语义，与 user_scopes 一致。"""
    sql = "SELECT * FROM orders"
    result = apply_permission(sql, ROLE_BUSINESS, {"store_id": 1, "region": "华东"})
    upper = result.upper()
    assert "OR" in upper and "STORE_ID = 1" in upper and "REGION = '华东'" in upper
    # 原有 AND 语义会导致 (store_id=1 AND region='华东') 恒空集
