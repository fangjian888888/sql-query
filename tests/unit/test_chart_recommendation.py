"""图表推荐评测（M2 轻量版：推荐准确率 ≥90%）。

从 eval_set.json 读取图表推荐用例，验证 recommend_chart 的推荐准确率。
"""
import json
from pathlib import Path

import pytest

from src.chart_recommendation import recommend_chart

_EVAL_SET = Path(__file__).parent.parent / "eval_set.json"


def _load_chart_cases() -> list[dict]:
    """加载图表推荐用例。"""
    with open(_EVAL_SET, encoding="utf-8") as f:
        eval_set = json.load(f)
    return [c for c in eval_set if c.get("category") == "chart_recommendation"]


def _build_mock_results(question: str) -> list[dict]:
    """根据问题构造模拟结果集（评测用）。

    真实场景应使用实际查询结果，但评测需要可复现的模拟数据。
    注意：明细/单值查询应返回单行或空结果（无图表），而非多行。
    """
    q = question.lower()

    # 明细/单值查询：返回单行或空（无图表）
    if any(kw in q for kw in ("明细", "列表", "所有订单", "总销售额", "是多少")):
        # 单值查询：返回单行（recommend_chart 要求 ≥2 行才画图）
        return [{"value": 100}]

    # 时序类：时间字段 + 数值
    if any(kw in q for kw in ("月", "日", "季度", "趋势", "走势", "变化")):
        return [
            {"month": "2024-01", "sales": 100},
            {"month": "2024-02", "sales": 200},
            {"month": "2024-03", "sales": 150},
        ]

    # 占比类：2 列 + 低基数
    if any(kw in q for kw in ("占比", "比例", "分布", "构成")):
        return [
            {"category": "A", "amount": 100},
            {"category": "B", "amount": 200},
        ]

    # 对比类：多列 + 高基数
    if any(kw in q for kw in ("对比", "排名", "top", "差异")):
        return [
            {"store": "华北", "sales": 100},
            {"store": "华东", "sales": 200},
            {"store": "华南", "sales": 150},
        ]

    # 无意图：多列数据
    return [
        {"store": "华北", "sales": 100, "profit": 50},
        {"store": "华东", "sales": 200, "profit": 80},
    ]


def test_chart_recommendation_accuracy():
    """验证图表推荐准确率 ≥90%（M2 验收标准）。"""
    cases = _load_chart_cases()
    if not cases:
        pytest.skip("无图表推荐用例")

    correct = 0
    total = len(cases)
    failures = []

    for case in cases:
        question = case["question"]
        expected = case.get("expected_chart")
        results = _build_mock_results(question)
        result = recommend_chart(results, question=question)
        got = result["type"] if result else None

        if got == expected:
            correct += 1
        else:
            failures.append({
                "id": case["id"],
                "question": question,
                "expected": expected,
                "got": got,
                "explanation": case.get("explanation", ""),
            })

    accuracy = correct / total if total else 0
    print(f"\n图表推荐准确率: {correct}/{total} = {accuracy:.1%}")
    if failures:
        print("失败用例:")
        for f in failures[:5]:  # 最多显示 5 条
            print(f"  {f['id']}: {f['question']} → 期望 {f['expected']} 实际 {f['got']} ({f['explanation']})")

    # M2 验收标准：准确率 ≥90%
    assert accuracy >= 0.9, f"图表推荐准确率 {accuracy:.1%} < 90%"


def test_chart_recommendation_edge_cases():
    """验证边界场景不崩溃（鲁棒性）。"""
    edge_cases = [
        ([], None),
        ([{"a": 1}], None),
        ([{"a": None, "b": 1}, {"a": None, "b": 2}], None),
        ([{"a": 1, "b": "x"}, {"a": "2", "b": "y"}], None),
    ]
    for data, question in edge_cases:
        try:
            result = recommend_chart(data, question=question)
            # 不崩溃即可（结果可能是 None 或具体类型）
        except Exception as e:
            pytest.fail(f"边界场景崩溃: {data} → {e}")
