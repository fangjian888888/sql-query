"""schema 读取回归测试（db.fetch_schema_rows / get_table_structure_text）。

背景：get_connection 默认使用 DictCursor，fetchall() 返回 dict；早期实现按位置
解包（`for a, b in rows`）导致拿到的是键名字符串，表结构退化成
'TABLE_NAME' / 'COLUMN_NAME' 占位符，SQL 生成因此看不到真实 schema。
本文件锁定该回归，且全部用假连接，不依赖外部数据库（CI 可跑）。
"""
from __future__ import annotations

import pytest

from src import db as db_mod

# 真实形态的 information_schema 返回（元组游标）
TABLE_ROWS = [("orders", "订单表"), ("products", "商品表")]
COLUMN_ROWS = [
    ("orders", "order_id", "int", "订单ID"),
    ("orders", "pay_amount", "decimal(10,2)", ""),
    ("products", "product_id", "int", "商品ID"),
]


class _FakeCursor:
    def __init__(self, results):
        self._results = list(results)
        self._i = 0
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append(sql)

    def fetchall(self):
        rows = self._results[self._i]
        self._i += 1
        return rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConn:
    def __init__(self, results):
        self._results = results
        self.closed = False

    def cursor(self):
        return _FakeCursor(self._results)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_conn(monkeypatch):
    """把 get_tuple_connection 替换为返回假连接的工厂。"""

    def _install(results):
        conn = _FakeConn(results)
        monkeypatch.setattr(db_mod, "get_tuple_connection", lambda config: conn)
        return conn

    return _install


MYSQL_CFG = {"database": {"db_type": "mysql", "database": "smart_query"}}

# get_connection 需要完整连接字段（供游标选择类测试使用）
MYSQL_CONN_CFG = {"database": {
    "db_type": "mysql", "database": "smart_query",
    "host": "h", "port": 3306, "user": "u", "password": "p",
}}


def test_fetch_schema_rows_unpacks_tuple_rows(fake_conn):
    """元组行按位置解包，得到真实表名/列名而非键名字面量。"""
    fake_conn([TABLE_ROWS, COLUMN_ROWS])

    tables, columns = db_mod.fetch_schema_rows(MYSQL_CFG)

    assert tables == {"orders": "订单表", "products": "商品表"}
    assert columns[0] == ("orders", "order_id", "int", "订单ID")
    assert all(len(row) == 4 for row in columns)


def test_fetch_schema_rows_tolerates_dict_rows(fake_conn):
    """即使游标返回 dict（DictCursor 形态）也必须正确，不得退化成占位符。"""
    dict_tables = [
        {"TABLE_NAME": "orders", "TABLE_COMMENT": "订单表"},
        {"TABLE_NAME": "products", "TABLE_COMMENT": "商品表"},
    ]
    dict_columns = [dict(zip(("TABLE_NAME", "COLUMN_NAME", "COLUMN_TYPE", "COLUMN_COMMENT"), r)) for r in COLUMN_ROWS]
    fake_conn([dict_tables, dict_columns])

    tables, columns = db_mod.fetch_schema_rows(MYSQL_CFG)

    assert tables == {"orders": "订单表", "products": "商品表"}
    assert columns[0][0] == "orders"
    assert "TABLE_NAME" not in tables


def test_fetch_schema_rows_pads_missing_comment(fake_conn):
    """列数不足 4 时补空注释，避免解包抛错。"""
    fake_conn([TABLE_ROWS, [("orders", "order_id", "int")]])

    _, columns = db_mod.fetch_schema_rows(MYSQL_CFG)

    assert columns == [("orders", "order_id", "int", "")]


def test_fetch_schema_rows_filters_allowed_tables(fake_conn):
    """allowed_tables 非 None 时只保留授权表。"""
    fake_conn([TABLE_ROWS, COLUMN_ROWS])

    _, columns = db_mod.fetch_schema_rows(MYSQL_CFG, allowed_tables=["products"])

    assert {row[0] for row in columns} == {"products"}


def test_fetch_schema_rows_keeps_all_when_allowed_is_none(fake_conn):
    """allowed_tables 为 None（练习库路径）时不过滤。"""
    fake_conn([TABLE_ROWS, COLUMN_ROWS])

    _, columns = db_mod.fetch_schema_rows(MYSQL_CFG, allowed_tables=None)

    assert {row[0] for row in columns} == {"orders", "products"}


def test_get_table_structure_text_has_no_placeholder(fake_conn):
    """核心回归：输出必须是真实表名，不得残留 TABLE_NAME/COLUMN_NAME 字面量。"""
    fake_conn([TABLE_ROWS, COLUMN_ROWS])

    text = db_mod.get_table_structure_text(MYSQL_CFG)

    assert "### orders（订单表）" in text
    assert "pay_amount decimal(10,2)" in text
    assert "-- 订单ID" in text
    assert "TABLE_NAME" not in text
    assert "COLUMN_NAME" not in text
    assert "COLUMN_TYPE" not in text


