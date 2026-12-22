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


# C1/K2：澄清触发检测（显式模糊词 OR 缺少关键实体）
_FUZZY_TERMS = ("最近", "当前", "增长", "下降", "最好", "最多", "环比", "同比")
# 关键实体类型：时间/区域/门店/品类（问题中应至少含其一）
_ENTITY_PATTERNS = (
    r"20\d{2}年?",                      # 时间
    r"(?:华北|华东|华南|华中|西北|西南|东北)区?",  # 区域
    r"[一-龥]{2,6}(?:店|门店|专卖店|体验店)",  # 门店
    r"[一-龥]{2,6}(?:品类|类别|分类)",      # 品类
    r"(?:月|周|日|季度|年)度?",            # 时间粒度
)


def detect_clarification_trigger(question: str) -> dict:
    """C1/K2：澄清触发检测（显式模糊词 OR 缺少关键实体）。

    Returns:
        {"triggered": bool, "reason": str, "clarification_question": str | None,
         "options": list[str]}
    """
    q = question.strip()
    if not q:
        return {"triggered": False, "reason": "", "clarification_question": None, "options": []}

    # 条件 1：显式模糊词
    has_fuzzy = any(term in q for term in _FUZZY_TERMS)
    # 条件 2：缺少关键实体（时间/区域/门店/品类/粒度均无）
    has_entity = any(re.search(p, q) for p in _ENTITY_PATTERNS)

    if not has_fuzzy and has_entity:
        return {"triggered": False, "reason": "", "clarification_question": None, "options": []}

    # 触发澄清：生成澄清问题 + 选项
    if has_fuzzy and not re.search(r"20\d{2}年?", q):
        # 模糊时间词 → 澄清时间范围
        return {
            "triggered": True,
            "reason": f"模糊时间词（{next(t for t in _FUZZY_TERMS if t in q)}）且无明确时间",
            "clarification_question": "您想查询哪个时间范围？",
            "options": ["最近 7 天", "最近 30 天", "本月", "上月", "今年"],
        }
    if not has_entity:
        # 缺关键实体 → 澄清查询维度
        # 排除聚合词（"总/合计/全部"等表示用户明确要总计，无需澄清维度）
        aggregate_words = ("总", "合计", "全部", "所有", "整体")
        if any(w in q for w in aggregate_words):
            return {"triggered": False, "reason": "", "clarification_question": None, "options": []}
        return {
            "triggered": True,
            "reason": "缺少关键实体（时间/区域/门店/品类）",
            "clarification_question": "您想按什么维度查询？",
            "options": ["按门店", "按区域", "按品类", "按时间", "不分组（总计）"],
        }
    return {"triggered": False, "reason": "", "clarification_question": None, "options": []}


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
