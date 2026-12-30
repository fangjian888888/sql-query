"""SQL 执行前安全策略。

所有模型生成或内部构造的 SQL 都必须经过此模块校验。策略采用 fail-closed：
仅允许单条 SELECT/只读 CTE，解析失败、方言不支持或对象无法识别时拒绝执行。
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp


class SQLPolicyError(ValueError):
    """SQL 未通过执行策略。"""


# sqlglot 未识别、但目标方言确实内置且只读的函数白名单。
# 为何需要白名单：sqlglot 把未知函数（含 MySQL UDF）统一解析为 exp.Anonymous，
# 但合法内置函数 NOW()/DATEDIFF() 同样落在 Anonymous 里（实测 16 条常见 SQL
# 误伤 2 条），所以不能全局拒绝 Anonymous；而 Anonymous.this 又丢失了库名前缀，
# 无法靠“是否带 schema”区分 UDF。因此采用 fail-closed 白名单：名单外一律拒。
# sqlglot 不识别、需白名单放行的 MySQL 内置函数（均为纯函数：无副作用、不访问元数据、
# 不写库）。未知函数（含 MySQL UDF 如 sys_eval）仍被拒绝 —— fail-closed。
# 注：SUM/COUNT/AVG/DATE_ADD 等 sqlglot 已识别的函数不走 Anonymous 分支，无需在此列出。
KNOWN_BUILTIN_FUNCTIONS = frozenset({
    # 当前时间/日期
    "NOW", "CURDATE", "CURTIME", "UTC_DATE", "UTC_TIME", "UTC_TIMESTAMP",
    "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURRENT_USER",
    "SESSION_USER", "SYSTEM_USER", "LOCALTIME", "LOCALTIMESTAMP", "SYSDATE",
    # 日期计算/格式化
    "DATEDIFF", "TIMEDIFF", "TIME_TO_SEC", "TIME_TO_USEC",
    "MAKEDATE", "MAKETIME", "DATE_FORMAT", "STR_TO_DATE", "EXTRACT",
    "QUARTER", "YEARWEEK", "WEEK", "WEEKDAY", "WEEKOFYEAR",
    "DAYNAME", "MONTHNAME", "LAST_DAY", "ADDDATE", "SUBDATE",
    "ADDTIME", "SUBTIME", "FROM_DAYS", "TO_DAYS", "TO_SECONDS",
    "UNIX_TIMESTAMP", "FROM_UNIXTIME", "TIMESTAMPDIFF", "TIMESTAMPADD",
    "PERIOD_ADD", "PERIOD_DIFF", "SEC_TO_TIME", "CONVERT_TZ",
    # 字符串
    "CONCAT", "CONCAT_WS", "SUBSTRING", "SUBSTR", "MID", "LEFT", "RIGHT",
    "LPAD", "RPAD", "LTRIM", "RTRIM", "TRIM", "UPPER", "LOWER", "UCASE",
    "LCASE", "LENGTH", "CHAR_LENGTH", "CHARACTER_LENGTH", "REPLACE",
    "REVERSE", "REPEAT", "SPACE", "LOCATE", "INSTR", "POSITION", "ELT",
    "FIELD", "FIND_IN_SET", "FORMAT", "SUBSTRING_INDEX", "STRCMP",
    "ORD", "ASCII", "BIN", "OCT", "HEX", "UNHEX", "CONV",
    # 数学
    "ABS", "CEIL", "CEILING", "FLOOR", "ROUND", "TRUNCATE", "MOD", "POW",
    "POWER", "SQRT", "EXP", "LN", "LOG", "LOG2", "LOG10", "SIGN", "PI",
    "GREATEST", "LEAST", "CRC32",
    # 条件/类型/其他
    "IFNULL", "NULLIF", "COALESCE", "IF",
    "UUID", "UUID_SHORT", "RAND", "RANDOM", "VERSION", "DATABASE", "SCHEMA",
    "USER", "LAST_INSERT_ID", "ROW_COUNT", "CONNECTION_ID",
})


@dataclass(frozen=True)
class SQLPolicy:
    dialect: str
    max_rows: int = 1000
    allowed_tables: frozenset[str] | None = None


def _dialect(config: dict) -> str:
    db_type = config.get("database", {}).get("db_type", "mysql").lower()
    # 方言映射委托 sql_dialect（金仓→postgres，达梦→oracle）
    from src.sql_dialect import get_sqlglot_dialect
    try:
        return get_sqlglot_dialect(db_type)
    except ValueError as exc:
        raise SQLPolicyError(f"Unsupported SQL dialect: {db_type}") from exc


def validate_readonly_sql(sql: str, config: dict) -> str:
    """校验单条只读 SELECT；返回规范化 SQL，失败时抛 SQLPolicyError。"""
    if not isinstance(sql, str) or not sql.strip():
        raise SQLPolicyError("SQL must be a non-empty string")

    dialect = _dialect(config)
    # 函数白名单按方言隔离（金仓→PG 函数，达梦→Oracle 函数）
    from src.sql_dialect import get_builtin_functions
    _db_type = config.get("database", {}).get("db_type", "mysql").lower()
    allowed_funcs = get_builtin_functions(_db_type)
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except Exception as exc:  # parser errors are security failures
        raise SQLPolicyError("SQL could not be parsed safely") from exc

    if len(statements) != 1 or statements[0] is None:
        raise SQLPolicyError("Exactly one SQL statement is allowed")

    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise SQLPolicyError("Only read-only SELECT queries are allowed")

    if tree.find(exp.Command) is not None:
        raise SQLPolicyError("Unsupported command in query")

    # Reject SELECT ... INTO, locking clauses, and side-effecting functions.
    # Functions are checked by normalized SQLGlot names to cover dialect aliases.
    if tree.find(exp.Into) is not None:
        raise SQLPolicyError("SELECT INTO is not allowed")
    if tree.find(exp.Lock) is not None:
        raise SQLPolicyError("Locking reads are not allowed")
    if tree.find(exp.DDL) is not None or tree.find(exp.DML) is not None:
        raise SQLPolicyError("Data modification is not allowed")
    forbidden_functions = {"SLEEP", "BENCHMARK", "LOAD_FILE", "PG_SLEEP", "PG_READ_FILE", "PG_READ_BINARY_FILE", "DUMPFILE", "INTO_OUTFILE"}
    for function in tree.find_all(exp.Func):
        names = {function.sql_name().upper(), function.name.upper()}
        if names & forbidden_functions:
            raise SQLPolicyError(f"Function {sorted(names & forbidden_functions)[0]} is not allowed")

    # 未知函数（含 MySQL UDF，如 sys_eval / sys_exec）一律拒绝：
    # 黑名单只能枚举已知危险项，白名单才能覆盖未知 UDF。
    for function in tree.find_all(exp.Anonymous):
        name = (function.name or "").upper()
        if name in forbidden_functions:
            raise SQLPolicyError(f"Function {name} is not allowed")
        if name not in allowed_funcs:
            raise SQLPolicyError(f"Unknown function {name} is not allowed")

    if config.get("datasource_name"):
        allowed = config.get("allowed_tables")
        if allowed is not None:  # 只在 allowed_tables 设置时才检查
            allowed = set(allowed)
            tables = list(tree.find_all(exp.Table))
            if not tables or any(
                not isinstance(t.this, exp.Identifier) or t.db or t.catalog or t.name not in allowed
                for t in tables
            ):
                raise SQLPolicyError("外部查询仅允许直接引用已授权的表")

    # 默认数据源（无 datasource_name）：拒绝引用其它库的表。
    # 否则 root 账号 + 无白名单下 LLM 一句「看看有哪些用户」就能读 mysql.user /
    # information_schema（审计实测通过）。结构性兜底：只允许当前库名前缀或无前缀；
    # 显式跨库仍走下方 cross_database 分支。
    if not config.get("datasource_name") and not config.get("cross_database"):
        current_db = (config.get("database") or {}).get("database")
        for table in tree.find_all(exp.Table):
            if (table.db or table.catalog) and table.db != current_db:
                raise SQLPolicyError(
                    f"默认数据源不允许跨库引用: {table.db or table.catalog}.{table.name}"
                )

    # 跨库查询：允许受控的库名前缀（cross_database=True 时）
    # 泛化：库名必须在允许的 datasource 列表中（数据驱动，不写死）
    if config.get("cross_database"):
        allowed_databases = set(config.get("allowed_databases", []))
        if allowed_databases:
            for table in tree.find_all(exp.Table):
                if table.db and table.db not in allowed_databases:
                    raise SQLPolicyError(f"跨库查询引用了未授权的数据库: {table.db}")

    return tree.sql(dialect=dialect)


def aggregate_clamped(sql: str, config: dict, max_rows: int = 1000) -> bool:
    """聚合查询会被行数上限截断 → 结果是部分合计，响应层需提示用户（数字偏小）。

    非聚合查询被截断是正常分页语义，不提示。
    """
    try:
        tree = sqlglot.parse_one(validate_readonly_sql(sql, config), read=_dialect(config))
    except Exception:
        return False
    limit = tree.args.get("limit")
    if limit is None:
        clamped = True
    else:
        try:
            clamped = int(limit.expression.this) > max_rows
        except (AttributeError, TypeError, ValueError):
            clamped = False
    return clamped and tree.find(exp.AggFunc) is not None


def enforce_row_limit(sql: str, config: dict, max_rows: int = 1000) -> str:
    """对顶层查询添加/收紧 LIMIT，防止无限制结果集。"""
    safe_sql = validate_readonly_sql(sql, config)
    dialect = _dialect(config)
    tree = sqlglot.parse_one(safe_sql, read=dialect)
    limit = tree.args.get("limit")
    if limit is None:
        tree = tree.limit(max_rows)
    else:
        try:
            requested = int(limit.expression.this)
        except (AttributeError, TypeError, ValueError):
            raise SQLPolicyError("LIMIT must be a non-negative integer")
        if requested < 0:
            raise SQLPolicyError("LIMIT must be non-negative")
        if requested > max_rows:
            tree = tree.limit(max_rows)
    offset = tree.args.get("offset")
    if offset is not None:
        if limit is None:
            raise SQLPolicyError("OFFSET requires an explicit bounded LIMIT")
        try:
            offset_value = int(offset.expression.this)
        except (AttributeError, TypeError, ValueError):
            raise SQLPolicyError("OFFSET must be a non-negative integer")
        if offset_value < 0:
            raise SQLPolicyError("OFFSET must be a non-negative integer")
        # 深分页会迫使数据库扫描 offset+limit 行，上限与行数上限对齐
        if offset_value >= max_rows:
            raise SQLPolicyError(f"OFFSET must be smaller than the row limit ({max_rows})")
    return tree.sql(dialect=dialect)
