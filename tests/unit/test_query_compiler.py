from src.query_compiler import compile_recipe
from src.query_plan import build_query_plan
from src.query_recipe import build_aggregation_recipe

MODEL = {
    "version": "test-1", "datasource": "practice",
    "metrics": [
        {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["store"], "default_filters": ["orders.status = 2"], "verification_status": "draft"},
        {"name": "payment_amount", "display_name": "支付金额", "datasource": "practice", "fact_table": "payments", "expression": "SUM(payments.amount)", "grain": "payment", "allowed_dimensions": ["store"], "default_filters": [], "verification_status": "draft"},
    ],
    "dimensions": [
        {"name": "store", "display_name": "门店", "datasource": "practice", "table": "stores", "column": "stores.name"},
    ],
    "relationships": [
        {"name": "orders_to_stores", "datasource": "practice", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "orders JOIN stores"},
        {"name": "payments_to_orders", "datasource": "practice", "from": "payments.order_id", "to": "orders.order_id", "type": "one_to_one", "join_sql": "payments JOIN orders"},
    ],
}


def _compile(question: str, model=MODEL, **kwargs):
    plan = build_query_plan(question, model=model)
    recipe = build_aggregation_recipe(plan, model)
    return recipe, compile_recipe(recipe, model, **kwargs)


def test_single_fact_compiles_with_dimension_display_join():
    recipe, compiled = _compile("各门店销售额")
    assert compiled["ok"] is True
    sql = compiled["sql"]
    assert "SUM(orders.pay_amount)" in sql
    assert "GROUP BY orders.store_id" in sql
    assert "LEFT JOIN stores" in sql
    assert "orders.status = 2" in sql


def test_supplier_style_multi_fact_compiles_only_after_explicit_join_choice():
    model = {
        "version": "t", "datasource": "supplier",
        "metrics": [
            {"name": "purchase_amount", "display_name": "采购额", "datasource": "supplier", "fact_table": "purchase_orders", "expression": "SUM(purchase_orders.total_amount)", "grain": "purchase_order", "allowed_dimensions": ["supplier"], "default_filters": [], "verification_status": "draft"},
            {"name": "payment_amount", "display_name": "付款额", "datasource": "supplier", "fact_table": "supplier_payments", "expression": "SUM(supplier_payments.amount)", "grain": "payment", "allowed_dimensions": ["supplier"], "default_filters": [], "verification_status": "draft"},
        ],
        "dimensions": [{"name": "supplier", "display_name": "供应商", "datasource": "supplier", "table": "suppliers", "column": "suppliers.name"}],
        "relationships": [
            {"name": "po_supplier", "datasource": "supplier", "from": "purchase_orders.supplier_id", "to": "suppliers.supplier_id", "type": "many_to_one", "join_sql": "purchase_orders JOIN suppliers"},
            {"name": "pay_supplier", "datasource": "supplier", "from": "supplier_payments.supplier_id", "to": "suppliers.supplier_id", "type": "many_to_one", "join_sql": "supplier_payments JOIN suppliers"},
        ],
    }
    recipe, compiled_without_choice = _compile("采购额和付款额按供应商", model=model)
    assert compiled_without_choice["ok"] is False
    assert compiled_without_choice["reason_code"] == "join_type_required"

    compiled = compile_recipe(recipe, model, join_type="left")
    assert compiled["ok"] is True
    sql = compiled["sql"]
    # Each fact aggregates alone in its own CTE; no fact-table cross join before SUM.
    assert sql.upper().count(" WITH ") + sql.upper().count(", AGG_") >= 1
    assert "SUM(purchase_orders.total_amount)" in sql
    assert "SUM(supplier_payments.amount)" in sql
    assert sql.count("GROUP BY") == 2
    assert "purchase_orders.supplier_id" in sql
    assert "supplier_payments.supplier_id" in sql
    assert "LEFT JOIN agg_1" in sql
    assert "`dim_supplier`.name" in sql


def test_mismatched_key_domains_refuse_to_merge():
    model = {
        "version": "t", "datasource": "practice",
        "metrics": [
            {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["store"], "default_filters": [], "verification_status": "draft"},
            {"name": "payment_amount", "display_name": "支付金额", "datasource": "practice", "fact_table": "payments", "expression": "SUM(payments.amount)", "grain": "payment", "allowed_dimensions": ["store"], "default_filters": [], "verification_status": "draft"},
        ],
        "dimensions": [{"name": "store", "display_name": "门店", "datasource": "practice", "table": "stores", "column": "stores.name"}],
        "relationships": [
            {"name": "orders_to_stores", "datasource": "practice", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "orders JOIN stores"},
            {"name": "payments_to_stores_by_code", "datasource": "practice", "from": "payments.store_code", "to": "stores.store_code", "type": "many_to_one", "join_sql": "payments JOIN stores"},
        ],
    }
    recipe, compiled = _compile("销售额和支付金额按门店", model=model, join_type="left")
    assert recipe["blockers"] == []
    assert compiled["ok"] is False
    assert compiled["reason_code"] == "join_key_domain_mismatch"
    assert compiled["sql"] is None


def test_blockers_refuse_compilation():
    model = {**MODEL, "metrics": [{**MODEL["metrics"][0], "expression": "UNVERIFIED: pending"}, MODEL["metrics"][1]]}
    recipe, compiled = _compile("销售额和支付金额按门店", model=model, join_type="left")
    assert compiled["ok"] is False
    assert compiled["reason_code"] == "recipe_blockers"


