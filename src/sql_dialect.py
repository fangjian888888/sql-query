"""SQL 方言抽象层（国产数据库接入：Oracle / 金仓 / 达梦）。

集中管理方言差异，避免散落在 db.py / sql_policy.py / sql_generation.py 各处。

方言复用策略（关键决策）：
    - 金仓 KingbaseES：基于 PG 内核 → 复用 postgres 方言 + psycopg2 驱动
    - 达梦 DM8：兼容 Oracle 语法 → 复用 oracle 方言 + dmPython 驱动
    - Oracle：oracledb thin 模式（pip 即装，免客户端）

sqlglot 30.41 原生支持 oracle/postgres，无 kingbase/dameng——
复用现有方言把改造成本从"新增 3 个方言"降到"映射 2 个别名"。

用法：
    from src.sql_dialect import get_dialect
    dialect = get_dialect("kingbase")   # → KingbaseDialect（sqlglot=postgres）
    conn = dialect.connect(db_config)
"""
from __future__ import annotations

# 支持的数据库类型 → sqlglot 方言名映射
# 金仓复用 postgres（PG 内核），达梦复用 oracle（Oracle 兼容）
DIALECT_MAP: dict[str, str] = {
    "mysql": "mysql",
    "postgres": "postgres",
    "postgresql": "postgres",
    "oracle": "oracle",
    "kingbase": "postgres",   # 金仓基于 PG 内核
    "dameng": "oracle",       # 达梦兼容 Oracle 语法
}

# 各数据库的默认端口
DEFAULT_PORTS: dict[str, int] = {
    "mysql": 3306,
    "postgres": 5432,
    "oracle": 1521,
    "kingbase": 54321,
    "dameng": 5236,
}

# 方言显示名（LLM 提示词用，人类可读）
DIALECT_DISPLAY: dict[str, str] = {
    "mysql": "MySQL",
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "oracle": "Oracle",
    "kingbase": "KingbaseES（PostgreSQL 兼容）",
    "dameng": "DM8（Oracle 兼容）",
}


def get_dialect_display(db_type: str) -> str:
    """返回方言的显示名（LLM 提示词用）。"""
    key = (db_type or "mysql").lower()
    return DIALECT_DISPLAY.get(key, "MySQL")


def get_sqlglot_dialect(db_type: str) -> str:
    """返回 sqlglot 解析用的方言名（金仓→postgres，达梦→oracle）。"""
    key = (db_type or "mysql").lower()
    if key not in DIALECT_MAP:
        raise ValueError(f"不支持的 db_type: {db_type}（支持 {sorted(DIALECT_MAP)}）")
    return DIALECT_MAP[key]


# ---------------------------------------------------------------------------
# 函数白名单（按方言隔离，避免 MySQL 函数混入 Oracle）
# ---------------------------------------------------------------------------

