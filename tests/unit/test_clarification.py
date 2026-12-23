from src.clarification import build_answer_explanation, parse_query_assumptions


def test_parses_explicit_month_and_granularity():
    result = parse_query_assumptions("2025年3月按月销售额")
    assert result["year"] == 2025
    assert result["month"] == 3
    assert result["granularity"] == "month"


def test_marks_ambiguous_relative_time_for_clarification():
    # Step 1.4 规则变更（R8=A）：仅意图词+缺时间才标记澄清
    # "最近"非意图词 → 不标记
    assert parse_query_assumptions("最近销售额")["clarification_needed"] is False
    # "环比/增长"是意图词 + 无显式时间 → 标记
    assert parse_query_assumptions("环比增长多少")["clarification_needed"] is True
    # 意图词 + 有显式时间 → 不标记
    assert parse_query_assumptions("2024年环比增长")["clarification_needed"] is False


def test_explanation_contains_sql_and_model_version():
    result = build_answer_explanation("总销售额", "SELECT 1", {"name": "销售额"}, {}, "1.0")
    assert result["sql"] == "SELECT 1"
    assert result["semantic_version"] == "1.0"
