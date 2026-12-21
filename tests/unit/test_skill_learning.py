from src.skill_learning import (
    learn_from_feedback,
    list_skills,
    retrieve_skills,
    save_skill,
    skill_stats,
)


def test_save_skill_returns_dict():
    skill = save_skill("query", "SUM", "总销售额是多少", "SELECT SUM(x)", success=True)
    assert skill["id"]
    assert skill["success"] is True
    assert skill["status"] == "approved"


def test_save_failed_skill_is_not_approved():
    skill = save_skill("query", "COUNT", "订单数", "SELECT COUNT(*)", success=False)
    assert skill["status"] == "candidate"


def test_feedback_creates_non_reusable_candidate():
    result = learn_from_feedback("销售额", "SELECT 1", "like")
    candidate = next(s for s in list_skills(limit=100) if s["id"] == result["skill_id"])
    assert candidate["status"] == "candidate"
    assert candidate["success"] is False
    assert candidate["id"] not in {s["id"] for s in retrieve_skills("销售额")}


def test_feedback_validation():
    import pytest
    with pytest.raises(ValueError):
        learn_from_feedback("q", "SELECT 1", "meh")


def test_retrieve_skills_returns_list():
    save_skill("query", "SELECT SUM", "总销售额是多少", "SELECT SUM(x)", success=True)
    assert isinstance(retrieve_skills("销售额"), list)


def test_list_and_stats():
    assert isinstance(list_skills(limit=10), list)
    stats = skill_stats()
    assert stats["total"] == stats["success_count"] + stats["fail_count"]
