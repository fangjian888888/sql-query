"""caliber_display：单一事实来源（calibers.yaml）+ SQL 解析表名（任意数据源通用）。"""
from __future__ import annotations

import src.caliber_display as src_cd
from src.caliber_display import extract_caliber_info


def test_sales_caliber_hit():
    r = extract_caliber_info(
        "SELECT SUM(pay_amount) AS sales FROM orders WHERE status = 2"
    )
    assert any("status=2" in c for c in r["calibers"])
    assert r["tables"] == ["orders"]


def test_net_sales_and_count_calibers():
    r = extract_caliber_info(
        "SELECT COUNT(*) AS cnt FROM orders o LEFT JOIN refunds rf ON o.order_id = rf.order_id"
    )
    # refunds 表命中净销售额口径；COUNT( 命中订单数口径
    assert any("净销售额" in c for c in r["calibers"])
    assert any("订单数" in c for c in r["calibers"])
    assert set(r["tables"]) == {"orders", "refunds"}


def test_tables_parsed_from_sql_not_whitelist():
    """14 表库 / supplier 库的表也必须识别（不再依赖 6 表白名单）。"""
    r = extract_caliber_info(
        "SELECT p.supplier_id, SUM(sp.amount) FROM suppliers p "
        "JOIN supplier_payments sp ON p.supplier_id = sp.supplier_id"
    )
    assert set(r["tables"]) == {"suppliers", "supplier_payments"}


def test_cte_and_subquery_not_counted_as_table():
    r = extract_caliber_info(
        "WITH t AS (SELECT 1) SELECT * FROM orders WHERE order_id IN (SELECT order_id FROM refunds)"
    )
    # t 是 CTE，不应计入
    assert "t" not in r["tables"]
    assert set(r["tables"]) == {"orders", "refunds"}


def test_no_caliber_hit():
    r = extract_caliber_info("SELECT name FROM stores")
    assert r["tables"] == ["stores"]
    assert r["calibers"] == []


def test_yaml_is_single_source():
    """硬编码副本已移除，规则全部来自 calibers.yaml。"""
    import inspect
    import src.caliber_display as cd
    src = inspect.getsource(cd)
    assert "_CALIBER_RULES" not in src
    assert "_KNOWN_TABLES" not in src
    rules = cd._load_sql_calibers()
    assert len(rules) >= 5


def test_corrupted_calibers_yaml_does_not_crash(tmp_path, monkeypatch):
    """calibers.yaml 损坏 → 返回空规则，绝不炸 /ask 主链路（ParserError 曾直接冒泡）。"""
    bad = tmp_path / "calibers.yaml"
    bad.write_text("calibers: [ { broken", encoding="utf-8")
    monkeypatch.setattr("src.caliber_display._CALIBERS_FILE", bad)
    assert src_cd._load_sql_calibers() == []
    # extract_caliber_info 全链路仍可用
    info = src_cd.extract_caliber_info("SELECT 1 FROM orders")
    assert isinstance(info, dict)