# MySQL 内置只读函数（沿用 sql_policy.KNOWN_BUILTIN_FUNCTIONS）
MYSQL_FUNCTIONS = frozenset({
    "NOW", "CURDATE", "CURTIME", "UTC_DATE", "UTC_TIME", "UTC_TIMESTAMP",
    "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURRENT_USER",
    "SESSION_USER", "SYSTEM_USER", "LOCALTIME", "LOCALTIMESTAMP", "SYSDATE",
    "DATEDIFF", "TIMEDIFF", "TIME_TO_SEC", "TIME_TO_USEC",
    "MAKEDATE", "MAKETIME", "DATE_FORMAT", "STR_TO_DATE", "EXTRACT",
    "QUARTER", "YEARWEEK", "WEEK", "WEEKDAY", "WEEKOFYEAR",
    "DAYNAME", "MONTHNAME", "LAST_DAY", "ADDDATE", "SUBDATE",
    "ADDTIME", "SUBTIME", "FROM_DAYS", "TO_DAYS", "TO_SECONDS",
    "UNIX_TIMESTAMP", "FROM_UNIXTIME", "TIMESTAMPDIFF", "TIMESTAMPADD",
    "PERIOD_ADD", "PERIOD_DIFF", "SEC_TO_TIME", "CONVERT_TZ",
    "CONCAT", "CONCAT_WS", "SUBSTRING", "SUBSTR", "MID", "LEFT", "RIGHT",
    "LPAD", "RPAD", "LTRIM", "RTRIM", "TRIM", "UPPER", "LOWER", "UCASE",
    "LCASE", "LENGTH", "CHAR_LENGTH", "CHARACTER_LENGTH", "REPLACE",
    "REVERSE", "REPEAT", "SPACE", "LOCATE", "INSTR", "POSITION", "ELT",
    "FIELD", "FIND_IN_SET", "FORMAT", "SUBSTRING_INDEX", "STRCMP",
    "ORD", "ASCII", "BIN", "OCT", "HEX", "UNHEX", "CONV",
    "ABS", "CEIL", "CEILING", "FLOOR", "ROUND", "TRUNCATE", "MOD", "POW",
    "POWER", "SQRT", "EXP", "LN", "LOG", "LOG2", "LOG10", "SIGN", "PI",
    "GREATEST", "LEAST", "CRC32",
    "IFNULL", "NULLIF", "COALESCE", "IF",
    "UUID", "UUID_SHORT", "RAND", "RANDOM", "VERSION", "DATABASE", "SCHEMA",
    "USER", "LAST_INSERT_ID", "ROW_COUNT", "CONNECTION_ID",
})

# PostgreSQL / 金仓 内置只读函数
POSTGRES_FUNCTIONS = frozenset({
    "NOW", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP",
    "CURRENT_USER", "SESSION_USER", "LOCALTIME", "LOCALTIMESTAMP",
    "DATE_PART", "DATE_TRUNC", "EXTRACT", "AGE",
    "TO_CHAR", "TO_DATE", "TO_TIMESTAMP", "TO_NUMBER",
    "MAKE_DATE", "MAKE_TIME", "MAKE_TIMESTAMP", "MAKE_INTERVAL",
    "JUSTIFY_DAYS", "JUSTIFY_HOURS", "JUSTIFY_INTERVAL",
    "CONCAT", "CONCAT_WS", "SUBSTRING", "SUBSTR", "LEFT", "RIGHT",
    "LPAD", "RPAD", "LTRIM", "RTRIM", "TRIM", "BTRIM", "UPPER", "LOWER",
    "LENGTH", "CHAR_LENGTH", "CHARACTER_LENGTH", "REPLACE", "REVERSE",
    "POSITION", "STRPOS", "OVERLAY", "SUBSTRING_INDEX",
    "ABS", "CEIL", "CEILING", "FLOOR", "ROUND", "TRUNC", "MOD",
    "POWER", "SQRT", "EXP", "LN", "LOG", "SIGN", "PI",
    "GREATEST", "LEAST",
    "COALESCE", "NULLIF", "GREATEST", "LEAST",
    "RANDOM", "VERSION", "CURRENT_DATABASE", "CURRENT_SCHEMA",
    "FORMAT", "INITCAP", "MD5", "SHA256",
})

