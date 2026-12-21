"""Self-evolution 自进化引擎（sql-query 3.0 P1，对标 Self-Evolving Data Agents）。

Self-Evolving Data Agents（VLDB 2026）："data-agent harness can evolve itself through a Meta-Harness workflow"
—— Meta-Harness workflow：自我迭代（分析技能使用 → 优化技能 → 更新知识库建议）。

L5 关键：系统不是静态的，而是"自我分析、自我优化、自我完善"。

职责：
- 分析技能使用（哪些技能常用、哪些成功率低）
- 优化技能（低成功率→标记改进，常用→提升为核心技能）
- 更新知识库建议（积累经验→建议补充样例/口径）
- 自进化报告（Meta-Harness workflow 输出）
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from src.skill_learning import list_skills, skill_stats

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_EVOLVE_LOG_FILE = _DATA_DIR / "evolve_log.json"


def _load_json(path: Path) -> list:
    """加载 JSON 文件（不存在返回空列表）。"""
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return []


def _save_json(path: Path, data: list):
    """保存 JSON 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def analyze_skill_usage() -> dict:
    """分析技能使用（Meta-Harness workflow 第一步）。

    Returns:
        {"total": ..., "success_rate": ..., "most_used": [...], "low_success": [...]}
    """
    stats = skill_stats()
    skills = list_skills()

    # 常用技能（use_count 高）
    most_used = sorted(skills, key=lambda x: -x.get("use_count", 0))[:5]
    # 低成功率技能（success=False）
    low_success = [s for s in skills if not s.get("success", False)]

    return {
        "total": stats["total"],
        "success_count": stats["success_count"],
        "fail_count": stats["fail_count"],
        "success_rate": round(stats["success_count"] / stats["total"], 4) if stats["total"] else 0,
        "most_used": [{"id": s["id"], "question": s["question"][:30], "use_count": s.get("use_count", 0)} for s in most_used],
        "low_success": [{"id": s["id"], "question": s["question"][:30]} for s in low_success],
    }


def optimize_skills() -> list[dict]:
    """优化技能（Meta-Harness workflow 第二步）。

    - 低成功率技能 → 标记改进（mark_for_improvement）
    - 常用技能 → 提升为核心技能（promote_to_core）
    """
    skills = list_skills()
    optimizations = []

    for skill in skills:
        # 低成功率技能 → 标记改进
        if not skill.get("success", False):
            optimizations.append({
                "skill_id": skill["id"],
                "action": "mark_for_improvement",
                "reason": "失败技能（点踩），避免复用或改进 SQL 模式",
                "question": skill["question"][:50],
            })
        # 常用技能（use_count >= 3）→ 提升为核心技能
        elif skill.get("use_count", 0) >= 3:
            optimizations.append({
                "skill_id": skill["id"],
                "action": "promote_to_core",
                "reason": f"高频技能（使用 {skill['use_count']} 次），提升为核心技能",
                "question": skill["question"][:50],
            })

    return optimizations


def suggest_knowledge_updates() -> list[dict]:
    """更新知识库建议（Meta-Harness workflow 第三步）。

    分析高频问题 → 建议补充样例/口径。
    """
    skills = list_skills()
    suggestions = []

    # 分析高频问题（成功技能中，问题关键词）
    success_skills = [s for s in skills if s.get("success", False)]
    question_counter = Counter()
    for s in success_skills:
        # 提取问题关键词（简化：取问题前 10 字符）
        key = s["question"][:10]
        question_counter[key] += 1

    # 高频问题（出现 >= 2 次）→ 建议补充样例
    for key, count in question_counter.items():
        if count >= 2:
            suggestions.append({
                "action": "suggest_add_sample",
                "reason": f"高频问题模式 '{key}...'（出现 {count} 次），建议补充到 samples.json",
                "frequency": count,
            })

    return suggestions


def self_evolve() -> dict:
    """自进化（Meta-Harness workflow，L5 核心）。

    完整流程：分析技能使用 → 优化技能 → 更新知识库建议 → 自进化报告。

    Returns:
        {"analysis": ..., "optimizations": [...], "suggestions": [...], "evolved_at": ...}
    """
    # Meta-Harness workflow 三步
    analysis = analyze_skill_usage()
    optimizations = optimize_skills()
    suggestions = suggest_knowledge_updates()

    report = {
        "analysis": analysis,
        "optimizations": optimizations,
        "suggestions": suggestions,
        "evolved_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total_skills": analysis["total"],
            "success_rate": analysis["success_rate"],
            "optimization_count": len(optimizations),
            "suggestion_count": len(suggestions),
        },
    }

    # 记录自进化日志
    log = _load_json(_EVOLVE_LOG_FILE)
    log.append(report)
    _save_json(_EVOLVE_LOG_FILE, log)

    return report


def get_evolve_history(limit: int = 10) -> list[dict]:
    """获取自进化历史。"""
    log = _load_json(_EVOLVE_LOG_FILE)
    return log[-limit:]


if __name__ == "__main__":
    # 独立测试
    print("=== P1 Self-evolution 自进化测试 ===\n")

    # 自进化（Meta-Harness workflow）
    report = self_evolve()
    print(f"✅ 自进化完成: {report['evolved_at']}")
    print(f"   技能总数: {report['summary']['total_skills']}")
    print(f"   成功率: {report['summary']['success_rate']:.1%}")
    print(f"   优化项: {report['summary']['optimization_count']} 条")
    print(f"   建议项: {report['summary']['suggestion_count']} 条")

    if report["optimizations"]:
        print(f"\n   优化详情:")
        for opt in report["optimizations"][:3]:
            print(f"     - {opt['action']}: {opt['reason']}")

    if report["suggestions"]:
        print(f"\n   知识库建议:")
        for sug in report["suggestions"][:3]:
            print(f"     - {sug['reason']}")
