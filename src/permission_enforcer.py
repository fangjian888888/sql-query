"""统一权限下推组件：按服务端用户身份对 SQL 施加范围过滤。

规则（grilling 确认稿）：
- admin / management：放行（行级不加谓词；列级脱敏仍只对 business）。
- business：按语义模型 scope_columns 声明，把范围谓词下推到事实表；
  事实未声明 scope_columns、或 SQL 引用模型外未知表、多事实 LLM SQL → 拒绝
  （PermissionError，fail closed，不重试）。
- 范围 = 被授权大区内的全部门店（动态展开）∪ 单独授权的门店。
"""
from __future__ import annotations

from sqlglot import exp, parse_one

from src.permissions import PermissionError


def _literal(value):
    """把 Python 值转为 sqlglot 字面量（字符串转义由 sqlglot 负责）。"""
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        return exp.Literal.number(str(value))
    return exp.Literal.string(str(value))


def _in_predicate(column: str, values: list[str]) -> exp.Expression:
    return exp.In(this=exp.column(column), expressions=[_literal(v) for v in values])


def _physical_tables(tree) -> list[str]:
    """SQL 引用的物理表名（排除 CTE 名）。"""
    cte_names = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    return [t.name for t in tree.find_all(exp.Table) if t.name not in cte_names]


def _model_tables(model: dict) -> tuple[set[str], set[str]]:
    fact_tables = {m.get("fact_table") for m in model.get("metrics", []) if isinstance(m, dict) and m.get("fact_table")}
    dim_tables = {d.get("table") for d in model.get("dimensions", []) if isinstance(d, dict) and d.get("table")}
    dim_tables |= {o.get("table") for o in model.get("objects", []) if isinstance(o, dict) and o.get("table")}
    return fact_tables, dim_tables


def enforce_scope(sql: str, user_id: int, config: dict, datasource: str | None = None) -> str:
    """按用户身份对 SQL 施加范围过滤。

    admin/management 直接返回原 SQL；business 按 scope_columns 声明下推谓词，
    无法安全过滤时抛 PermissionError（调用方应立即返回，不重试）。
    """
    from src import admin_auth

    user = admin_auth.get_user(user_id)
    if not user:
        raise PermissionError("用户不存在")
    if user.get("role") in ("admin", "management"):
        return sql
    if user.get("role") != "business":
        raise PermissionError(f"Unknown role: {user.get('role')}")

    from src.knowledge_retrieval import load_semantic_layer
    from src.semantic_model import fact_scope_columns
    from src.user_scopes import resolve_scope, expand_regions_to_stores

    model = load_semantic_layer(datasource=datasource)
    if not model or model.get("status") == "missing":
        raise PermissionError("语义模型缺失，无法为 business 角色安全过滤")
    fact_tables, dim_tables = _model_tables(model)
    scope = resolve_scope(user_id)
    if not scope["stores"] and not scope["regions"]:
        raise PermissionError("business role requires store_id or region scope")

    dialect = config.get("database", {}).get("db_type", "mysql")
    try:
        tree = parse_one(sql, read=dialect)
    except Exception as exc:
        raise PermissionError("Cannot safely apply row-level permission") from exc
    if not isinstance(tree, exp.Select):
        raise PermissionError("Only read-only queries can receive row permissions")

    tables = _physical_tables(tree)
    if not tables:
        raise PermissionError("Cannot safely apply row-level permission")
    # 引用了模型外未知表 → 无法验证范围，拒绝。
    for t in tables:
        if t not in fact_tables and t not in dim_tables:
            raise PermissionError(f"Table '{t}' is not in the semantic model; refusing for business role")

    # 每个事实表都必须有 scope_columns 声明。
    declarations: dict[str, dict[str, str]] = {}
    for t in tables:
        if t in fact_tables:
            decl = fact_scope_columns(model, t)
            if not decl:
                raise PermissionError(f"Fact table '{t}' has no scope_columns declaration; refusing for business role")
            declarations[t] = decl

    # LLM 路径只支持「范围列直接在事实表上」的事实；间接（经维度表）需治理路径。
    predicates: list[exp.Expression] = []
    for table, decl in declarations.items():
        store_col = decl.get("store")
        region_col = decl.get("region")
        if store_col and store_col.split(".")[0] == table:
            values = list(scope["stores"])
            if scope["regions"]:
                values += expand_regions_to_stores(scope["regions"], config, datasource)
            if not values:
                raise PermissionError(f"No scope values resolvable for fact table '{table}'")
            predicates.append(_in_predicate(store_col, sorted(set(values))))
        elif region_col and region_col.split(".")[0] == table:
            if not scope["regions"]:
                raise PermissionError(f"Fact table '{table}' requires region scope")
            predicates.append(_in_predicate(region_col, scope["regions"]))
        else:
            raise PermissionError(
                f"Scope columns for fact table '{table}' are not on the fact table; "
                "LLM path cannot filter safely"
            )

    if not declarations:
        # 只引用维度表（无事实表）：不含事实数据，放行。
        return sql
    if len(declarations) > 1:
        raise PermissionError("Multi-fact LLM SQL cannot be scope-filtered; use the governed path")

    predicate = predicates[0]
    for extra in predicates[1:]:
        predicate = predicate.and_(extra)
    existing = tree.args.get("where")
    if existing:
        tree.set("where", exp.Where(this=exp.and_(existing.this, predicate)))
    else:
        tree.set("where", exp.Where(this=predicate))
    return tree.sql(dialect=dialect)
