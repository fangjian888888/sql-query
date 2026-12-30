"""跨库执行正确性评测（评测集即测试，数据驱动）。

来源：tests/eval_set.json 中 category=cross_db_execution 的用例。
覆盖合并语义的执行正确性（非澄清决策）：
  merge          — 可加指标跨库合并 / AVG 加权合并 / 键规范化 / None 处理
  reject         — 不可加指标 fail-closed 拒绝（裸 AVG / COUNT_DISTINCT）
  pushdown_sql   — AVG 指标下推对偶分解（SUM/COUNT 对而非 AVG()）
"""

import json
from pathlib import Path

import pytest

from src.cross_query import DatasourceStep, MultiDatasourceExecutor, join_aggregations

_EVAL_SET = Path(__file__).resolve().parents[1] / "eval_set.json"


def _cross_db_cases() -> list[dict]:
    data = json.loads(_EVAL_SET.read_text(encoding="utf-8"))
    return [c for c in data.get("questions", []) if c.get("category") == "cross_db_execution"]


def _assert_merge(case: dict) -> None:
    g = case["cross_db"]
    merged = join_aggregations(
        g["results"], g["join_keys"], g["final_aggregation"], metric_types=g["metric_types"]
    )
    assert merged == g["expect_rows"], f"{case['id']}: 合并结果不符\n实际: {merged}\n期望: {g['expect_rows']}"


def _assert_reject(case: dict) -> None:
    g = case["cross_db"]
    with pytest.raises(ValueError, match=g["expect_error"]):
        join_aggregations(
            g["results"], g["join_keys"], g["final_aggregation"], metric_types=g["metric_types"]
        )


def _assert_pushdown_sql(case: dict, monkeypatch) -> None:
    g = case["cross_db"]
    captured = {}

    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql):
            captured["sql"] = sql

        def fetchall(self):
            return []

    class _Conn:
        def cursor(self):
            return _Cur()

        def close(self):
            pass

    from src import admin_auth
    monkeypatch.setattr(admin_auth, "get_user", lambda uid: {"role": "admin", "id": uid})
    monkeypatch.setattr("src.sql_dialect.connect", lambda *a, **k: _Conn())
    monkeypatch.setattr("src.sql_dialect.dict_cursor_class", lambda db_type: None)

    config = {"database": {"db_type": "mysql", "datasources": {
        g["step"]["datasource"]: {"host": "localhost", "port": 3307, "user": "root",
                                  "password": "x", "database": "db"}}}}
    executor = MultiDatasourceExecutor(config, user_id=1)
    step = DatasourceStep(**g["step"])
    executor.execute_aggregation(step)

    sql = captured.get("sql", "")
    for token in g["expect_sql_contains"]:
        assert token in sql, f"{case['id']}: 下推 SQL 缺少 {token}\n实际: {sql}"
    for token in g["expect_sql_not_contains"]:
        assert token not in sql, f"{case['id']}: 下推 SQL 不应包含 {token}\n实际: {sql}"


@pytest.mark.parametrize("case", _cross_db_cases(), ids=lambda c: c["id"])
def test_cross_db_execution_case(case: dict, monkeypatch) -> None:
    kind = case["cross_db"]["kind"]
    if kind == "merge":
        _assert_merge(case)
    elif kind == "reject":
        _assert_reject(case)
    elif kind == "pushdown_sql":
        _assert_pushdown_sql(case, monkeypatch)
    else:  # pragma: no cover - 新类型进来即失败提醒
        raise AssertionError(f"{case['id']}: 未知跨库执行用例类型 {kind}")
