"""问数执行失败的用户可见行为测试。

背景：execute_with_retry 抛错时曾直接冒泡成 HTTP 500，用户只看到
"Internal Server Error"，既不知道原因也没有审计留痕。
本文件锁定：执行失败必须返回 200 + 结构化提示，并写审计与轨迹。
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
def stubbed_up_to_execution(monkeypatch):
    """屏蔽 LLM 依赖，让流程走到执行阶段。"""
    monkeypatch.setattr(
        "src.intent_understanding.understand_intent",
        lambda question, config: {"answerable": True, "intent_type": "query"},
    )
    monkeypatch.setattr("src.governed_answer.try_governed_sql", lambda *a, **kw: None)
    monkeypatch.setattr(web, "generate_sql_with_knowledge", lambda *a, **kw: "SELECT * FROM missing_table")
    monkeypatch.setattr("src.reasoning_trace.record_trace", MagicMock())


def test_execution_failure_returns_structured_error(client, audit_db, stubbed_up_to_execution, monkeypatch):
    """数据库错误不得变成 500。"""
    import pymysql

    def _boom(sql, config, *a, **kw):
        raise pymysql.err.ProgrammingError(1146, "Table 'db.missing_table' doesn't exist")

    monkeypatch.setattr(web, "execute_with_retry", _boom)

    response = client.post("/ask", json={"question": "查一个不存在的表", "role": "admin"})

    assert response.status_code == 200, "执行失败不应返回 5xx"
    body = response.json()
    assert body["results"] == []
    assert body["row_count"] == 0
    # 用户能看到原因与建议，而不是空白
    assert "⚠️" in body["highlights"]
    assert "ProgrammingError" in body["explanation"]["error_type"]
    # 失败也要留痕（审计 + 轨迹）
    assert audit_db.list("audit"), "失败路径未写审计"
    traces = audit_db.list("request_trace")
    assert any(t.get("failed") for t in traces), "失败路径未写 request_trace"


def test_execution_failure_records_metric(client, audit_db, stubbed_up_to_execution, monkeypatch):
    """失败要计入 Prometheus 的 sql_execution_total{status=error}。"""
    from prometheus_client import REGISTRY

    import pymysql

    before = REGISTRY.get_sample_value("sql_execution_total", {"status": "error"}) or 0.0

    def _boom(sql, config, *a, **kw):
        raise pymysql.err.OperationalError(2003, "Can't connect to MySQL server")

    monkeypatch.setattr(web, "execute_with_retry", _boom)

    response = client.post("/ask", json={"question": "连不上的库", "role": "admin"})

    assert response.status_code == 200
    after = REGISTRY.get_sample_value("sql_execution_total", {"status": "error"}) or 0.0
    assert after > before, "执行失败未计入 error 指标"


def test_permission_error_also_handled(client, audit_db, stubbed_up_to_execution, monkeypatch):
    """权限类错误（business 多表拒绝）同样要友好返回。"""
    def _boom(sql, config, *a, **kw):
        raise PermissionError("Business row policy currently requires exactly one physical table")

    monkeypatch.setattr(web, "execute_with_retry", _boom)

    response = client.post(
        "/ask",
        json={"question": "各门店销售额", "role": "business", "user_context": {"store_id": 1}},
    )

    assert response.status_code == 200
    assert response.json()["explanation"]["error_type"] == "PermissionError"
