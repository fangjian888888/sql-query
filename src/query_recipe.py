"""Aggregation recipe builder: per-fact aggregation then join, never fan-out SUM.

The recipe is a structural blueprint for a safe multi-fact query. It is NOT SQL
and `executable` is always False: join type, display columns and filters still
require explicit compilation and review. When a safe structure cannot be
proven, the recipe records blockers instead of guessing.
"""
from __future__ import annotations

from typing import Any

from src.query_plan import _relation_path, _table


def _fact_group_key(fact: str, dimension: dict, relationships: list[dict], datasource: str | None, blockers: list[dict], metric_name: str, dimension_name: str) -> str | None:
    """Resolve the safe grouping column for a dimension on one fact table."""
    column = dimension.get("column")
    if dimension.get("table") == fact:
        if not isinstance(column, str) or not column or "(" in column:
            # Expression dimensions (DATE_FORMAT etc.) cannot be emitted as a
            # plain group key: the CTE select/outer select would need the full
            # expression, which is a structural choice requiring review.
            blockers.append({
                "code": "expression_dimension_grouping_needs_review",
                "metric": metric_name,
                "dimension": dimension_name,
                "message": f"维度 {dimension_name} 是表达式列，不能自动生成分组键，须单独审核。",
            })
            return None
        return column
    path = _relation_path(fact, dimension.get("table"), relationships, datasource)
    if path is None:
        blockers.append({
            "code": "dimension_path_missing_or_ambiguous",
            "metric": metric_name,
            "dimension": dimension_name,
            "message": f"指标 {metric_name} 的事实表 {fact} 到维度 {dimension_name} 无唯一关系路径。",
        })
        return None
    if len(path) > 1:
        # Multi-hop rollup (e.g. payments -> orders -> stores) changes grain twice.
        blockers.append({
            "code": "multi_hop_dimension_rollup_needs_review",
            "metric": metric_name,
            "dimension": dimension_name,
            "message": "维度需多跳上卷，聚合结构须单独审核，不能自动生成。",
        })
        return None
    step = path[0]
    relationship = step["relationship"]
    if step["traverse_from"] != fact:
        blockers.append({
            "code": "dimension_path_direction_unsafe",
            "metric": metric_name,
            "dimension": dimension_name,
            "message": "唯一路径从维度侧进入事实表，方向不支持直接分组。",
        })
        return None
    return relationship.get("from")