def test_policy_check_runs_when_config_given(config):
    recipe, _ = _compile("各门店销售额")
    compiled = compile_recipe(recipe, MODEL, config=config)
    assert compiled["ok"] is True
    assert compiled.get("policy_checked") is True
    assert compiled.get("policy_sql")


def test_zero_dimension_aggregation_has_no_empty_group_by():
    """无维度聚合（总数题）不得产出 "GROUP BY " 空子句的坏 SQL。"""
    recipe = {
        "datasource": "practice", "strategy": "single_fact", "shared_dimensions": [],
        "blockers": [],
        "facts": [{"metric": "sales_amount", "fact_table": "orders",
                   "expression": "SUM(orders.pay_amount)", "group_keys": {},
                   "default_filters": ["orders.status = 2"]}],
    }
    result = compile_recipe(recipe, MODEL, join_type=None)
    assert result["ok"] is True
    assert "GROUP BY" not in result["sql"]
    assert "SUM(orders.pay_amount)" in result["sql"]


# --- 文章启示吸收 Phase 1：time_dimension 时间粒度编译 ---

_TIME_GRAIN_MODEL = {
    "version": "t", "datasource": "practice",
    "metrics": [
        {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["store"], "default_filters": ["orders.status = 2"], "verification_status": "draft", "time_dimension": {"field": "order_date", "default_grain": "month"}},
    ],
    "dimensions": [{"name": "store", "display_name": "门店", "datasource": "practice", "table": "stores", "column": "stores.name"}],
    "relationships": [{"name": "orders_to_stores", "datasource": "practice", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "orders JOIN stores"}],
}


def test_time_grain_compiles_group_by_time_expression():
    """time_grain recipe → compiler 展开时间分组（time_dim_expr，泛化不硬编码字段）。"""
    recipe, compiled = _compile("每月销售额", model=_TIME_GRAIN_MODEL)
    assert recipe.get("time_grain") == {"grain": "month", "field": "order_date"}
    assert compiled["ok"] is True
    sql = compiled["sql"]
    assert "GROUP BY DATE_FORMAT(order_date, '%Y-%m')" in sql
    assert "AS `month`" in sql


def test_time_grain_multi_fact_refused():
    """多事实 + time_grain → 拒绝（v1 仅单事实，fail loudly 不静默错）。"""
    model = {
        "version": "t", "datasource": "practice",
        "metrics": [
            {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": [], "default_filters": [], "verification_status": "draft", "time_dimension": {"field": "order_date", "default_grain": "month"}},
            {"name": "payment_amount", "display_name": "支付金额", "datasource": "practice", "fact_table": "payments", "expression": "SUM(payments.amount)", "grain": "payment", "allowed_dimensions": [], "default_filters": [], "verification_status": "draft", "time_dimension": {"field": "order_date", "default_grain": "month"}},
        ],
        "dimensions": [], "relationships": [],
    }
    recipe = {
        "blockers": [], "datasource": "practice", "shared_dimensions": [],
        "facts": [
            {"metric": "sales_amount", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "default_filters": [], "group_keys": {}},
            {"metric": "payment_amount", "fact_table": "payments", "expression": "SUM(payments.amount)", "default_filters": [], "group_keys": {}},
        ],
        "time_grain": {"grain": "month", "field": "order_date"},
    }
    compiled = compile_recipe(recipe, model, join_type="left")
    assert compiled["ok"] is False
    assert compiled["reason_code"] == "time_grain_multi_fact_unsupported"


def test_compile_recipe_scope_injects_predicate_and_join():
    """business scope：范围谓词注入事实 CTE，region 列在维度表时补 JOIN 链。"""
    from src.semantic_model import load_semantic_model
    from src.query_compiler import compile_recipe

    model = load_semantic_model()
    recipe = {
        "facts": [{"metric": "sales_amount", "fact_table": "orders",
                   "expression": "SUM(orders.pay_amount)",
                   "group_keys": {"store": "orders.store_id"},
                   "default_filters": ["orders.status = 2"]}],
        "shared_dimensions": ["store"],
        "datasource": "practice",
    }
    out = compile_recipe(recipe, model, config={"database": {"db_type": "mysql"}},
                         scope={"stores": ["S1"], "regions": ["华东"]})
    assert out["ok"], out
    assert "JOIN stores ON orders.store_id = stores.store_id" in out["sql"]
    assert "stores.region IN ('华东')" in out["sql"]
    assert "orders.store_id IN ('S1')" in out["sql"]


def test_compile_recipe_scope_missing_declaration_refuses():
    """事实未声明 scope_columns 时，带 scope 编译拒绝（fail closed）。"""
    from src.query_compiler import compile_recipe

    model = {"metrics": [{"name": "m1", "fact_table": "orders", "expression": "SUM(x)"}],
             "dimensions": [], "relationships": []}
    recipe = {
        "facts": [{"metric": "m1", "fact_table": "orders", "expression": "SUM(x)",
                   "group_keys": {}, "default_filters": []}],
        "shared_dimensions": [],
        "datasource": "practice",
    }
    out = compile_recipe(recipe, model, scope={"stores": ["S1"], "regions": []})
    assert not out["ok"]
    assert out["reason_code"] == "scope_columns_missing"
