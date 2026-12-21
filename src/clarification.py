"""Deterministic slot parsing and clarification hints for query explanations."""
from __future__ import annotations

import re


def parse_query_assumptions(question: str) -> dict:
    """Extract explicit time/granularity hints; never invent missing values."""
    year_match = re.search(r"(20\d{2})年?", question)
    month_match = re.search(r"(20\d{2})[-年](0?[1-9]|1[0-2])月?", question)
    granularities = [("月", "month"), ("周", "week"), ("日", "day")]
    granularity = next((value for label, value in granularities if label in question), None)
    return {
        "year": int(year_match.group(1)) if year_match else None,
        "month": int(month_match.group(2)) if month_match else None,
        "granularity": granularity,
        "explicit_time": bool(year_match or month_match or any(label in question for label, _ in granularities)),
        "clarification_needed": any(term in question for term in ("最近", "当前", "增长", "下降", "最好", "最多")) and not (year_match or month_match),
    }


def build_answer_explanation(question: str, sql: str, caliber: dict | None, assumptions: dict, semantic_version: str) -> dict:
    return {
        "question": question,
        "metric_definition": caliber,
        "time_assumptions": assumptions,
        "semantic_version": semantic_version,
        "sql": sql,
        "clarification_needed": bool(assumptions.get("clarification_needed", False)),
        "source": "已展示 SQL；结果由当前配置的数据源执行",
    }
