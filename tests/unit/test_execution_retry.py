"""执行重试策略测试：区分「可自纠错」与「不可自纠错」错误。"""
from __future__ import annotations

import pymysql
import pytest

from src import execution


def test_connection_error_is_non_retryable():
    assert execution._is_non_retryable(pymysql.err.OperationalError(2013, "Lost connection"))
    assert execution._is_non_retryable(pymysql.err.InterfaceError("bad state"))
    assert execution._is_non_retryable(TimeoutError())
    assert execution._is_non_retryable(ConnectionError())


def test_sql_semantic_error_is_retryable():
    """表不存在/语法错属于自纠错目标，必须可重试。"""
    assert not execution._is_non_retryable(pymysql.err.ProgrammingError(1146, "Table doesn't exist"))
    assert not execution._is_non_retryable(ValueError("bad sql"))


def test_connection_error_skips_llm_retry(monkeypatch):
    """连接类错误不得触发 regenerate_sql_with_error（省掉无谓模型调用）。"""
    calls = []
    monkeypatch.setattr(
        "src.sql_generation.regenerate_sql_with_error",
        lambda sql, err, question, config: calls.append(err) or "SELECT 2",
    )

    def _boom(sql, config, max_rows=None):
        raise pymysql.err.OperationalError(2003, "Can't connect")

    monkeypatch.setattr(execution, "execute_sql", _boom)

    with pytest.raises(pymysql.err.OperationalError):
        execution.execute_with_retry("SELECT 1", {"database": {}}, "q", max_retries=2)

    assert calls == [], "连接错误不应喂回 LLM"


def test_semantic_error_still_retries(monkeypatch):
    """SQL 语义错误仍走自纠错重试。"""
    calls = []
    monkeypatch.setattr(
        "src.sql_generation.regenerate_sql_with_error",
        lambda sql, err, question, config: calls.append(err) or "SELECT 2",
    )
    attempts = []

    def _flaky(sql, config, max_rows=None):
        attempts.append(sql)
        if len(attempts) == 1:
            raise pymysql.err.ProgrammingError(1146, "Table doesn't exist")
        return [{"id": 1}]

    monkeypatch.setattr(execution, "execute_sql", _flaky)

    rows, final_sql, retry_count = execution.execute_with_retry(
        "SELECT 1", {"database": {}}, "q", max_retries=2
    )

    assert rows == [{"id": 1}]
    assert retry_count == 1
    assert len(calls) == 1


def test_mysql_server_side_semantic_errors_are_retryable():
    """审计修复：服务端语义错误（1054 Unknown column 等）保持自纠错重试。"""
    assert not execution._is_non_retryable(pymysql.err.OperationalError(1054, "Unknown column 'x'"))
    assert not execution._is_non_retryable(pymysql.err.OperationalError(1205, "Lock wait timeout"))
    assert execution._is_non_retryable(pymysql.err.OperationalError(2003, "Can't connect"))
    assert execution._is_non_retryable(pymysql.err.OperationalError(2013, "Lost connection"))
