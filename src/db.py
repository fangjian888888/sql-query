"""数据库抽象层（P2-1 连接器广度）。

支持 MySQL / PostgreSQL（可扩展）。
对标 WrenAI/ThoughtSpot 的多连接器能力（轻量版：先支持 MySQL + PostgreSQL）。

用法：
    from src.db import get_connection
    conn = get_connection(config)  # 根据 db_type 自动选择 MySQL/PostgreSQL
"""
from __future__ import annotations

import pymysql


def get_connection(config: dict, cursor_class=None):
    """获取数据库连接（根据 db_type 自动选择）。

    Args:
        config: 配置 dict（含 database 段）
        cursor_class: 游标类（如 pymysql.cursors.DictCursor）

    Returns:
        数据库连接

    config.yaml 示例：
        database:
          db_type: mysql        # mysql / postgres
          host: localhost
          port: 3307
          ...
    """
    db = config["database"]
    db_type = db.get("db_type", "mysql")

    if db_type == "mysql":
        return pymysql.connect(
            host=db["host"], port=db["port"], user=db["user"],
            password=db["password"], database=db["database"],
            charset=db.get("charset", "utf8mb4"),
            cursorclass=cursor_class or pymysql.cursors.DictCursor,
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
        return psycopg2.connect(
            host=db["host"], port=db["port"], user=db["user"],
            password=db["password"], dbname=db["database"],
            connect_timeout=int(db.get("connect_timeout", 5)),
            options=f"-c statement_timeout={int(db.get('statement_timeout_ms', 30000))}"
                    + (" -c search_path=public -c default_transaction_read_only=on" if db.get("revision") else ""),
            cursor_factory=cursor_class or RealDictCursor,
        )
    else:
        raise ValueError(f"不支持的 db_type: {db_type}（支持 mysql / postgres）")


def get_table_structure_text(config: dict) -> str:
    """读取表结构文本（MySQL/PostgreSQL 通用，information_schema 兼容）。

    Returns:
        表结构文本（含表注释 + 列注释）
    """
    db = config["database"]
    conn = get_connection(config)
    try:
        with conn.cursor() as cur:
            # 表注释（MySQL: TABLE_COMMENT；PostgreSQL: obj_description）
            if db.get("db_type", "mysql") == "postgres":
                cur.execute(
                    "SELECT c.relname AS table_name, "
                    "obj_description(c.oid, 'pg_class') AS table_comment "
                    "FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname"
                )
            else:
                cur.execute(
                    "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME",
                    (db["database"],),
                )
            tables = {name: (comment or "") for name, comment in cur.fetchall()}

            # 列结构 + 注释
            if db.get("db_type", "mysql") == "postgres":
                cur.execute(
                    "SELECT c.relname AS table_name, a.attname AS column_name, "
                    "format_type(a.atttypid, a.atttypmod) AS column_type, "
                    "col_description(c.oid, a.attnum) AS column_comment "
                    "FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid "
                    "JOIN pg_attribute a ON a.attrelid = c.oid "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 "
                    "ORDER BY c.relname, a.attnum"
                )
            else:
                cur.execute(
                    "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_COMMENT "
                    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s "
                    "ORDER BY TABLE_NAME, ORDINAL_POSITION",
                    (db["database"],),
                )
            columns = cur.fetchall()
    finally:
        conn.close()

    # 拼装表结构文本
    lines = ["## 数据库结构"]
    current_table = None
    for table_name, col_name, col_type, col_comment in columns:
        if table_name != current_table:
            current_table = table_name
            table_comment = tables.get(table_name, "")
            lines.append(f"\n### {table_name}（{table_comment}）")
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