# Oracle / 达梦 内置只读函数
ORACLE_FUNCTIONS = frozenset({
    "SYSDATE", "SYSTIMESTAMP", "CURRENT_DATE", "CURRENT_TIMESTAMP",
    "LOCALTIMESTAMP", "DBTIMEZONE", "SESSIONTIMEZONE",
    "TO_CHAR", "TO_DATE", "TO_TIMESTAMP", "TO_NUMBER", "TO_DSINTERVAL",
    "TRUNC", "ROUND", "MONTHS_BETWEEN", "ADD_MONTHS", "NEXT_DAY",
    "LAST_DAY", "NEW_TIME", "NUMTODSINTERVAL", "NUMTOYMINTERVAL",
    "EXTRACT", "ALTER_SESSION",
    "CONCAT", "SUBSTR", "INSTR", "LENGTH", "LENGTHB", "UPPER", "LOWER",
    "INITCAP", "LPAD", "RPAD", "LTRIM", "RTRIM", "TRIM", "REPLACE",
    "TRANSLATE", "REVERSE", "NLS_UPPER", "NLS_LOWER",
    "ABS", "CEIL", "FLOOR", "MOD", "POWER", "SQRT", "EXP", "LN", "LOG",
    "SIGN", "TRUNC", "ROUND",
    "COALESCE", "NVL", "NVL2", "NULLIF", "COALESCE", "DECODE",
    "GREATEST", "LEAST", "ORA_HASH", "STANDARD_HASH",
    "SYS_CONTEXT", "USERENV", "UID", "USER", "SYS_GUID",
    "ROWNUM", "ROWID", "LEVEL",  # 伪列（只读）
})

# 各 db_type → 函数白名单
FUNCTION_WHITELIST: dict[str, frozenset] = {
    "mysql": MYSQL_FUNCTIONS,
    "postgres": POSTGRES_FUNCTIONS,
    "postgresql": POSTGRES_FUNCTIONS,
    "oracle": ORACLE_FUNCTIONS,
    "kingbase": POSTGRES_FUNCTIONS,   # 金仓复用 PG
    "dameng": ORACLE_FUNCTIONS,       # 达梦复用 Oracle
}


def get_builtin_functions(db_type: str) -> frozenset:
    """返回指定方言的内置只读函数白名单。"""
    key = (db_type or "mysql").lower()
    if key not in FUNCTION_WHITELIST:
        raise ValueError(f"不支持的 db_type: {db_type}")
    return FUNCTION_WHITELIST[key]


# ---------------------------------------------------------------------------
# 时间维度表达式（按方言生成，避免硬编码 MySQL DATE_FORMAT）
# ---------------------------------------------------------------------------

def time_dim_expr(db_type: str, dim: str, column: str) -> str:
    """返回指定方言的时间维度表达式。

    Args:
        db_type: 数据库类型
        dim: 维度名（month/week/quarter/day）
        column: 日期列名（如 order_date）

    Returns:
        方言对应的 SQL 表达式
    """
    key = (db_type or "mysql").lower()
    if key in ("mysql",):
        return {
            "month": f"DATE_FORMAT({column}, '%Y-%m')",
            "week": f"DATE_FORMAT({column}, '%x-W%v')",
            "quarter": f"CONCAT(YEAR({column}), '-Q', QUARTER({column}))",
            "day": f"DATE({column})",
        }[dim]
    if key in ("postgres", "postgresql", "kingbase"):
        return {
            "month": f"TO_CHAR({column}, 'YYYY-MM')",
            "week": f"TO_CHAR({column}, 'IYYY-IW')",
            "quarter": f"TO_CHAR({column}, 'YYYY') || '-Q' || EXTRACT(QUARTER FROM {column})",
            "day": f"({column}::date)",
        }[dim]
    if key in ("oracle", "dameng"):
        return {
            "month": f"TO_CHAR({column}, 'YYYY-MM')",
            "week": f"TO_CHAR({column}, 'IYYY-IW')",
            "quarter": f"TO_CHAR({column}, 'YYYY') || '-Q' || TO_CHAR({column}, 'Q')",
            "day": f"TRUNC({column})",
        }[dim]
    raise ValueError(f"不支持的 db_type: {db_type}")


# ---------------------------------------------------------------------------
# schema 发现 / 外键发现 SQL（按方言）
# ---------------------------------------------------------------------------

