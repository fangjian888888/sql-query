"""Deterministic slot parsing and clarification hints for query explanations."""
from __future__ import annotations

import re


def parse_query_assumptions(question: str) -> dict:
    """Extract explicit time/granularity hints; never invent missing values."""
    year_match = re.search(r"(20\d{2})年?", question)
    month_match = re.search(r"(20\d{2})[-年](0?[1-9]|1[0-2])月?", question)
    granularities = [("月", "month"), ("周", "week"), ("日", "day")]
    granularity = next((value for label, value in granularities if label in question), None)
    # Step 1.4：与 detect_clarification_trigger 规则一致（R8=A：意图词+缺时间）
    has_intent = any(term in question for term in _INTENT_TERMS)
    has_explicit_time = bool(year_match or month_match)
    return {
        "year": int(year_match.group(1)) if year_match else None,
        "month": int(month_match.group(2)) if month_match else None,
        "granularity": granularity,
        "explicit_time": bool(year_match or month_match or any(label in question for label, _ in granularities)),
        "clarification_needed": has_intent and not has_explicit_time,
    }


# C1/K2：澄清触发检测（Step 1.4 审计修复：R8=A 规则变更）
# 旧版：「显式模糊词 OR 缺少关键实体」→ 太激进（简单指标问题也弹澄清）
# 新版：「比较/趋势/归因意图词 + 缺时间范围」→ 只在真正需要时间范围时才澄清
_INTENT_TERMS = ("环比", "同比", "增长", "下降", "为什么", "趋势", "变化")
# 时间表达模式（有则视为不缺时间）
_TIME_PATTERNS = (
    r"20\d{2}年?",                      # 年份
    r"(?:最近|近)\d+天",                 # 最近N天
    r"(?:最近|近)\d+个月?",              # 最近N月
    r"本月|上月|今年|去年|本周|上周",     # 相对时间
    r"(?:第[一二三四五六七八九十\d]+)季度?",  # 季度
    r"\d{1,2}月",                        # 月份
)


def detect_clarification_trigger(question: str) -> dict:
    """C1/K2：澄清触发检测（Step 1.4 规则变更：R8=A）。

    新规则：仅当问题含比较/趋势/归因意图词且缺时间范围时才澄清。
    简单指标问题（"退款率是多少"）不再弹澄清（有默认口径兖底）。

    Returns:
        {"triggered": bool, "reason": str, "clarification_question": str | None,
         "options": list[str]}
    """
    q = question.strip()
    if not q:
        return {"triggered": False, "reason": "", "clarification_question": None, "options": []}

    # 条件 1：含比较/趋势/归因意图词
    has_intent = any(term in q for term in _INTENT_TERMS)
    if not has_intent:
        return {"triggered": False, "reason": "", "clarification_question": None, "options": []}

    # 条件 2：缺时间范围（无显式时间表达）
    has_time = any(re.search(p, q) for p in _TIME_PATTERNS)
    if has_time:
        return {"triggered": False, "reason": "", "clarification_question": None, "options": []}

    # 触发澄清：意图词 + 缺时间 → 澄清时间范围
    matched_intent = next(t for t in _INTENT_TERMS if t in q)
    return {
        "triggered": True,
        "reason": f"比较/趋势/归因意图词（{matched_intent}）且缺时间范围",
        "clarification_question": "您想查询哪个时间范围？",
        "options": ["最近 7 天", "最近 30 天", "本月", "上月", "今年"],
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
