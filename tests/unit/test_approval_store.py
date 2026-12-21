import pytest

from src.approval_store import ApprovalStore, recipe_signature
from src.query_compiler import compile_recipe
from src.query_plan import build_query_plan
from src.query_recipe import build_aggregation_recipe

MODEL = {
    "version": "test-1", "datasource": "practice",
    "metrics": [
        {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["store"], "default_filters": ["orders.status = 2"], "verification_status": "draft"},
    ],
    "dimensions": [{"name": "store", "display_name": "门店", "datasource": "practice", "table": "stores", "column": "stores.name"}],
    "relationships": [{"name": "orders_to_stores", "datasource": "practice", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "orders JOIN stores"}],
}


SUPPLIER_MODEL = {
    "version": "t", "datasource": "supplier",
    "metrics": [
        {"name": "purchase_amount", "display_name": "采购额", "datasource": "supplier", "fact_table": "purchase_orders", "expression": "SUM(purchase_orders.total_amount)", "grain": "purchase_order", "allowed_dimensions": ["supplier"], "default_filters": [], "verification_status": "draft"},
        {"name": "payment_record_amount", "display_name": "付款额", "datasource": "supplier", "fact_table": "supplier_payments", "expression": "SUM(supplier_payments.amount)", "grain": "payment", "allowed_dimensions": ["supplier"], "default_filters": [], "verification_status": "draft"},
    ],
    "dimensions": [{"name": "supplier", "display_name": "供应商", "datasource": "supplier", "table": "suppliers", "column": "suppliers.name"}],
    "relationships": [
        {"name": "po_supplier", "datasource": "supplier", "from": "purchase_orders.supplier_id", "to": "suppliers.supplier_id", "type": "many_to_one", "join_sql": "purchase_orders JOIN suppliers"},
        {"name": "pay_supplier", "datasource": "supplier", "from": "supplier_payments.supplier_id", "to": "suppliers.supplier_id", "type": "many_to_one", "join_sql": "supplier_payments JOIN suppliers"},
    ],
}


def test_metric_decision_roundtrip_and_revoke(tmp_path):
    store = ApprovalStore(tmp_path / "a.sqlite3")
    store.record_metric_decision("supplier", "purchase_amount", "1.0", "张三", "approved", evidence="对账通过")
    assert store.approved_metrics("supplier", "1.0") == {"purchase_amount"}
    store.record_metric_decision("supplier", "purchase_amount", "1.0", "李四", "revoked")
    assert store.approved_metrics("supplier", "1.0") == set()


def test_model_version_scopes_approvals(tmp_path):
    store = ApprovalStore(tmp_path / "a.sqlite3")
    store.record_metric_decision("supplier", "purchase_amount", "1.0", "张三", "approved")
    assert "purchase_amount" not in store.approved_metrics("supplier", "2.0")


def test_join_choice_signature_is_order_insensitive(tmp_path):
    store = ApprovalStore(tmp_path / "a.sqlite3")
    sig_a = recipe_signature({"datasource": "supplier", "shared_dimensions": ["supplier"], "facts": [{"fact_table": "supplier_payments"}, {"fact_table": "purchase_orders"}]})
    sig_b = recipe_signature({"datasource": "supplier", "shared_dimensions": ["supplier"], "facts": [{"fact_table": "purchase_orders"}, {"fact_table": "supplier_payments"}]})
    assert sig_a == sig_b
    store.record_join_choice("supplier", sig_a, "left", "张三", reason="采购与付款对齐")
    choice = store.latest_join_choice("supplier", sig_b)
    assert choice["join_type"] == "left"
    assert store.latest_join_choice("practice", sig_a) is None


def test_unapproved_metrics_refuse_compilation(tmp_path):
    store = ApprovalStore(tmp_path / "a.sqlite3")
    provider = store.approved_metrics
    plan = build_query_plan("各供应商采购额和付款额", datasource="supplier")
    recipe = build_aggregation_recipe(plan, SUPPLIER_MODEL)
    compiled = compile_recipe(recipe, SUPPLIER_MODEL, join_type="left", approval_check=lambda ds, m: m in provider(ds))
    assert compiled["ok"] is False
    assert compiled["reason_code"] == "metric_not_approved"
    assert set(compiled["metrics"]) == {"purchase_amount", "payment_record_amount"}


def test_approved_metrics_compile(tmp_path):
    store = ApprovalStore(tmp_path / "a.sqlite3")
    for metric in ("purchase_amount", "payment_record_amount"):
        store.record_metric_decision("supplier", metric, "t", "张三", "approved")
    plan = build_query_plan("各供应商采购额和付款额", datasource="supplier")
    recipe = build_aggregation_recipe(plan, SUPPLIER_MODEL)
    compiled = compile_recipe(recipe, SUPPLIER_MODEL, join_type="left", approval_check=lambda ds, m: m in store.approved_metrics(ds))
    assert compiled["ok"] is True
    assert compiled["sql"]


def test_single_fact_respects_approval_gate(tmp_path):
    store = ApprovalStore(tmp_path / "a.sqlite3")
    plan = build_query_plan("各门店销售额", model=MODEL)
    recipe = build_aggregation_recipe(plan, MODEL)
    compiled = compile_recipe(recipe, MODEL, approval_check=lambda ds, m: False)
    assert compiled["ok"] is False
    assert compiled["reason_code"] == "metric_not_approved"
