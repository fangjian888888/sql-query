"""审计身份绑定测试。

背景：/ask 与 /ask-multi 此前把审计 user 硬编码为 "web" / "cached"，
且 /ask-multi 完全没有审计——企业合规场景下无法溯源到真实提问人。
本文件锁定：审计必须记录真实登录身份，且多步查询同样入审计。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src import web_main as web
from src.sql_policy import enforce_row_limit


@pytest.fixture
def audit_db(tmp_path, monkeypatch):
    store = web.AuditStore(tmp_path / "audit.db")
    monkeypatch.setattr(web, "_audit_store", store)
    return store


@pytest.fixture
def stubbed(monkeypatch):
    """屏蔽 LLM 与数据库执行依赖，只保留编排与审计链路。"""
    monkeypatch.setattr(
        "src.intent_understanding.understand_intent",
        lambda question, config: {"answerable": True, "intent_type": "query"},
    )
    monkeypatch.setattr("src.governed_answer.try_governed_sql", lambda *a, **kw: None)
    monkeypatch.setattr(web, "generate_sql_with_knowledge", lambda *a, **kw: "SELECT id FROM orders")
    monkeypatch.setattr(
        web, "execute_with_retry",
        lambda sql, config, *a, **kw: ([{"id": 1}], enforce_row_limit(sql, config), 0),
    )
    monkeypatch.setattr(web, "record_usage", MagicMock())
    monkeypatch.setattr("src.reasoning_trace.record_trace", MagicMock())


def test_ask_audit_records_real_identity(client, audit_db, stubbed):
    """审计 user 必须是登录用户名，而不是硬编码 'web'。"""
    response = client.post("/ask", json={"question": "总销售额是多少", "role": "admin"})

    assert response.status_code == 200, response.text
    records = audit_db.list("audit")
    assert records, "问数成功却未写审计"
    users = {r["user"] for r in records}
    assert "web" not in users, "审计仍是硬编码占位身份"
    assert users == {"admin"}


def test_ask_cache_hit_records_real_identity(client, audit_db, stubbed):
    """缓存命中路径同样要记录真实身份（此前是 'cached'）。"""
    first = client.post("/ask", json={"question": "重复问题审计", "role": "admin"})
    assert first.status_code == 200, first.text
    second = client.post("/ask", json={"question": "重复问题审计", "role": "admin"})
    assert second.status_code == 200, second.text
    assert second.json()["explanation"].get("cache_hit") is True

    users = {r["user"] for r in audit_db.list("audit")}
    assert "cached" not in users
    assert users == {"admin"}


def test_ask_multi_writes_audit(client, audit_db, stubbed, monkeypatch):
    """多步查询此前完全无审计，必须补上。"""
    monkeypatch.setattr(
        "src.sql_generation.generate_sql_multi_step",
        lambda question, config: {
            "is_complex": True,
            "steps": [
                {"step": 1, "question": "第一步", "sql": "SELECT id FROM orders", "purpose": "p"},
                {"step": 2, "question": "第二步", "sql": "SELECT id FROM orders", "purpose": "p"},
            ],
            "final_analysis": "done",
        },
    )

    response = client.post("/ask-multi", json={"question": "对比两批数据", "role": "admin"})

    assert response.status_code == 200, response.text
    records = audit_db.list("audit")
    assert records, "多步查询未写审计"
    assert {r["user"] for r in records} == {"admin"}
    # 多步 SQL 应全部留痕，便于合规回溯
    assert records[-1]["sql"].count(";") == 1


def test_audit_actor_falls_back_when_unauthenticated():
    """无认证上下文时降级为 unknown，不得抛错。"""

    class _Req:
        state = object()

    assert web._audit_actor(None) == "unknown"
    assert web._audit_actor(_Req()) == "unknown"
