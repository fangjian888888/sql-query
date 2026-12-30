"""图表推荐评测（真实执行版）。

从 eval_set.json 读取图表推荐用例，为每道题写一条真实 SQL 在练习库执行，
取真实 rows 喂 recommend_chart——不再用问题关键词反推 mock 数据形状
（旧版 _build_mock_results 是循环论证：问题含"月"→mock 时序数据→推荐 line）。
"""
import json
from pathlib import Path

import pytest

from src.chart_recommendation import recommend_chart

_EVAL_SET = Path(__file__).parent.parent / "eval_set.json"

# 每道 chart 题对应的真实 SQL（口径：销售额只算 status=2；订单数不过滤 status）
_MONTH_SALES = (
    "SELECT DATE_FORMAT(o.order_date, '%Y-%m') AS month, SUM(o.pay_amount) AS sales "
    "FROM orders o WHERE o.status = 2 GROUP BY month ORDER BY month"
)
_CATEGORY_SALES = (
    "SELECT p.category, SUM(oi.quantity * oi.unit_price) AS sales "
    "FROM order_items oi JOIN orders o ON oi.order_id = o.order_id "
    "JOIN products p ON oi.product_id = p.product_id "
    "WHERE o.status = 2 GROUP BY p.category"
)
_STORE_SALES = (
    "SELECT s.name, SUM(o.pay_amount) AS sales "
    "FROM orders o JOIN stores s ON o.store_id = s.store_id "
    "WHERE o.status = 2 GROUP BY s.name"
)

_CHART_SQL = {
    "chart-001": _MONTH_SALES,
    "chart-002": _MONTH_SALES,
    "chart-003": (
        "SELECT DATE_FORMAT(o.order_date, '%Y-%m-%d') AS day, COUNT(*) AS cnt "
        "FROM orders o GROUP BY day ORDER BY day"
    ),
    "chart-004": (
        "SELECT CONCAT(YEAR(o.order_date), '-Q', QUARTER(o.order_date)) AS quarter, "
        "SUM(o.pay_amount) AS sales FROM orders o WHERE o.status = 2 "
        "GROUP BY quarter ORDER BY quarter"
    ),
    "chart-005": _CATEGORY_SALES,
    "chart-006": "SELECT o.status, COUNT(*) AS cnt FROM orders o GROUP BY o.status",
    "chart-007": "SELECT p.payment_method, COUNT(*) AS cnt FROM payments p GROUP BY p.payment_method",
    "chart-008": "SELECT c.gender, COUNT(*) AS cnt FROM customers c GROUP BY c.gender",
    "chart-009": (
        "SELECT s.region, SUM(o.pay_amount) AS sales FROM orders o "
        "JOIN stores s ON o.store_id = s.store_id "
        "WHERE o.status = 2 AND s.region IN ('华北', '华东') GROUP BY s.region"
    ),
    "chart-010": _STORE_SALES + " ORDER BY sales DESC",
    "chart-011": (
        "SELECT p.name, SUM(oi.quantity * oi.unit_price) AS sales "
        "FROM order_items oi JOIN orders o ON oi.order_id = o.order_id "
        "JOIN products p ON oi.product_id = p.product_id "
        "WHERE o.status = 2 GROUP BY p.name ORDER BY sales DESC LIMIT 10"
    ),
    "chart-012": (
        "SELECT s.city, SUM(o.pay_amount) AS sales FROM orders o "
        "JOIN stores s ON o.store_id = s.store_id WHERE o.status = 2 GROUP BY s.city"
    ),
    "chart-013": _STORE_SALES,
    "chart-014": (
        "SELECT DATE_FORMAT(o.order_date, '%Y-%m') AS month, SUM(o.pay_amount) AS sales "
        "FROM orders o WHERE o.status = 2 AND YEAR(o.order_date) = 2026 "
        "GROUP BY month ORDER BY month"
    ),
    "chart-015": _MONTH_SALES,
    "chart-016": _CATEGORY_SALES,
    "chart-017": _STORE_SALES,
    "chart-018": _CATEGORY_SALES,
    "chart-019": (
        "SELECT s.name, SUM(o.pay_amount) AS sales, NULL AS extra "
        "FROM orders o JOIN stores s ON o.store_id = s.store_id "
        "WHERE o.status = 2 GROUP BY s.name"
    ),
    "chart-020": _CATEGORY_SALES,
}


def _load_chart_cases() -> list[dict]:
    """加载图表推荐用例（eval_set.json 是 {version, questions, stats} 包装）。"""
    with open(_EVAL_SET, encoding="utf-8") as f:
        eval_set = json.load(f)
    if isinstance(eval_set, dict):
        eval_set = eval_set.get("questions", [])
    return [c for c in eval_set if c.get("category") == "chart_recommendation"]


def _execute_chart_sql(sql: str) -> list[dict]:
    """在练习库真实执行 SQL，返回 list[dict]。"""
    import pymysql

    conn = pymysql.connect(
        host="localhost", port=3307, user="root", password="password",
        database="smart_query", connect_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            columns = [d[0] for d in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def test_chart_recommendation_accuracy():
    """验证图表推荐准确率 ≥90%（M2 验收标准，真实执行版）。"""
    cases = _load_chart_cases()
    if not cases:
        pytest.skip("无图表推荐用例")

    try:
        _execute_chart_sql("SELECT 1")
    except Exception as exc:
        pytest.skip(f"练习库不可用，跳过真实执行评测: {exc}")

    correct = 0
    total = len(cases)
    failures = []

    for case in cases:
        question = case["question"]
        expected = case.get("expected_chart")
        sql = _CHART_SQL.get(case["id"])
        if not sql:
            failures.append({"id": case["id"], "question": question, "expected": expected,
                             "got": None, "explanation": "无对应 SQL 模板"})
            continue
        results = _execute_chart_sql(sql)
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
    print(f"\n图表推荐准确率（真实执行）: {correct}/{total} = {accuracy:.1%}")
    if failures:
        print("失败用例:")
        for f in failures[:5]:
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
