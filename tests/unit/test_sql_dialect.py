"""方言抽象层测试（国产数据库接入：Oracle / 金仓 / 达梦）。

验证：
- 方言映射（5 库 → sqlglot 方言名，金仓→postgres，达梦→oracle）
- 函数白名单按方言隔离（不串台）
- 时间维度表达式按方言生成
- schema/外键发现 SQL 按方言
- 驱动缺失友好报错
"""
import pytest

from src.sql_dialect import (
    DIALECT_MAP, DEFAULT_PORTS, DIALECT_DISPLAY,
    get_sqlglot_dialect, get_builtin_functions, get_dialect_display,
    time_dim_expr, schema_queries, foreign_key_query,
    MYSQL_FUNCTIONS, POSTGRES_FUNCTIONS, ORACLE_FUNCTIONS,
)


# ---------------------------------------------------------------------------
# 1. 方言映射
# ---------------------------------------------------------------------------

def test_dialect_map_covers_five_databases():
    """5 个数据库都有方言映射。"""
    for db_type in ["mysql", "postgres", "oracle", "kingbase", "dameng"]:
        assert db_type in DIALECT_MAP


def test_kingbase_reuses_postgres_dialect():
    """金仓复用 postgres 方言（PG 内核）。"""
    assert get_sqlglot_dialect("kingbase") == "postgres"


def test_dameng_reuses_oracle_dialect():
    """达梦复用 oracle 方言（Oracle 兼容）。"""
    assert get_sqlglot_dialect("dameng") == "oracle"


def test_default_ports():
    """各数据库默认端口正确。"""
    assert DEFAULT_PORTS["mysql"] == 3306
    assert DEFAULT_PORTS["postgres"] == 5432
    assert DEFAULT_PORTS["oracle"] == 1521
    assert DEFAULT_PORTS["kingbase"] == 54321
    assert DEFAULT_PORTS["dameng"] == 5236


def test_unsupported_db_type_raises():
    """未知 db_type 报错。"""
    with pytest.raises(ValueError):
        get_sqlglot_dialect("sqlite")


# ---------------------------------------------------------------------------
# 2. 函数白名单按方言隔离
# ---------------------------------------------------------------------------

def test_mysql_has_date_format():
    """MySQL 白名单有 DATE_FORMAT。"""
    assert "DATE_FORMAT" in get_builtin_functions("mysql")


def test_oracle_has_to_char():
    """Oracle 白名单有 TO_CHAR。"""
    assert "TO_CHAR" in get_builtin_functions("oracle")


def test_kingbase_uses_postgres_functions():
    """金仓复用 PG 函数白名单。"""
    assert get_builtin_functions("kingbase") == POSTGRES_FUNCTIONS


def test_dameng_uses_oracle_functions():
    """达梦复用 Oracle 函数白名单。"""
    assert get_builtin_functions("dameng") == ORACLE_FUNCTIONS


def test_function_whitelists_do_not_cross():
    """函数白名单不串台（MySQL 无 TO_CHAR，Oracle 无 DATE_FORMAT）。"""
    assert "TO_CHAR" not in MYSQL_FUNCTIONS
    assert "DATE_FORMAT" not in ORACLE_FUNCTIONS


# ---------------------------------------------------------------------------
# 3. 时间维度表达式按方言
# ---------------------------------------------------------------------------

def test_time_dim_expr_mysql():
    """MySQL 时间表达式用 DATE_FORMAT。"""
    expr = time_dim_expr("mysql", "month", "order_date")
    assert "DATE_FORMAT" in expr
    assert "%Y-%m" in expr


def test_time_dim_expr_postgres():
    """PG 时间表达式用 TO_CHAR。"""
    expr = time_dim_expr("postgres", "month", "order_date")
    assert "TO_CHAR" in expr
    assert "YYYY-MM" in expr


def test_time_dim_expr_kingbase_same_as_postgres():
    """金仓时间表达式与 PG 一致。"""
    assert time_dim_expr("kingbase", "month", "col") == time_dim_expr("postgres", "month", "col")


