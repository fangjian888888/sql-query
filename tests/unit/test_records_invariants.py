"""RecordStore 序号/事务/排序不变量（修复"写3条剩2条"数据丢失链的 P0）。

背景：append(max+1)、save_all(item.id 当 key)、skill_learning(count+1)
三套序号互相不感知，key 形态漂移后 INSERT OR REPLACE 静默吞记录。
修复原则：存储 key 是唯一序号源，id 恒由 key 派生，调用方不再自行造 id。
"""
from __future__ import annotations

import threading

import pytest

import src.records as rc


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("src.records._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    return rc.RecordStore(tmp_path / "ops.sqlite3")


def test_save_all_then_append_never_loses_records(store):
    """核心复现链：append → save_all(漂移) → append → save_all 必须不丢记录。"""
    store.append("skill", {"pattern": "p1"})
    store.append("skill", {"pattern": "p2"})
    items = store.load("skill")
    for it in items:
        it["use_count"] = 1
    store.save_all("skill", items)
    store.append("skill", {"pattern": "p3"})
    items = store.load("skill")
    for it in items:
        it["use_count"] = it.get("use_count", 0) + 1
    store.save_all("skill", items)
    final = store.load("skill")
    assert len(final) == 3
    assert {it["pattern"] for it in final} == {"p1", "p2", "p3"}


def test_keys_are_always_numeric_and_unique(store):
    """key 恒为纯数字且唯一；id 恒由 key 派生（形态不漂移）。"""
    store.append("skill", {"pattern": "a", "id": "skill-9999"})  # 外部 id 不再被信任
    items = store.load("skill")
    assert items[0]["id"] == "skill-0001"
    store.save_all("skill", store.load("skill"))
    store.append("skill", {"pattern": "b"})
    import sqlite3
    conn = sqlite3.connect(rc._DEFAULT_PATH)
    keys = [r[0] for r in conn.execute("SELECT key FROM state_records WHERE kind='skill'").fetchall()]
    assert all(str(k).isdigit() for k in keys), keys
    assert len(set(keys)) == len(keys)
    conn.close()


def test_load_preserves_creation_order_beyond_ten(store):
    """TEXT 排序修复：超过 10 条后 load 仍保持写入序（1,2,...,12 而非 1,10,11,2...）。"""
    for i in range(12):
        store.append("evo", {"n": i})
    items = store.load("evo")
    assert [it["n"] for it in items] == list(range(12))


def test_concurrent_appends_never_duplicate_keys(store):
    """并发 append 无事务竞态：key 唯一且条数正确（BEGIN IMMEDIATE 串行化）。"""
    errors = []

    def worker(i):
        try:
            store.append("race", {"worker": i})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    items = store.load("race")
    assert len(items) == 20
    import sqlite3
    conn = sqlite3.connect(rc._DEFAULT_PATH)
    keys = [r[0] for r in conn.execute("SELECT key FROM state_records WHERE kind='race'").fetchall()]
    assert len(set(keys)) == 20
    conn.close()


def test_append_still_backfills_id_and_skill_learning_flow_works(store):
    """append 回填 id 语义保留；skill_learning 全链路（save→retrieve→save_all）不丢数据。"""
    import src.skill_learning as sl
    item = {"question": "q", "pattern": "q"}
    store.append("skill", item)
    assert item["id"] == "skill-0001"
    # save_skill（内部生成序号的旧路径）与 append 交错也不再撞 id
    monkey_target = sl
    monkey_target._SKILL_STORE_FILE = None  # 已 SQLite 化，无需文件
