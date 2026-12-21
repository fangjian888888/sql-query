"""skill_learning.retrieve_skills：2-gram 覆盖率匹配（替换原单字符匹配）。"""
from __future__ import annotations

import src.skill_learning as sl


def _seed(tmp_path, monkeypatch, skills):
    f = tmp_path / "skill_store.json"
    import json
    f.write_text(json.dumps(skills, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sl, "_SKILL_STORE_FILE", f)


def _skill(qid, question, tags=None, success=True):
    return {"id": qid, "question": question, "pattern": question, "tags": tags or [], "success": success, "status": "approved", "use_count": 0}


def test_relevant_skill_ranks_first(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, [
        _skill("s1", "各门店的销售额是多少", ["销售额"]),
        _skill("s2", "各供应商的采购订单数", ["采购"]),
    ])
    result = sl.retrieve_skills("各门店的销售额", top_k=1)
    assert result and result[0]["id"] == "s1"


def test_noise_char_no_longer_matches_everything(tmp_path, monkeypatch):
    """旧实现单字符匹配：任意技能含“的”即得分；新实现要求语义片段命中。"""
    _seed(tmp_path, monkeypatch, [_skill("s1", "各门店的销售额是多少")])
    result = sl.retrieve_skills(" entirely unrelated xyz ", top_k=3)
    assert result == []


def test_unapproved_skills_excluded(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, [
        {"id": "s1", "question": "各门店的销售额", "pattern": "各门店的销售额", "tags": [], "success": True, "status": "pending", "use_count": 0},
    ])
    assert sl.retrieve_skills("各门店的销售额") == []


def test_topk_ordering(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, [
        _skill("s1", "各门店的销售额", ["销售额"]),
        _skill("s2", "各门店的销售额和订单数", ["销售额"]),
        _skill("s3", "客户的退款总额", ["退款"]),
    ])
    result = sl.retrieve_skills("各门店的销售额和订单数", top_k=2)
    ids = [r["id"] for r in result]
    assert ids[0] == "s2"  # 完全匹配覆盖率最高
    assert len(ids) == 2
