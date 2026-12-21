"""RecordStore：状态型记录存储（UPSERT 语义 + 旧 JSON 自动迁移）。"""
from __future__ import annotations

import json

import pytest

from src.records import RecordStore


@pytest.fixture()
def store(tmp_path):
    return RecordStore(path=tmp_path / "ops.sqlite3")


def test_append_and_load_order(store):
    for name in ["a", "b", "c"]:
        store.append("skill", {"name": name})
    items = store.load("skill")
    assert [i["name"] for i in items] == ["a", "b", "c"]
    assert [i["id"] for i in items] == ["skill-0001", "skill-0002", "skill-0003"]


def test_save_all_replaces_group(store):
    store.append("skill", {"id": "skill-0001", "use_count": 0})
    store.save_all("skill", [{"id": "skill-0001", "use_count": 3}, {"id": "skill-0002", "use_count": 0}])
    items = store.load("skill")
    assert len(items) == 2 and items[0]["use_count"] == 3
    assert store.count("skill") == 2


def test_save_all_is_atomic_on_error(store):
    """save_all 中途异常不应留下半组数据（事务回滚，旧数据保留）。"""
    store.append("skill", {"id": "skill-0001", "name": "old"})

    class Bad(dict):
        def __init__(self):  # 触发 executemany 序列化失败
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        store.save_all("skill", [{"id": "skill-0002", "name": "new"}, Bad()])
    assert store.load("skill")[0]["name"] == "old"  # 旧数据完好


def test_kinds_isolated(store):
    store.append("skill", {"x": 1})
    store.append("evolve_log", {"y": 2})
    assert store.count("skill") == 1 and store.count("evolve_log") == 1
    assert store.load("skill")[0]["x"] == 1


def test_migrate_legacy_json(tmp_path, store):
    legacy = tmp_path / "skill_store.json"
    legacy.write_text(json.dumps([{"id": "skill-0001", "pattern": "p1"}, {"id": "skill-0002", "pattern": "p2"}]), encoding="utf-8")
    n = store.migrate_legacy_json("skill", legacy)
    assert n == 2
    assert store.load("skill")[1]["pattern"] == "p2"
    assert not legacy.exists() and (tmp_path / "skill_store.json.migrated").exists()
    # 幂等：已迁移（文件不存在）再调用返回 0
    assert store.migrate_legacy_json("skill", legacy) == 0


def test_migrate_nonexistent_returns_zero(store, tmp_path):
    assert store.migrate_legacy_json("skill", tmp_path / "nope.json") == 0


def test_shared_db_with_audit_store(tmp_path):
    """RecordStore 与 AuditStore 同库共存（operations.sqlite3 双表）。"""
    from src.audit_store import AuditStore

    db = tmp_path / "ops.sqlite3"
    AuditStore(path=db).append("usage", {"timestamp": "t", "q": 1})
    rs = RecordStore(path=db)
    rs.append("skill", {"x": 1})
    assert AuditStore(path=db).count("usage") == 1
    assert rs.count("skill") == 1
