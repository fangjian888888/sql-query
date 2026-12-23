"""Restricted recipe-to-SQL compiler: CTE per fact, join only aligned keys.

The compiler refuses to emit SQL unless the recipe is blocker-free, a join
type was explicitly chosen by review, every fact can group on every shared
dimension in one hop, and all facts' keys resolve to the same dimension-side
column (same key domain). Emitted SQL then goes through the existing readonly
policy for normalization and safety checks.
"""
from __future__ import annotations

from typing import Any, Callable

from src.query_filter import FilterError, build_fact_predicates, validate_user_filters
from src.sql_dialect import time_dim_expr
from src.sql_policy import SQLPolicyError, validate_readonly_sql

_ALLOWED_JOIN_TYPES = {"left", "inner"}

# 时间粒度聚合的内部列别名（CTE 内 GROUP BY 键，外层 SELECT 重命名为 grain 名）。
_TIME_KEY_ALIAS = "__time_key__"


def _refuse(reason_code: str, message: str, **details: Any) -> dict[str, Any]:
    return {"ok": False, "reason_code": reason_code, "message": message, **details, "sql": None}


def _dimension_side_column(key_column: str, relationships: list[dict], datasource: str | None) -> str | None:
    """Resolve which dimension-side column a fact key maps to (key-domain id)."""
    for relationship in relationships:
        if relationship.get("datasource") in (None, datasource) and relationship.get("from") == key_column:
            return relationship.get("to")
    return None


def _display_is_plain_column(column: Any) -> bool:
    return (
        isinstance(column, str)
        and "." in column
        and "(" not in column
        and " " not in column.strip()
    )


def _fact_cte(index: int, fact: dict[str, Any], keys: list[tuple[str, str]], user_predicates: list[str], time_expr: str | None = None) -> str:
    select_parts = [f"{column} AS `{dimension}_key`" for dimension, column in keys]
    if time_expr:
        # 文章启示吸收 Phase 1：时间粒度聚合（time_dim_expr 展开，如 DATE_FORMAT(order_date,'%Y-%m')）。
        select_parts.append(f"{time_expr} AS `{_TIME_KEY_ALIAS}`")
    select_parts.append(f"{fact['expression']} AS `{fact['metric']}`")
    sql = f"SELECT {', '.join(select_parts)} FROM {fact['fact_table']}"
    conditions = [f"({condition})" for condition in (fact.get("default_filters") or [])]
    conditions.extend(f"({predicate})" for predicate in user_predicates)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    group_cols = [column for _, column in keys]
    if time_expr:
        group_cols.append(time_expr)
    if group_cols:
        sql += " GROUP BY " + ", ".join(group_cols)
    return sql


