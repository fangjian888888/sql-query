"""sql_semantic_validation 单测：文章启示吸收 Phase 3（口径/时间校验，高精度）。

覆盖验收：① 口径不符触发 ② 时间不符触发 ③ 弱信号/合法查询不误触发。
"""
from src.sql_semantic_validation import check_caliber, check_time, validate_sql


# --- 验收①：口径不符 → finding ---

def test_caliber_violation_detected():
    """正例：问「销售额」但 SQL 无 status=2 → 口径 finding。"""
    findings = check_caliber("SELECT SUM(pay_amount) FROM orders", "销售额")
    assert any(f["type"] == "caliber_violation" for f in findings)


# --- 验收③：合法查询不误触发 ---

def test_caliber_satisfied_no_finding():
    """负例：问「销售额」且 SQL 有 status=2 → 合规，无 finding。"""
    findings = check_caliber("SELECT SUM(pay_amount) FROM orders WHERE status = 2", "销售额")
    assert findings == []


def test_caliber_override_no_finding():
    """负例：问「各状态销售额」（覆盖词=用户明确要全量）→ 不误报。"""
    findings = check_caliber(
        "SELECT status, SUM(pay_amount) FROM orders GROUP BY status", "各状态销售额"
    )
    assert findings == []


def test_caliber_unrelated_metric_no_finding():
    """负例：问「订单数」（非销售额口径）→ 不触发销售额口径校验。"""
    findings = check_caliber("SELECT COUNT(DISTINCT order_id) FROM orders", "订单数")
    # 订单数口径要求 COUNT( —— SQL 有 COUNT → 合规
    assert findings == []


# --- 验收②：时间不符 → finding ---

def test_time_mismatch_detected():
    """正例：问「2026年1月」但 SQL 用 2025-12 → 时间 finding。"""
    sql = "SELECT SUM(pay_amount) FROM orders WHERE order_date >= '2025-12-01' AND order_date < '2026-01-01'"
    findings = check_time(sql, "2026年1月销售额")
    assert any(f["type"] == "time_mismatch" for f in findings)


def test_time_correct_range_no_finding():
    """负例：问「2026年1月」且 SQL 用正确边界 [start, end] → 无 finding。"""
    sql = "SELECT SUM(pay_amount) FROM orders WHERE order_date >= '2026-01-01' AND order_date < '2026-02-01'"
    findings = check_time(sql, "2026年1月销售额")
    assert findings == []


def test_time_no_expression_no_finding():
    """负例：问「销售额」（无时间表达）→ 弱信号，不校验时间。"""
    sql = "SELECT SUM(pay_amount) FROM orders WHERE order_date >= '2025-01-01'"
    findings = check_time(sql, "销售额")
    assert findings == []


def test_time_no_filter_in_sql_no_finding():
    """负例：SQL 无日期字面量（全量聚合）→ 不校验。"""
    findings = check_time("SELECT SUM(pay_amount) FROM orders WHERE status = 2", "2026年1月销售额")
    assert findings == []


# --- 鲁棒性 ---

def test_validate_sql_robust_empty():
    """鲁棒：空 sql/question → 不崩溃，返回空。"""
    assert validate_sql("", "") == []
    assert validate_sql("SELECT 1", "") == []
    assert validate_sql("", "销售额") == []


def test_validate_sql_combines_findings():
    """validate_sql 聚合口径 + 时间 finding。"""
    sql = "SELECT SUM(pay_amount) FROM orders WHERE order_date >= '2025-12-01'"
    findings = validate_sql(sql, "2026年1月销售额")
    types = {f["type"] for f in findings}
    assert "caliber_violation" in types  # 无 status=2
    assert "time_mismatch" in types  # 2025-12 越界