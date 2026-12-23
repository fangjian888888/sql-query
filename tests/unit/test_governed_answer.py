import tempfile
from pathlib import Path

from src.approval_store import ApprovalStore, recipe_signature
from src.governed_answer import try_governed_sql
from src.config import load_config


SUPPLIER_MODEL = {
    "version": "t", "datasource": "supplier",
    "metrics": [
        {"name": "purchase_amount", "display_name": "采购额", "datasource": "supplier", "fact_table": "purchase_orders", "expression": "SUM(purchase_orders.total_amount)", "grain": "purchase_order", "allowed_dimensions": ["supplier"], "default_filters": [], "verification_status": "draft"},
        {"name": "payment_record_amount", "display_name": "付款记录金额", "datasource": "supplier", "fact_table": "supplier_payments", "expression": "SUM(supplier_payments.amount)", "grain": "payment", "allowed_dimensions": ["supplier"], "default_filters": [], "verification_status": "draft"},
    ],
    "dimensions": [{"name": "supplier", "display_name": "供应商", "datasource": "supplier", "table": "suppliers", "column": "suppliers.name"}],
    "relationships": [
        {"name": "po_supplier", "datasource": "supplier", "from": "purchase_orders.supplier_id", "to": "suppliers.supplier_id", "type": "many_to_one", "join_sql": "purchase_orders JOIN suppliers"},
        {"name": "pay_supplier", "datasource": "supplier", "from": "supplier_payments.supplier_id", "to": "suppliers.supplier_id", "type": "many_to_one", "join_sql": "supplier_payments JOIN suppliers"},
    ],
}


def _store_with(tmp_path, metrics, join_choice=False, signature=None):
    store = ApprovalStore(Path(tmp_path) / "a.sqlite3")
    for metric in metrics:
        store.record_metric_decision("supplier", metric, "t", "张三", "approved")
    if join_choice:
        store.record_join_choice("supplier", signature, "left", "张三")
    return store


def test_empty_approval_store_bypasses_everything(tmp_path, monkeypatch):
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = ApprovalStore(Path(tmp_path) / "empty.sqlite3")
    assert try_governed_sql("各供应商采购额和付款记录金额", "supplier", load_config(), store=store) is None


def test_approved_single_fact_returns_governed_sql(tmp_path, monkeypatch):
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = _store_with(tmp_path, ["purchase_amount"])
    result = try_governed_sql("各供应商采购额", "supplier", load_config(), store=store)
    assert result is not None
    assert result["strategy"] == "single_fact"
    assert "SUM(purchase_orders.total_amount)" in result["sql"]


def test_multi_fact_requires_join_choice(tmp_path, monkeypatch):
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = _store_with(tmp_path, ["purchase_amount", "payment_record_amount"])
    assert try_governed_sql("各供应商采购额和付款记录金额", "supplier", load_config(), store=store) is None
    sig = recipe_signature({
        "datasource": "supplier", "shared_dimensions": ["supplier"],
        "facts": [{"fact_table": "purchase_orders"}, {"fact_table": "supplier_payments"}],
    })
    store.record_join_choice("supplier", sig, "left", "张三")
    result = try_governed_sql("各供应商采购额和付款记录金额", "supplier", load_config(), store=store)
    assert result is not None and result["join_type"] == "left"


def test_conversation_context_bypasses(tmp_path, monkeypatch):
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = _store_with(tmp_path, ["purchase_amount"])
    assert try_governed_sql("那上个月呢", "supplier", load_config(), store=store, conversation_context={"question": "x"}) is None


