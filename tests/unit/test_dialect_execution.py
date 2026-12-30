"""方言执行层：Oracle/达梦元组游标按 description 转 dict；MySQL/PG 字典游标直通。"""
from __future__ import annotations

import pytest

from src import execution


class _StubCursor:
    def __init__(self, rows, description):
        self._rows = rows
        self.description = description

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql):
        self.sql = sql

    def fetchall(self):
        return self._rows


class _StubConn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def close(self):
        pass


def _patch_conn(monkeypatch, cursor):
    monkeypatch.setattr("src.db.get_connection", lambda config, cursor_class=None, tuple_cursor=False: _StubConn(cursor))


def test_tuple_cursor_converted_via_description(monkeypatch):
    # Oracle/达梦：默认元组游标
    _patch_conn(monkeypatch, _StubCursor([(1, "华东"), (2, "华北")], [("store_id",), ("region",)]))
    out = execution.execute_sql("SELECT store_id, region FROM stores", {"database": {"db_type": "oracle"}})
    assert out == [{"store_id": 1, "region": "华东"}, {"store_id": 2, "region": "华北"}]


def test_dict_cursor_passthrough(monkeypatch):
    _patch_conn(monkeypatch, _StubCursor([{"v": 1}], [("v",)]))
    out = execution.execute_sql("SELECT 1 AS v", {"database": {"db_type": "mysql"}})
    assert out == [{"v": 1}]


def test_decimal_and_date_serialized(monkeypatch):
    import datetime
    from decimal import Decimal

    _patch_conn(monkeypatch, _StubCursor([{"amt": Decimal("1.5"), "d": datetime.date(2026, 1, 1)}], [("amt",), ("d",)]))
    out = execution.execute_sql("SELECT 1", {"database": {"db_type": "mysql"}})
    assert out == [{"amt": 1.5, "d": "2026-01-01"}]
