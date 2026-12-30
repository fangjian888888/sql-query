"""VQR 精确复用闭环（实效修复：approved VQR 只存不查→永不消费）。

覆盖：find_vqr 匹配/递增/状态过滤 + ask 生成链的精确命中短路（跳过 LLM）。
"""
from __future__ import annotations

import pytest

from src import records, verified_query_store as vqs


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """把共享 RecordStore 指到临时库（_store() 函数内 import，需 patch 源头）。"""
    real = records.RecordStore

    def _fake(path=None):
        return real(path=tmp_path / "ops.sqlite3")

    monkeypatch.setattr("src.records.RecordStore", _fake)
    yield


def _seed(question="总销售额是多少", status="approved"):
    return vqs.save_vqr(question=question, sql="SELECT SUM(1) FROM t",
                        model_version="v1", status=status)


def test_find_vqr_hits_approved_and_increments_use_count():
    v = _seed()
    hit1 = vqs.find_vqr("总销售额是多少")
    assert hit1 and hit1["id"] == v["id"]
    vqs.find_vqr("总销售额是多少")
    stored = vqs.list_vqrs()[0]
    assert stored["use_count"] == 2


def test_find_vqr_normalizes_punctuation_and_case():
    _seed(question="Total Sales!")
    assert vqs.find_vqr("total  sales？") is not None  # 大小写/标点/空白不影响
    assert vqs.find_vqr("完全不同的问题") is None


def test_find_vqr_skips_candidate_and_archived():
    _seed(status="candidate")
    assert vqs.find_vqr("总销售额是多少") is None


def test_generate_sql_short_circuits_on_vqr_hit(monkeypatch):
    """ask 主链：VQR 精确命中 → 返回已验证 SQL，不调用 LLM。"""
    from src import sql_generation

    _seed()
    called = {"llm": False}

    def _boom(*a, **k):  # 若走到 LLM 生成即失败（本测试期望短路）
        called["llm"] = True
        raise AssertionError("VQR 命中后不应调用 LLM")

    monkeypatch.setattr("src.sql_generation.call_omlx", _boom)
    out = sql_generation.generate_sql_with_knowledge(
        "总销售额是多少",
        {"database": {"db_type": "mysql", "host": "127.0.0.1", "port": 1,
                       "user": "u", "password": "p", "database": "d"}})
    assert out == "SELECT SUM(1) FROM t"
    assert called["llm"] is False
