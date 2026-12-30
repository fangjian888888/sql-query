"""授权范围解析：并集 + 动态展开（region → 全部门店）。"""
from __future__ import annotations

import pytest

from src import admin_auth
from src.user_scopes import set_user_scopes, resolve_scope, expand_regions_to_stores


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("SQL_QUERY_SCOPES_DB", str(tmp_path / "scopes.sqlite3"))
    yield


def test_resolve_scope_union():
    user = admin_auth.create_user("u1", "password123", "business")
    set_user_scopes(user["id"], [
        {"scope_type": "store", "scope_value": "S1"},
        {"scope_type": "region", "scope_value": "华东"},
        {"scope_type": "region", "scope_value": "华北"},
    ])
    scope = resolve_scope(user["id"])
    assert scope["stores"] == ["S1"]
    assert sorted(scope["regions"]) == sorted(["华北", "华东"])


def test_expand_regions_uses_stores_table(monkeypatch):
    captured = {}

    class _Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params=None):
            captured["sql"] = sql
            captured["params"] = params
        def fetchall(self):
            return [{"store_id": 1}, {"store_id": 2}]

    class _Conn:
        def cursor(self): return _Cur()
        def close(self): pass

    monkeypatch.setattr("src.db.get_connection", lambda config, cursor_class=None, tuple_cursor=False: _Conn())
    from src.user_scopes import clear_expansion_cache
    clear_expansion_cache()
    out = expand_regions_to_stores(["华东"], {"database": {"db_type": "mysql"}}, datasource="practice")
    assert out == ["1", "2"]
    assert "FROM stores" in captured["sql"]
