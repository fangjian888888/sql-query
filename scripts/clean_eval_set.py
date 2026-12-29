#!/usr/bin/env python3
"""
评测集清洗脚本
职责：
- 修复缺失/非法的 id（前缀-序号 格式，序号递增）
- 为缺 category 的题目自动分类
- 补全 risk / difficulty（基于 category 推断）
- 删除非题目字段（timestamp/sql/row_count/retry_count 等原始记录字段）
- 重算 stats
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
EVAL_SET_PATH = _ROOT / "tests" / "eval_set.json"

# 原始记录字段（usage.json 合并时混入，不属于题目结构）
RAW_FIELDS = {"timestamp", "sql", "row_count", "retry_count"}

# 类别 → id 前缀
CATEGORY_PREFIX = {
    "simple_aggregation": "sa",
    "time_series": "ts",
    "join_aggregation": "ja",
    "group_distribution": "gd",
    "join_limit": "jl",
    "multi_join": "mj",
    "join_group": "jg",
    "complex_caliber": "cc",
    "simple_group": "sg",
    "time_series_aggregation": "tsa",
    "time_filter": "tf",
    "subquery_having": "sh",
    "having": "hav",
    "multi_join_limit": "mjl",
    "multi_aggregation": "ma",
    "join_time_series": "jts",
    "multi_join_aggregation": "mja",
    "join_left": "jleft",
    "time_filter_aggregation": "tfa",
    "multi_join_count": "mjc",
    "chart_recommendation": "chart",
    "followup_understanding": "fu",
    "clarification_trigger": "cl",
    "negative": "neg",
    "cross_db": "cd",
    "ambiguous_time": "at",
    "null_boundary": "nb",
}

# 风险推断规则
RISK_RULES = {
    "negative": "high",
    "cross_db": "high",
    "ambiguous_time": "high",
    "null_boundary": "high",
    "complex_caliber": "medium",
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
    "chart_recommendation": "medium",
    "followup_understanding": "medium",
    "clarification_trigger": "medium",
    "simple_aggregation": "low",
    "group_distribution": "low",
    "simple_group": "low",
    "time_filter": "low",
    "join_limit": "low",
    "join_group": "low",
}

# 难度推断规则
DIFFICULTY_RULES = {
    "multi_join": "hard",
    "multi_join_aggregation": "hard",
    "multi_join_limit": "hard",
    "multi_join_count": "hard",
    "multi_aggregation": "hard",
    "complex_caliber": "hard",
    "cross_db": "hard",
    "null_boundary": "hard",
    "simple_aggregation": "easy",
    "group_distribution": "easy",
    "simple_group": "easy",
    "time_filter": "easy",
    "join_limit": "medium",
    "join_aggregation": "medium",
    "join_group": "medium",
    "join_left": "medium",
    "join_time_series": "medium",
    "time_series": "medium",
    "time_series_aggregation": "medium",
    "subquery_having": "medium",
    "having": "medium",
    "time_filter_aggregation": "medium",
    "chart_recommendation": "medium",
    "followup_understanding": "medium",
    "clarification_trigger": "medium",
    "negative": "medium",
    "ambiguous_time": "medium",
}

ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*-\d{3}$")


def classify_question(question: str) -> str:
    """基于关键词匹配对问题分类（与 refresh_eval_set.py 保持一致）"""
    q_lower = question.lower()

    if any(kw in q_lower for kw in ["为什么", "如何", "怎么", "原因", "因素", "分析一下", "帮我分析"]):
        return "negative"
    if any(kw in q_lower for kw in ["跨库", "跨数据源", "两个数据库", "库存库", "订单库"]):
        return "cross_db"
    if any(kw in q_lower for kw in ["最近", "上季度", "去年", "今年", "上周", "本月", "近30天", "近一周", "上个月"]):
        return "ambiguous_time"
    if any(kw in q_lower for kw in ["空", "null", "缺失", "没有填", "未填", "为 0", "为0"]):
        return "null_boundary"
    if any(kw in q_lower for kw in ["每月", "每年", "季度", "月度", "年度", "各月", "按月"]):
        return "time_series"
    if any(kw in q_lower for kw in ["各门店", "各客户", "各品类", "各供应商", "各城市"]):
        return "join_aggregation"
    if any(kw in q_lower for kw in ["前10", "前 10", "前5", "前 5", "最高", "最低", "top"]):
        return "join_limit"
    if any(kw in q_lower for kw in ["总销售额", "总订单数", "总金额", "总数"]):
        return "simple_aggregation"
    if any(kw in q_lower for kw in ["各状态", "各类型", "各渠道", "各支付"]):
        return "group_distribution"
    if any(kw in q_lower for kw in ["2024年", "2023年", "上半年", "下半年", "2025年", "2026年"]):
        return "time_filter"
    return "simple_aggregation"


def main():
    print("=" * 60)
    print("评测集清洗脚本")
    print("=" * 60)

    with open(EVAL_SET_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    questions = data.get("questions", []) if isinstance(data, dict) else data
    print(f"\n加载了 {len(questions)} 条题目")

    # 统计现有各前缀的最大序号
    max_seq: dict[str, int] = {}
    for q in questions:
        qid = q.get("id")
        if isinstance(qid, str) and ID_PATTERN.match(qid):
            prefix, seq = qid.rsplit("-", 1)
            max_seq[prefix] = max(max_seq.get(prefix, 0), int(seq))

    def next_id(prefix: str) -> str:
        seq = max_seq.get(prefix, 0) + 1
        max_seq[prefix] = seq
        return f"{prefix}-{seq:03d}"

    cleaned = []
    stats = {"id_fixed": 0, "id_generated": 0, "category_added": 0, "risk_added": 0,
             "difficulty_added": 0, "raw_fields_removed": 0}

    for q in questions:
        # 1. 删除原始记录字段
        for field in RAW_FIELDS:
            if field in q:
                del q[field]
                stats["raw_fields_removed"] += 1

        # 2. 修复 id
        qid = q.get("id")
        if not isinstance(qid, str) or not ID_PATTERN.match(qid):
            category = q.get("category") or classify_question(q.get("question", ""))
            prefix = CATEGORY_PREFIX.get(category, "eval")
            new_id = next_id(prefix)
            if qid is None:
                stats["id_fixed"] += 1
            else:
                stats["id_generated"] += 1
            q["id"] = new_id

        # 3. 补 category
        if not q.get("category"):
            q["category"] = classify_question(q.get("question", ""))
            stats["category_added"] += 1

        # 4. 补 risk
        if not q.get("risk"):
            q["risk"] = RISK_RULES.get(q["category"], "medium")
            stats["risk_added"] += 1

        # 5. 补 difficulty
        if not q.get("difficulty"):
            q["difficulty"] = DIFFICULTY_RULES.get(q["category"], "medium")
            stats["difficulty_added"] += 1

        cleaned.append(q)

    # 6. id 去重检查
    ids = [q["id"] for q in cleaned]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        print(f"[ERROR] 清洗后仍有重复 id: {dup}")
        sys.exit(1)

    # 7. 重算 stats
    by_category: dict[str, int] = {}
    by_risk = {"high": 0, "medium": 0, "low": 0}
    by_difficulty = {"easy": 0, "medium": 0, "hard": 0}
    for q in cleaned:
        by_category[q["category"]] = by_category.get(q["category"], 0) + 1
        by_risk[q["risk"]] = by_risk.get(q["risk"], 0) + 1
        by_difficulty[q["difficulty"]] = by_difficulty.get(q["difficulty"], 0) + 1

    output = {
        "version": "2.0",
        "questions": cleaned,
        "stats": {
            "total": len(cleaned),
            "by_category": by_category,
            "by_risk": by_risk,
            "by_difficulty": by_difficulty,
        },
    }

    with open(EVAL_SET_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n清洗统计: {json.dumps(stats, ensure_ascii=False)}")
    print(f"风险分布: {by_risk}")
    print(f"难度分布: {by_difficulty}")
    print(f"\n✓ 已写入 {EVAL_SET_PATH}（共 {len(cleaned)} 条）")


if __name__ == "__main__":
    main()
