from concurrent.futures import ThreadPoolExecutor

from src.audit_store import AuditStore


def test_append_list_and_count(tmp_path):
    store = AuditStore(tmp_path / "audit.sqlite3")
    store.append("audit", {"timestamp": "t1", "question": "q1"})
    store.append("audit", {"timestamp": "t2", "question": "q2"})
    assert store.count("audit") == 2
    assert [x["question"] for x in store.list("audit", 1)] == ["q2"]


def test_concurrent_appends_are_not_lost(tmp_path):
    store = AuditStore(tmp_path / "audit.sqlite3")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: store.append("usage", {"timestamp": str(i), "i": i}), range(40)))
    assert store.count("usage") == 40


def test_append_swallows_storage_failure(tmp_path):
    """审计修复：operations.sqlite3 抖动（锁/磁盘满）不得让业务请求 500。"""
    from src.audit_store import AuditStore
    store = AuditStore(path=tmp_path / "ok.sqlite3")
    store.append("perf", {"timestamp": "t", "endpoint": "/ask", "duration_ms": 1.0})
    store.path = tmp_path  # 模拟中途损坏（指向目录，sqlite 无法打开）
    store.append("perf", {"timestamp": "t", "endpoint": "/ask", "duration_ms": 2.0})  # 不应抛异常


def test_prune_deletes_only_expired_records():
    """审计修复回归：运营记录保留期清理，只删过期、保留期内不受影响。"""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        store = AuditStore(path=Path(td) / "ops.sqlite3")
        old = {"timestamp": "2020-01-01T00:00:00+00:00", "kind": "x"}
        fresh = {"timestamp": "2099-01-01T00:00:00+00:00", "kind": "x"}
        store.append("trace", old)
        store.append("trace", fresh)
        assert store.count("trace") == 2
        deleted = store.prune(retention_days=180)
        assert deleted == 1
        assert store.count("trace") == 1
        # 保留的应是新记录
        assert store.list("trace")[0]["timestamp"] == fresh["timestamp"]
        # retention_days=0 不删
        assert store.prune(retention_days=0) == 0
