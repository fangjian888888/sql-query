"""sql_generation 单测：文章启示吸收 Phase 1.4 time_dimension prompt 注入。"""
from src.config import load_config
from src.sql_generation import build_time_grain_hint


def test_build_time_grain_hint_includes_contract():
    """time_dimension prompt 注入（R2=C LLM 路径侧）：hint 含指标时间契约。"""
    hint = build_time_grain_hint(load_config(), "practice")
    assert "时间粒度契约" in hint
    assert "order_date" in hint  # 时间字段来自指标契约（泛化，非硬编码）
    assert "sales_amount" in hint


def test_build_time_grain_hint_dialect_aware():
    """泛化：hint 聚合表达式方言感知（postgres 用 TO_CHAR 而非 DATE_FORMAT）。"""
    config = load_config()
    pg = {**config, "database": {**config["database"], "db_type": "postgres"}}
    hint = build_time_grain_hint(pg, "practice")
    assert "TO_CHAR(order_date" in hint
    assert "DATE_FORMAT" not in hint


def test_build_time_grain_hint_empty_on_missing_model(monkeypatch):
    """鲁棒：模型缺失 → 空串（不阻断主流程）。"""
    monkeypatch.setattr(
        "src.knowledge_retrieval.load_semantic_layer",
        lambda datasource=None, path=None: {"status": "missing"},
    )
    assert build_time_grain_hint(load_config(), "practice") == ""


def test_build_time_grain_hint_empty_without_contracts(monkeypatch):
    """鲁棒：指标都无 time_dimension → 空串（不注入空契约）。"""
    monkeypatch.setattr(
        "src.knowledge_retrieval.load_semantic_layer",
        lambda datasource=None, path=None: {
            "status": "ok",
            "metrics": [{"name": "m", "display_name": "M"}],  # 无 time_dimension
            "dimensions": [], "relationships": [],
        },
    )
    assert build_time_grain_hint(load_config(), "practice") == ""