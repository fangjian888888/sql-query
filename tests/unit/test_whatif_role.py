"""角色由服务端会话派生：请求体自报的 role 被忽略；business 无授权范围时拒绝。"""
from __future__ import annotations

import pytest

from fastapi.testclient import TestClient
from src.web_main import app


@pytest.fixture
def anon(tmp_path, monkeypatch):
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "identity.db"))
    monkeypatch.setattr("src.auth_routes.load_config", lambda: {"admin": {"username": "admin", "password": "1234"}})
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 51000))
    r = client.post("/auth/login", json={"username": "admin", "password": "1234"})
    csrf = r.json()["csrf_token"]
    assert client.post("/auth/password", json={"password": "new-password-test"}, headers={"x-csrf-token": csrf}).status_code == 200
    relogin = client.post("/auth/login", json={"username": "admin", "password": "new-password-test"})
    client.headers["x-csrf-token"] = relogin.json()["csrf_token"]
    return client


def _login_as(client, username, password):
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf_token"]
    return client


def test_whatif_rejects_business_without_scope(anon):
    from src import admin_auth
    admin_auth.create_user("biz1", "password123", "business")
    _login_as(anon, "biz1", "password123")
    r = anon.post("/whatif", json={"question": "总销售额", "scenarios": [{"name": "a", "change_pct": 10}]})
    assert r.status_code == 403


def test_whatif_ignores_client_supplied_role(anon, monkeypatch):
    """admin 会话发送 role='root' 也应被忽略（服务端身份为准），走正常基线查询。"""
    monkeypatch.setattr("src.web_main.generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, c: [{"v": 100}])
    r = anon.post("/whatif", json={"question": "总销售额", "scenarios": [{"name": "a", "change_pct": 10}], "role": "root"})
    assert r.status_code == 200


def test_whatif_admin_baseline_unchanged(anon, monkeypatch):
    """admin 默认路径行为不变（基线走真实查询，scenario 输出结构不变）。"""
    monkeypatch.setattr("src.web_main.generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, c: [{"v": 100}])  # whatif 内函数级 import
    r = anon.post("/whatif", json={"question": "总销售额", "scenarios": [{"name": "a", "change_pct": 10}]})
    assert r.status_code == 200
    analysis = r.json()["report"]["analysis"]
    assert analysis["baseline_value"] == 100.0
