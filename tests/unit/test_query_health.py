"""失败查询周报（改进 #4）：窗口聚合 + 落库 + 阈值告警。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.audit_store import AuditStore
from src.query_health import FAILURE_RATE_ALERT, run_weekly_report, weekly_failure_report


@pytest.fixture
def store(tmp_path):
    s = AuditStore(path=tmp_path / "ops.sqlite3")
    for payload in [
        {"request_id": "r1", "failed": True, "error_type": "OperationalError"},
        {"request_id": "r2", "failed": True, "error_type": "OperationalError"},
        {"request_id": "r3", "failed": True, "error_type": "KeyError"},
        {"request_id": "r4", "cache_hit": True},
        {"request_id": "r5", "cross_database": True},
        {"request_id": "r6"},
    ]:
        s.append("request_trace", payload)
    # 一条 8 天前的旧记录（应被 7 天窗口排除）
    old = {"request_id": "old", "failed": True, "error_type": "OperationalError"}
    s.append("request_trace", {**old, "timestamp": (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()})
    return s


def test_window_aggregation(store):
    r = weekly_failure_report(store=store)
    assert r["total"] == 6          # 8 天前的排除
    assert r["failed"] == 3
    assert r["failure_rate"] == 0.5
    assert r["error_types"] == {"OperationalError": 2, "KeyError": 1}
    assert r["cache_hit_rate"] == 0.1667
    assert r["cross_db_rate"] == 0.1667


def test_empty_window(store):
    r = weekly_failure_report(days=0, store=store)  # 窗口为 0 → cutoff=now → 全排除
    assert r["total"] == 0 and r["failure_rate"] == 0.0


def test_run_weekly_report_persists_and_alerts(store, monkeypatch):
    monkeypatch.setattr("src.audit_store.AuditStore", lambda: store)
    sent = []
    monkeypatch.setattr("src.notify.notify_alert", lambda alert, cfg: sent.append(alert))
    report = run_weekly_report({})
    assert report["failure_rate"] >= FAILURE_RATE_ALERT  # 50% 触发
    assert len(sent) == 1 and "查询失败率" in sent[0]["message"]
    persisted = store.list("query_health_report")
    assert len(persisted) == 1 and persisted[0]["total"] == 6


def test_below_threshold_no_alert(monkeypatch, tmp_path):
    store = AuditStore(path=tmp_path / "ok.sqlite3")
    store.append("request_trace", {"request_id": "a"})  # 1 成功 0 失败
    monkeypatch.setattr("src.audit_store.AuditStore", lambda: store)
    sent = []
    monkeypatch.setattr("src.notify.notify_alert", lambda alert, cfg: sent.append(alert))
    run_weekly_report({})
    assert sent == []
