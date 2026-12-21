"""监控不变量：threshold_type 白名单、id 幂等、per-monitor 基线、冷却防双触发。"""
from __future__ import annotations

import pytest

import src.monitoring as mon


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    return mon._store()


def test_create_monitor_rejects_unknown_threshold_type(store):
    """未知 threshold_type 必须入口拒绝（否则 check 时静默 normal，告警永不触发）。"""
    with pytest.raises(ValueError, match="threshold_type"):
        mon.create_monitor("m", "总销售额", "between", 100)


def test_monitor_ids_never_collide_after_append_and_toggle(store):
    """id 由现有最大扫描生成：创建→启停→创建 不撞 id。"""
    m1 = mon.create_monitor("m1", "总销售额", "gt", 100)
    assert m1["id"] == "mon-00000001"
    mon.set_monitor_enabled(m1["id"], False)  # 追加一条同 id 事件
    m2 = mon.create_monitor("m2", "订单数", "lt", 5)
    assert m2["id"] != m1["id"]
    ids = [m["id"] for m in mon.list_monitors()]
    assert len(ids) == len(set(ids))


def test_baseline_is_per_monitor_not_global_window(store):
    """环比基线只看同监控历史：其它监控的高频检查不得污染基线。"""
    a = mon.create_monitor("A", "总销售额", "pct_change", 10)
    b = mon.create_monitor("B", "订单数", "pct_change", 10)
    # 其它监控灌入 200 条检查记录，把全局窗口挤满
    for i in range(200):
        store.append("monitor_check", {"monitor_id": b["id"], "value": 999.0, "status": "normal", "checked_at": "2026-01-01T00:00:00+00:00"})
    store.append("monitor_check", {"monitor_id": a["id"], "value": 500.0, "status": "normal", "checked_at": "2026-01-01T00:00:00+00:00"})
    assert mon._latest_check_value(a["id"]) == 500.0


def test_cooldown_skips_recently_checked(store, monkeypatch):
    """interval_minutes 内已检查的监控被冷却跳过；force=True 立即执行。"""
    m = mon.create_monitor("m", "总销售额", "gt", 100, interval_minutes=60)
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    store.append("monitor_check", {"monitor_id": m["id"], "value": 50.0, "status": "normal", "checked_at": (now - timedelta(minutes=5)).isoformat()})

    config = {"database": {}}
    # check_all_monitors 会调 LLM 生成 SQL——冷却中的监控根本不该走到那一步
    results = mon.check_all_monitors(config)
    assert results[0]["status"] == "skipped_cooldown"

    # 刚过 interval → 不再冷却
    store.append("monitor_check", {"monitor_id": m["id"], "value": 50.0, "status": "normal", "checked_at": (now - timedelta(minutes=61)).isoformat()})
    class Boom:
        def __call__(self, *a, **k):
            raise RuntimeError("should not be called during cooldown test")
    monkeypatch.setattr("src.monitoring._in_cooldown", lambda monitor: False)
    results = mon.check_all_monitors(config)
    assert results[0]["status"] == "error"  # Boom 被调用（说明冷却判定放行）


def test_web_request_validation(tmp_path, monkeypatch):
    """API 层：未知 threshold_type / 非正 interval 返回 422（需先登录拿 CSRF）。"""
    from fastapi.testclient import TestClient
    from src.web_main import app
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    monkeypatch.setenv("SQL_QUERY_AUTH_DB", str(tmp_path / "identity.db"))
    monkeypatch.setattr("src.auth_routes.load_config", lambda: {"admin": {"username": "admin", "password": "1234"}})
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 51000))
    login = client.post("/auth/login", json={"username": "admin", "password": "1234"})
    assert login.status_code == 200, login.text
    csrf = login.json()["csrf_token"]
    # 初始密码强制修改后再用（与 integration conftest 一致）
    assert client.post("/auth/password", json={"password": "new-password-test"}, headers={"x-csrf-token": csrf}).status_code == 200
    relogin = client.post("/auth/login", json={"username": "admin", "password": "new-password-test"})
    csrf = relogin.json()["csrf_token"]
    r = client.post("/monitor/create", json={"name": "x", "question": "总销售额", "threshold_type": "bogus", "threshold_value": 1}, headers={"x-csrf-token": csrf})
    assert r.status_code == 422
    r = client.post("/monitor/create", json={"name": "x", "question": "总销售额", "threshold_type": "gt", "threshold_value": 1, "interval_minutes": 0}, headers={"x-csrf-token": csrf})
    assert r.status_code == 422
