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


def apply_permission(sql: str, role: str = ROLE_ADMIN, user_context: dict | None = None, dialect: str = "mysql", cross_database: bool = False) -> str:
    """应用行级权限。

    Args:
        sql: 待校验的 SQL
        role: 角色（admin/business/management）
        user_context: 用户上下文（store_id/region）
        dialect: SQL 方言
        cross_database: 是否跨库查询（跨库时允许带库名前缀的表引用）
    """
    try:
        sql = enforce_row_limit(sql, {"database": {"db_type": dialect}, "cross_database": cross_database})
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
    # 跨库查询例外：允许带库名前缀的表引用（cross_database=True 时）
    tables = [t for t in tree.find_all(exp.Table) if not t.name.startswith("__")]
    physical = [t for t in tables if not any(cte.alias_or_name == t.name for cte in tree.find_all(exp.CTE))]
    if len(physical) != 1:
        # 跨库查询：检查是否所有表都带库名前缀（受控跨库）
        if cross_database and all(t.db for t in physical):
            pass  # 跨库查询允许带库名前缀的多表
        else:
            raise PermissionError("Business row policy currently requires exactly one physical table")

    # 同一 user_context 同时给 store_id + region 时语义应为 OR（看自己店或授权大区），
    # 与 user_scopes.compile_scope 一致；旧实现 AND 成交集，两条件不重叠时恒为空集。
    predicate = conditions[0]
    for condition in conditions[1:]:
        predicate = predicate.or_(condition)
    existing = tree.args.get("where")
    if existing:
        tree.set("where", exp.Where(this=exp.and_(existing.this, predicate)))
    else:
        tree.set("where", exp.Where(this=predicate))
    return tree.sql(dialect=dialect)


SENSITIVE_FIELD_RULES = {
    "phone": lambda v: (str(v)[:3] + "****" + str(v)[-4:]) if v and len(str(v)) >= 7 else "***",
    "email": lambda v: (str(v)[0] + "***@" + str(v).split("@")[-1]) if v and "@" in str(v) else "***",
    "id_card": lambda v: (str(v)[:4] + "**********" + str(v)[-4:]) if v and len(str(v)) >= 8 else "***",
    "salary": lambda v: "***",
}


def _output_source_map(sql: str, dialect: str = "mysql") -> dict[str, set[str]] | None:
    """解析 SQL，返回最外层 SELECT 的 {输出列名 → 源物理列名集合} 映射。

    用于列级脱敏的别名溯源：SELECT phone AS contact 时，输出列 contact 的
    源列是 phone，必须按 phone 脱敏。解析失败返回 None（调用方退回按
    输出列名精确匹配的保守行为）。SELECT * 无法静态展开，对应输出列
    查不到映射时同样退回按列名匹配（展开后列名即物理名，安全）。

    CTE/派生表内的别名重命名也要溯源（WITH m AS (SELECT phone AS n ...) SELECT n FROM m）：
    只看最外层投影会把 n 当普通列名漏脱敏（审计发现的逃逸路径），逐层解析到物理列。
    """
    try:
        tree = parse_one(sql, read=dialect)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(tree, exp.Select):
        return None

    # 收集 CTE / 别名派生表的 {表别名 → {列别名 → 内层列名集合}}
    alias_maps: dict[str, dict[str, set[str]]] = {}

    def _collect(select: exp.Expression, table_alias: str) -> None:
        m: dict[str, set[str]] = {}
        for e in select.selects:
            a = e.alias_or_name
            if a and a != "*":
                m[a] = {c.name for c in e.find_all(exp.Column)}
        if m:
            alias_maps[table_alias] = m

    for cte in tree.find_all(exp.CTE):
        if isinstance(cte.this, exp.Select):
            _collect(cte.this, cte.alias_or_name)
    for sub in tree.find_all(exp.Subquery):
        if sub.alias_or_name and isinstance(sub.this, exp.Select):
            _collect(sub.this, sub.alias_or_name)

    def resolve(cols: set[str], depth: int = 0) -> set[str]:
        """把列名集合逐层解析到物理列（列名若命中某 CTE 的别名则继续下钻）。"""
        out: set[str] = set()
        for c in cols:
            hit = False
            if depth < 6:  # 防循环引用
                for m in alias_maps.values():
                    if c in m:
                        out |= resolve(m[c], depth + 1)
                        hit = True
                        break
            if not hit:
                out.add(c)
        return out

    mapping: dict[str, set[str]] = {}
    for e in tree.selects:
        alias = e.alias_or_name
        if not alias or alias == "*":
            continue
        cols = {c.name for c in e.find_all(exp.Column)}
        mapping[alias] = resolve(cols) if cols else set()
    return mapping


def apply_column_permission(results: list[dict], role: str, sql: str | None = None, dialect: str = "mysql") -> list[dict]:
    """business 角色列级脱敏。

    脱敏判定按“物理源列”而非输出列名：
    - 提供 sql 时做别名溯源（SELECT phone AS contact 也会脱敏）
    - 未提供 sql 或解析失败时退回按输出列名匹配（保守行为，大小写不敏感）
    """
    if role not in VALID_ROLES:
        raise PermissionError(f"Unknown role: {role}")
    if role != ROLE_BUSINESS:
        return results
    rules_lower = {k.lower(): rule for k, rule in SENSITIVE_FIELD_RULES.items()}
    source_map = _output_source_map(sql, dialect) if sql else None

    def mask(column: str, value):
        sources = None
        if source_map is not None:
            sources = source_map.get(column)
            if sources is None:
                # 大小写不敏感地找别名（MySQL 列名不区分大小写）
                for alias, srcs in source_map.items():
                    if alias.lower() == column.lower():
                        sources = srcs
                        break
        if not sources:  # None 或空集：SELECT * / 字面量 / 解析不全 → 退回按输出列名判定
            sources = {column}
        for src in sources:
            rule = rules_lower.get(str(src).lower())
            if rule is not None:
                return rule(value)
        return value

    return [{k: mask(k, v) for k, v in row.items()} for row in results]
