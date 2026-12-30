"""跨库权限：business 的分库聚合注入范围谓词；未声明 scope_columns 拒绝。"""
from __future__ import annotations

import pytest

from src import admin_auth
from src.cross_query import DatasourceStep, MultiDatasourceExecutor
from src.permissions import PermissionError


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("SQL_QUERY_SCOPES_DB", str(tmp_path / "scopes.sqlite3"))
    yield


def _business_with_scope():
    from src.user_scopes import set_user_scopes
    user = admin_auth.create_user("bizx", "password123", "business")
    set_user_scopes(user["id"], [{"scope_type": "store", "scope_value": "S1"}])
    return user


def test_cross_aggregation_injects_scope_predicate(monkeypatch):
    user = _business_with_scope()
    captured = {}

    class _Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql):
            captured["sql"] = sql
        def fetchall(self):
            return [{"sales_amount": 1.0}]

    class _Conn:
        def cursor(self): return _Cur()
        def close(self): pass

    monkeypatch.setattr("src.sql_dialect.connect", lambda *a, **k: _Conn())
    monkeypatch.setattr("src.sql_dialect.dict_cursor_class", lambda db_type: None)
    executor = MultiDatasourceExecutor({"database": {"db_type": "mysql", "datasources": {
        "practice": {"host": "localhost", "port": 3307, "user": "root", "password": "x", "database": "smart_query"},
        "supplier": {"host": "localhost", "port": 3307, "user": "root", "password": "x", "database": "supplier_db"},
    }}}, user_id=user["id"])
    step = DatasourceStep(datasource="practice", fact_table="orders", metric="sales_amount",
                          expression="SUM(pay_amount)", group_keys={}, default_filters=["status=2"])
    out = executor.execute_aggregation(step)
    assert out == [{"sales_amount": 1.0}]
    assert "orders.store_id IN ('S1')" in captured["sql"]


def test_cross_aggregation_undeclared_fact_refused(monkeypatch):
    user = _business_with_scope()
    executor = MultiDatasourceExecutor({"database": {"db_type": "mysql", "datasources": {
        "practice": {"host": "localhost", "port": 3307, "user": "root", "password": "x", "database": "smart_query"},
        "supplier": {"host": "localhost", "port": 3307, "user": "root", "password": "x", "database": "supplier_db"},
    }}}, user_id=user["id"])
    step = DatasourceStep(datasource="supplier", fact_table="purchase_orders", metric="purchase_amount",
                          expression="SUM(total_amount)", group_keys={}, default_filters=[])
    with pytest.raises(PermissionError):
        executor.execute_aggregation(step)


def test_cross_aggregation_fail_closed_without_identity(monkeypatch):
    """审计修复：user_id 缺失/用户已删除时必须拒绝，不得静默跳过范围谓词。"""
    from src.user_scopes import set_user_scopes
    user = _business_with_scope()
    set_user_scopes(user["id"], [])
    step = DatasourceStep(datasource="practice", fact_table="orders", metric="sales_amount",
                          expression="SUM(pay_amount)", group_keys={}, default_filters=[])
    cfg = {"database": {"db_type": "mysql", "datasources": {
        "practice": {"host": "localhost", "port": 3307, "user": "root", "password": "x", "database": "smart_query"}}}}
    # 未认证
    with pytest.raises(PermissionError):
        MultiDatasourceExecutor(cfg, user_id=None).execute_aggregation(step)
    # 用户已删除：直接构造不存在的 user_id
    with pytest.raises(PermissionError):
        MultiDatasourceExecutor(cfg, user_id=999999).execute_aggregation(step)
