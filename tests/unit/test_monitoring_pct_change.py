"""monitoring.pct_change 环比告警：基线来自检查历史，首次检查只建基线。"""
from __future__ import annotations

import pytest

import src.monitoring as mon
from src.audit_store import AuditStore


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(mon, "_store", lambda: AuditStore(tmp_path / "operations.sqlite3"))
    return tmp_path


def _patch_query(monkeypatch, value):
    monkeypatch.setattr("src.sql_generation.generate_sql_with_knowledge", lambda q, c: "SELECT 1")
    monkeypatch.setattr("src.permissions.apply_permission", lambda sql, **kw: sql)
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, c: [{"v": value}] if value is not None else [])


CONFIG = {"database": {"db_type": "mysql"}}


def _monitor(threshold=20.0):
    return {
        "id": "mon-test01",
        "name": "环比监控",
        "question": "总销售额",
        "threshold_type": "pct_change",
        "threshold_value": threshold,
        "owner": "op",
        "role": "admin",
        "enabled": True,
    }


def test_first_check_builds_baseline_no_alert(isolated_store, monkeypatch):
    _patch_query(monkeypatch, 100.0)
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["status"] == "normal"
    assert r["pct_change"] is None and r["baseline"] is None


def test_pct_change_alert_on_spike(isolated_store, monkeypatch):
    _patch_query(monkeypatch, 100.0)
    mon.check_monitor(_monitor(), CONFIG)
    _patch_query(monkeypatch, 150.0)  # +50% > 20%
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["status"] == "alert"
    assert r["pct_change"] == 50.0 and r["baseline"] == 100.0


def test_pct_change_normal_within_threshold(isolated_store, monkeypatch):
    _patch_query(monkeypatch, 100.0)
    mon.check_monitor(_monitor(), CONFIG)
    _patch_query(monkeypatch, 110.0)  # +10% ≤ 20%
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["status"] == "normal"
    assert r["pct_change"] == 10.0


def test_pct_change_negative_drop_alerts(isolated_store, monkeypatch):
    _patch_query(monkeypatch, 100.0)
    mon.check_monitor(_monitor(), CONFIG)
    _patch_query(monkeypatch, 60.0)  # -40%，下降也告警
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["status"] == "alert"
    assert r["pct_change"] == -40.0


def test_pct_change_zero_baseline_no_crash(isolated_store, monkeypatch):
    _patch_query(monkeypatch, 0.0)
    mon.check_monitor(_monitor(), CONFIG)
    _patch_query(monkeypatch, 50.0)  # 基线为 0：跳过计算，不告警
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["status"] == "normal"
    assert r["pct_change"] is None


def test_no_data_does_not_pollute_baseline(isolated_store, monkeypatch):
    _patch_query(monkeypatch, 100.0)
    mon.check_monitor(_monitor(), CONFIG)
    _patch_query(monkeypatch, None)  # no_data
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["status"] == "no_data"
    _patch_query(monkeypatch, 120.0)  # 基线仍是 100 而非空值
    r = mon.check_monitor(_monitor(), CONFIG)
    assert r["baseline"] == 100.0
