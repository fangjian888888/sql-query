"""权限控制（行级策略 + 列级脱敏）。

安全原则：未知角色、缺少业务范围或无法安全改写的 SQL 均拒绝，不透传。
"""
from __future__ import annotations

from sqlglot import exp, parse_one

from src.sql_policy import SQLPolicyError, enforce_row_limit

ROLE_ADMIN = "admin"
ROLE_BUSINESS = "business"
ROLE_MANAGEMENT = "management"
VALID_ROLES = {ROLE_ADMIN, ROLE_BUSINESS, ROLE_MANAGEMENT}


class PermissionError(ValueError):
    """请求无法被安全授权。"""


def apply_permission(sql: str, role: str = ROLE_ADMIN, user_context: dict | None = None, dialect: str = "mysql") -> str:
    try:
        sql = enforce_row_limit(sql, {"database": {"db_type": dialect}})
    except SQLPolicyError as exc:
        raise PermissionError(str(exc)) from exc
    if role not in VALID_ROLES:
        raise PermissionError(f"Unknown role: {role}")
    if role in (ROLE_ADMIN, ROLE_MANAGEMENT):
        return sql
    if not user_context:
        raise PermissionError("Business role requires a row-scope context")

    conditions = []
    store_id = user_context.get("store_id")
    region = user_context.get("region")
    if store_id is not None:
        try:
            conditions.append(exp.column("store_id").eq(int(store_id)))
        except (TypeError, ValueError) as exc:
            raise PermissionError("Invalid store_id scope") from exc
    if region is not None:
        conditions.append(exp.column("region").eq(str(region)))
    if not conditions:
        raise PermissionError("Business role requires store_id or region scope")

    try:
        tree = parse_one(sql, read=dialect)
    except Exception as exc:
        raise PermissionError("Cannot safely apply row-level permission") from exc
    if not isinstance(tree, exp.Query):
        raise PermissionError("Only read-only queries can receive row permissions")

    # Conservative first implementation: require one physical table. Multi-table
    # queries need explicit per-table policy rather than an ambiguous global WHERE.
    tables = [t for t in tree.find_all(exp.Table) if not t.name.startswith("__")]
    physical = [t for t in tables if not any(cte.alias_or_name == t.name for cte in tree.find_all(exp.CTE))]
    if len(physical) != 1:
        raise PermissionError("Business row policy currently requires exactly one physical table")

    predicate = conditions[0]
    for condition in conditions[1:]:
        predicate = predicate.and_(condition)
    existing = tree.args.get("where")
    if existing:
        tree.set("where", exp.Where(this=exp.and_(existing.this, predicate)))
    else:
        tree.set("where", exp.Where(this=predicate))
    return tree.sql(dialect=dialect)


def get_role_permissions(role: str) -> dict:
    if role not in VALID_ROLES:
        return {"role": role, "scope": "none", "description": "未知角色"}
    if role == ROLE_BUSINESS:
        return {"role": role, "scope": "row_level", "description": "只看授权门店或大区的数据"}
    return {"role": role, "scope": "all", "description": "看全部数据"}


SENSITIVE_FIELD_RULES = {
    "phone": lambda v: (str(v)[:3] + "****" + str(v)[-4:]) if v and len(str(v)) >= 7 else "***",
    "email": lambda v: (str(v)[0] + "***@" + str(v).split("@")[-1]) if v and "@" in str(v) else "***",
    "id_card": lambda v: (str(v)[:4] + "**********" + str(v)[-4:]) if v and len(str(v)) >= 8 else "***",
    "salary": lambda v: "***",
}


def apply_column_permission(results: list[dict], role: str) -> list[dict]:
    if role not in VALID_ROLES:
        raise PermissionError(f"Unknown role: {role}")
    if role != ROLE_BUSINESS:
        return results
    return [{k: SENSITIVE_FIELD_RULES[k](v) if k in SENSITIVE_FIELD_RULES else v for k, v in row.items()} for row in results]
