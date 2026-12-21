from src.audit_store import AuditStore
import src.monitoring as monitoring


def test_monitor_state_and_alerts_use_sqlite(tmp_path, monkeypatch):
    store = AuditStore(tmp_path / "ops.db")
    monkeypatch.setattr(monitoring, "_store", lambda: store)
    created = monitoring.create_monitor("m", "q", "gt", 10, role="business", user_context={"store_id": 4})
    assert monitoring.list_monitors()[0]["id"] == created["id"]
    updated = monitoring.set_monitor_enabled(created["id"], False)
    assert updated["enabled"] is False
    assert monitoring.list_monitors(enabled_only=True) == []
    monitoring.record_alert({"monitor_id": created["id"], "status": "alert", "timestamp": "now"})
    assert monitoring.list_alerts()[0]["status"] == "alert"
