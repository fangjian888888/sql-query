"""监控调度器 + webhook 通知渠道。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import src.scheduler as sched
from src.scheduler import MonitorScheduler, is_due, run_due_monitors

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


# --- is_due 纯函数 ---

def test_is_due_no_history():
    assert is_due(None, 60, NOW)


def test_is_due_not_yet():
    last = NOW - timedelta(minutes=10)
    assert not is_due(last.isoformat(), 60, NOW)


def test_is_due_elapsed():
    last = NOW - timedelta(minutes=61)
    assert is_due(last.isoformat(), 60, NOW)


def test_is_due_bad_timestamp_fails_open():
    """时间戳解析失败 → 保守检查（fail-open）。"""
    assert is_due("not-a-date", 60, NOW)


def test_is_due_naive_timestamp_treated_as_utc():
    last = NOW - timedelta(hours=2)
    assert is_due(last.replace(tzinfo=None).isoformat(), 60, NOW)


# --- run_due_monitors ---

@pytest.fixture()
def scheduler_env(monkeypatch, tmp_path):
    """隔离环境：独立 AuditStore + 假检查函数。"""
    from src.audit_store import AuditStore

    store = AuditStore(path=tmp_path / "ops.sqlite3")
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    checks = []
    monitors = []

    def fake_check(monitor, config):
        checks.append(monitor["id"])
        if monitor["name"] == "告警监控":
            return {"monitor_id": monitor["id"], "name": monitor["name"], "status": "alert", "checked_at": NOW.isoformat()}
        return {"monitor_id": monitor["id"], "name": monitor["name"], "status": "normal", "checked_at": NOW.isoformat()}

    monkeypatch.setattr("src.monitoring.check_monitor", fake_check)
    monkeypatch.setattr("src.monitoring.list_monitors", lambda enabled_only=False: [m for m in monitors if m.get("enabled", True)] if enabled_only else monitors)
    notified = []

    def fake_notify(alert, config):
        notified.append(alert["name"])
        return True

    monkeypatch.setattr("src.notify.notify_alert", fake_notify)
    return {"store": store, "checks": checks, "monitors": monitors, "notified": notified}


def test_run_due_checks_only_overdue(scheduler_env, monkeypatch):
    env = scheduler_env
    overdue = {"id": "mon-1", "name": "到期监控", "interval_minutes": 60, "enabled": True}
    fresh = {"id": "mon-2", "name": "刚检查过", "interval_minutes": 60, "enabled": True}
    env["monitors"].extend([overdue, fresh])
    # mon-2 十分钟前刚检查过 → 不应再查
    env["store"].append("monitor_check", {"monitor_id": "mon-2", "value": 1, "status": "normal", "checked_at": (NOW - timedelta(minutes=10)).isoformat()})
    alerts = run_due_monitors({}, now=NOW)
    assert env["checks"] == ["mon-1"]
    assert alerts == []  # normal 无告警


def test_run_due_alert_records_and_notifies(scheduler_env):
    env = scheduler_env
    env["monitors"].append({"id": "mon-9", "name": "告警监控", "interval_minutes": 60, "enabled": True})
    alerts = run_due_monitors({}, now=NOW)
    assert [a["name"] for a in alerts] == ["告警监控"]
    assert env["notified"] == ["告警监控"]
    assert env["store"].count("alert") == 1


def test_run_due_single_failure_does_not_stop_others(scheduler_env, monkeypatch):
    env = scheduler_env
    bad = {"id": "mon-bad", "name": "会炸的", "interval_minutes": 60, "enabled": True}
    good = {"id": "mon-good", "name": "正常的", "interval_minutes": 60, "enabled": True}
    env["monitors"].extend([bad, good])

    def flaky(monitor, config):
        if monitor["id"] == "mon-bad":
            raise RuntimeError("db down")
        env["checks"].append(monitor["id"])
        return {"monitor_id": monitor["id"], "name": monitor["name"], "status": "normal", "checked_at": NOW.isoformat()}

    monkeypatch.setattr("src.monitoring.check_monitor", flaky)
    alerts = run_due_monitors({}, now=NOW)
    assert "mon-good" in env["checks"]  # 后面的监控仍被检查
    assert alerts == []


def test_disabled_monitor_skipped(scheduler_env):
    env = scheduler_env
    env["monitors"].append({"id": "mon-x", "name": "已禁用", "interval_minutes": 60, "enabled": False})
    run_due_monitors({}, now=NOW)
    assert env["checks"] == []


# --- 线程 ---

def test_scheduler_start_idempotent_and_stop():
    s = MonitorScheduler(config_provider=lambda: {"monitoring": {"scheduler": {"enabled": True}}}, tick_seconds=0.05)
    s.start()
    s.start()  # 幂等：不会重复起线程（内部判断 running）
    assert s.running
    s.stop(timeout=2)
    assert not s.running


def test_scheduler_loop_survives_exceptions(monkeypatch):
    """tick 内异常不打死线程。"""
    calls = []

    def boom(config):
        calls.append(1)
        raise RuntimeError("x")

    monkeypatch.setattr("src.scheduler.run_due_monitors", boom)
    s = MonitorScheduler(config_provider=lambda: {}, tick_seconds=0.05)
    s.start()
    import time
    deadline = time.time() + 3
    while len(calls) < 3 and time.time() < deadline:
        time.sleep(0.05)
    s.stop(timeout=2)
    assert len(calls) >= 3


# --- notify webhook ---

def test_webhook_post_success(monkeypatch):
    from src.notify import webhook_post

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    captured = {}

    def fake_urlopen(req, timeout):
        captured["url"] = req.full_url
        captured["data"] = req.data
        return Resp()

    monkeypatch.setattr("src.notify.urllib.request.urlopen", fake_urlopen)
    assert webhook_post("http://hook", {"a": 1}) is True
    assert b'"a": 1' in captured["data"] or b'"a":1' in captured["data"]


def test_webhook_post_failure_failsafe(monkeypatch):
    from src.notify import webhook_post

    def fake_urlopen(req, timeout):
        raise OSError("refused")

    monkeypatch.setattr("src.notify.urllib.request.urlopen", fake_urlopen)
    assert webhook_post("http://hook", {}) is False  # 异常不抛出


def test_notify_alert_no_config_returns_false():
    from src.notify import notify_alert

    assert notify_alert({"name": "x"}, {"actions": {"notify": {}}}) is False
    assert notify_alert({"name": "x"}, {}) is False


def test_notify_alert_with_config(monkeypatch):
    from src.notify import notify_alert

    called = {}
    monkeypatch.setattr("src.notify.webhook_post", lambda url, payload, timeout=5.0, headers=None: called.update({"url": url, "payload": payload}) or True)
    config = {"actions": {"notify": {"webhook_url": "http://hook"}}}
    assert notify_alert({"name": "告警"}, config) is True
    assert called["url"] == "http://hook"
    assert called["payload"]["type"] == "monitor_alert"


def test_make_webhook_handler_none_without_config():
    from src.notify import make_webhook_handler

    assert make_webhook_handler({"actions": {"notify": {}}}) is None
    handler = make_webhook_handler({"actions": {"notify": {"webhook_url": "http://h"}}})
    assert callable(handler)


def test_scheduler_stop_then_start_recovers():
    """stop 后线程引用清空，start 能重启新线程；running 属性不摸私有字段。"""
    from src.scheduler import MonitorScheduler
    s = MonitorScheduler(tick_seconds=0.05)
    s.start()
    assert s.running
    s.stop(timeout=2)
    assert not s.running
    s.stop()  # 幂等：再 stop 不炸
    s.start()
    assert s.running
    s.stop(timeout=2)


def test_scheduler_stop_is_idempotent_before_start():
    s = MonitorScheduler()
    s.stop()  # 从未启动时 stop 不炸
    assert not s.running