def test_get_tuple_connection_requests_tuple_cursor(monkeypatch):
    """get_tuple_connection 必须请求元组游标，而不是默认的 DictCursor。"""
    captured = {}

    def _fake_get_connection(config, cursor_class=None, tuple_cursor=False):
        captured["tuple_cursor"] = tuple_cursor
        captured["cursor_class"] = cursor_class
        return _FakeConn([[], []])

    monkeypatch.setattr(db_mod, "get_connection", _fake_get_connection)

    db_mod.get_tuple_connection(MYSQL_CFG)

    assert captured["tuple_cursor"] is True
    # 游标类由 get_connection 内部决定，调用方不传
    assert captured["cursor_class"] is None


def test_get_connection_selects_tuple_cursor_for_mysql(monkeypatch):
    """tuple_cursor=True 时 MySQL 分支必须选 pymysql.cursors.Cursor。"""
    import pymysql

    captured = {}

    class _FakePymysql:
        cursors = pymysql.cursors

        @staticmethod
        def connect(**kwargs):
            captured.update(kwargs)
            return _FakeConn([[], []])

    monkeypatch.setattr(db_mod, "pymysql", _FakePymysql)

    db_mod.get_connection(MYSQL_CONN_CFG, tuple_cursor=True)
    assert captured["cursorclass"] is pymysql.cursors.Cursor

    db_mod.get_connection(MYSQL_CONN_CFG)
    assert captured["cursorclass"] is pymysql.cursors.DictCursor


def test_get_connection_explicit_cursor_class_wins(monkeypatch):
    """显式传入 cursor_class 时优先于 tuple_cursor 推断。"""
    import pymysql

    captured = {}

    class _FakePymysql:
        cursors = pymysql.cursors

        @staticmethod
        def connect(**kwargs):
            captured.update(kwargs)
            return _FakeConn([[], []])

    monkeypatch.setattr(db_mod, "pymysql", _FakePymysql)

    db_mod.get_connection(MYSQL_CONN_CFG, cursor_class=pymysql.cursors.SSCursor, tuple_cursor=True)
    assert captured["cursorclass"] is pymysql.cursors.SSCursor


def test_get_tuple_connection_rejects_unknown_db_type(monkeypatch):
    """未知 db_type 必须报错，不能静默走 MySQL 分支。"""
    called = []

    def _fake_get_connection(config, cursor_class=None, tuple_cursor=False):
        called.append(config)
        return _FakeConn([[], []])

    monkeypatch.setattr(db_mod, "get_connection", _fake_get_connection)

    with pytest.raises(ValueError):
        db_mod.get_tuple_connection({"database": {"db_type": "sqlite"}})
    assert not called, "未知方言不得触达连接层"


def test_vector_store_reuses_single_schema_entry(monkeypatch):
    """表选择层必须复用 db.fetch_schema_rows，防止两处实现再次分叉。"""
    from src import vector_store

    calls = []

    def _fake_fetch(config, allowed_tables=None):
        calls.append(allowed_tables)
        return TABLE_ROWS and ({"orders": "订单表", "products": "商品表"}, COLUMN_ROWS)

    monkeypatch.setattr(db_mod, "fetch_schema_rows", _fake_fetch)

    result = vector_store.get_table_structure_by_table(MYSQL_CFG)

    assert calls == [None]
    assert set(result) == {"orders", "products"}
    assert "### orders（订单表）" in result["orders"]


def test_vector_store_passes_allowed_tables_for_external_source(monkeypatch):
    """外部数据源（datasource_name）才把 allowed_tables 传下去。"""
    from src import vector_store

    captured = []

    def _fake_fetch(config, allowed_tables=None):
        captured.append(allowed_tables)
        return {"orders": ""}, COLUMN_ROWS

    monkeypatch.setattr(db_mod, "fetch_schema_rows", _fake_fetch)

    vector_store.get_table_structure_by_table(
        {"database": {"db_type": "mysql"}, "datasource_name": "supplier", "allowed_tables": ["orders"]}
    )

    assert captured == [["orders"]]


def _mysql_available():
    """按当前生效配置探测数据库可达性（不硬编码端口，兼容 SQL_QUERY_CONFIG）。"""
    try:
        import pymysql

        from src.config import load_config

        db = load_config()["database"]
        conn = pymysql.connect(
            host=db["host"], port=int(db["port"]), user=db["user"],
            password=db["password"], database=db["database"], connect_timeout=2,
        )
        conn.close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _mysql_available(), reason="需要可达的数据库（见当前配置）")
def test_real_schema_text_matches_database():
    """真实库集成校验：表结构文本必须覆盖库中实际存在的表。"""
    import pymysql

    from src.config import load_config

    cfg = load_config()
    text = db_mod.get_table_structure_text(cfg)

    conn = pymysql.connect(
        host=cfg["database"]["host"], port=cfg["database"]["port"],
        user=cfg["database"]["user"], password=cfg["database"]["password"],
        database=cfg["database"]["database"], connect_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES")
            actual = {row[0] for row in cur.fetchall()}
    finally:
        conn.close()

    assert actual, "练习库为空，无法校验"
    missing = {t for t in actual if f"### {t}（" not in text}
    assert not missing, f"schema 文本缺少真实表: {missing}"
    assert "TABLE_NAME" not in text
