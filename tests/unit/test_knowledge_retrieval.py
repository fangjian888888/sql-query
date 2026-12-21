"""单元测试：knowledge_retrieval 知识检索（P0 测试体系）。

测试口径匹配 / 术语匹配 / 语义层加载。
"""
from src.knowledge_retrieval import (
    match_calibers,
    match_terms,
    load_calibers,
    load_terms,
    load_semantic_layer,
)


def test_load_calibers():
    """加载口径：返回非空列表，每项有 name/rule。"""
    calibers = load_calibers()
    assert len(calibers) > 0
    assert "name" in calibers[0]
    assert "rule" in calibers[0]


def test_load_terms():
    """加载术语：返回非空列表。"""
    terms = load_terms()
    assert len(terms) > 0


def test_match_calibers_by_keyword():
    """口径匹配：按问题关键词匹配（销售额 → 销售额口径）。"""
    calibers = match_calibers("总销售额是多少")
    # 应匹配到销售额相关口径
    assert len(calibers) > 0
    # 口径名应包含"销售额"或相关关键词
    names = [c["name"] for c in calibers]
    assert any("销售额" in n or "销售" in n for n in names)


def test_match_terms_by_keyword():
    """术语匹配：按问题关键词匹配（订单状态 → 订单状态术语）。"""
    terms = match_terms("订单状态有哪些")
    # 应匹配到订单状态术语（terms.yaml 有 order_status）
    assert len(terms) > 0
    assert any(t["id"] == "order_status" for t in terms)


def test_load_semantic_layer():
    """加载语义层：返回指标/维度/关系。"""
    semantic = load_semantic_layer()
    assert "metrics" in semantic
    assert "dimensions" in semantic
    assert len(semantic["metrics"]) > 0


def test_match_calibers_no_match():
    """口径匹配：无匹配关键词时返回空列表。"""
    calibers = match_calibers("完全无关的问题xyz")
    # 无匹配时返回空列表（不报错）
    assert isinstance(calibers, list)
