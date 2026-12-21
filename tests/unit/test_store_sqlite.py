"""skill_learning / self_evolve SQLite 化：迁移 + 读写正确性。"""
from __future__ import annotations

import json

import pytest

import src.skill_learning as sl
import src.self_evolve as se


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    """独立存储 + legacy 路径指向 tmp。"""
    monkeypatch.setattr("src.records._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    monkeypatch.setattr(sl, "_SKILL_STORE_FILE", tmp_path / "skill_store.json")
    monkeypatch.setattr(se, "_EVOLVE_LOG_FILE", tmp_path / "evolve_log.json")
    return tmp_path


def test_save_and_retrieve_roundtrip(isolated_store):
    sl.save_skill("sql_pattern", "时序聚合用 DATE_FORMAT", "各月销售额", "SELECT ...", success=True, tags=["time_series"])
    skills = sl._store().load("skill")
    assert len(skills) == 1
    assert skills[0]["id"] == "skill-0001"
    assert skills[0]["status"] == "approved"


def test_id_sequence_uses_store_count(isolated_store):
    """id 用 SQLite 计数生成，连续不撞号（旧 JSON len+1 方案在有删除时会撞）。"""
    for i in range(3):
        sl.save_skill("sql_pattern", f"p{i}", "q", "SELECT 1", success=True)
    ids = [s["id"] for s in sl._store().load("skill")]
    assert ids == ["skill-0001", "skill-0002", "skill-0003"]


def test_use_count_persisted(isolated_store):
    sl.save_skill("sql_pattern", "月度报表模板", "各月销售额", "SELECT ...", success=True)
    result = sl.retrieve_skills("各月销售额")
    assert result, "应检索到已审核技能"
    skills = sl._store().load("skill")
    assert skills[0]["use_count"] == 1  # 持久化在 SQLite，不再依赖 JSON


def test_legacy_json_auto_migrated(isolated_store):
    legacy = isolated_store / "skill_store.json"
    legacy.write_text(json.dumps([{"id": "skill-0001", "pattern": "旧技能", "question": "老问题", "success": True, "status": "approved", "tags": []}]), encoding="utf-8")
    skills = sl._store().load("skill")
    assert skills[0]["pattern"] == "旧技能"
    assert (isolated_store / "skill_store.json.migrated").exists()


def test_candidate_not_retrieved(isolated_store):
    """点踩反馈生成的候选不进入线上检索。"""
    sl.learn_from_feedback("订单数是多少", "SELECT 1", "dislike")
    assert sl.retrieve_skills("订单数是多少") == []


def test_evolve_log_append_and_history(isolated_store):
    for i in range(5):
        se._store().append("evolve_log", {"iteration": i})
    history = se.get_evolve_history(limit=3)
    assert [h["iteration"] for h in history] == [2, 3, 4]


def test_evolve_legacy_json_auto_migrated(isolated_store):
    legacy = isolated_store / "evolve_log.json"
    legacy.write_text(json.dumps([{"evolved_at": "2026-01-01"}]), encoding="utf-8")
    log = se.get_evolve_history()
    assert log[0]["evolved_at"] == "2026-01-01"
    assert (isolated_store / "evolve_log.json.migrated").exists()


def test_self_evolve_records_to_sqlite(isolated_store, monkeypatch):
    """self_evolve() 主流程日志落 SQLite。"""
    monkeypatch.setattr(se, "analyze_skill_usage", lambda: {"total": 0, "success_rate": 0, "most_used": [], "low_success": []})
    monkeypatch.setattr(se, "optimize_skills", lambda: [])
    monkeypatch.setattr(se, "suggest_knowledge_updates", lambda: [])
    report = se.self_evolve()
    assert report["summary"]["optimization_count"] == 0
    log = se._store().load("evolve_log")
    assert log and log[-1]["evolved_at"] == report["evolved_at"]
