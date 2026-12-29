"""澄清触发规则单元测试（R8/R9/R10）。

验证评测集中全部澄清类题目（clarification_trigger + negative + cross_db，
共 58 条）的 expected_clarify 与 detect_clarification_trigger 输出一致。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src.clarification import detect_clarification_trigger


def _load_eval_set():
    with open(Path(__file__).resolve().parent.parent / "eval_set.json", encoding="utf-8") as f:
        data = json.load(f)
    return data["questions"] if isinstance(data, dict) else data


def test_clarification_rules_match_eval_set():
    """全部澄清类题目：规则输出 == expected_clarify"""
    questions = _load_eval_set()
    clarify_items = [q for q in questions if "expected_clarify" in q]
    assert len(clarify_items) == 58, f"期望 58 条澄清类题目，实际 {len(clarify_items)}"

    failures = []
    for item in clarify_items:
        actual = detect_clarification_trigger(item["question"])["triggered"]
        if actual != item["expected_clarify"]:
            failures.append((item["id"], item["question"], item["expected_clarify"], actual))

    assert not failures, f"澄清规则不匹配 {len(failures)} 条：{failures}"


def test_simple_metric_questions_do_not_trigger():
    """简单指标问题不触发澄清（R8 兖底口径）"""
    for q in ["总销售额是多少", "各门店的销售额", "2024年各月销售额", "当前库存量", "最近销售额"]:
        assert detect_clarification_trigger(q)["triggered"] is False, q


def test_intent_without_time_triggers():
    """比较/趋势意图词 + 缺时间 → 触发（R8）"""
    assert detect_clarification_trigger("增长最快的品类")["triggered"] is True
    assert detect_clarification_trigger("下降最多的门店")["triggered"] is True
    # 有时间表达 → 不触发
    assert detect_clarification_trigger("2025年增长最快的品类")["triggered"] is False


def test_subjective_evaluation_triggers():
    """主观评价/模糊口径 → 触发（R9）"""
    for q in ["最近店里生意怎么样啊？", "客户复购这块儿表现如何？", "哪个门店在拖后腿？",
              "新上的货好不好卖？", "咱家库存健不健康？"]:
        assert detect_clarification_trigger(q)["triggered"] is True, q


def test_cross_source_triggers():
    """外部系统/跨数据源 → 触发（R10）"""
    for q in ["能不能把企微群里客户咨询的售后问题，跟订单数据放一起看",
              "采购系统里的到货及时率能不能一起放进来",
              "广告后台的投放花费，跟订单系统里各店铺的成交额放一起"]:
        assert detect_clarification_trigger(q)["triggered"] is True, q


def test_empty_question_no_trigger():
    assert detect_clarification_trigger("")["triggered"] is False
    assert detect_clarification_trigger("   ")["triggered"] is False