def test_time_dim_expr_oracle():
    """Oracle 时间表达式用 TO_CHAR。"""
    expr = time_dim_expr("oracle", "month", "order_date")
    assert "TO_CHAR" in expr


def test_time_dim_expr_dameng_same_as_oracle():
    """达梦时间表达式与 Oracle 一致。"""
    assert time_dim_expr("dameng", "month", "col") == time_dim_expr("oracle", "month", "col")


# ---------------------------------------------------------------------------
# 4. schema / 外键发现 SQL
# ---------------------------------------------------------------------------

def test_schema_queries_mysql_uses_information_schema():
    """MySQL schema 查询用 information_schema。"""
    (t_sql, c_sql), params = schema_queries("mysql", "testdb")
    assert "information_schema" in t_sql
    assert params == ("testdb",)


def test_schema_queries_postgres_uses_pg_class():
    """PG schema 查询用 pg_class。"""
    (t_sql, c_sql), params = schema_queries("postgres", "testdb")
    assert "pg_class" in t_sql
    assert params == ()


def test_schema_queries_kingbase_same_as_postgres():
    """金仓 schema 查询与 PG 一致。"""
    assert schema_queries("kingbase", "db")[0][0] == schema_queries("postgres", "db")[0][0]


def test_schema_queries_oracle_uses_all_tables():
    """Oracle schema 查询用 ALL_TABLES。"""
    (t_sql, c_sql), params = schema_queries("oracle", "testdb")
    assert "ALL_TABLES" in t_sql
    assert params == ("TESTDB",)  # Oracle owner 大写


def test_schema_queries_dameng_same_as_oracle():
    """达梦 schema 查询与 Oracle 一致。"""
    assert schema_queries("dameng", "db")[0][0] == schema_queries("oracle", "db")[0][0]


def test_foreign_key_query_mysql():
    """MySQL 外键查询用 KEY_COLUMN_USAGE。"""
    sql, _ = foreign_key_query("mysql")
    assert "KEY_COLUMN_USAGE" in sql


def test_foreign_key_query_postgres():
    """PG 外键查询用 pg_constraint。"""
    sql, _ = foreign_key_query("postgres")
    assert "pg_constraint" in sql


def test_foreign_key_query_oracle():
    """Oracle 外键查询用 ALL_CONSTRAINTS。"""
    sql, _ = foreign_key_query("oracle")
    assert "ALL_CONSTRAINTS" in sql


# ---------------------------------------------------------------------------
# 5. 方言显示名
# ---------------------------------------------------------------------------

def test_dialect_display():
    """方言显示名正确。"""
    assert get_dialect_display("mysql") == "MySQL"
    assert get_dialect_display("oracle") == "Oracle"
    assert "KingbaseES" in get_dialect_display("kingbase")
    assert "DM8" in get_dialect_display("dameng")


# ---------------------------------------------------------------------------
# 6. 驱动缺失友好报错
# ---------------------------------------------------------------------------

def test_connect_dameng_driver_missing_friendly_error(monkeypatch):
    """达梦驱动缺失时友好报错（提示官方渠道）。"""
    import builtins
    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name == "dmPython":
            raise ImportError("No module named 'dmPython'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", mock_import)

    from src.sql_dialect import connect
    db = {"host": "localhost", "port": 5236, "user": "u", "password": "p", "database": "d"}
    with pytest.raises(ImportError) as exc_info:
        connect("dameng", db)
    assert "dmPython" in str(exc_info.value)
    assert "dameng.com" in str(exc_info.value)  # 提示官方渠道


def test_connect_oracle_driver_missing_friendly_error(monkeypatch):
    """Oracle 驱动缺失时友好报错。"""
    import builtins
    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name == "oracledb":
            raise ImportError("No module named 'oracledb'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", mock_import)

    from src.sql_dialect import connect
    db = {"host": "localhost", "port": 1521, "user": "u", "password": "p", "database": "ORCL"}
    with pytest.raises(ImportError) as exc_info:
        connect("oracle", db)
    assert "oracledb" in str(exc_info.value)
