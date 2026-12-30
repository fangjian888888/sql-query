"""批次④ P2 清理回归：stores closing+commit、login 503、admin/errors limit 语义。"""
from __future__ import annotations

import sqlite3

import pytest

from fastapi.testclient import TestClient
from src.web_main import app


def test_audit_store_persists_after_reopen(tmp_path, monkeypatch):
    """closing 改造后写操作必须真实落盘（with conn 自动 commit 语义已由显式 commit 替代）。"""
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    from src.audit_store import AuditStore
    AuditStore().append("perf", {"v": 1})
    # 新连接读 → 数据在
    assert AuditStore().count("perf") == 1


def test_actions_store_persists_insert_and_update(tmp_path, monkeypatch):
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    from src.actions import ActionStore
    store = ActionStore(tmp_path / "actions.db")
    row = store.insert({"action_type": "notify", "question": "q", "sql": "SELECT 1"})
    assert row["public_id"].startswith("act-")
    updated = store.update_status(row["public_id"], "done", note="ok")
    assert updated["status"] == "done"
    # 新实例验证持久化
    store2 = ActionStore(tmp_path / "actions.db")
    assert store2.update_status(row["public_id"], "done")["status"] == "done"


def test_approval_store_persists(tmp_path, monkeypatch):
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    from src.approval_store import ApprovalStore
    store = ApprovalStore(tmp_path / "approval.db")
    store.record_metric_decision("practice", "sales_amount", "1.1.0", "admin", "approved")
    assert "sales_amount" in store.approved_metrics("practice")
    assert "sales_amount" in ApprovalStore(tmp_path / "approval.db").approved_metrics("practice")


def test_login_503_when_auth_db_broken(monkeypatch):
    """认证存储故障 → 503（而不是误导性的 401 密码错误）。"""
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", "/nonexistent-dir-impossible/x/identity.db")
    monkeypatch.setattr("src.auth_routes.load_config", lambda: {"admin": {"username": "admin", "password": "1234"}})
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 51000))
    r = client.post("/auth/login", json={"username": "admin", "password": "1234"})
    assert r.status_code == 503, r.text


def test_admin_errors_limit_semantics(tmp_path, monkeypatch):
    """limit 直接下发存储层；total 是全量计数而非切片长度。"""
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "identity.db"))
    monkeypatch.setattr("src.auth_routes.load_config", lambda: {"admin": {"username": "admin", "password": "1234"}})
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 51000))
    r = client.post("/auth/login", json={"username": "admin", "password": "1234"})
    csrf = r.json()["csrf_token"]
    client.post("/auth/password", json={"password": "new-password-test"}, headers={"x-csrf-token": csrf})
    csrf = client.post("/auth/login", json={"username": "admin", "password": "new-password-test"}).json()["csrf_token"]
    client.headers["x-csrf-token"] = csrf
    import src.web_admin as wa
    import src.web_main as wm
    from src.audit_store import AuditStore
    store = AuditStore(tmp_path / "ops.sqlite3")
    # admin 端点已拆到 web_admin（改进 #5）：两个模块的 _audit_store 都要指向临时库
    monkeypatch.setattr(wm, "_audit_store", store)
    monkeypatch.setattr(wa, "_audit_store", store)
    for i in range(7):
        store.append("error", {"n": i})
    r = client.get("/admin/errors?limit=3")
    body = r.json()
    assert body["total"] == 7
    assert len(body["errors"]) == 3
    assert body["errors"][-1]["n"] == 6  # 最近优先语义保持