def compile_recipe(
    recipe: dict[str, Any],
    model: dict[str, Any],
    join_type: str | None = None,
    config: dict | None = None,
    user_filters: list[dict[str, Any]] | None = None,
    approval_check: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    """Compile a blocker-free recipe into policy-checked SQL; refuse otherwise.

    When `approval_check` is provided, EVERY metric in the recipe must pass it
    (usually backed by ApprovalStore records). Offline reconciliation tests run
    without the gate; runtime paths must inject it.
    """
    if recipe.get("blockers"):
        return _refuse("recipe_blockers", "蓝图存在未解决阻断项，拒绝编译。", blockers=recipe["blockers"])

    facts = recipe.get("facts") or []
    if not facts:
        return _refuse("no_facts", "蓝图中没有事实。")
    shared_dimensions = recipe.get("shared_dimensions") or []

    if approval_check is not None:
        datasource = recipe.get("datasource")
        unapproved = [
            fact.get("metric")
            for fact in facts
            if not approval_check(datasource, fact.get("metric"))
        ]
        if unapproved:
            return _refuse(
                "metric_not_approved",
                "存在未经审批的指标，拒绝编译为可执行 SQL。",
                metrics=unapproved,
            )

    multi_fact = len(facts) > 1
    if multi_fact and join_type not in _ALLOWED_JOIN_TYPES:
        return _refuse(
            "join_type_required",
            "多事实编译需要审批者显式选择 join 类型（left/inner）；MySQL 下不支持 full，不得默认。",
        )

    relationships = model.get("relationships", [])
    datasource = recipe.get("datasource")

    # Every fact must group on every shared dimension, in one hop.
    fact_keys: list[list[tuple[str, str]]] = []
    for fact in facts:
        keys = []
        for dimension in shared_dimensions:
            column = (fact.get("group_keys") or {}).get(dimension)
            if not column:
                return _refuse(
                    "incomplete_group_keys",
                    f"事实 {fact.get('metric')} 无法在维度 {dimension} 上安全分组，拒绝编译。",
                    metric=fact.get("metric"),
                    dimension=dimension,
                )
            keys.append((dimension, column))
        fact_keys.append(keys)

    try:
        validated_filters = validate_user_filters(user_filters)
        dimension_catalog = {dimension.get("name"): dimension for dimension in model.get("dimensions", [])}
        fact_predicates = [
            build_fact_predicates(validated_filters, fact.get("fact_table"), dimension_catalog)
            for fact in facts
        ]
    except FilterError as exc:
        return _refuse("filter_rejected", f"用户过滤条件被拒绝：{exc}")

    # Multi-fact joins require identical dimension-side columns across facts.
    # A single fact has no join to reconcile; same-table keys (e.g.
    # payments.payment_method) legitimately resolve to no relationship.
    if len(facts) > 1:
        key_domains: dict[str, set[str | None]] = {}
        for dimension in shared_dimensions:
            domains = set()
            for fact, keys in zip(facts, fact_keys):
                column = dict(keys)[dimension]
                domain = _dimension_side_column(column, relationships, datasource)
                domains.add(domain)
            key_domains[dimension] = domains
            if len(domains) > 1 or None in domains:
                return _refuse(
                    "join_key_domain_mismatch",
                    f"维度 {dimension} 在各事实上的键域不一致或无法解析，拒绝合并。",
                    domains=sorted(str(item) for item in domains),
                )

    # Dimension display columns must be plain table.column references.
    display_columns: dict[str, str] = {}
    for dimension in shared_dimensions:
        raw = dimension_catalog.get(dimension, {}).get("column")
        if not _display_is_plain_column(raw):
            return _refuse(
                "display_column_not_plain",
                f"维度 {dimension} 的显示列不是简单的表.字段引用，需人工审核。",
                column=raw,
            )
        display_columns[dimension] = raw

    # 文章启示吸收 Phase 1：时间粒度聚合（time_grain recipe 字段）。
    # 泛化：时间表达式由 time_dim_expr 按方言展开（field 来自指标 time_dimension 契约）；
    # 鲁棒：仅单事实支持（多事实时间对齐是结构决策，v1 拒绝而非静默错）；grain 白名单防注入。
    time_grain = recipe.get("time_grain") or {}
    time_expr: str | None = None
    if time_grain:
        if len(facts) > 1:
            return _refuse(
                "time_grain_multi_fact_unsupported",
                "时间粒度聚合暂仅支持单事实；多事实时间对齐须单独审核。",
            )
        tg_field = time_grain.get("field")
        tg_grain = time_grain.get("grain")
        if not isinstance(tg_field, str) or not tg_field or tg_grain not in ("month", "week", "quarter", "day", "year"):
            return _refuse("time_grain_invalid", f"时间粒度契约非法：{time_grain!r}")
        db_type = (config or {}).get("database", {}).get("db_type", "mysql")
        time_expr = time_dim_expr(db_type, tg_grain, tg_field)

    # Build one CTE per fact.
    ctes = []
    for index, fact in enumerate(facts):
        ctes.append(_fact_cte(index, fact, fact_keys[index], fact_predicates[index], time_expr=time_expr))

    base_index = 0
    base_alias = "t0"
    join_clauses = []
    for index in range(1, len(facts)):
        conditions = " AND ".join(
            f"{base_alias}.`{dimension}_key` = t{index}.`{dimension}_key`" for dimension, _ in fact_keys[0]
        )
        join_clauses.append(f"{'LEFT' if join_type == 'left' else 'INNER'} JOIN agg_{index} AS t{index} ON {conditions}")

    dimension_joins = []
    select_parts = []
    group_outer = []
    for dimension, column in fact_keys[0]:
        display = display_columns[dimension]
        dim_table, dim_column = display.split(".", 1)
        fact_side = dict(fact_keys[0])[dimension]
        dim_key = _dimension_side_column(fact_side, relationships, datasource)
        if dim_key:
            _, dim_side_column = dim_key.split(".", 1)
            dimension_joins.append(
                f"LEFT JOIN {dim_table} AS `dim_{dimension}` ON {base_alias}.`{dimension}_key` = `dim_{dimension}`.{dim_side_column}"
            )
            select_parts.append(f"`dim_{dimension}`.{dim_column} AS `{dimension}`")
        else:
            # Same-table key: the CTE already selected it AS `{dimension}_key`;
            # the outer query has no real table to reference.
            select_parts.append(f"{base_alias}.`{dimension}_key` AS `{dimension}`")
        group_outer.append(f"`{dimension}`")

    for index, fact in enumerate(facts):
        select_parts.append(f"t{index}.`{fact['metric']}`")

    # 时间粒度列：从 base CTE 选出（别名 = grain 名，如 month）。
    if time_expr:
        select_parts.insert(0, f"{base_alias}.`{_TIME_KEY_ALIAS}` AS `{time_grain['grain']}`")

    body = f"SELECT {', '.join(select_parts)} FROM agg_0 AS {base_alias}"
    body += (" " + " ".join(join_clauses)) if join_clauses else ""
    body += (" " + " ".join(dimension_joins)) if dimension_joins else ""

    if ctes:
        sql = "WITH " + ", ".join(f"agg_{i} AS ({content})" for i, content in enumerate(ctes)) + " " + body
    else:  # pragma: no cover - facts is never empty here
        sql = body

    # Step 2.4：ORDER BY / LIMIT 编译（审计修复：旧版无排序支持→ranking/Top-N 全 bypass）
    order_by = recipe.get("order_by")
    limit = recipe.get("limit")
    if order_by and facts:
        # 按第一个指标列排序（排名类问题的常见模式）
        metric_col = f"`{facts[0]['metric']}`"
        direction = "ASC" if order_by == "asc" else "DESC"
        sql += f" ORDER BY {metric_col} {direction}"
    if limit:
        try:
            sql += f" LIMIT {int(limit)}"
        except (ValueError, TypeError):
            pass  # 非法 limit 忽略（策略层兖底）

    result: dict[str, Any] = {"ok": True, "sql": sql, "dialect": "mysql", "join_type": join_type}
    if config is not None:
        try:
            normalized = validate_readonly_sql(sql, config)
            result["policy_sql"] = normalized
            result["policy_checked"] = True
        except SQLPolicyError as exc:
            return _refuse("policy_rejected", f"SQL 策略校验拒绝：{exc}", sql=sql)
    return result
