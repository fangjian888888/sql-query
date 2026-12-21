from src.clarification import build_answer_explanation, parse_query_assumptions


def test_parses_explicit_month_and_granularity():
    result = parse_query_assumptions("2025年3月按月销售额")
    assert result["year"] == 2025
    assert result["month"] == 3
    assert result["granularity"] == "month"


def test_marks_ambiguous_relative_time_for_clarification():
    assert parse_query_assumptions("最近销售额") ["clarification_needed"] is True


def test_explanation_contains_sql_and_model_version():
    result = build_answer_explanation("总销售额", "SELECT 1", {"name": "销售额"}, {}, "1.0")
    assert result["sql"] == "SELECT 1"
    assert result["semantic_version"] == "1.0"
