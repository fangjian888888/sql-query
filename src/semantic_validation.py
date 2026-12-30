"""Static governance checks for the semantic catalog; never mutates source data."""
from __future__ import annotations

from typing import Any
import re

_ALLOWED_CARDINALITIES = {"one_to_one", "one_to_many", "many_to_one", "many_to_many"}

# SQL 函数名（表达式校验时剥离 FUNC( 形式，避免误判为列引用）。
# 覆盖 MySQL/PG/Oracle 常用日期/字符串/聚合函数；未收录的新函数会导致误报，
# 可按需扩充（与 sql_policy 的函数白名单教训一致）。
# 多方言：合并三方言白名单（金仓→PG，达梦→Oracle），确保各方言函数都被覆盖。
from src.sql_dialect import MYSQL_FUNCTIONS, POSTGRES_FUNCTIONS, ORACLE_FUNCTIONS

_SQL_FUNCTION_NAMES = {
    "DATE_FORMAT", "DATE", "YEAR", "QUARTER", "MONTH", "WEEK", "DAY", "HOUR",
    "CONCAT", "CONCAT_WS", "SUBSTRING", "SUBSTR", "TRIM", "UPPER", "LOWER",
    "MAKEDATE", "MAKETIME", "DATE_ADD", "DATE_SUB", "DATEDIFF", "TIMESTAMPDIFF",
    "EXTRACT", "UNIX_TIMESTAMP", "FROM_UNIXTIME", "STR_TO_DATE", "LAST_DAY",
    "SUM", "COUNT", "AVG", "MIN", "MAX", "ROUND", "ABS", "CEIL", "FLOOR",
    "IFNULL", "NULLIF", "COALESCE", "IF", "CASE", "CAST", "GREATEST", "LEAST",
} | MYSQL_FUNCTIONS | POSTGRES_FUNCTIONS | ORACLE_FUNCTIONS

# 其他非列关键字（不作为列名校验）。
_SQL_KEYWORDS = {"AS", "AND", "OR", "NOT", "NULL", "WHEN", "THEN", "ELSE", "END"}


def _schema_tables(schema: Any) -> dict[str, set[str]]:
    """Normalize common read-only schema shapes into table -> columns."""
    if not isinstance(schema, dict):
        return {}
    tables = schema.get("tables", schema)
    if not isinstance(tables, dict):
        return {}
    normalized: dict[str, set[str]] = {}
    for table, value in tables.items():
        if isinstance(value, dict):
            columns = value.get("columns", value.get("fields", []))
        else:
            columns = value
        if isinstance(columns, dict):
            columns = columns.keys()
        if isinstance(columns, (list, tuple, set)):
            normalized[str(table)] = {str(column) for column in columns}
    return normalized


