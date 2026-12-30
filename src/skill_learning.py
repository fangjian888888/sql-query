"""Skill learning 技能学习（sql-query 3.0 P0，对标 EvoDS/CASCADE）。

EvoDS（ACM 2026）："self-evolving autonomous data science agent with skill learning"
CASCADE（Nature MI 2026）："transition from 'LLM + tool use' to 'LLM + skill acquisition'"
—— 积累可复用经验（成功 SQL 模式/分析方法），跨任务复用。

职责：
- 技能库管理（skill_store：成功 SQL 模式/分析方法/口径经验）
- 从反馈学习（learn_from_feedback：点赞→沉淀技能，点踩→标记失败）
- 技能检索（retrieve_skills：相似问题→复用技能）
- 技能进化（evolve_skill：技能使用统计→优化）

L5 关键：技能不是静态的，而是"积累可复用经验、跨任务复用、自我完善"。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_SKILL_STORE_FILE = _DATA_DIR / "skill_store.json"  # legacy；新数据入 SQLite，首次访问自动迁移
_SKILL_KIND = "skill"
# use_count 的读-改-写全程持锁，避免并发检索丢计数
_SKILL_LOCK = threading.Lock()


def _store():
    """共享 RecordStore；首次调用自动迁移旧 JSON（重命名为 .migrated）。"""
    from src.records import RecordStore

    store = RecordStore()
    store.migrate_legacy_json(_SKILL_KIND, _SKILL_STORE_FILE)
    return store


def save_skill(
    skill_type: str,
    pattern: str,
    question: str,
    sql: str,
    success: bool = True,
    tags: list[str] | None = None,
) -> dict:
    """沉淀技能（成功 SQL 模式/分析方法/口径经验）。

    Args:
        skill_type: 技能类型（sql_pattern: SQL 模式 / analysis_method: 分析方法 / caliber_experience: 口径经验）
        pattern: 技能模式（如"时序聚合用 DATE_FORMAT('%Y-%m')"）
        question: 触发问题
        sql: 相关 SQL
        success: 是否成功（点赞=True，点踩=False）
        tags: 标签（如 ["time_series", "aggregation"]）
    """
    skill = {
        "id": f"skill-{_store().count(_SKILL_KIND) + 1:04d}",
        "skill_type": skill_type,
        "pattern": pattern,
        "question": question,
        "sql": sql,
        "success": success,
        "status": "approved" if success and "from_feedback" not in (tags or []) else "candidate",
        "tags": tags or [],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "use_count": 0,  # 使用次数（技能进化用）
        "success_rate": 1.0 if success else 0.0,  # 成功率
    }
    _store().append(_SKILL_KIND, skill)
    return skill


def learn_from_feedback(question: str, sql: str, feedback: str, comment: str = "") -> dict:
    """从反馈学习（P0 Skill learning 核心）。

    - 点赞（like）→ 沉淀成功技能（success=True）
    - 点踩（dislike）→ 标记失败技能（success=False，避免复用）

    Args:
        question: 问题
        sql: SQL
        feedback: 反馈（like/dislike）
        comment: 评论
    """
    if feedback not in {"like", "dislike"}:
        raise ValueError("feedback must be 'like' or 'dislike'")
    # 反馈只能形成待审核候选，不会直接进入线上技能复用。
    success = feedback == "like"
    skill = save_skill(
        skill_type="sql_pattern",
        pattern=f"问题模式: {question[:50]}",
        question=question,
        sql=sql,
        success=False,
        tags=["from_feedback", feedback, "candidate"],
    )
    return {
        "status": "ok",
        "skill_id": skill["id"],
        "message": "反馈已记录为待审核候选，不会直接影响线上技能复用",
        "candidate_success_signal": success,
    }


def _tokenize(text: str) -> set[str]:
    """检索分词：中文 2-gram + 英文/数字词（无分词依赖，单字符不参与匹配）。

    单字符匹配无区分度（“的”“是”几乎命中一切），2-gram 保留语义片段。"""
    import re

    text = text.lower()
    tokens = set(re.findall(r"[a-z0-9_]+", text))
    han = re.sub(r"[^\u4e00-\u9fff]", "", text)
    tokens |= {han[i : i + 2] for i in range(len(han) - 1)}
    return tokens


def retrieve_skills(question: str, top_k: int = 3) -> list[dict]:
    """技能检索（相似问题→复用技能）。

    实现：中文 2-gram + 英文词的覆盖率匹配；分数 = 命中片段数 / 问题片段数。
    L5 进化方向：向量检索（技能向量化）。
    """
    skills = _store().load(_SKILL_KIND)
    question_tokens = _tokenize(question)
    if not question_tokens:
        return []
    matched = []
    for skill in skills:
        # 只复用显式审核通过的技能；历史记录无 status 时沿用原 success 行为。
        if not skill.get("success", False) or skill.get("status", "approved") != "approved":
            continue
        skill_text = f"{skill.get('pattern', '')} {skill.get('question', '')} {' '.join(skill.get('tags', []))}".lower()
        skill_tokens = _tokenize(skill_text)
        # 覆盖率：问题片段在技能文本中的命中比例（有区分度，过滤噪音命中）
        score = len(question_tokens & skill_tokens) / len(question_tokens)
        if score > 0:
            matched.append((score, skill))
    # 按 score 排序，取 top_k
    matched.sort(key=lambda x: -x[0])
    result = [skill for _, skill in matched[:top_k]]
    # 更新使用次数（技能进化用）：RMW 全程持锁，并发检索不丢计数
    if result:
        used = {r["id"] for r in result}
        with _SKILL_LOCK:
            skills = _store().load(_SKILL_KIND)
            for skill in skills:
                if skill["id"] in used:
                    skill["use_count"] = skill.get("use_count", 0) + 1
            _store().save_all(_SKILL_KIND, skills)  # 事务原子替换，不再写裸 JSON 文件
    return result


def list_skills(skill_type: str | None = None, limit: int = 50) -> list[dict]:
    """列出技能。"""
    skills = _store().load(_SKILL_KIND)
    if skill_type:
        skills = [s for s in skills if s.get("skill_type") == skill_type]
    return skills[-limit:]


def approve_skill(skill_id: str) -> dict:
    """审批转正：candidate → approved + success=True，进入线上技能复用池。

    修复学习闭环断点：反馈只能产生 candidate（设计如此，防污染），但此前
    无审批入口，candidate 永远不可复用——生产库 88 个点赞技能全部死在候选区。
    """
    skills = _store().load(_SKILL_KIND)
    for skill in skills:
        if skill.get("id") == skill_id:
            skill["status"] = "approved"
            skill["success"] = True
            skill["approved_at"] = datetime.now(timezone.utc).isoformat()
            _store().save_all(_SKILL_KIND, skills)
            return skill
    raise ValueError(f"skill not found: {skill_id}")


def reject_skill(skill_id: str) -> dict:
    """拒绝：candidate → archived，退出候选区且不可复用（用户否决信号）。"""
    skills = _store().load(_SKILL_KIND)
    for skill in skills:
        if skill.get("id") == skill_id:
            skill["status"] = "archived"
            skill["archived_at"] = datetime.now(timezone.utc).isoformat()
            _store().save_all(_SKILL_KIND, skills)
            return skill
    raise ValueError(f"skill not found: {skill_id}")


def list_candidates(limit: int = 50) -> list[dict]:
    """列出待审批候选（审批工作队列）。"""
    skills = [s for s in _store().load(_SKILL_KIND) if s.get("status") == "candidate"]
    return skills[-limit:]


def skill_stats() -> dict:
    """技能统计（技能进化用）。"""
    skills = _store().load(_SKILL_KIND)
    total = len(skills)
    success_count = sum(1 for s in skills if s.get("success", False))
    by_type = {}
    for s in skills:
        t = s.get("skill_type", "unknown")
        by_type[t] = by_type.get(t, 0) + 1
    return {
        "total": total,
        "success_count": success_count,
        "fail_count": total - success_count,
        "by_type": by_type,
        "most_used": sorted(skills, key=lambda x: -x.get("use_count", 0))[:5],
    }


if __name__ == "__main__":
    # 独立测试
    print("=== P0 Skill learning 技能学习测试 ===\n")

    # 沉淀成功技能（模拟点赞）
    skill = learn_from_feedback(
        question="总销售额是多少",
        sql="SELECT SUM(pay_amount) FROM orders WHERE status=2",
        feedback="like",
    )
    print(f"✅ 点赞学习: {skill['message']} (skill_id={skill['skill_id']})")

    # 沉淀失败技能（模拟点踩）
    skill2 = learn_from_feedback(
        question="明年销售额",
        sql="SELECT SUM(pay_amount) FROM orders WHERE YEAR(order_date)=YEAR(CURDATE())+1",
        feedback="dislike",
    )
    print(f"✅ 点踩学习: {skill2['message']} (skill_id={skill2['skill_id']})")

    # 技能检索
    skills = retrieve_skills("总销售额")
    print(f"✅ 技能检索（'总销售额'）: {len(skills)} 条")

    # 技能统计
    stats = skill_stats()
    print(f"✅ 技能统计: 总 {stats['total']} 条, 成功 {stats['success_count']}, 失败 {stats['fail_count']}")
    print(f"   按类型: {stats['by_type']}")
