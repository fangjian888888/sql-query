"""actions.py：SQLite 存储、ID 稳定性、fail-safe 执行语义。"""
from __future__ import annotations

import sqlite3

import pytest

import src.actions as actions_mod


@pytest.fixture()
def action_store(tmp_path, monkeypatch):
    """用临时库 + 临时 legacy json 初始化 actions 模块。"""
    db = tmp_path / "actions.sqlite3"
    legacy = tmp_path / "actions.json"
    monkeypatch.setattr(actions_mod, "_DB_PATH", db)
    monkeypatch.setattr(actions_mod, "_LEGACY_JSON", legacy)
    return db, legacy


def test_trigger_action_persists_to_sqlite(action_store):
    db, legacy = action_store
    action = actions_mod.trigger_action(
        action_type="notify",
        question="总销售额",
        sql="SELECT 1",
        results=[{"a": 1}, {"a": 2}],
        target="销售团队",
    )
    assert action["id"].startswith("act-")
    assert action["status"] == "pending"
    assert action["result_summary"] == "2 行"
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT public_id, action_type FROM actions").fetchall()
    assert len(rows) == 1 and rows[0][0] == action["id"]


def test_legacy_json_migration(action_store):
    db, legacy = action_store
    legacy.write_text(
        '[{"id": "act-0001", "action_type": "notify", "question": "旧问题",'
        ' "sql": "SELECT 1", "result_summary": "1 行", "target": "t", "reason": "r",'
        ' "created_at": "2026-01-01T00:00:00+00:00", "status": "pending"}]',
        encoding="utf-8",
    )
    actions_mod.trigger_action(action_type="notify", question="新问题", sql="SELECT 2", results=[])
    # 迁移后旧文件重命名为 .migrated 备份
    assert not legacy.exists()
    assert legacy.with_suffix(".json.migrated").exists()
    items = actions_mod.list_actions()
    assert len(items) == 2
    assert {i["id"] for i in items} == {"act-0001", "act-0002"}


def test_id_not_reused_after_delete(action_store):
    """删除后重建不得撞号（自增 seq 不回退）。"""
    db, _ = action_store
    first = actions_mod.trigger_action(action_type="notify", question="q1", sql="s", results=[])
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM actions WHERE public_id = ?", (first["id"],))
    second = actions_mod.trigger_action(action_type="notify", question="q2", sql="s", results=[])
    assert second["id"] != first["id"]


def test_writeback_is_fail_safe(action_store):
    """writeback 仅存档 SQL，不自动写库。"""
    action = actions_mod.trigger_action(
        action_type="writeback", question="写目标", sql="INSERT INTO targets VALUES (1)", results=[]
    )
    assert action["status"] == "pending"
    assert "不自动写库" in action["execution_note"]
    # SQLite 里只存了行动记录，没有任何真实写回痕迹以外的东西
    db, _ = action_store
    with sqlite3.connect(db) as conn:
        n = conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0]
    assert n == 1


def test_notify_uses_registered_handler(action_store):
    """notify 走可插拔 handler，投递结果写入 execution_note。"""
    calls = []

    def handler(action):
        calls.append(action["target"])
        return True

    actions_mod._register_notify_handler("default", handler)
    action = actions_mod.trigger_action(action_type="notify", question="q", sql="s", results=[], target="值班群")
    assert calls == ["值班群"]
    assert action["execution_note"] == "notify delivered"


def test_invalid_action_type_rejected(action_store):
    with pytest.raises(ValueError):
        actions_mod.trigger_action(action_type="explode", question="q", sql="s", results=[])


def test_set_action_status_whitelist(action_store):
    action = actions_mod.trigger_action(action_type="approve", question="q", sql="s", results=[])
    with pytest.raises(ValueError):
        actions_mod.set_action_status(action["id"], "banana")
    updated = actions_mod.set_action_status(action["id"], "done")
    assert updated["status"] == "done" and updated["updated_at"]


def test_set_action_status_unknown_id(action_store):
    actions_mod.trigger_action(action_type="notify", question="q", sql="s", results=[])
    assert actions_mod.set_action_status("act-9999", "done") is None
