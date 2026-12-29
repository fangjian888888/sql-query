"""Deterministic slot parsing and clarification hints for query explanations."""
from __future__ import annotations

import re


def parse_query_assumptions(question: str) -> dict:
    """Extract explicit time/granularity hints; never invent missing values."""
    year_match = re.search(r"(20\d{2})年?", question)
    month_match = re.search(r"(20\d{2})[-年](0?[1-9]|1[0-2])月?", question)
    granularities = [("月", "month"), ("周", "week"), ("日", "day")]
    granularity = next((value for label, value in granularities if label in question), None)
    # 与 detect_clarification_trigger 规则一致（R8/R9/R10）
    return {
        "year": int(year_match.group(1)) if year_match else None,
        "month": int(month_match.group(2)) if month_match else None,
        "granularity": granularity,
        "explicit_time": bool(year_match or month_match or any(label in question for label, _ in granularities)),
        "clarification_needed": detect_clarification_trigger(question)["triggered"],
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

# R9：主观评价/模糊口径词（口语化评价，无明确指标）
_SUBJECTIVE_TERMS = (
    "怎么样", "咋样", "如何", "好不好", "行不行", "多不多", "是不是",
    "感觉", "表现", "厉害", "拖后腿", "压得", "健不健康", "还行",
    "拉得动", "掉了没", "还回来", "卖不动", "什么人", "最赚钱",
    "最能带货", "最能卖", "卖得好", "卖得比较好", "变慢", "强吗", "好不好卖",
    "卖得咋样", "压得厉害", "压得有点",
)

# R10：外部系统/跨数据源词（单库无法回答）
_EXTERNAL_TERMS = (
    "企微", "CRM", "采购系统", "广告后台", "会员中心", "POS",
    "排班系统", "客服系统", "HR系统", "客流系统", "WMS",
    "快递公司", "投放后台", "运营那边", "仓库那边", "财务系统",
    "导购提成", "券核销", "差评标签", "门店客流", "排班", "班次",
    "工单", "提成", "运费账单", "对账单", "到货准时率", "缺货率",
    "进店人数", "进店转化率", "复购人数", "投放花费", "成交额",
    "实收金额", "实付金额", "GMV", "出库件数", "下单量", "差评",
    "投诉工单", "售后问题", "推广计划", "滞销SKU", "物流发货时长",
    "发货时长",
)


def detect_clarification_trigger(question: str) -> dict:
    """C1/K2：澄清触发检测（R8/R9/R10 三层规则）。

    - R10：外部系统/跨数据源词 → 澄清（说明单库限制）
    - R9：主观评价/模糊口径词 → 澄清指标口径
    - R8：比较/趋势/归因意图词 + 缺时间范围 → 澄清时间范围
    简单指标问题（"退款率是多少"）不再弹澄清（有默认口径兖底）。

    Returns:
        {"triggered": bool, "reason": str, "clarification_question": str | None,
         "options": list[str]}
    """
    q = question.strip()
    if not q:
        return {"triggered": False, "reason": "", "clarification_question": None, "options": []}

    # R10：外部系统/跨数据源 → 澄清（说明单库限制）
    matched_external = next((t for t in _EXTERNAL_TERMS if t in q), None)
    if matched_external:
        return {
            "triggered": True,
            "reason": f"涉及外部系统/跨数据源（{matched_external}），当前仅支持订单库查询",
            "clarification_question": "该问题涉及外部系统数据，当前仅支持订单库查询。您想如何处理？",
            "options": ["仅查订单库数据", "换一个问题"],
        }

    # R9：主观评价/模糊口径 → 澄清指标口径
    matched_subjective = next((t for t in _SUBJECTIVE_TERMS if t in q), None)
    if matched_subjective:
        return {
            "triggered": True,
            "reason": f"主观评价/模糊口径（{matched_subjective}），缺少明确指标",
            "clarification_question": "请明确您想看的具体指标和口径：",
            "options": ["销售额", "订单数", "退款率", "库存量"],
        }

    # R8：比较/趋势/归因意图词 + 缺时间 → 澄清时间范围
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
