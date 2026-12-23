"""数据库抽象层（P2-1 连接器广度）。

支持 MySQL / PostgreSQL（可扩展）。
对标 WrenAI/ThoughtSpot 的多连接器能力（轻量版：先支持 MySQL + PostgreSQL）。

用法：
    from src.db import get_connection
    conn = get_connection(config)  # 根据 db_type 自动选择 MySQL/PostgreSQL
"""
from __future__ import annotations

import pymysql


def get_connection(config: dict, cursor_class=None, tuple_cursor: bool = False):
    """获取数据库连接（根据 db_type 自动选择）。

    Args:
        config: 配置 dict（含 database 段）
        cursor_class: 游标类（如 pymysql.cursors.DictCursor）
        tuple_cursor: True 时取元组游标（供 information_schema 按位置解包）；
            默认 False 取字典游标。游标类选择下沉到本函数，调用方无需自行
            import 驱动，避免在缺少可选驱动（如 psycopg2）时提前报错。

    Returns:
        数据库连接

    config.yaml 示例：
        database:
          db_type: mysql        # mysql / postgres
          host: localhost
          port: 3306
          ...
    """
    db = config["database"]
    db_type = db.get("db_type", "mysql")

    if db_type == "mysql":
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
    elif db_type == "postgres":
        try:
            import psycopg2
            from psycopg2.extras import RealDictCursor
        except ImportError:
            raise ImportError(
                "PostgreSQL 支持需要 psycopg2：pip3 install psycopg2-binary"
            )
        if cursor_class is None:
            cursor_class = psycopg2.extensions.cursor if tuple_cursor else RealDictCursor
        return psycopg2.connect(
            host=db["host"], port=db["port"], user=db["user"],
            password=db["password"], dbname=db["database"],
            connect_timeout=int(db.get("connect_timeout", 5)),
            options=f"-c statement_timeout={int(db.get('statement_timeout_ms', 30000))}"
                    + (" -c search_path=public -c default_transaction_read_only=on" if db.get("revision") else ""),
            cursor_factory=cursor_class,
        )
    else:
        # 国产数据库（Oracle / 金仓 / 达梦）：委托方言抽象层
        # 金仓复用 postgres（PG 内核），达梦/Oracle 复用 oracle 方言
        from src.sql_dialect import connect as dialect_connect
        return dialect_connect(db_type, db, cursor_class=cursor_class, tuple_cursor=tuple_cursor)


def get_tuple_connection(config: dict):
    """获取返回元组行的连接，供 information_schema 按位置解包使用。

    get_connection 默认使用 DictCursor / RealDictCursor，fetchall() 返回 dict；
    对 dict 执行 `for a, b in rows` 解包得到的是**键名字符串**而不是值，会让表
    结构退化成 'TABLE_NAME' / 'COLUMN_NAME' 之类的占位符。凡需要按位置解包的
    地方都必须用本函数。

    游标类的具体选择由 get_connection(tuple_cursor=True) 完成，本函数只负责
    方言校验与转发，因此不会在缺少可选驱动时提前报错。
    """
    db_type = config["database"].get("db_type", "mysql")
    if db_type not in ("mysql", "postgres", "oracle", "kingbase", "dameng"):
        # fail-closed：未知方言不得静默走 MySQL 分支
        raise ValueError(f"不支持的 db_type: {db_type}（支持 mysql / postgres / oracle / kingbase / dameng）")
    return get_connection(config, tuple_cursor=True)


def _pair_rows(rows):
    """把 (name, comment) 行统一成 dict，兼容元组游标与字典游标。

    直接 `for name, comment in rows` 在 rows 为 dict 列表时解包得到的是键名，
    会让表注释映射退化成占位符，因此统一走本函数。
    """
    out: dict[str, str] = {}
    for row in rows:
        values = tuple(row.values()) if isinstance(row, dict) else tuple(row)
        if len(values) >= 2:
            out[values[0]] = values[1] or ""
        elif len(values) == 1:
            out[values[0]] = ""
    return out


