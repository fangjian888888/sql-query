"""Asset mining 需求驱动挖掘（第三梯队：需求驱动挖掘 + 覆盖率看板）。

第三梯队核心：先挖「该喂什么」，再决定喂什么。
- 分析 audit_store / usage 记录，发现**高频 LLM 路径问题**
- 生成「喂养优先级清单」：哪些高频问题该晋升为 VQR/语义模型
- 统计 WHERE/GROUP BY 高频列 → 候选维度；高频聚合 → 候选指标
- 统计被反复纠正的口径 → 候选口径规则

关键设计：
- **需求驱动而非盲目喂**：先挖「该喂什么」，再决定喂什么
- `SQL_SOURCE_TOTAL` 已在测 verified/governed/llm 占比——**用它定位「哪些高频问题还在走 LLM 兜底」**，那就是喂养优先级清单
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from src.audit_store import AuditStore


def mine_high_frequency_questions(limit: int = 100) -> list[dict[str, Any]]:
    """挖掘高频问题（从 feedback / usage 记录）。

    Returns:
        高频问题列表，按出现次数降序
    """
    store = AuditStore()

    # 统计问题出现次数
    question_counts: Counter[str] = Counter()

    # 从 feedback 记录统计
    feedbacks = store.list("feedback", limit=1000)
    for fb in feedbacks:
        question = fb.get("question", "").strip()
        if question:
            question_counts[question] += 1

    # 从 usage 记录统计
    usages = store.list("usage", limit=1000)
    for u in usages:
        question = u.get("question", "").strip()
        if question:
            question_counts[question] += 1

    # 生成高频问题列表
    result = []
    for question, count in question_counts.most_common(limit):
        result.append({
            "question": question,
            "count": count,
        })

    return result


def mine_llm_path_questions(limit: int = 100) -> list[dict[str, Any]]:
    """挖掘走 LLM 兜底的高频问题（喂养优先级清单）。

    关键设计：`SQL_SOURCE_TOTAL` 已在测 verified/governed/llm 占比——
    **用它定位「哪些高频问题还在走 LLM 兜底」**，那就是喂养优先级清单。

    Returns:
        LLM 路径问题列表，按出现次数降序
    """
    store = AuditStore()

    # 统计走 LLM 路径的问题
    llm_questions: Counter[str] = Counter()

    # 从 usage 记录统计（sql_source=llm 的问题）
    usages = store.list("usage", limit=1000)
    for u in usages:
        # 注意：usage 记录可能没有 sql_source 字段（旧版本）
        # 这里假设：如果没有 sql_source 字段，或者 sql_source=llm，都算作 LLM 路径
        sql_source = u.get("sql_source", "llm")  # 默认 llm
        if sql_source == "llm":
            question = u.get("question", "").strip()
            if question:
                llm_questions[question] += 1

    # 生成 LLM 路径问题列表
    result = []
    for question, count in llm_questions.most_common(limit):
        result.append({
            "question": question,
            "count": count,
            "priority": "high" if count >= 5 else "medium" if count >= 3 else "low",
        })

    return result


def mine_candidate_dimensions(limit: int = 50) -> list[dict[str, Any]]:
    """挖掘候选维度（从 SQL 的 WHERE/GROUP BY 子句）。

    统计 WHERE/GROUP BY 高频列 → 候选维度。

    Returns:
        候选维度列表，按出现次数降序
    """
    store = AuditStore()

    # 统计 WHERE/GROUP BY 中的列
    column_counts: Counter[str] = Counter()

    # 从 usage 记录统计
    usages = store.list("usage", limit=1000)
    for u in usages:
        sql = u.get("sql", "")
        if not sql:
            continue

        # 提取 WHERE 子句中的列
        where_match = re.search(r"WHERE\s+(.+?)(?:\s+GROUP\s+BY|\s+ORDER\s+BY|\s+LIMIT|$)", sql, re.IGNORECASE)
        if where_match:
            where_clause = where_match.group(1)
            # 提取列名（简单的启发式：匹配 identifier.identifier 或 identifier）
            columns = re.findall(r"\b(\w+)\s*[=<>!]", where_clause)
            for col in columns:
                if col.upper() not in {"AND", "OR", "NOT", "IN", "LIKE", "BETWEEN"}:
                    column_counts[col] += 1

        # 提取 GROUP BY 子句中的列
        group_match = re.search(r"GROUP\s+BY\s+(.+?)(?:\s+ORDER\s+BY|\s+LIMIT|$)", sql, re.IGNORECASE)
        if group_match:
            group_clause = group_match.group(1)
            # 提取列名
            columns = re.findall(r"\b(\w+)\b", group_clause)
            for col in columns:
                if col.upper() not in {"ASC", "DESC", "NULLS", "FIRST", "LAST"}:
                    column_counts[col] += 1

    # 生成候选维度列表
    result = []
    for column, count in column_counts.most_common(limit):
        result.append({
            "column": column,
            "count": count,
        })

    return result


def mine_candidate_metrics(limit: int = 50) -> list[dict[str, Any]]:
    """挖掘候选指标（从 SQL 的聚合函数）。

    统计高频聚合 → 候选指标。

    Returns:
        候选指标列表，按出现次数降序
    """
    store = AuditStore()

    # 统计聚合函数
    aggregation_counts: Counter[str] = Counter()

    # 从 usage 记录统计
    usages = store.list("usage", limit=1000)
    for u in usages:
        sql = u.get("sql", "")
        if not sql:
            continue

        # 提取聚合函数（SUM/COUNT/AVG/MIN/MAX）
        aggregations = re.findall(r"\b(SUM|COUNT|AVG|MIN|MAX)\s*\(", sql, re.IGNORECASE)
        for agg in aggregations:
            aggregation_counts[agg.upper()] += 1

    # 生成候选指标列表
    result = []
    for agg, count in aggregation_counts.most_common(limit):
        result.append({
            "aggregation": agg,
            "count": count,
        })

    return result


def mine_candidate_calibers(limit: int = 50) -> list[dict[str, Any]]:
    """挖掘候选口径规则（从被反复纠正的口径）。

    统计被反复纠正的口径 → 候选口径规则。

    Returns:
        候选口径规则列表，按出现次数降序
    """
    store = AuditStore()

    # 统计被纠正的口径
    caliber_counts: Counter[str] = Counter()

    # 从 feedback 记录统计（feedback=dislike 的问题）
    feedbacks = store.list("feedback", limit=1000)
    for fb in feedbacks:
        if fb.get("feedback") == "dislike":
            # 这里假设：被点踩的问题可能涉及口径问题
            # 实际应该分析 comment 字段，提取口径相关的关键词
            comment = fb.get("comment", "")
            if comment:
                # 简单的启发式：提取关键词
                keywords = re.findall(r"[\u4e00-\u9fff]+", comment)
                for keyword in keywords:
                    if len(keyword) >= 2:  # 至少 2 个字符
                        caliber_counts[keyword] += 1

    # 生成候选口径规则列表
    result = []
    for keyword, count in caliber_counts.most_common(limit):
        result.append({
            "keyword": keyword,
            "count": count,
        })

    return result


def generate_feeding_priority_list(limit: int = 20) -> list[dict[str, Any]]:
    """生成喂养优先级清单。

    综合高频问题 + LLM 路径问题 + 候选维度/指标/口径，
    生成「该喂什么」的优先级清单。

    Returns:
        喂养优先级清单，按优先级降序
    """
    # 挖掘高频问题
    high_freq_questions = mine_high_frequency_questions(limit=limit)

    # 挖掘 LLM 路径问题
    llm_path_questions = mine_llm_path_questions(limit=limit)

    # 挖掘候选维度
    candidate_dimensions = mine_candidate_dimensions(limit=limit)

    # 挖掘候选指标
    candidate_metrics = mine_candidate_metrics(limit=limit)

    # 挖掘候选口径规则
    candidate_calibers = mine_candidate_calibers(limit=limit)

    # 生成优先级清单
    priority_list = []

    # 高频问题（优先级最高）
    for item in high_freq_questions[:limit]:
        priority_list.append({
            "type": "high_frequency_question",
            "question": item["question"],
            "count": item["count"],
            "priority": "high",
        })

    # LLM 路径问题（优先级次高）
    for item in llm_path_questions[:limit]:
        priority_list.append({
            "type": "llm_path_question",
            "question": item["question"],
            "count": item["count"],
            "priority": item["priority"],
        })

    # 候选维度（优先级中）
    for item in candidate_dimensions[:limit]:
        priority_list.append({
            "type": "candidate_dimension",
            "column": item["column"],
            "count": item["count"],
            "priority": "medium",
        })

    # 候选指标（优先级中）
    for item in candidate_metrics[:limit]:
        priority_list.append({
            "type": "candidate_metric",
            "aggregation": item["aggregation"],
            "count": item["count"],
            "priority": "medium",
        })

    # 候选口径规则（优先级低）
    for item in candidate_calibers[:limit]:
        priority_list.append({
            "type": "candidate_caliber",
            "keyword": item["keyword"],
            "count": item["count"],
            "priority": "low",
        })

    return priority_list[:limit]


if __name__ == "__main__":
    # 独立测试
    print("=== 需求驱动挖掘测试 ===\n")

    # 测试高频问题挖掘
    print("=== 高频问题 ===")
    high_freq = mine_high_frequency_questions(limit=5)
    for item in high_freq:
        print(f"  {item['question']}: {item['count']} 次")

    # 测试 LLM 路径问题挖掘
    print("\n=== LLM 路径问题 ===")
    llm_path = mine_llm_path_questions(limit=5)
    for item in llm_path:
        print(f"  {item['question']}: {item['count']} 次 (优先级: {item['priority']})")

    # 测试候选维度挖掘
    print("\n=== 候选维度 ===")
    dimensions = mine_candidate_dimensions(limit=5)
    for item in dimensions:
        print(f"  {item['column']}: {item['count']} 次")

    # 测试候选指标挖掘
    print("\n=== 候选指标 ===")
    metrics = mine_candidate_metrics(limit=5)
    for item in metrics:
        print(f"  {item['aggregation']}: {item['count']} 次")

    # 测试喂养优先级清单
    print("\n=== 喂养优先级清单 ===")
    priority_list = generate_feeding_priority_list(limit=10)
    for item in priority_list:
        print(f"  [{item['priority']}] {item['type']}: {item.get('question', item.get('column', item.get('aggregation', item.get('keyword', 'N/A'))))}")