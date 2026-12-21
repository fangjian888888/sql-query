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
