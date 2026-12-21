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
