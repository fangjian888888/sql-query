"""M2/I2/S2：追问理解 + 澄清触发评测（准确率验证）。

从 eval_set.json 读取 followup_understanding / clarification_trigger 用例，
验证 detect_followup / classify_followup_intent / parse_query_assumptions 的准确率。
"""
import json
from pathlib import Path

import pytest

from src.intent_understanding import detect_followup, classify_followup_intent
from src.clarification import parse_query_assumptions

_EVAL_SET = Path(__file__).parent.parent / "eval_set.json"


def _load_cases(category: str) -> list[dict]:
    """加载指定分类的评测用例（eval_set.json 是 {version, questions, stats} 包装）。"""
    with open(_EVAL_SET, encoding="utf-8") as f:
        eval_set = json.load(f)
    if isinstance(eval_set, dict):
        eval_set = eval_set.get("questions", [])
    return [c for c in eval_set if c.get("category") == category]


def test_followup_understanding_accuracy():
    """验证追问理解准确率 ≥85%（I2 验收标准）。"""
    cases = _load_cases("followup_understanding")
    if not cases:
        pytest.skip("无追问理解用例")

    correct = 0
    total = len(cases)
    failures = []

    for case in cases:
        question = case["question"]
        expected_followup = case.get("expected_followup")
        expected_intent = case.get("expected_intent")

        got_followup = detect_followup(question)
        got_intent = classify_followup_intent(question)

        if got_followup == expected_followup and got_intent == expected_intent:
            correct += 1
        else:
            failures.append({
                "id": case["id"],
                "question": question,
                "expected": (expected_followup, expected_intent),
                "got": (got_followup, got_intent),
                "explanation": case.get("explanation", ""),
            })

    accuracy = correct / total if total else 0
    print(f"\n追问理解准确率: {correct}/{total} = {accuracy:.1%}")
    if failures:
        print("失败用例:")
        for f in failures[:5]:
            print(f"  {f['id']}: {f['question']} → 期望 {f['expected']} 实际 {f['got']} ({f['explanation']})")

    # I2 验收标准：准确率 ≥85%
    assert accuracy >= 0.85, f"追问理解准确率 {accuracy:.1%} < 85%"


def test_clarification_trigger_accuracy():
    """验证澄清触发准确率 ≥80%（S2 验收标准）。"""
    cases = _load_cases("clarification_trigger")
    if not cases:
        pytest.skip("无澄清触发用例")

    correct = 0
    total = len(cases)
    failures = []

    for case in cases:
        question = case["question"]
        expected_clarify = case.get("expected_clarify")

        assumptions = parse_query_assumptions(question)
        got_clarify = assumptions.get("clarification_needed", False)

        if got_clarify == expected_clarify:
            correct += 1
        else:
            failures.append({
                "id": case["id"],
                "question": question,
                "expected": expected_clarify,
                "got": got_clarify,
                "explanation": case.get("explanation", ""),
            })

    accuracy = correct / total if total else 0
    print(f"\n澄清触发准确率: {correct}/{total} = {accuracy:.1%}")
    if failures:
        print("失败用例:")
        for f in failures[:5]:
            print(f"  {f['id']}: {f['question']} → 期望 {f['expected']} 实际 {f['got']} ({f['explanation']})")

    # S2 验收标准：准确率 ≥80%
    assert accuracy >= 0.80, f"澄清触发准确率 {accuracy:.1%} < 80%"