def test_temporal_question_applies_half_open_range_filters(tmp_path, monkeypatch):
    model = {
        **SUPPLIER_MODEL,
        "metrics": [dict(SUPPLIER_MODEL["metrics"][0], allowed_dimensions=["supplier", "order_date"])],
        "dimensions": [
            SUPPLIER_MODEL["dimensions"][0],
            {"name": "order_date", "display_name": "订单日期", "datasource": "supplier", "table": "purchase_orders", "column": "purchase_orders.order_date", "temporal": True},
        ],
        "relationships": SUPPLIER_MODEL["relationships"],
    }
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: model)
    store = _store_with(tmp_path, ["purchase_amount"])
    result = try_governed_sql("2025年6月各供应商采购额", "supplier", load_config(), store=store)
    assert result is not None
    sql = result["sql"]
    assert ">= '2025-06-01'" in sql
    assert "< '2025-07-01'" in sql
    assert "BETWEEN" not in sql


def test_temporal_question_without_temporal_dimension_bypasses(tmp_path, monkeypatch):
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = _store_with(tmp_path, ["purchase_amount"])
    assert try_governed_sql("2025年6月各供应商采购额", "supplier", load_config(), store=store) is None


def test_ambiguous_time_expression_bypasses(tmp_path, monkeypatch):
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer", lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = _store_with(tmp_path, ["purchase_amount"])
    assert try_governed_sql("6月各供应商采购额", "supplier", load_config(), store=store) is None


def test_missing_catalog_bypasses(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.knowledge_retrieval.load_semantic_layer",
        lambda datasource=None, path=None: {"status": "missing", "metrics": [], "dimensions": [], "relationships": []},
    )
    assert try_governed_sql("各供应商采购额", "unknown_ds", load_config()) is None


def test_real_approval_store_unapproved_metrics_bypass(tmp_path, monkeypatch):
    """治理门禁：未审批指标全部旁路（用隔离的临时审批库，不依赖共享环境状态）。"""
    store = ApprovalStore(path=tmp_path / "approvals.sqlite3")
    assert store.approved_metrics("practice") == set()
    assert store.approved_metrics("supplier") == set()
    result = try_governed_sql("各门店销售额", "practice", load_config(), store=store)
    assert result is None


def test_approved_metric_releases_governed_sql(tmp_path, monkeypatch):
    """治理闭环放行：审批后，同问题由 LLM 路径转为治理编译 SQL。"""
    from src.semantic_model import load_semantic_model, semantic_version

    store = ApprovalStore(path=tmp_path / "approvals.sqlite3")
    store.record_metric_decision("practice", "sales_amount", semantic_version(load_semantic_model()),
                                 "tester", "approved", evidence="unit-test")
    result = try_governed_sql("各门店销售额", "practice", load_config(), store=store)
    assert result is not None
    assert result.get("sql", "").upper().startswith("WITH")  # 治理编译器结构


# --- 文章启示吸收 Phase 1：time_dimension 解除 grain bypass ---

def test_time_grain_with_contract_returns_governed_sql(tmp_path):
    """grain + time_dimension 契约 → governed 不再 bypass，SQL 含时间分组（真实模型）。"""
    from src.semantic_model import load_semantic_model, semantic_version
    store = ApprovalStore(path=tmp_path / "approvals.sqlite3")
    store.record_metric_decision("practice", "sales_amount", semantic_version(load_semantic_model()),
                                 "tester", "approved", evidence="unit-test")
    result = try_governed_sql("每月销售额", "practice", load_config(), store=store)
    assert result is not None, "有 time_dimension 契约时 grain 问题不应 bypass"
    sql = result["sql"]
    assert "GROUP BY DATE_FORMAT(order_date, '%Y-%m')" in sql
    assert "AS `month`" in sql


def test_time_grain_without_contract_bypasses(tmp_path, monkeypatch):
    """grain + 指标无 time_dimension → 仍 bypass（兜底，不静默错）。"""
    monkeypatch.setattr("src.knowledge_retrieval.load_semantic_layer",
                        lambda datasource=None, path=None: SUPPLIER_MODEL)
    store = _store_with(tmp_path, ["purchase_amount"])
    assert try_governed_sql("每月采购额", "supplier", load_config(), store=store) is None
