"""文章启示吸收 Phase 3：/ask LLM 路径语义校验 → 重生成一次（集成）。

锁定：LLM 生成「能跑但错」的 SQL（口径不符）时，/ask 流程触发一次重生成
（R3=B）；合规 SQL 不触发；governed/verified 路径不被重复校验。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src import web_main as web


@pytest.fixture
def audit_db(tmp_path, monkeypatch):
    store = web.AuditStore(tmp_path / "audit.db")
    monkeypatch.setattr(web, "_audit_store", store)
    return store


@pytest.fixture
def stubbed_llm_path(monkeypatch):
    """强制 LLM 路径（无 VQR / 无 governed），屏蔽 LLM 与执行依赖。"""
    monkeypatch.setattr(
        "src.intent_understanding.understand_intent",
        lambda question, config: {"answerable": True, "intent_type": "query"},
    )
    monkeypatch.setattr("src.verified_query_retrieval.retrieve_verified_query", lambda *a, **kw: None)
    monkeypatch.setattr("src.governed_answer.try_governed_sql", lambda *a, **kw: None)
    monkeypatch.setattr("src.semantic_plan.try_semantic_plan_sql", lambda *a, **kw: None)
    monkeypatch.setattr("src.reasoning_trace.record_trace", MagicMock())


def _stub_regen(monkeypatch, calls, corrected):
    def _regen(bad_sql, error, question, config):
        calls.append((bad_sql, error))
        return corrected
    monkeypatch.setattr("src.sql_generation.regenerate_sql_with_error", _regen)


def test_caliber_violation_triggers_regeneration(client, audit_db, stubbed_llm_path, monkeypatch):
    """问「销售额」但 LLM 生成无 status=2 的 SQL → 口径校验触发重生成一次。"""
    monkeypatch.setattr(web, "generate_sql_with_knowledge", lambda *a, **kw: "SELECT SUM(pay_amount) FROM orders")
    regen_calls: list = []
    _stub_regen(monkeypatch, regen_calls, "SELECT SUM(pay_amount) FROM orders WHERE status = 2")
    monkeypatch.setattr(web, "execute_with_retry", lambda sql, config, *a, **kw: ([{"sales_amount": 100}], sql, 0))

    response = client.post("/ask", json={"question": "销售额", "role": "admin"})
    assert response.status_code == 200
    assert len(regen_calls) == 1, "口径不符应触发重生成一次"
    # 反馈带口径提示（喂回 LLM 的 error 内容）
    assert "口径" in regen_calls[0][1] or "status" in regen_calls[0][1]


def test_compliant_sql_no_regeneration(client, audit_db, stubbed_llm_path, monkeypatch):
    """LLM 生成合规 SQL（有 status=2）→ 不触发重生成（高精度，不误杀）。"""
    monkeypatch.setattr(web, "generate_sql_with_knowledge", lambda *a, **kw: "SELECT SUM(pay_amount) FROM orders WHERE status = 2")
    regen_calls: list = []
    _stub_regen(monkeypatch, regen_calls, "SHOULD_NOT_BE_CALLED")
    monkeypatch.setattr(web, "execute_with_retry", lambda sql, config, *a, **kw: ([{"sales_amount": 100}], sql, 0))

    response = client.post("/ask", json={"question": "销售额", "role": "admin"})
    assert response.status_code == 200
    assert len(regen_calls) == 0, "合规 SQL 不应触发重生成"


def test_governed_path_not_validated(client, audit_db, stubbed_llm_path, monkeypatch):
    """governed 路径（确定性编译）不被语义校验重复触发重生成。

    故意用「若被校验会触口径 finding」的 governed SQL（无 status=2），
    验证校验钩子仅作用于 llm 路径（sql_source 门控）：governed 跳过校验。
    """
    monkeypatch.setattr(
        "src.governed_answer.try_governed_sql",
        lambda *a, **kw: {"sql": "SELECT SUM(pay_amount) FROM orders", "recipe": {}, "signature": None, "join_type": None, "strategy": "single_fact"},
    )
    regen_calls: list = []
    _stub_regen(monkeypatch, regen_calls, "SHOULD_NOT_BE_CALLED")
    monkeypatch.setattr(web, "execute_with_retry", lambda sql, config, *a, **kw: ([{"sales_amount": 100}], sql, 0))

    response = client.post("/ask", json={"question": "销售额", "role": "admin"})
    assert response.status_code == 200
    assert len(regen_calls) == 0, "governed 路径不应触发语义校验重生成"