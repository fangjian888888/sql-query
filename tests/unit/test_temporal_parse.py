from datetime import date

from src.temporal_parse import parse_temporal_range


def test_explicit_year_month_range():
    r = parse_temporal_range("2025年6月各门店销售额", today=date(2026, 1, 1))
    assert r["start"] == "2025-06-01"
    assert r["end_exclusive"] == "2025-07-01"
    assert r["kind"] == "month"


def test_numeric_month_format():
    r = parse_temporal_range("2025-06 销售额", today=date(2026, 1, 1))
    assert r["start"] == "2025-06-01" and r["end_exclusive"] == "2025-07-01"


def test_single_day_range_is_one_day_wide():
    r = parse_temporal_range("2025年6月18日的销售额", today=date(2026, 1, 1))
    assert r["start"] == "2025-06-18" and r["end_exclusive"] == "2025-06-19"


def test_relative_last_month_with_fixed_today():
    r = parse_temporal_range("上个月销售额", today=date(2026, 1, 15))
    assert r["start"] == "2025-12-01" and r["end_exclusive"] == "2026-01-01"


def test_this_month_and_last_last_month():
    r = parse_temporal_range("本月销售额", today=date(2026, 1, 15))
    assert r["start"] == "2026-01-01" and r["end_exclusive"] == "2026-02-01"
    r2 = parse_temporal_range("上上个月的销售额", today=date(2026, 1, 15))
    assert r2["start"] == "2025-11-01" and r2["end_exclusive"] == "2025-12-01"


def test_this_year_and_last_year():
    r = parse_temporal_range("今年的销售额", today=date(2026, 1, 15))
    assert r["start"] == "2026-01-01" and r["end_exclusive"] == "2026-01-15"
    r2 = parse_temporal_range("去年的销售额", today=date(2026, 1, 15))
    assert r2["start"] == "2025-01-01" and r2["end_exclusive"] == "2026-01-01"


def test_rolling_windows():
    r = parse_temporal_range("近3个月销售额", today=date(2026, 1, 15))
    assert r["start"] == "2025-10-01" and r["end_exclusive"] == "2026-01-15"
    r2 = parse_temporal_range("近30天销售额", today=date(2026, 1, 15))
    assert r2["start"] == "2025-12-16" and r2["end_exclusive"] == "2026-01-15"


def test_prefixed_month_uses_prefix_year():
    r = parse_temporal_range("去年12月销售额", today=date(2026, 1, 15))
    assert r["start"] == "2025-12-01" and r["end_exclusive"] == "2026-01-01"


def test_bare_month_is_refused_not_guessed():
    assert parse_temporal_range("6月销售额", today=date(2026, 1, 15)) is None


def test_multiple_expressions_are_refused():
    assert parse_temporal_range("6月和7月的销售额", today=date(2026, 1, 15)) is None
    assert parse_temporal_range("2025年6月和去年销售额", today=date(2026, 1, 15)) is None


def test_no_time_expression_returns_none():
    assert parse_temporal_range("各门店销售额", today=date(2026, 1, 15)) is None


def test_month_patterns_do_not_swallow_quarters_or_ordinals():
    # "第1月" isn't a real expression; 2025年6月 must not match inside 2025年61月
    assert parse_temporal_range("2025年61月", today=date(2026, 1, 1)) is None


def test_relative_days_weeks_quarters_and_years():
    t = date(2025, 7, 1)
    assert parse_temporal_range("昨天", today=t)["start"] == "2025-06-30"
    assert parse_temporal_range("大前天", today=t)["end_exclusive"] == "2025-06-29"
    r = parse_temporal_range("上周", today=t)
    assert (r["start"], r["end_exclusive"]) == ("2025-06-23", "2025-06-30")
    r2 = parse_temporal_range("上季度", today=t)
    assert (r2["start"], r2["end_exclusive"]) == ("2025-04-01", "2025-07-01")
    # “上上季度”变体（无“个”字）必须解析为上上个季度，不得子串误匹配成“上季度”。
    r4 = parse_temporal_range("上上季度销售额", today=t)
    assert (r4["start"], r4["end_exclusive"]) == ("2025-01-01", "2025-04-01")
    assert r4["expression"] == "上上季度"
    r3 = parse_temporal_range("2025年第一季度", today=t)
    assert (r3["start"], r3["end_exclusive"]) == ("2025-01-01", "2025-04-01")
    assert parse_temporal_range("今年", today=t)["end_exclusive"] == "2025-07-01"
    assert parse_temporal_range("去年", today=t)["start"] == "2024-01-01"
    # Future years have no data; refuse to parse (bypass for clarification).
    assert parse_temporal_range("明年各门店销售额", today=t) is None


def test_unsupported_time_words_are_detected_by_net():
    from src.temporal_parse import has_temporal_expression
    assert has_temporal_expression("上个月") is True
    assert has_temporal_expression("下个月销售额") is True
    assert has_temporal_expression("大前天的销量") is True
    assert has_temporal_expression("2025 Q2 采购额") is True
    # No time words at all -> net must not fire.
    assert has_temporal_expression("各门店销售额") is False
    # Slash/dot date forms: parseable ones resolve; unparseable ones still trip the net (fail-closed).
    r = parse_temporal_range("2025/6/30的销售额", today=date(2026, 12, 21))
    assert r is not None and (r["start"], r["end_exclusive"]) == ("2025-06-30", "2025-07-01")
    assert has_temporal_expression("2025.6.30的销售额") is True
