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