def validate_semantic_schema(model: dict[str, Any], schema: dict[str, Any]) -> list[dict[str, str]]:
    """Validate catalog table/column references against a read-only schema snapshot.

    This function deliberately does not infer missing columns or repair the model.
    An incomplete metadata snapshot is reported separately from a confirmed defect.
    """
    issues: list[dict[str, str]] = []
    tables = _schema_tables(schema)
    if not tables:
        return [{"code": "schema_snapshot_missing", "path": "schema", "message": "未提供可用的表字段快照，不能完成物理映射校验。"}]

    def check_column(reference: Any, path: str) -> None:
        if not isinstance(reference, str) or "." not in reference:
            issues.append({"code": "physical_reference_invalid", "path": path, "message": "物理字段必须使用 table.column 格式。"})
            return
        table, column = reference.split(".", 1)
        if table not in tables:
            issues.append({"code": "physical_table_missing", "path": path, "message": f"物理表 {table} 不存在于 schema 快照。"})
        elif column not in tables[table]:
            issues.append({"code": "physical_column_missing", "path": path, "message": f"物理字段 {reference} 不存在于 schema 快照。"})

    for index, metric in enumerate(model.get("metrics", [])):
        fact = metric.get("fact_table")
        path = f"metrics[{index}].fact_table"
        if not isinstance(fact, str) or fact not in tables:
            issues.append({"code": "physical_table_missing", "path": path, "message": f"指标事实表 {fact!r} 不存在于 schema 快照。"})
        expression = metric.get("expression")
        if isinstance(expression, str) and not expression.strip().upper().startswith("UNVERIFIED"):
            for table, column in re.findall(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b", expression):
                check_column(f"{table}.{column}", f"metrics[{index}].expression")

    for index, dimension in enumerate(model.get("dimensions", [])):
        column = dimension.get("column")
        table = dimension.get("table")
        if table not in tables:
            issues.append({"code": "physical_table_missing", "path": f"dimensions[{index}].table", "message": f"维度表 {table!r} 不存在于 schema 快照。"})
        elif isinstance(column, str) and "." in column:
            check_column(column, f"dimensions[{index}].column")
        elif isinstance(column, str) and column.strip():
            # A dimension may be a SQL expression (for example DATE_FORMAT).
            # Validate qualified references and simple unqualified identifiers
            # against its declared table without pretending the expression is a column.
            # String literals (format masks like '%Y-%m') are stripped first so
            # their characters are never mistaken for column identifiers.
            # SQL 函数名先剥离（否则 CONCAT/QUARTER/DATE 等会被误判为列，
            # 与 sql_policy 白名单误拦 golden SQL 是同类教训：不能靠穷举追函数）。
            without_literals = re.sub(r"'[^']*'", " ", column)
            without_functions = re.sub(
                r"\b(?:" + "|".join(_SQL_FUNCTION_NAMES) + r")\s*\(", "(",
                without_literals, flags=re.IGNORECASE,
            )
            refs = re.findall(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b", without_functions)
            if refs:
                for ref_table, ref_column in refs:
                    check_column(f"{ref_table}.{ref_column}", f"dimensions[{index}].column")
            else:
                identifiers = [token for token in re.findall(r"\b[A-Za-z_]\w*\b", without_functions) if token.upper() not in _SQL_KEYWORDS]
                for identifier in identifiers:
                    if identifier not in tables.get(table, set()):
                        issues.append({"code": "physical_column_missing", "path": f"dimensions[{index}].column", "message": f"维度表达式引用的字段 {table}.{identifier} 不存在。"})

    for index, relationship in enumerate(model.get("relationships", [])):
        for field in ("from", "to"):
            check_column(relationship.get(field), f"relationships[{index}].{field}")
    return issues


def validate_relationship_cardinality(
    model: dict[str, Any], schema: dict[str, Any], connection: Any, sample_limit: int = 1000
) -> list[dict[str, Any]]:
    """Read-only cardinality probe. Results describe this snapshot, not constraints."""
    tables = _schema_tables(schema)
    if sample_limit < 1:
        return [{"code": "invalid_sample_limit", "path": "sample_limit", "severity": "error"}]
    findings: list[dict[str, Any]] = []
    cursor = connection.cursor()
    try:
        for index, relationship in enumerate(model.get("relationships", [])):
            left, right = relationship.get("from"), relationship.get("to")
            if not isinstance(left, str) or not isinstance(right, str) or "." not in left or "." not in right:
                findings.append({"code": "relationship_reference_invalid", "index": index, "severity": "error"})
                continue
            lt, lc = left.split(".", 1); rt, rc = right.split(".", 1)
            if lt not in tables or rt not in tables or lc not in tables.get(lt, set()) or rc not in tables.get(rt, set()):
                findings.append({"code": "relationship_schema_unverified", "index": index, "severity": "error"})
                continue
            # Identifiers are accepted only after membership validation against the schema snapshot.
            q = lambda identifier: "`" + identifier.replace("`", "``") + "`"
            # 采样去偏：随机采样而非物理顺序 LIMIT，避免有序数据
            # 导致 distinct 统计有偏；右表按键域 distinct 采样。
            # 随机函数按驱动选择：MySQL/Oracle/达梦用 RAND()，PG/SQLite 用 RANDOM()。
            _mod = type(connection).__module__ or ""
            _rand = "RANDOM()" if ("sqlite3" in _mod or "psycopg" in _mod) else "RAND()"
            sub_l = f"(SELECT * FROM {q(lt)} ORDER BY {_rand} LIMIT {int(sample_limit)})"
            sub_r = f"(SELECT * FROM {q(rt)} ORDER BY {_rand} LIMIT {int(sample_limit)})"
            cursor.execute(f"SELECT COUNT(*) AS n, COUNT(DISTINCT {q(lc)}) AS d, COALESCE(SUM({q(lc)} IS NULL), 0) AS nulls FROM {sub_l}")
            lrow = cursor.fetchone(); cursor.execute(f"SELECT COUNT(*) AS n, COUNT(DISTINCT {q(rc)}) AS d, COALESCE(SUM({q(rc)} IS NULL), 0) AS nulls FROM {sub_r}")
            rrow = cursor.fetchone()
            def value(row: Any, key: str, position: int) -> int:
                return int(row.get(key, 0) or 0) if isinstance(row, dict) else int(row[position] or 0)
            left_n, left_d, left_null = value(lrow,"n",0), value(lrow,"d",1), value(lrow,"nulls",2)
            right_n, right_d, right_null = value(rrow,"n",0), value(rrow,"d",1), value(rrow,"nulls",2)
            declared = relationship.get("type")
            # Endpoint uniqueness translates to observed maximum relationship shape.
            # many_to_one means the from-side repeats (orders -> stores).
            left_unique, right_unique = left_n == left_d + left_null, right_n == right_d + right_null
            observed = "one_to_one" if left_unique and right_unique else "many_to_one" if right_unique else "one_to_many" if left_unique else "many_to_many"
            mismatch = declared != observed
            findings.append({"code": "cardinality_snapshot_mismatch" if mismatch else "cardinality_snapshot_matches",
                "index": index, "relationship": relationship.get("name"), "declared": declared,
                "observed": observed, "left_rows": left_n, "left_distinct": left_d, "left_nulls": left_null,
                "right_rows": right_n, "right_distinct": right_d, "right_nulls": right_null,
                "evidence": "snapshot_only", "severity": "warning" if mismatch else "info"})
    finally:
        cursor.close()
    return findings


def validate_semantic_model(model: dict[str, Any]) -> list[dict[str, str]]:
    """Return actionable catalog defects; no issues means structural completeness only."""
    issues: list[dict[str, str]] = []
    metrics = model.get("metrics", [])
    dimensions = model.get("dimensions", [])
    relationships = model.get("relationships", [])

    if model.get("status") != "approved":
        issues.append({"code": "model_not_approved", "path": "status", "message": "语义模型未审核批准，不应作为可信查询契约。"})
    model_datasource = model.get("datasource")
    if not model_datasource:
        issues.append({"code": "model_datasource_missing", "path": "datasource", "message": "语义模型必须声明唯一数据源。"})

    def duplicate_names(items: list[dict], section: str) -> None:
        seen: dict[str, int] = {}
        for index, item in enumerate(items):
            name = item.get("name")
            if not name:
                continue
            if name in seen:
                issues.append({"code": "duplicate_definition", "path": f"{section}[{index}].name", "message": f"{section} 中重复定义 {name}。"})
            seen[name] = index

    duplicate_names(metrics, "metrics")
    duplicate_names(dimensions, "dimensions")
    duplicate_names(relationships, "relationships")

    for index, metric in enumerate(metrics):
        name = str(metric.get("name", f"metrics[{index}]"))
        for field in ("datasource", "expression", "fact_table", "grain", "verification_status"):
            if not metric.get(field):
                issues.append({"code": "metric_contract_missing", "path": f"metrics[{index}].{field}", "message": f"指标 {name} 缺少 {field}。"})
        if metric.get("verification_status") != "approved":
            issues.append({"code": "metric_not_approved", "path": f"metrics[{index}].verification_status", "message": f"指标 {name} 尚未审核批准。"})
        if model_datasource and metric.get("datasource") != model_datasource:
            issues.append({"code": "catalog_source_mismatch", "path": f"metrics[{index}].datasource", "message": f"指标 {name} 不属于模型数据源 {model_datasource}。"})
        if isinstance(metric.get("expression"), str) and metric["expression"].strip().upper().startswith("UNVERIFIED"):
            issues.append({"code": "unresolved_expression", "path": f"metrics[{index}].expression", "message": f"指标 {name} 的表达式尚未确定。"})
        for field in ("allowed_dimensions", "default_filters"): 
            if field not in metric or not isinstance(metric.get(field), list):
                issues.append({"code": "metric_policy_missing", "path": f"metrics[{index}].{field}", "message": f"指标 {name} 缺少有效的 {field} 列表。"})
        allowed = metric.get("allowed_dimensions")
        if not isinstance(allowed, list) or not all(isinstance(d, str) for d in allowed):
            continue
        unknown_dimensions = set(allowed) - {d.get("name") for d in dimensions if d.get("datasource") == metric.get("datasource")}
        if unknown_dimensions:
            issues.append({"code": "unknown_allowed_dimension", "path": f"metrics[{index}].allowed_dimensions", "message": f"指标 {name} 引用了未定义维度：{', '.join(sorted(unknown_dimensions))}。"})

    for index, dimension in enumerate(dimensions):
        name = str(dimension.get("name", f"dimensions[{index}]"))
        for field in ("datasource", "column", "table"):
            if not dimension.get(field):
                issues.append({"code": "dimension_mapping_missing", "path": f"dimensions[{index}].{field}", "message": f"维度 {name} 缺少 {field}。"})
        if model_datasource and dimension.get("datasource") != model_datasource:
            issues.append({"code": "catalog_source_mismatch", "path": f"dimensions[{index}].datasource", "message": f"维度 {name} 不属于模型数据源 {model_datasource}。"})
        if dimension.get("column") and dimension.get("table") and isinstance(dimension["column"], str):
            column_table = dimension["column"].split(".", 1)[0]
            if "." in dimension["column"] and column_table != dimension["table"]:
                issues.append({"code": "dimension_table_mismatch", "path": f"dimensions[{index}].column", "message": f"维度 {name} 的列不属于声明表 {dimension['table']}。"})

    for index, relationship in enumerate(relationships):
        name = str(relationship.get("name", f"relationships[{index}]"))
        if relationship.get("type") not in _ALLOWED_CARDINALITIES:
            issues.append({"code": "relationship_cardinality_invalid", "path": f"relationships[{index}].type", "message": f"关系 {name} 缺少有效基数。"})
        for field in ("from", "to", "join_sql", "datasource"):
            if not relationship.get(field):
                issues.append({"code": "relationship_mapping_missing", "path": f"relationships[{index}].{field}", "message": f"关系 {name} 缺少 {field}。"})
        if model_datasource and relationship.get("datasource") != model_datasource:
            issues.append({"code": "catalog_source_mismatch", "path": f"relationships[{index}].datasource", "message": f"关系 {name} 不属于模型数据源 {model_datasource}。"})
        endpoints = [relationship.get("from"), relationship.get("to")]
        if all(isinstance(endpoint, str) and "." in endpoint for endpoint in endpoints):
            tables = [endpoint.split(".", 1)[0] for endpoint in endpoints]
            if tables[0] == tables[1]:
                issues.append({"code": "relationship_same_table", "path": f"relationships[{index}]", "message": f"关系 {name} 的两端属于同一张表。"})

    return issues
