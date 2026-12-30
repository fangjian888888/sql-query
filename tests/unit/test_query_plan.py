from src.query_plan import build_query_plan


MODEL = {
    "version": "test-1",
    "metrics": [
        {"name": "sales_amount", "display_name": "销售额", "synonyms": ["营收"], "datasource": "practice", "fact_table": "orders", "expression": "SUM(orders.pay_amount)", "grain": "order", "allowed_dimensions": ["store", "region"], "verification_status": "draft"},
        {"name": "order_count", "display_name": "订单数", "datasource": "practice", "fact_table": "orders", "expression": "COUNT(DISTINCT orders.order_id)", "grain": "order", "allowed_dimensions": [], "verification_status": "draft"},
    ],
    "dimensions": [
        {"name": "store", "display_name": "门店", "datasource": "practice", "table": "stores", "column": "stores.name"},
        {"name": "region", "display_name": "大区", "datasource": "practice", "table": "stores", "column": "stores.region"},
        {"name": "payment_method", "display_name": "支付方式", "datasource": "practice", "table": "payments", "column": "payments.payment_method"},
        {"name": "refund_reason", "display_name": "退款原因", "datasource": "practice", "table": "refunds", "column": "refunds.reason"},
    ],
    "relationships": [
        {"name": "orders_to_stores", "datasource": "practice", "from": "orders.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "orders JOIN stores"},
        {"name": "payments_to_orders", "datasource": "practice", "from": "payments.order_id", "to": "orders.order_id", "type": "one_to_many", "join_sql": "payments JOIN orders"},
    ],
}


def test_parses_metric_dimension_top_n_and_explicit_source():
    plan = build_query_plan("各门店销售额最高的前5名", datasource="practice", model=MODEL)
    assert plan["datasource"] == {"value": "practice", "status": "explicit"}
    assert [item["name"] for item in plan["metrics"]] == ["sales_amount"]
    assert [item["name"] for item in plan["dimensions"]] == ["store"]
    assert plan["top_n"] == 5
    assert plan["sort_direction"] == "desc"
    # Step 2.4 审计修复：compiler 已支持 ORDER BY/LIMIT，排序+TopN 不再标记歧义。
    assert plan["status"] == "parsed"
    assert not any(item["type"] == "ranking_order_not_supported" for item in plan["ambiguities"])
    assert plan["join_paths"][0]["relationships"] == ["orders_to_stores"]


def test_reports_unresolved_metric_instead_of_guessing():
    plan = build_query_plan("表现怎么样", model=MODEL)
    assert plan["status"] == "needs_clarification"
    assert {item["type"] for item in plan["ambiguities"]} == {"unresolved_metric"}


def test_flags_dimension_not_allowed_for_metric():
    plan = build_query_plan("销售额按支付方式", model=MODEL)
    assert any(item["type"] == "incompatible_dimension" for item in plan["ambiguities"])


def test_flags_explicit_datasource_conflict():
    plan = build_query_plan("销售额", datasource="supplier", model=MODEL)
    assert any(item["type"] == "datasource_metric_conflict" for item in plan["ambiguities"])


def test_many_to_one_from_fact_to_dimension_does_not_flag_fanout():
    plan = build_query_plan("销售额按门店", model=MODEL)
    assert plan["grain_findings"] == []


def test_reversed_one_to_many_traversal_from_fact_to_parent_flags_fanout():
    # Orders are the metric fact; traversing orders -> refunds expands facts.
    model = {**MODEL, "metrics": [dict(MODEL["metrics"][0], allowed_dimensions=["refund_reason"])], "relationships": [
        {"name": "orders_to_refunds", "datasource": "practice", "from": "orders.order_id", "to": "refunds.order_id", "type": "one_to_many", "join_sql": "orders JOIN refunds"},
    ]}
    plan = build_query_plan("销售额按退款原因", model=model)
    assert any(item["type"] == "fanout_risk" for item in plan["grain_findings"])


def test_unapproved_many_to_many_join_path_is_flagged_as_fanout():
    model = {**MODEL, "relationships": [
        {"name": "orders_to_bridge", "datasource": "practice", "from": "orders.order_id", "to": "order_tags.order_id", "type": "one_to_many", "join_sql": "orders JOIN order_tags"},
        {"name": "bridge_to_store", "datasource": "practice", "from": "order_tags.store_id", "to": "stores.store_id", "type": "many_to_one", "join_sql": "order_tags JOIN stores"},
    ]}
    plan = build_query_plan("销售额按门店", model=model)
    assert any(item["type"] == "fanout_risk" for item in plan["grain_findings"])
    assert plan["trusted_for_execution"] is False


def test_ranking_without_explicit_direction_is_not_guessed():
    plan = build_query_plan("各门店销售额排名", model=MODEL)
    assert plan["sort_direction"] is None
    assert any(item["type"] == "ranking_direction_unspecified" for item in plan["ambiguities"])


def test_sort_request_bypasses_governed_path():
    """Step 2.4 审计修复：compiler 已支持 ORDER BY/LIMIT，排序请求不再旁路。

    旧版：任何排序请求（最高/最低/升序/降序）必须旁路到 LLM。
    新版：排序方向明确时治理链路可编译带 ORDER BY 的 SQL，不再旁路。
    """
    for question in ("销售额最高的门店是哪家", "销售额最低的商品", "按销售额升序列出各门店"):
        plan = build_query_plan(question, model=MODEL)
        assert plan["sort_direction"] is not None, question
        # 排序方向明确 → 不再标记 ranking_order_not_supported（compiler 已支持）
        assert not any(item["type"] == "ranking_order_not_supported" for item in plan["ambiguities"]), question


def test_parses_explicit_month_and_grain():
    plan = build_query_plan("2025年3月每月销售额", model=MODEL)
    assert plan["time"] == {"year": 2025, "month": 3}
    assert plan["grain"] == "month"


def test_datasource_selects_catalog_without_question_word_special_cases():
    plan = build_query_plan("采购订单总额", datasource="supplier")
    assert plan["datasource"] == {"value": "supplier", "status": "explicit"}
    assert [metric["name"] for metric in plan["metrics"]] == ["purchase_amount"]


def test_unknown_datasource_does_not_fall_back_to_practice_catalog():
    plan = build_query_plan("销售额", datasource="unknown_source")
    assert plan["metrics"] == []
    assert plan["datasource"]["value"] == "unknown_source"
    assert any(item["type"] == "unresolved_metric" for item in plan["ambiguities"])


def test_equal_length_relationship_paths_are_ambiguous():
    # allowed_dimensions 需包含 region_dim，否则维度在路径检查前被 allowlist 跳过（与本测试意图无关）
    model = {**MODEL, "metrics": [dict(MODEL["metrics"][0], allowed_dimensions=["store", "region_dim"])], "relationships": [
        *MODEL["relationships"],
        {"name": "orders_to_customers", "datasource": "practice", "from": "orders.customer_id", "to": "customers.customer_id", "type": "many_to_one", "join_sql": "orders JOIN customers"},
        {"name": "stores_to_region", "datasource": "practice", "from": "stores.region_id", "to": "regions.region_id", "type": "many_to_one", "join_sql": "stores JOIN regions"},
        {"name": "customers_to_region", "datasource": "practice", "from": "customers.region_id", "to": "regions.region_id", "type": "many_to_one", "join_sql": "customers JOIN regions"},
    ], "dimensions": [*MODEL["dimensions"], {"name": "region_dim", "display_name": "区域", "datasource": "practice", "table": "regions", "column": "regions.name"}]}
    plan = build_query_plan("销售额按区域", model=model)
    assert any(item["type"] == "missing_or_ambiguous_relationship_path" for item in plan["ambiguities"])


def test_multiple_metrics_emit_common_grain_warning_without_choosing_one():
    model = {**MODEL, "metrics": [
        *MODEL["metrics"],
        {"name": "payment_amount", "display_name": "支付金额", "datasource": "practice", "fact_table": "payments", "expression": "SUM(payments.amount)", "grain": "payment", "allowed_dimensions": ["store"], "verification_status": "draft"},
    ]}
    plan = build_query_plan("销售额和支付金额按门店", model=model)
    assert any(item["type"] == "multiple_metrics" for item in plan["ambiguities"])
    assert any(item["type"] == "multi_fact_fanout" for item in plan["grain_findings"])


# --- 文章启示吸收 Phase 2.1：drill 层级推导（hierarchy → 下一层级）---

def test_derive_drill_level_from_hierarchy():
    """drill 下一层级来自 hierarchy 声明（泛化，不硬编码层级）。"""
    from src.query_plan import derive_drill_level
    model = {
        "dimensions": [
            {"name": "region", "display_name": "大区"},
            {"name": "city", "display_name": "城市", "hierarchy": {"parent": "region"}},
            {"name": "store", "display_name": "门店", "hierarchy": {"parent": "city"}},
        ],
    }
    assert derive_drill_level("region", model) == "city"
    assert derive_drill_level("city", model) == "store"
    assert derive_drill_level("store", model) is None  # 最细粒度无子级
    assert derive_drill_level("unknown_dim", model) is None


def test_derive_drill_level_robust():
    """鲁棒：非法输入 / 畸形 hierarchy → None（不崩溃）。"""
    from src.query_plan import derive_drill_level
    assert derive_drill_level("", {}) is None
    assert derive_drill_level("region", None) is None
    # 畸形 hierarchy（字符串而非 dict）→ 跳过，不崩溃
    assert derive_drill_level("region", {"dimensions": [{"name": "city", "hierarchy": "region"}]}) is None
    # 维度缺 name → 跳过
    assert derive_drill_level("region", {"dimensions": [{"hierarchy": {"parent": "region"}}]}) is None
