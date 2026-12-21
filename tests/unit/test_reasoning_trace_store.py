from src.audit_store import AuditStore
import src.reasoning_trace as trace_module


def test_trace_store_round_trip(tmp_path, monkeypatch):
    store = AuditStore(tmp_path / "ops.db")
    monkeypatch.setattr("src.audit_store.AuditStore", lambda: store)
    trace = trace_module.record_trace("q", [{"step": "intent", "evidence": {"q": "q"}}], {"version": "1"})
    assert trace_module.get_latest_trace("q")["trace_id"] == trace["trace_id"]
    assert trace_module.list_traces(1)[0]["metadata"]["version"] == "1"
