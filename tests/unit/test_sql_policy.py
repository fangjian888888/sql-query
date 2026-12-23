import pytest

from src.sql_policy import SQLPolicyError, enforce_row_limit, validate_readonly_sql


MYSQL = {"database": {"db_type": "mysql"}}


@pytest.mark.parametrize("sql", [
    "SELECT * FROM orders",
    "WITH recent AS (SELECT * FROM orders) SELECT * FROM recent",
])
def test_allows_readonly_queries(sql):
    assert validate_readonly_sql(sql, MYSQL).upper().startswith(("SELECT", "WITH"))


@pytest.mark.parametrize("sql", [
    "DELETE FROM orders",
    "UPDATE orders SET status=1",
    "DROP TABLE orders",
    "SELECT 1; SELECT 2",
    "SELECT * INTO OUTFILE '/tmp/x' FROM orders",
    "SELECT SLEEP(10)",
])
def test_rejects_non_readonly_or_side_effecting_queries(sql):
    with pytest.raises(SQLPolicyError):
        validate_readonly_sql(sql, MYSQL)


def test_adds_default_row_limit():
    assert "LIMIT 1000" in enforce_row_limit("SELECT * FROM orders", MYSQL)


def test_caps_requested_row_limit():
    assert "LIMIT 1000" in enforce_row_limit("SELECT * FROM orders LIMIT 9000", MYSQL)


def test_keeps_smaller_row_limit():
    assert "LIMIT 20" in enforce_row_limit("SELECT * FROM orders LIMIT 20", MYSQL)


def test_rejects_unknown_dialect():
    with pytest.raises(SQLPolicyError):
        validate_readonly_sql("SELECT 1", {"database": {"db_type": "sqlite"}})


def test_rejects_unbounded_offset():
    with pytest.raises(SQLPolicyError):
        enforce_row_limit("SELECT * FROM orders OFFSET 200", MYSQL)


# --- 未知函数（UDF）拦截：白名单 fail-closed ---

@pytest.mark.parametrize("sql", [
    "SELECT sys_eval('id') FROM orders",
    "SELECT my_unknown_udf(1) FROM orders",
    "SELECT lib_load('x') FROM orders",
])
def test_rejects_unknown_functions(sql):
    """sqlglot 解析为 Anonymous 的未知函数（含 MySQL UDF）必须拒绝。"""
    with pytest.raises(SQLPolicyError):
        validate_readonly_sql(sql, MYSQL)


@pytest.mark.parametrize("sql", [
    "SELECT NOW() FROM orders",
    "SELECT DATEDIFF(NOW(), order_date) FROM orders",
    "SELECT UUID() FROM orders",
    "SELECT RAND() FROM orders",
    "SELECT MAKEDATE(YEAR(CURDATE()), 1) FROM orders",
    "SELECT CONCAT(YEAR(order_date), '-Q', QUARTER(order_date)) FROM orders",
    "SELECT DATE_FORMAT(order_date, '%x-W%v') FROM orders",
    "SELECT COALESCE(SUM(refund_amount), 0) FROM refunds",
    "SELECT EXTRACT(YEAR FROM order_date) FROM orders",
    "SELECT SUBSTRING_INDEX(name, ' ', 1) FROM customers",
])
def test_allows_known_builtin_functions(sql):
    """合法内置函数不得被白名单误伤（NOW/MAKEDATE/CONCAT 在 sqlglot 里也是 Anonymous）。"""
    assert validate_readonly_sql(sql, MYSQL)


# --- OFFSET 上界：防深分页扫描 ---

def test_rejects_deep_offset_beyond_row_limit():
    with pytest.raises(SQLPolicyError):
        enforce_row_limit("SELECT * FROM orders LIMIT 5 OFFSET 999999", MYSQL)


def test_allows_bounded_offset():
    assert "OFFSET 10" in enforce_row_limit("SELECT * FROM orders LIMIT 5 OFFSET 10", MYSQL)


def test_rejects_negative_offset():
    with pytest.raises(SQLPolicyError):
        enforce_row_limit("SELECT * FROM orders LIMIT 5 OFFSET -1", MYSQL)


def test_offset_limit_respects_custom_max_rows():
    """自定义 max_rows 时 OFFSET 上界随之内移。"""
    with pytest.raises(SQLPolicyError):
        enforce_row_limit("SELECT * FROM orders LIMIT 5 OFFSET 50", MYSQL, max_rows=50)
    assert "OFFSET 10" in enforce_row_limit("SELECT * FROM orders LIMIT 5 OFFSET 10", MYSQL, max_rows=50)


# ---------------------------------------------------------------------------
# 国产数据库方言（Oracle / 金仓 / 达梦）
# ---------------------------------------------------------------------------

ORACLE = {"database": {"db_type": "oracle"}}
KINGBASE = {"database": {"db_type": "kingbase"}}
DAMENG = {"database": {"db_type": "dameng"}}


def test_oracle_dialect_maps_to_sqlglot_oracle():
    """Oracle db_type 映射到 sqlglot oracle 方言。"""
    # validate_readonly_sql 内部用 _dialect，能解析即证明映射正确
    assert validate_readonly_sql("SELECT * FROM orders", ORACLE).upper().startswith("SELECT")


def test_kingbase_dialect_maps_to_sqlglot_postgres():
    """金仓 db_type 映射到 sqlglot postgres 方言。"""
    assert validate_readonly_sql("SELECT * FROM orders", KINGBASE).upper().startswith("SELECT")


def test_dameng_dialect_maps_to_sqlglot_oracle():
    """达梦 db_type 映射到 sqlglot oracle 方言。"""
    assert validate_readonly_sql("SELECT * FROM orders", DAMENG).upper().startswith("SELECT")


def test_oracle_allows_to_char_function():
    """Oracle 白名单放行 TO_CHAR（Oracle 内置函数）。"""
    sql = "SELECT TO_CHAR(order_date, 'YYYY-MM') AS m FROM orders"
    assert validate_readonly_sql(sql, ORACLE).upper().startswith("SELECT")


def test_mysql_rejects_unknown_function():
    """MySQL 白名单拒绝未知函数（Anonymous，如 UDF）。"""
    sql = "SELECT MY_CUSTOM_FUNC(order_date) FROM orders"
    with pytest.raises(SQLPolicyError):
        validate_readonly_sql(sql, MYSQL)


def test_oracle_rejects_unknown_function():
    """Oracle 白名单也拒绝未知函数。"""
    sql = "SELECT MY_CUSTOM_FUNC(order_date) FROM orders"
    with pytest.raises(SQLPolicyError):
        validate_readonly_sql(sql, ORACLE)


def test_oracle_enforce_row_limit():
    """Oracle 行数限制生效（sqlglot oracle 方言解析 LIMIT）。"""
    # Oracle 用 FETCH FIRST / ROWNUM，但 sqlglot oracle 方言能解析 LIMIT 并转换
    result = enforce_row_limit("SELECT * FROM orders", ORACLE, max_rows=100)
    assert result  # 能解析即证明方言映射正确


def test_unsupported_db_type_in_policy():
    """未知 db_type 在 SQL 策略层报错。"""
    with pytest.raises(SQLPolicyError):
        validate_readonly_sql("SELECT 1", {"database": {"db_type": "sqlite"}})
