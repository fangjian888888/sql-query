"""What-if scenario analysis 情景分析（sql-query 3.0 P5，对标 Zoho Zia）。

Zoho Zia（Agentic Analytics）："What-if scenario analysis: Explore different future outcomes by changing the fact..."
—— 情景分析（改变参数，探索不同未来的结果）。

L5 关键：情景分析能力（what-if analysis），从"预测未来"到"模拟不同未来"。

职责：
- 情景分析（whatif_analysis：改变参数，探索不同未来结果）
- 情景对比（compare_scenarios：对比不同情景）
- 情景报告（scenario_report：生成情景分析报告）

典型场景：
- "如果销售额增长 20%，利润会怎样？"
- "如果退款率下降 5%，净销售额会怎样？"
- "如果门店扩张 2 家，销售额会怎样？"
"""
from __future__ import annotations

from datetime import datetime, timezone


def whatif_analysis(
    baseline_value: float,
    scenarios: list[dict],
    metric_name: str = "指标",
) -> dict:
    """What-if 情景分析。

    Args:
        baseline_value: 基线值（如当前销售额 100000）
        scenarios: 情景列表，每个 {"name": "情景名", "change_pct": 变化百分比}
            例：[{"name": "增长20%", "change_pct": 20}, {"name": "下降10%", "change_pct": -10}]
        metric_name: 指标名（如"销售额"）

    Returns:
        {"baseline": ..., "scenarios": [...], "comparison": ...}
    """
    results = []
    for scenario in scenarios:
        change_pct = scenario.get("change_pct", 0)
        new_value = baseline_value * (1 + change_pct / 100)
        results.append({
            "name": scenario.get("name", f"情景{len(results) + 1}"),
            "change_pct": change_pct,
            "baseline_value": baseline_value,
            "new_value": round(new_value, 2),
            "delta": round(new_value - baseline_value, 2),
            "delta_pct": change_pct,
        })

    return {
        "metric_name": metric_name,
        "baseline_value": baseline_value,
        "scenarios": results,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
    }


def compare_scenarios(analysis: dict) -> dict:
    """情景对比（对比不同情景的结果）。

    Args:
        analysis: whatif_analysis 的输出

    Returns:
        {"best": ..., "worst": ..., "ranking": [...]}
    """
    scenarios = analysis.get("scenarios", [])
    if not scenarios:
        return {"best": None, "worst": None, "ranking": []}

    # 按 new_value 排序（降序）
    ranking = sorted(scenarios, key=lambda x: -x["new_value"])
    best = ranking[0]
    worst = ranking[-1]

    return {
        "metric_name": analysis.get("metric_name"),
        "best": {"name": best["name"], "new_value": best["new_value"], "change_pct": best["change_pct"]},
        "worst": {"name": worst["name"], "new_value": worst["new_value"], "change_pct": worst["change_pct"]},
        "ranking": [{"name": s["name"], "new_value": s["new_value"], "change_pct": s["change_pct"]} for s in ranking],
    }


def scenario_report(
    baseline_value: float,
    scenarios: list[dict],
    metric_name: str = "指标",
) -> dict:
    """情景报告（生成情景分析报告）。

    Args:
        baseline_value: 基线值
        scenarios: 情景列表
        metric_name: 指标名

    Returns:
        {"analysis": ..., "comparison": ..., "report": "...", "generated_at": ...}
    """
    analysis = whatif_analysis(baseline_value, scenarios, metric_name)
    comparison = compare_scenarios(analysis)

    # 生成报告文本
    report_lines = [
        f"## {metric_name} 情景分析报告",
        f"",
        f"基线值: {baseline_value:,.2f}",
        f"",
        f"### 情景对比",
    ]
    for s in analysis["scenarios"]:
        report_lines.append(
            f"- {s['name']}（{s['change_pct']:+.1f}%）: {s['new_value']:,.2f}（{s['delta']:+,.2f}）"
        )
    report_lines.append("")
    if comparison["best"]:
        report_lines.append(f"最优情景: {comparison['best']['name']}（{comparison['best']['new_value']:,.2f}）")
    if comparison["worst"]:
        report_lines.append(f"最差情景: {comparison['worst']['name']}（{comparison['worst']['new_value']:,.2f}）")

    return {
        "analysis": analysis,
        "comparison": comparison,
        "report": "\n".join(report_lines),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    # 独立测试
    print("=== P5 What-if scenario analysis 情景分析测试 ===\n")

    # 情景分析：销售额增长/下降情景
    baseline = 100000.0  # 基线销售额 10 万
    scenarios = [
        {"name": "乐观（增长20%）", "change_pct": 20},
        {"name": "中性（增长5%）", "change_pct": 5},
        {"name": "悲观（下降10%）", "change_pct": -10},
    ]

    report = scenario_report(baseline, scenarios, metric_name="销售额")
    print(f"✅ 情景报告生成: {report['generated_at']}")
    print()
    print(report["report"])
