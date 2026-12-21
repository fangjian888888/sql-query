"""学习闭环完整性：反馈 → candidate → 审批转正 → 可复用（88 个 prod 死技能的根治）。"""
from __future__ import annotations

import pytest

import src.skill_learning as sl


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("src.records._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    return sl._store()


def test_full_learning_loop_feedback_to_reuse(store):
    """like 反馈产生 candidate → approve → retrieve_skills 可复用。"""
    result = sl.learn_from_feedback("总销售额是多少", "SELECT SUM(pay_amount) FROM orders", "like")
    sid = result["skill_id"]
    # 转正前不可复用
    assert sid not in {s["id"] for s in sl.retrieve_skills("总销售额是多少")}
    # 审批转正
    approved = sl.approve_skill(sid)
    assert approved["status"] == "approved" and approved["success"] is True
    assert approved["approved_at"]
    # 转正后可复用
    assert sid in {s["id"] for s in sl.retrieve_skills("总销售额是多少")}


def test_reject_removes_from_candidate_pool(store):
    result = sl.learn_from_feedback("订单数", "SELECT COUNT(*) FROM orders", "like")
    sid = result["skill_id"]
    rejected = sl.reject_skill(sid)
    assert rejected["status"] == "archived"
    assert sid not in {c["id"] for c in sl.list_candidates()}
    assert sid not in {s["id"] for s in sl.retrieve_skills("订单数")}


def test_unknown_skill_id_raises(store):
    with pytest.raises(ValueError, match="not found"):
        sl.approve_skill("skill-9999")
    with pytest.raises(ValueError, match="not found"):
        sl.reject_skill("skill-9999")


def test_candidate_queue_lists_pending_only(store):
    a = sl.learn_from_feedback("总销售额是多少", "SELECT 1", "like")["skill_id"]
    b = sl.learn_from_feedback("订单数是多少", "SELECT 2", "like")["skill_id"]
    sl.approve_skill(a)
    candidates = {c["id"] for c in sl.list_candidates()}
    assert b in candidates and a not in candidates
