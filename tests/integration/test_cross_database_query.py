"""跨库查询集成测试（Cross-Database Query Integration Tests）。

覆盖：
- /ask 端点的跨库路由
- 跨库查询的完整流程（规划 → 分库聚合 → 应用层合并）
- 维度路径不一致时的优雅降级
"""
from __future__ import annotations

import pytest


def test_cross_database_query_routing(client, monkeypatch):
    """跨库查询路由：识别多 datasource 问题并路由到跨库执行器。"""
    # Mock 跨库查询规划，返回多 datasource 计划
    from src import cross_query

    mock_plan = cross_query.CrossQueryPlan(
        question="各供应商的采购额和销售额",
        steps=[
            cross_query.DatasourceStep(
                datasource="practice", fact_table="orders", metric="sales_amount",
                expression="SUM(pay_amount)", group_keys={}, default_filters=["status=2"],
            ),
            cross_query.DatasourceStep(
                datasource="supplier", fact_table="purchase_orders", metric="purchase_amount",
                expression="SUM(total_amount)", group_keys={"supplier": "suppliers.supplier_id"},
                default_filters=[],
            ),
        ],
        join_keys=["supplier"],
        final_aggregation="SUM",
    )
    monkeypatch.setattr(cross_query, "plan_cross_datasource_query", lambda q, c: mock_plan)
    # 意图判定 mock：不依赖真实 oMLX（可用时可能判定不可回答提前返回）
    monkeypatch.setattr("src.intent_understanding.understand_intent",
                        lambda q, c: {"answerable": True, "intent_type": "query"})

    # Mock 跨库查询执行，返回合并结果
    mock_result = {
        "status": "ok",
        "plan": {"question": "各供应商的采购额和销售额", "steps": [{"datasource": "practice"}, {"datasource": "supplier"}], "join_keys": ["supplier"]},
        "results": {"practice": [{"sales_amount": 1000.0}], "supplier": [{"supplier_key": 1, "purchase_amount": 500.0}]},
        "merged": [{"supplier_key": None, "sales_amount": 1000.0}, {"supplier_key": 1, "purchase_amount": 500.0}],
    }
    monkeypatch.setattr(cross_query, "execute_cross_query", lambda q, c, role=None, user_context=None, **kw: mock_result)

    response = client.post("/ask", json={"question": "各供应商的采购额和销售额", "role": "admin"})
    assert response.status_code == 200
    data = response.json()
    assert data["sql"] == "CROSS_DB_QUERY"
    assert "跨库组合查询" in data["highlights"]
    assert data["explanation"]["cross_database"] is True


def test_cross_database_query_fallback_to_single(client, monkeypatch):
    """跨库查询失败时回退到单库路径（不阻断）。"""
    from src import cross_query

    # Mock 跨库查询规划，返回不可执行计划
    mock_plan = cross_query.CrossQueryPlan(
        question="总销售额",
        steps=[],
        join_keys=[],
        final_aggregation="",
        blockers=[{"code": "no_metrics"}],
    )
    monkeypatch.setattr(cross_query, "plan_cross_datasource_query", lambda q, c: mock_plan)

    # 单库路径应正常执行（mock LLM 生成 SQL）
    monkeypatch.setattr("src.web_main.generate_sql_with_knowledge", lambda q, c, context=None: "SELECT SUM(pay_amount) FROM orders WHERE status=2")
    monkeypatch.setattr("src.web_main.execute_with_retry", lambda sql, c, q, sql_transform=None: ([{"total": 1000.0}], sql, 0))

    response = client.post("/ask", json={"question": "总销售额", "role": "admin"})
    assert response.status_code == 200
    data = response.json()
    assert data["sql"] != "CROSS_DB_QUERY"  # 回退到单库路径


def test_cross_database_query_dimension_path_validation(monkeypatch):
    """维度路径校验：无法到达的维度优雅降级。

    治理门禁的 schema 探针需要真实库；集成测试隔离之（门禁行为由单元专项覆盖）。
    """
    from src.cross_query import CrossRelationship, plan_cross_datasource_query

    fake_rel = CrossRelationship(
        id="rel_fake", display_name="fake", left_entity="orders", left_column="supplier_id",
        right_entity="suppliers", right_column="supplier_id", cardinality="many_to_one",
        key_domain="supplier_id", global_key="supplier_id", approved=True,
    )
    monkeypatch.setattr("src.cross_query.validate_cross_relationships",
                        lambda config, models, path=None: ([fake_rel], []))
    models = {
        "practice": {
            "version": "1.0",
            "metrics": [
                {"name": "sales_amount", "display_name": "销售额", "fact_table": "orders", "expression": "SUM(pay_amount)", "default_filters": []},
            ],
            "dimensions": [
                {"name": "supplier", "display_name": "供应商", "table": "suppliers", "column": "suppliers.name", "key": "suppliers.supplier_id"},
            ],
            "relationships": [],  # 无关系路径：orders 无法到达 suppliers
        },
    }
    plan = plan_cross_datasource_query("各供应商的销售额", {}, models=models)
    # 维度路径不可达时，group_keys 应为空（优雅降级）
    assert len(plan.steps) == 1
    assert plan.steps[0].group_keys == {}  # 降级为全量聚合