def schema_queries(db_type: str, database: str) -> tuple[str, str]:
    """返回 (表查询 SQL, 列查询 SQL)。

    MySQL/PG 用 %s 占位符（参数化）；Oracle/达梦用 :1 占位符（oracledb/dmPython）。
    """
    key = (db_type or "mysql").lower()
    if key == "mysql":
        return (
            "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME",
            "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_COMMENT "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s "
            "ORDER BY TABLE_NAME, ORDINAL_POSITION",
        ), (database,)
    if key in ("postgres", "postgresql", "kingbase"):
        return (
            "SELECT c.relname, obj_description(c.oid, 'pg_class') "
            "FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
            "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname",
            "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), "
            "col_description(c.oid, a.attnum) "
            "FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
            "JOIN pg_attribute a ON a.attrelid = c.oid "
            "WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 "
            "ORDER BY c.relname, a.attnum",
        ), ()
    if key in ("oracle", "dameng"):
        # Oracle/达梦：ALL_TABLES / ALL_TAB_COLUMNS / ALL_COL_COMMENTS
        owner = database.upper() if database else None
        tables_sql = (
            "SELECT t.TABLE_NAME, c.COMMENTS "
            "FROM ALL_TABLES t LEFT JOIN ALL_TAB_COMMENTS c "
            "ON t.OWNER = c.OWNER AND t.TABLE_NAME = c.TABLE_NAME "
            "WHERE t.OWNER = :1 ORDER BY t.TABLE_NAME"
        )
        columns_sql = (
            "SELECT col.TABLE_NAME, col.COLUMN_NAME, col.DATA_TYPE, com.COMMENTS "
            "FROM ALL_TAB_COLUMNS col "
            "LEFT JOIN ALL_COL_COMMENTS com "
            "ON col.OWNER = com.OWNER AND col.TABLE_NAME = com.TABLE_NAME "
            "AND col.COLUMN_NAME = com.COLUMN_NAME "
            "WHERE col.OWNER = :1 ORDER BY col.TABLE_NAME, col.COLUMN_ID"
        )
        return (tables_sql, columns_sql), (owner,)
    raise ValueError(f"不支持的 db_type: {db_type}")


def foreign_key_query(db_type: str) -> tuple[str, tuple]:
    """返回外键发现 SQL + 参数。"""
    key = (db_type or "mysql").lower()
    if key == "mysql":
        return (
            "SELECT kcu.CONSTRAINT_NAME, kcu.TABLE_NAME, kcu.COLUMN_NAME, "
            "kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME "
            "FROM information_schema.KEY_COLUMN_USAGE kcu "
            "WHERE kcu.TABLE_SCHEMA = %s AND kcu.REFERENCED_TABLE_NAME IS NOT NULL",
            None,  # 参数由调用方填 database
        )
    if key in ("postgres", "postgresql", "kingbase"):
        return (
            "SELECT con.conname, c.relname, a.attname, frel.relname, fa.attname "
            "FROM pg_constraint con "
            "JOIN pg_class c ON c.oid = con.conrelid "
            "JOIN pg_class frel ON frel.oid = con.confrelid "
            "JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = ANY(con.conkey) "
            "JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = ANY(con.confkey) "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE con.contype = 'f' AND n.nspname = 'public'",
            (),
        )
    if key in ("oracle", "dameng"):
        # Oracle/达梦：ALL_CONSTRAINTS / ALL_CONS_COLUMNS
        return (
            "SELECT ac.CONSTRAINT_NAME, ac.TABLE_NAME, acc.COLUMN_NAME, "
            "ac.R_TABLE_NAME, acc.R_COLUMN_NAME "
            "FROM ALL_CONSTRAINTS ac "
            "JOIN ALL_CONS_COLUMNS acc ON ac.OWNER = acc.OWNER "
            "AND ac.CONSTRAINT_NAME = acc.CONSTRAINT_NAME "
            "JOIN ALL_CONSTRAINTS rc ON ac.R_OWNER = rc.OWNER "
            "AND ac.R_CONSTRAINT_NAME = rc.CONSTRAINT_NAME "
            "WHERE ac.CONSTRAINT_TYPE = 'R' AND ac.OWNER = :1",
            None,  # 参数由调用方填 owner
        )
    raise ValueError(f"不支持的 db_type: {db_type}")


# ---------------------------------------------------------------------------
# 驱动连接（按方言）
# ---------------------------------------------------------------------------