def fetch_schema_rows(config: dict, allowed_tables: list[str] | None = None):
    """读取数据库 schema，返回 (表注释映射, 列行列表)。

    MySQL 与 PostgreSQL 共用此入口，避免各处自行实现导致行为分叉
    （历史上 db.get_table_structure_text 与 vector_store.get_table_structure_by_table
    各写一份，前者因游标类型用错而失效）。

    列行统一为 (table_name, column_name, column_type, column_comment) 四元组。

    Args:
        config: 完整配置
        allowed_tables: 非 None 时只保留这些表（外部数据源授权范围）

    Returns:
        (tables, columns)
        tables:  {table_name: table_comment}
        columns: [(table_name, column_name, column_type, column_comment), ...]
    """
    db = config["database"]
    db_type = db.get("db_type", "mysql")
    conn = get_tuple_connection(config)
    try:
        with conn.cursor() as cur:
            if db_type in ("postgres", "kingbase"):
                # PostgreSQL / 金仓（PG 内核，复用 pg_class/pg_attribute）
                cur.execute(
                    "SELECT c.relname, obj_description(c.oid, 'pg_class') "
                    "FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname"
                )
                tables = _pair_rows(cur.fetchall())
                cur.execute(
                    "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), "
                    "col_description(c.oid, a.attnum) "
                    "FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
                    "JOIN pg_attribute a ON a.attrelid = c.oid "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 "
                    "ORDER BY c.relname, a.attnum"
                )
            elif db_type in ("oracle", "dameng"):
                # Oracle / 达梦（ALL_TABLES / ALL_TAB_COLUMNS，Oracle 兼容）
                from src.sql_dialect import schema_queries
                (tables_sql, columns_sql), params = schema_queries(db_type, db.get("database", ""))
                cur.execute(tables_sql, params)
                tables = _pair_rows(cur.fetchall())
                cur.execute(columns_sql, params)
            else:
                # MySQL
                cur.execute(
                    "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME",
                    (db["database"],),
                )
                tables = _pair_rows(cur.fetchall())
                cur.execute(
                    "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_COMMENT "
                    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s "
                    "ORDER BY TABLE_NAME, ORDINAL_POSITION",
                    (db["database"],),
                )
            columns = []
            for row in cur.fetchall():
                values = tuple(row.values()) if isinstance(row, dict) else tuple(row)
                columns.append(values if len(values) == 4 else (*values, ""))
    finally:
        conn.close()

    if allowed_tables is not None:
        columns = [row for row in columns if row[0] in allowed_tables]
    return tables, columns


def fetch_declared_foreign_keys(config: dict) -> list[dict[str, str]]:
    """读取数据库声明的外键约束（关系发现的最可信来源）。

    MySQL 生产库普遍不建 FK（性能考虑），此时返回空列表，
    调用方应回退到命名推断 + 数据验证。

    Returns:
        [{from_table, from_column, to_table, to_column, constraint_name}]
    """
    db = config.get("database", config)
    if not isinstance(db, dict):
        return []
    db_type = db.get("db_type", "mysql")
    conn = get_tuple_connection({"database": db})
    try:
        with conn.cursor() as cur:
            if db_type in ("postgres", "kingbase"):
                # PostgreSQL / 金仓（pg_constraint）
                cur.execute(
                    "SELECT con.conname, c.relname, a.attname, frel.relname, fa.attname "
                    "FROM pg_constraint con "
                    "JOIN pg_class c ON c.oid = con.conrelid "
                    "JOIN pg_class frel ON frel.oid = con.confrelid "
                    "JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = ANY(con.conkey) "
                    "JOIN pg_attribute fa ON fa.attrelid = con.confrelid AND fa.attnum = ANY(con.confkey) "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE con.contype = 'f' AND n.nspname = 'public'"
                )
            elif db_type in ("oracle", "dameng"):
                # Oracle / 达梦（ALL_CONSTRAINTS / ALL_CONS_COLUMNS，Oracle 兼容）
                from src.sql_dialect import foreign_key_query
                fk_sql, _ = foreign_key_query(db_type)
                cur.execute(fk_sql, (db.get("database", "").upper(),))
            else:
                # MySQL
                cur.execute(
                    "SELECT kcu.CONSTRAINT_NAME, kcu.TABLE_NAME, kcu.COLUMN_NAME, "
                    "kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME "
                    "FROM information_schema.KEY_COLUMN_USAGE kcu "
                    "WHERE kcu.TABLE_SCHEMA = %s AND kcu.REFERENCED_TABLE_NAME IS NOT NULL",
                    (db.get("database"),),
                )
            rows = cur.fetchall()
    finally:
        conn.close()
    keys = []
    for row in rows:
        values = tuple(row.values()) if isinstance(row, dict) else tuple(row)
        if len(values) != 5:
            continue
        keys.append({
            "constraint_name": str(values[0]),
            "from_table": str(values[1]), "from_column": str(values[2]),
            "to_table": str(values[3]), "to_column": str(values[4]),
        })
    return keys


def get_table_structure_text(config: dict) -> str:
    """读取表结构文本（MySQL/PostgreSQL 通用）。

    Returns:
        表结构文本（含表注释 + 列注释）
    """
    tables, columns = fetch_schema_rows(config)

    # 拼装表结构文本
    lines = ["## 数据库结构"]
    current_table = None
    for table_name, col_name, col_type, col_comment in columns:
        if table_name != current_table:
            current_table = table_name
            lines.append(f"\n### {table_name}（{tables.get(table_name, '')}）")
        comment_str = f"  -- {col_comment}" if col_comment else ""
        lines.append(f"  {col_name} {col_type}{comment_str}")
    return "\n".join(lines)


if __name__ == "__main__":
    # 独立测试
    from src.config import load_config

    config = load_config()
    print("=== 数据库抽象层测试 ===\n")
    print(f"db_type: {config['database'].get('db_type', 'mysql')}")
    conn = get_connection(config)
    print(f"✅ 连接成功: {type(conn).__module__}.{type(conn).__name__}")
    conn.close()
