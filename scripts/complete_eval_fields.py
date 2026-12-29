#!/usr/bin/env python3
"""
评测集字段补全脚本
职责：
- 为旧题目添加缺失的 risk 和 difficulty 字段
- 基于 category 推断 risk 和 difficulty
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
EVAL_SET_PATH = _ROOT / "tests" / "eval_set.json"

# 风险推断规则
RISK_RULES = {
    # 高风险类别
    "negative": "high",
    "cross_db": "high",
    "ambiguous_time": "high",
    "null_boundary": "high",
    # 中风险类别
    "time_series": "medium",
    "join_aggregation": "medium",
    "multi_join": "medium",
    "time_series_aggregation": "medium",
    "subquery_having": "medium",
    "having": "medium",
    "multi_join_limit": "medium",
    "multi_aggregation": "medium",
    "join_time_series": "medium",
    "multi_join_aggregation": "medium",
    "join_left": "medium",
    "time_filter_aggregation": "medium",
    "multi_join_count": "medium",
    "complex_caliber": "medium",
    "chart_recommendation": "medium",
    "followup_understanding": "medium",
    "clarification_trigger": "medium",
    # 低风险类别
    "simple_aggregation": "low",
    "group_distribution": "low",
    "simple_group": "low",
    "time_filter": "low",
    "join_limit": "low",
    "join_group": "low",
}

# 难度推断规则
DIFFICULTY_RULES = {
    # Hard
    "multi_join": "hard",
    "multi_join_aggregation": "hard",
    "multi_join_limit": "hard",
    "multi_join_count": "hard",
    "multi_aggregation": "hard",
    "complex_caliber": "hard",
    "cross_db": "hard",
    # Easy
    "simple_aggregation": "easy",
    "group_distribution": "easy",
    "simple_group": "easy",
    "time_filter": "easy",
    # Medium
    "time_series": "medium",
    "join_aggregation": "medium",
    "join_limit": "medium",
    "join_group": "medium",
    "time_series_aggregation": "medium",
    "subquery_having": "medium",
    "having": "medium",
    "join_time_series": "medium",
    "join_left": "medium",
    "time_filter_aggregation": "medium",
    "chart_recommendation": "medium",
    "followup_understanding": "medium",
    "clarification_trigger": "medium",
}


def infer_risk(category: str) -> str:
    """基于 category 推断 risk"""
    return RISK_RULES.get(category, "medium")


def infer_difficulty(category: str) -> str:
    """基于 category 推断 difficulty"""
    return DIFFICULTY_RULES.get(category, "medium")


def main():
    print("=" * 60)
    print("评测集字段补全脚本")
    print("=" * 60)
    
    # 1. 加载评测集
    if not EVAL_SET_PATH.exists():
        print(f"[ERROR] 评测集文件不存在: {EVAL_SET_PATH}")
        sys.exit(1)
    
    with open(EVAL_SET_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    questions = data.get("questions", [])
    print(f"\n加载了 {len(questions)} 条题目")
    
    # 2. 补全字段
    updated_count = 0
    for q in questions:
        category = q.get("category", "")
        
        # 补全 risk
        if "risk" not in q:
            q["risk"] = infer_risk(category)
            updated_count += 1
        
        # 补全 difficulty
        if "difficulty" not in q:
            q["difficulty"] = infer_difficulty(category)
            updated_count += 1
    
    print(f"补全了 {updated_count} 个字段")
    
    # 3. 更新统计信息
    by_category = {}
    by_risk = {"high": 0, "medium": 0, "low": 0}
    by_difficulty = {"easy": 0, "medium": 0, "hard": 0}
    
    for q in questions:
        cat = q.get("category", "unknown")
        by_category[cat] = by_category.get(cat, 0) + 1
        
        risk = q.get("risk", "medium")
        by_risk[risk] = by_risk.get(risk, 0) + 1
        
        diff = q.get("difficulty", "medium")
        by_difficulty[diff] = by_difficulty.get(diff, 0) + 1
    
    data["stats"] = {
        "total": len(questions),
        "by_category": by_category,
        "by_difficulty": by_difficulty,
        "by_risk": by_risk,
    }
    
    # 4. 写入文件
    with open(EVAL_SET_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    
    print(f"\n✓ 已写入 {EVAL_SET_PATH}")
    print(f"  共 {len(questions)} 条题目")
    
    print(f"\n{'=' * 60}")
    print("完成！")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
