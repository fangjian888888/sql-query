"""MCP server 安全审计：role 必填（杜绝默认 admin 全权）+ 调用落审计库。"""
from __future__ import annotations

import inspect
import json

import pytest

import src.mcp_server as ms

# @mcp.tool() 把 ask 包装成 FunctionTool；测试通过 .fn 访问原始函数
ASK = ms.ask.fn


def test_ask_role_has_no_default_admin():
    """role 参数不允许默认值：任何调用方省略 role 即静默获得 admin 全权是 P0 漏洞。"""
    sig = inspect.signature(ASK)
    assert sig.parameters["role"].default is inspect.Parameter.empty


def test_ask_rejects_unknown_role():
    with pytest.raises(ValueError, match="unknown role"):
        ASK(question="总销售额", role="root")


def test_ask_records_audit(tmp_path, monkeypatch):
    """每次 MCP ask 都必须以 user=mcp 落审计库（与 web 版同等的可溯源能力）。"""
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    store = ms.AuditStore(tmp_path / "ops.sqlite3")
    monkeypatch.setattr(ms, "_audit_store", store)
    monkeypatch.setattr(ms, "generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")
    monkeypatch.setattr(ms, "execute_with_retry", lambda sql, c, q, sql_transform: ([{"v": 1}], "SELECT 1 AS v", 0))

    result = ASK(question="总销售额是多少", role="admin")
    assert result["row_count"] == 1
    audits = store.list("audit", limit=10)
    assert len(audits) == 1
    rec = audits[0]
    assert rec["user"] == "mcp"
    assert rec["role"] == "admin"
    assert rec["question"] == "总销售额是多少"
    assert rec["sql"] == "SELECT 1 AS v"
    assert rec["row_count"] == 1


def test_ask_failure_still_records_audit(tmp_path, monkeypatch):
    """执行失败也要留痕（执行失败不留审计 = 审计旁路）。"""
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    store = ms.AuditStore(tmp_path / "ops.sqlite3")
    monkeypatch.setattr(ms, "_audit_store", store)
    monkeypatch.setattr(ms, "generate_sql_with_knowledge", lambda q, c: "SELECT 1 AS v")

    def boom(sql, c, q, sql_transform):
        raise RuntimeError("db down")

    monkeypatch.setattr(ms, "execute_with_retry", boom)
    with pytest.raises(RuntimeError):
        ASK(question="总销售额是多少", role="admin")
    audits = store.list("audit", limit=10)
    assert len(audits) == 1 and audits[0]["row_count"] == 0
