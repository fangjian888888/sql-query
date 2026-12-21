"""/whatif 基线查询不再硬编码 admin：角色显式声明 + business 行级过滤 + 未知角色拒绝。"""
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


def test_whatif_rejects_business_without_scope(anon):
    r = anon.post("/whatif", json={"baseline_value": 100, "scenarios": [{"name": "a", "change_pct": 10}], "role": "business"})
    assert r.status_code == 403


def test_whatif_rejects_unknown_role(anon):
    r = anon.post("/whatif", json={"baseline_value": 100, "scenarios": [{"name": "a", "change_pct": 10}], "role": "root"})
    assert r.status_code == 403


def test_whatif_admin_baseline_unchanged(anon, monkeypatch):
    """admin 默认路径行为不变（基线走真实查询，scenario 输出结构不变）。"""
    monkeypatch.setattr("src.web_main.generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, c: [{"v": 100}])  # whatif 内函数级 import
    r = anon.post("/whatif", json={"question": "总销售额", "scenarios": [{"name": "a", "change_pct": 10}]})
    assert r.status_code == 200
    analysis = r.json()["report"]["analysis"]
    assert analysis["baseline_value"] == 100.0