def connect(db_type: str, db: dict, cursor_class=None, tuple_cursor: bool = False):
    """按方言建立数据库连接。

    Args:
        db_type: 数据库类型
        db: 数据源配置（host/port/user/password/database）
        cursor_class: 游标类（None 时按方言默认）
        tuple_cursor: True 时取元组游标

    Returns:
        数据库连接
    """
    key = (db_type or "mysql").lower()

    if key == "mysql":
        import pymysql
        if cursor_class is None:
            cursor_class = pymysql.cursors.Cursor if tuple_cursor else pymysql.cursors.DictCursor
        return pymysql.connect(
            host=db["host"], port=db["port"], user=db["user"],
            password=db["password"], database=db["database"],
            charset=db.get("charset", "utf8mb4"),
            cursorclass=cursor_class,
            connect_timeout=int(db.get("connect_timeout", 5)),
            read_timeout=int(db.get("read_timeout", 30)),
            write_timeout=int(db.get("write_timeout", 5)),
        )

    if key in ("postgres", "postgresql", "kingbase"):
        try:
            import psycopg2
            from psycopg2.extras import RealDictCursor
        except ImportError:
            raise ImportError(
                f"{db_type} 支持需要 psycopg2：pip3 install psycopg2-binary"
            )
        if cursor_class is None:
            cursor_class = psycopg2.extensions.cursor if tuple_cursor else RealDictCursor
        return psycopg2.connect(
            host=db["host"], port=db["port"], user=db["user"],
            password=db["password"], dbname=db["database"],
            connect_timeout=int(db.get("connect_timeout", 5)),
            # 本系统只读：default_transaction_read_only 无条件开启（旧逻辑挂在 revision 条件上）。
            options=f"-c statement_timeout={int(db.get('statement_timeout_ms', 30000))}"
                    " -c default_transaction_read_only=on"
                    + (" -c search_path=public" if db.get("revision") else ""),
            cursor_factory=cursor_class,
        )

    if key == "oracle":
        try:
            import oracledb
        except ImportError:
            raise ImportError(
                "Oracle 支持需要 oracledb：pip3 install oracledb"
            )
        # thin 模式（免 Oracle Client）；dsn 用 host:port/service_name
        dsn = oracledb.makedsn(db["host"], int(db["port"]), service_name=db.get("database") or db.get("service_name", "ORCL"))
        return oracledb.connect(
            user=db["user"], password=db["password"], dsn=dsn,
            # call_timeout（毫秒）：旧默认 0 = 永不超时，请求线程可无限挂起
            call_timeout=int(db.get("statement_timeout_ms", 30000)),
        )

    if key == "dameng":
        try:
            import dmPython
        except ImportError:
            raise ImportError(
                "达梦支持需要 dmPython：pip3 install dmPython（需达梦客户端库，"
                "官方渠道下载：https://eco.dameng.com/download/）"
            )
        # dmPython 接口与 DB-API 2.0 兼容
        # shortcut: 达梦驱动无文档化的语句超时参数，暂无服务端超时；确认驱动版本后补
        return dmPython.connect(
            user=db["user"], password=db["password"],
            server=db["host"], port=int(db["port"]),
        )

    raise ValueError(f"不支持的 db_type: {db_type}（支持 {sorted(DIALECT_MAP)}）")


def dict_cursor_class(db_type: str):
    """返回方言的字典游标类（供执行层使用）。"""
    key = (db_type or "mysql").lower()
    if key == "mysql":
        import pymysql
        return pymysql.cursors.DictCursor
    if key in ("postgres", "postgresql", "kingbase"):
        from psycopg2.extras import RealDictCursor
        return RealDictCursor
    if key in ("oracle", "dameng"):
        # oracledb/dmPython 默认游标返回元组，需包装为字典
        # 这里返回 None，由调用方用 _row_to_dict 处理
        return None
    raise ValueError(f"不支持的 db_type: {db_type}")
