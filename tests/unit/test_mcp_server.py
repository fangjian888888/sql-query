"""MCP server 安全审计：服务账号执行（不接受调用方自报角色）+ 调用落审计库。"""
from __future__ import annotations

import inspect

import pytest

import src.mcp_server as ms

ASK = ms.ask


def test_ask_has_no_role_parameter():
    """ask 不再接受 role 参数：角色由服务账号决定，杜绝调用方自报 admin。"""
    sig = inspect.signature(ASK)
    assert "role" not in sig.parameters
    assert "user_context" not in sig.parameters


def test_ask_requires_service_account(tmp_path, monkeypatch):
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    with pytest.raises(RuntimeError, match="服务账号"):
        ASK(question="总销售额")


def test_ask_records_audit(tmp_path, monkeypatch):
    """每次 MCP ask 都必须以服务账号身份落审计库。"""
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    from src import admin_auth
    admin_auth.create_user("mcp-service", "password123", "admin")
    store = ms.AuditStore(tmp_path / "ops.sqlite3")
    monkeypatch.setattr(ms, "_audit_store", store)
    monkeypatch.setattr(ms, "generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")
    monkeypatch.setattr(ms, "execute_with_retry", lambda sql, c, q, sql_transform: ([{"v": 1}], "SELECT 1 AS v", 0))

    result = ASK(question="总销售额是多少")
    assert result["row_count"] == 1
    audits = store.list("audit", limit=10)
    assert len(audits) == 1
    rec = audits[0]
    assert rec["user"] == "mcp-service"
    assert rec["role"] == "admin"
    assert rec["question"] == "总销售额是多少"
    assert rec["sql"] == "SELECT 1 AS v"
    assert rec["row_count"] == 1


def test_ask_failure_still_records_audit(tmp_path, monkeypatch):
    """执行失败也要留痕（执行失败不留审计 = 审计旁路）。"""
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    from src import admin_auth
    admin_auth.create_user("mcp-service", "password123", "admin")
    store = ms.AuditStore(tmp_path / "ops.sqlite3")
    monkeypatch.setattr(ms, "_audit_store", store)
    monkeypatch.setattr(ms, "generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")

    def boom(sql, c, q, sql_transform):
        raise RuntimeError("db down")

    monkeypatch.setattr(ms, "execute_with_retry", boom)
    with pytest.raises(RuntimeError):
        ASK(question="总销售额是多少")
    audits = store.list("audit", limit=10)
    assert len(audits) == 1 and audits[0]["row_count"] == 0
