"""关系发现管线单元测试：声明 FK → 命名推断 → 基数探针裁决。"""
import pytest

from src.semantic_bootstrap import (
    _infer_fk_candidates,
    _rel_key,
    _split_ref,
    _validate_draft_against_schema,
)

SCHEMA = {
    "orders": [("order_id", "int", "主键"), ("customer_id", "int", "客户"), ("store_id", "int", "门店"),
               ("order_date", "date", ""), ("amount", "decimal", "")],
    "customers": [("customer_id", "int", "主键"), ("name", "varchar", "")],
    "stores": [("store_id", "int", "主键"), ("city", "varchar", "")],
    "order_items": [("item_id", "int", ""), ("order_id", "int", ""), ("product_id", "int", "")],
    "products": [("product_id", "int", "主键"), ("title", "varchar", "")],
}


def test_split_ref():
    assert _split_ref("orders.customer_id") == ("orders", "customer_id")
    assert _split_ref("orders") == ("orders", "")


def test_rel_key_bidirectional():
    assert _rel_key("orders", "customer_id", "customers", "customer_id") == \
        _rel_key("customers", "customer_id", "orders", "customer_id")


def test_infer_fk_candidates_matches_singular_and_plural():
    candidates = _infer_fk_candidates(SCHEMA)
    pairs = {(c["from_table"], c["from_column"], c["to_table"], c["to_column"]) for c in candidates}
    # orders.customer_id → customers.customer_id（base+"s"）
    assert ("orders", "customer_id", "customers", "customer_id") in pairs
    # orders.store_id → stores.store_id
    assert ("orders", "store_id", "stores", "store_id") in pairs
    # order_items.order_id → orders.order_id（单数形式）
    assert ("order_items", "order_id", "orders", "order_id") in pairs
    # 自引用不出现（orders.order_id 不指向 orders）
    assert not any(c["from_table"] == c["to_table"] for c in candidates)


def test_validate_fact_table_is_plain_table_name():
    """回归：fact_table 是纯表名（不含 "."），不能走要求 table.column 的 ref_exists。"""
    draft = {"metrics": [{"name": "sales", "fact_table": "orders",
                          "expression": "SUM(orders.amount)"}],
             "dimensions": [], "relationships": []}
    cleaned, removed = _validate_draft_against_schema(draft, SCHEMA)
    assert not removed
    assert cleaned["metrics"][0]["name"] == "sales"


def test_validate_dimension_function_expression_not_mistaken_as_column():
    """回归：DATE_FORMAT(...) 表达式维度不能整体当列名剔除，需提取内部引用验证。"""
    draft = {"metrics": [], "relationships": [],
             "dimensions": [
                 {"name": "month", "table": "orders", "column": "DATE_FORMAT(orders.order_date,'%Y-%m')"},
                 {"name": "bad_month", "table": "orders", "column": "DATE_FORMAT(orders.missing_col,'%Y-%m')"},
             ]}
    cleaned, removed = _validate_draft_against_schema(draft, SCHEMA)
    names = [d["name"] for d in cleaned["dimensions"]]
    assert "month" in names
    assert "bad_month" not in names
    assert any("bad_month" in r for r in removed)


def test_validate_llm_relationship_requires_probe_when_config_given(monkeypatch):
    """LLM 关系必须过探针：探针覆盖率 < 0.5 剔除；mock 保证不触真实库。"""
    from src.semantic_bootstrap import _probe_relationship

    def fake_probe(config, ft, fc, tt, tc, sample_limit=1000):
        return {"observed": "many_to_one", "left_rows": 10, "left_distinct": 5, "left_nulls": 0,
                "right_rows": 5, "right_distinct": 5, "right_nulls": 0,
                "joined_distinct": 1, "coverage": 0.2, "sample_limit": sample_limit}

    monkeypatch.setattr("src.semantic_bootstrap._probe_relationship", fake_probe)
    draft = {"metrics": [], "dimensions": [],
             "relationships": [{"name": "guess", "from": "orders.customer_id",
                                "to": "customers.customer_id", "type": "many_to_one"}]}
    cleaned, removed = _validate_draft_against_schema(
        draft, SCHEMA, config={"database": {"db_type": "mysql"}}, sample_limit=10)
    assert not cleaned["relationships"]
    assert any("探针裁决未通过" in r for r in removed)


def test_validate_llm_relationship_passing_probe_kept_with_evidence(monkeypatch):
    def fake_probe(config, ft, fc, tt, tc, sample_limit=1000):
        return {"observed": "many_to_one", "left_rows": 10, "left_distinct": 5, "left_nulls": 0,
                "right_rows": 5, "right_distinct": 5, "right_nulls": 0,
                "joined_distinct": 5, "coverage": 1.0, "sample_limit": sample_limit}

    monkeypatch.setattr("src.semantic_bootstrap._probe_relationship", fake_probe)
    draft = {"metrics": [], "dimensions": [],
             "relationships": [{"name": "guess", "from": "orders.customer_id",
                                "to": "customers.customer_id", "type": "many_to_one"}]}
    cleaned, _ = _validate_draft_against_schema(
        draft, SCHEMA, config={"database": {"db_type": "mysql"}}, sample_limit=10)
    assert cleaned["relationships"][0]["evidence"]["source"] == "llm_probe"
    assert cleaned["relationships"][0]["evidence"]["coverage"] == 1.0


def test_validate_llm_relationship_dedup_with_discovered(monkeypatch):
    """与系统发现重复的关系跳过，不重复进模型。"""
    draft = {"metrics": [], "dimensions": [],
             "relationships": [{"name": "dup", "from": "customers.customer_id",
                                "to": "orders.customer_id", "type": "many_to_one"}]}
    excluded = {_rel_key("orders", "customer_id", "customers", "customer_id")}
    cleaned, removed = _validate_draft_against_schema(draft, SCHEMA, excluded_keys=excluded)
    assert not cleaned["relationships"]
    assert any("重复" in r for r in removed)


def test_discover_relationships_prefers_declared_fk(monkeypatch):
    """声明 FK 直接采信（即使覆盖率低）；命名推断排除已声明对。"""
    import src.semantic_bootstrap as sb

    monkeypatch.setattr("src.db.fetch_declared_foreign_keys",
                        lambda config: [{"constraint_name": "fk1", "from_table": "orders",
                                         "from_column": "customer_id", "to_table": "customers",
                                         "to_column": "customer_id"}])
    monkeypatch.setattr(sb, "_probe_relationship",
                        lambda config, ft, fc, tt, tc, sample_limit=1000: {
                            "observed": "many_to_one", "left_rows": 10, "left_distinct": 5,
                            "left_nulls": 0, "right_rows": 5, "right_distinct": 5, "right_nulls": 0,
                            "joined_distinct": 5, "coverage": 1.0, "sample_limit": sample_limit})
    rels, notes = _discover_cfg(monkeypatch)
    by_source = {r["evidence"]["source"] for r in rels}
    assert "declared_fk" in by_source
    assert any("声明外键 1 条" in n for n in notes)


def _discover_cfg(monkeypatch):
    import src.semantic_bootstrap as sb
    return sb._discover_relationships({"database": {"db_type": "mysql"}}, SCHEMA)