def build_aggregation_recipe(plan: dict[str, Any], model: dict[str, Any]) -> dict[str, Any]:
    """Turn a parsed plan into a grain-safe aggregation blueprint (never SQL)."""
    blockers: list[dict[str, Any]] = []
    metric_contracts = {metric.get("name"): metric for metric in model.get("metrics", [])}
    dimension_catalog = {dimension.get("name"): dimension for dimension in model.get("dimensions", [])}
    relationships = model.get("relationships", [])

    selected = []
    for reference in plan.get("metrics", []):
        contract = metric_contracts.get(reference["name"])
        if contract is None:
            blockers.append({"code": "metric_contract_absent", "metric": reference["name"], "message": "计划中的指标不在当前语义模型。"})
        else:
            selected.append(contract)
    if not selected:
        blockers.append({"code": "no_executable_metric", "message": "没有可构建蓝图的指标。"})

    dimensions = [dimension_catalog[ref["name"]] for ref in plan.get("dimensions", []) if ref["name"] in dimension_catalog]

    # 审计修复回归：所有指标都不允许的维度必须阻断（防「按X分组」静默退化为全量总数）。
    # 依据 plan.ambiguities 的 incompatible_dimension（同词歧义消歧场景不会产生该标记）。
    blocked_dims = {amb["dimension"] for amb in plan.get("ambiguities", [])
                    if amb.get("type") == "incompatible_dimension" and amb.get("dimension")}
    planned_dims = {ref["name"] for ref in plan.get("dimensions", [])}
    if planned_dims and planned_dims <= blocked_dims:
        blockers.append({"code": "dimension_not_allowed_by_all_metrics",
                         "dimensions": sorted(planned_dims),
                         "message": "所有指标均不允许按所选维度分组，不能构建蓝图。"})

    datasource = plan.get("datasource", {}).get("value")
    sources = {contract.get("datasource") for contract in selected}
    if len(sources) > 1:
        blockers.append({"code": "cross_datasource_metrics", "message": "指标分属不同数据源，无法构建单一蓝图。"})

    for contract in selected:
        expression = contract.get("expression")
        if not isinstance(expression, str) or not expression.strip() or expression.strip().upper().startswith("UNVERIFIED"):
            blockers.append({"code": "unresolved_expression", "metric": contract.get("name"), "message": f"指标 {contract.get('name')} 表达式未定，不能进入蓝图。"})

    # 文章启示吸收 Phase 1：时间粒度（time_grain）——plan.grain + 指标 time_dimension 契约。
    # 泛化：field 来自指标契约（不硬编码 order_date）；鲁棒：grain 存在但契约缺失/冲突
    # → blocker（fail loudly，防静默丢失时间分组产生错答案）。
    time_grain = None
    grain = plan.get("grain")
    if grain and selected:
        tds = [c.get("time_dimension") for c in selected]
        if all(isinstance(td, dict) and td.get("field") for td in tds):
            fields = {td["field"] for td in tds}
            if len(fields) == 1:
                time_grain = {"grain": grain, "field": next(iter(fields))}
            else:
                blockers.append({"code": "time_grain_conflicting_field", "grain": grain, "fields": sorted(fields), "message": f"时间粒度 {grain} 要求各指标 time_dimension.field 一致。"})
        else:
            blockers.append({"code": "time_grain_missing", "grain": grain, "message": f"时间粒度 {grain} 需要指标声明 time_dimension 契约。"})
    # 时间粒度维度去重：grain 对应维度（如 month）由 time_grain 处理，
    # 在 allowed 检查前排除，避免表达式维度 blocker + 双重分组。
    if time_grain:
        dimensions = [d for d in dimensions if d["name"] != time_grain["grain"]]

    # Shared dimensions: 歧义词（如「城市」同时命中 city 与 customer_city）优先用
    # 所有指标都允许的维度消歧；不被所有指标允许的维度过滤掉（不报 blocker），
    # 避免歧义命中导致整题 bypass。
    shared = []
    for dimension in dimensions:
        name = dimension["name"]
        if all(name in contract.get("allowed_dimensions", []) for contract in selected):
            shared.append(dimension)

    facts = []
    for contract in selected:
        fact = contract.get("fact_table")
        per_dimension = {}
        if isinstance(fact, str):
            for dimension in shared:
                key = _fact_group_key(fact, dimension, relationships, datasource, blockers, contract.get("name"), dimension["name"])
                if key is not None:
                    per_dimension[dimension["name"]] = key
        if contract.get("grain") is None or fact is None:
            blockers.append({"code": "metric_grain_missing", "metric": contract.get("name"), "message": "指标缺少事实表或粒度声明。"})
        facts.append({
            "metric": contract.get("name"),
            "fact_table": fact,
            "grain": contract.get("grain"),
            "expression": contract.get("expression"),
            "default_filters": contract.get("default_filters", []),
            "group_keys": per_dimension,
        })

    join_keys = [
        {
            "dimension": dimension["name"],
            "per_fact_keys": {item["metric"]: item["group_keys"].get(dimension["name"]) for item in facts if item["fact_table"] != dimension.get("table")},
            "display_column": dimension.get("column"),
        }
        for dimension in shared
    ]

    strategy = "single_fact" if len(facts) == 1 else "per_fact_aggregate_then_join"
    return {
        "strategy": strategy,
        "datasource": datasource,
        "shared_dimensions": [dimension["name"] for dimension in shared],
        "facts": facts,
        # Join type (inner/left/full) changes business semantics when a fact has
        # no row for some dimension value; that choice belongs to the reviewer.
        "join_plan": {"type": "pending_user_choice", "keys": join_keys},
        "blockers": blockers,
        "executable": False,
        "model_version": model.get("version"),
        # Step 2.4：排序/Top-N 支持（审计修复：compiler 无 ORDER BY/LIMIT → governed 覆盖率损失）
        "order_by": plan.get("sort_direction"),  # "asc"/"desc"/None
        "limit": plan.get("top_n"),  # int/None
        "time_grain": time_grain,  # 文章启示吸收 Phase 1：时间粒度契约 {grain, field}
    }
