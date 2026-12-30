"""统一权限组件：business 范围下推、fail closed、拒绝不重试。"""
from __future__ import annotations

import pytest

from src import admin_auth
from src.permission_enforcer import enforce_scope
from src.permissions import PermissionError


@pytest.fixture(autouse=True)
def isolated_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("SQL_QUERY_SCOPES_DB", str(tmp_path / "scopes.sqlite3"))
    yield


def _make_user(username, role, scopes):
    from src.user_scopes import set_user_scopes
    user = admin_auth.create_user(username, "password123", role)
    if scopes:
        set_user_scopes(user["id"], scopes)
    return user


def test_admin_passthrough():
    user = _make_user("adm1", "admin", [])
    sql = "SELECT SUM(pay_amount) FROM orders WHERE status = 2"
    assert enforce_scope(sql, user["id"], {"database": {"db_type": "mysql"}}, datasource="practice") == sql


def test_business_store_scope_injected():
    user = _make_user("biz1", "business", [{"scope_type": "store", "scope_value": "S1"}])
    out = enforce_scope(
        "SELECT SUM(pay_amount) FROM orders WHERE status = 2",
        user["id"], {"database": {"db_type": "mysql"}}, datasource="practice",
    )
    assert "IN ('S1')" in out


def test_business_region_scope_expands_to_stores(monkeypatch):
    user = _make_user("biz2", "business", [{"scope_type": "region", "scope_value": "华东"}])
    monkeypatch.setattr("src.user_scopes.expand_regions_to_stores",
                        lambda regions, config, datasource=None: ["S1", "S2"])
    out = enforce_scope(
        "SELECT SUM(pay_amount) FROM orders",
        user["id"], {"database": {"db_type": "mysql"}}, datasource="practice",
    )
    assert "S1" in out and "S2" in out


def test_business_no_scope_rejected():
    user = _make_user("biz3", "business", [])
    with pytest.raises(PermissionError):
        enforce_scope("SELECT SUM(pay_amount) FROM orders", user["id"],
                      {"database": {"db_type": "mysql"}}, datasource="practice")


def test_business_unknown_table_rejected():
    user = _make_user("biz4", "business", [{"scope_type": "store", "scope_value": "S1"}])
    with pytest.raises(PermissionError):
        enforce_scope("SELECT * FROM secret_table", user["id"],
                      {"database": {"db_type": "mysql"}}, datasource="practice")


def test_business_multi_fact_rejected():
    user = _make_user("biz5", "business", [{"scope_type": "store", "scope_value": "S1"}])
    with pytest.raises(PermissionError):
        enforce_scope(
            "SELECT SUM(pay_amount) FROM orders UNION ALL SELECT SUM(stock_quantity) FROM inventory",
            user["id"], {"database": {"db_type": "mysql"}}, datasource="practice",
        )


def test_permission_error_not_retried(monkeypatch):
    from src import execution
    from src.permissions import PermissionError as PE

    calls = {"regen": 0}

    def fake_regen(*a, **k):
        calls["regen"] += 1
        return "SELECT 1"

    monkeypatch.setattr("src.sql_generation.regenerate_sql_with_error", fake_regen)
    monkeypatch.setattr(execution, "execute_sql", lambda sql, config: (_ for _ in ()).throw(PE("denied")))
    with pytest.raises(PE):
        execution.execute_with_retry("SELECT 1", {"database": {"db_type": "mysql"}}, "q",
                                     sql_transform=lambda c: (_ for _ in ()).throw(PE("denied")))
    assert calls["regen"] == 0
