"""单元测试：whatif_analysis 情景分析（P0 测试体系）。

测试情景分析 / 情景对比 / 情景报告。
"""
from src.whatif_analysis import whatif_analysis, compare_scenarios, scenario_report


def test_whatif_analysis_calculates_correctly():
    """情景分析：正确计算情景值。"""
    baseline = 100000.0
    scenarios = [
        {"name": "乐观", "change_pct": 20},
        {"name": "悲观", "change_pct": -10},
    ]
    result = whatif_analysis(baseline, scenarios, metric_name="销售额")
    assert len(result["scenarios"]) == 2
    # 乐观：100000 * 1.2 = 120000
    assert result["scenarios"][0]["new_value"] == 120000.0
    # 悲观：100000 * 0.9 = 90000
    assert result["scenarios"][1]["new_value"] == 90000.0


def test_whatif_analysis_delta():
    """情景分析：正确计算 delta。"""
    baseline = 100000.0
    scenarios = [{"name": "乐观", "change_pct": 20}]
    result = whatif_analysis(baseline, scenarios)
    # delta = 120000 - 100000 = 20000
    assert result["scenarios"][0]["delta"] == 20000.0


def test_compare_scenarios_best_worst():
    """情景对比：正确返回最优/最差。"""
    baseline = 100000.0
    scenarios = [
        {"name": "乐观", "change_pct": 20},
        {"name": "中性", "change_pct": 5},
        {"name": "悲观", "change_pct": -10},
    ]
    analysis = whatif_analysis(baseline, scenarios)
    comparison = compare_scenarios(analysis)
    assert comparison["best"]["name"] == "乐观"
    assert comparison["worst"]["name"] == "悲观"
    assert len(comparison["ranking"]) == 3


def test_scenario_report_generates_text():
    """情景报告：生成报告文本。"""
    baseline = 100000.0
    scenarios = [{"name": "乐观", "change_pct": 20}]
    report = scenario_report(baseline, scenarios, metric_name="销售额")
    assert "report" in report
    assert "销售额" in report["report"]
    assert "乐观" in report["report"]


def test_scenario_report_empty_scenarios():
    """情景报告：空情景列表。"""
    report = scenario_report(100000.0, [], metric_name="销售额")
    assert report["analysis"]["scenarios"] == []
