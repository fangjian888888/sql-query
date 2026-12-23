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


def test_single_fact_recipe_groups_on_fact_side_key():
    plan = build_query_plan("各门店销售额", model=MODEL)
    recipe = build_aggregation_recipe(plan, MODEL)
    assert recipe["strategy"] == "single_fact"
    assert recipe["executable"] is False
    fact = recipe["facts"][0]
    assert fact["fact_table"] == "orders"
    assert fact["group_keys"]["store"] == "orders.store_id"
    assert fact["default_filters"] == ["orders.status = 2"]
    assert recipe["blockers"] == []


def test_multi_fact_recipe_never_joins_before_aggregating():
    plan = build_query_plan("销售额和支付金额按门店", model=MODEL)
    recipe = build_aggregation_recipe(plan, MODEL)
    assert recipe["strategy"] == "per_fact_aggregate_then_join"
    assert [fact["fact_table"] for fact in recipe["facts"]] == ["orders", "payments"]
    orders_fact = recipe["facts"][0]
    assert orders_fact["group_keys"] == {"store": "orders.store_id"}
    # payments has no one-hop store key: its group_keys stay empty here,
    # and the multi-hop blocker (next test) prevents silent guessing.
    assert recipe["facts"][1]["group_keys"] == {}
    join_keys = recipe["join_plan"]["keys"][0]
    assert join_keys["dimension"] == "store"
    # Orders group directly on store_id; payments cannot group safely on store
    # in one hop, and the None here makes that gap explicit instead of hidden.
    assert join_keys["per_fact_keys"] == {"sales_amount": "orders.store_id", "payment_amount": None}
    assert recipe["join_plan"]["type"] == "pending_user_choice"
    assert recipe["executable"] is False


def test_multi_hop_dimension_is_blocked_not_guessed():
    # payments -> orders -> stores is two hops for the store dimension on payments.
    plan = build_query_plan("销售额和支付金额按门店", model=MODEL)
    recipe = build_aggregation_recipe(plan, MODEL)
    codes = {blocker["code"] for blocker in recipe["blockers"]}
    assert "multi_hop_dimension_rollup_needs_review" in codes
    assert recipe["executable"] is False


def test_unverified_expression_blocks_recipe():
    model = {**MODEL, "metrics": [dict(MODEL["metrics"][0], expression="UNVERIFIED: pending")]}
    plan = build_query_plan("各门店销售额", model=model)
    recipe = build_aggregation_recipe(plan, model)
    assert any(blocker["code"] == "unresolved_expression" for blocker in recipe["blockers"])
    assert recipe["executable"] is False


def test_dimension_not_allowed_by_every_metric_is_blocked():
    model = {**MODEL, "metrics": [MODEL["metrics"][0], dict(MODEL["metrics"][1], allowed_dimensions=[])]}
    plan = build_query_plan("销售额和支付金额按门店", model=model)
    recipe = build_aggregation_recipe(plan, model)
    assert any(blocker["code"] == "dimension_not_allowed_by_all_metrics" for blocker in recipe["blockers"])


def test_expression_dimension_grouping_is_blocked_not_emitted():
    """表达式维度（DATE_FORMAT 等）不能直接进入 group key，必须拒绝审核。"""
    model = {
        "version": "t", "datasource": "practice",
        "metrics": [{"name": "sales_amount", "display_name": "销售额", "datasource": "practice",
                     "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order",
                     "allowed_dimensions": ["month"], "default_filters": [], "verification_status": "draft"}],
        "dimensions": [{"name": "month", "display_name": "月份", "datasource": "practice",
                        "table": "orders", "column": "DATE_FORMAT(order_date, '%Y-%m)"}],
        "relationships": [],
    }
    plan = {"metrics": [{"name": "sales_amount"}], "dimensions": [{"name": "month"}], "ambiguities": []}
    recipe = build_aggregation_recipe(plan, model)
    codes = {b["code"] for b in recipe.get("blockers", [])}
    assert "expression_dimension_grouping_needs_review" in codes


# --- 文章启示吸收 Phase 1：time_grain recipe 字段 ---

_TIME_GRAIN_MODEL = {
    "version": "t", "datasource": "practice",
    "metrics": [
        {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["store"], "default_filters": ["orders.status = 2"], "verification_status": "draft", "time_dimension": {"field": "order_date", "default_grain": "month"}},
    ],
    "dimensions": [{"name": "store", "display_name": "门店", "datasource": "practice", "table": "stores", "column": "stores.name"}],
    "relationships": [{"name": "orders_to_stores", "datasource": "practice", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "orders JOIN stores"}],
}


def test_time_grain_set_from_contract():
    """plan.grain + 指标 time_dimension → recipe.time_grain（field 来自契约，泛化）。"""
    plan = build_query_plan("每月销售额", model=_TIME_GRAIN_MODEL)
    recipe = build_aggregation_recipe(plan, _TIME_GRAIN_MODEL)
    assert recipe["time_grain"] == {"grain": "month", "field": "order_date"}
    assert recipe["blockers"] == []


def test_time_grain_missing_blocker():
    """plan.grain + 指标无 time_dimension → time_grain_missing blocker（fail loudly）。"""
    plan = build_query_plan("每月销售额", model=MODEL)  # MODEL 的 sales_amount 无 time_dimension
    recipe = build_aggregation_recipe(plan, MODEL)
    codes = [b["code"] for b in recipe["blockers"]]
    assert "time_grain_missing" in codes


def test_time_grain_dedups_grain_dimension():
    """grain 对应维度（month）由 time_grain 处理，从 shared_dimensions 去重。"""
    model = {
        "version": "t", "datasource": "practice",
        "metrics": [
            {"name": "sales_amount", "display_name": "销售额", "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["month", "store"], "default_filters": [], "verification_status": "draft", "time_dimension": {"field": "order_date", "default_grain": "month"}},
        ],
        "dimensions": [
            {"name": "month", "display_name": "月份", "datasource": "practice", "table": "orders", "column": "DATE_FORMAT(order_date, '%Y-%m')"},
        ],
        "relationships": [],
    }
    plan = build_query_plan("各月份销售额", model=model)  # 各月→grain=month；月份→month 维度
    recipe = build_aggregation_recipe(plan, model)
    assert recipe.get("time_grain") == {"grain": "month", "field": "order_date"}
    # month 维度被去重（不进 shared_dimensions），避免表达式维度 blocker
    assert "month" not in recipe["shared_dimensions"]
