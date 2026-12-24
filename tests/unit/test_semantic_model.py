import pytest
import yaml

from src.semantic_model import load_semantic_model, load_verified_queries, validate_verified_queries


def test_loads_versioned_semantic_model():
    model = load_semantic_model()
    assert model["version"] == "1.1.0"
    assert model["metrics"]
    assert model["dimensions"]
    assert model["relationships"]


def test_loads_verified_query_repository(tmp_path, monkeypatch):
    # 统一存储重构：先填充临时数据库（模拟迁移后的状态）
    from src.records import RecordStore
    tmp_db = tmp_path / "ops.sqlite3"
    monkeypatch.setattr("src.records._DEFAULT_PATH", tmp_db)
    
    # 填充测试数据（模拟 50 条种子库）
    store = RecordStore()
    test_entries = [
        {
            "id": f"vqr-eval-{i:03d}",
            "question": f"测试问题 {i}",
            "sql": f"SELECT {i}",
            "model_version": "1.1.0",
            "status": "approved",
            "tags": ["test"],
            "verification": "test verification",
            "reviewer": "test_reviewer",
            "reviewed_at": "2026-12-24T00:00:00+00:00",
        }
        for i in range(1, 51)
    ]
    store.save_all("verified_query", test_entries)
    
    entries = load_verified_queries()
    validate_verified_queries(entries)
    # Step 1.2 种子库：50 条 golden SQL 批量 approved（seeded_from: eval_set）
    assert entries, "VQR 库不应为空"
    approved = [e for e in entries if e.get("status") == "approved"]
    assert approved, "种子库应包含 approved 条目"


def test_approved_query_requires_review_metadata():
    with pytest.raises(ValueError, match="requires reviewer"):
        validate_verified_queries([{
            "id": "q1", "question": "q", "sql": "SELECT 1",
            "model_version": "1", "status": "approved", "verification": "checked",
        }])


def test_rejects_duplicate_ids():
    entry = {"id": "q1", "question": "q", "sql": "SELECT 1", "model_version": "1", "status": "draft", "verification": "pending"}
    with pytest.raises(ValueError, match="duplicate"):
        validate_verified_queries([entry, entry])


# --- 文章启示吸收 Phase 0：objects/time_dimension/hierarchy 泛化性 + 鲁棒性 ---


def _write_model(tmp_path, **sections):
    """写一个临时语义模型 YAML（semantic_model 包裹）。"""
    p = tmp_path / "model.yaml"
    p.write_text(yaml.dump({"semantic_model": sections}, allow_unicode=True), encoding="utf-8")
    return str(p)


def test_real_model_exposes_objects_and_contracts():
    """泛化性：真实模型数据驱动暴露 objects/time_dimension/hierarchy（非硬编码）。"""
    model = load_semantic_model()
    assert model["objects"], "practice 模型应声明 objects"
    names = {o["name"] for o in model["objects"]}
    assert {"customer", "order", "supplier"} <= names
    # 跨库实体 supplier 的 source_mapping 应双库声明
    supplier_obj = next(o for o in model["objects"] if o["name"] == "supplier")
    assert set(supplier_obj["source_mapping"]) == {"practice", "supplier"}
    # 至少一个指标带 time_dimension 契约
    assert any(m.get("time_dimension") for m in model["metrics"])
    # 至少一个维度带 hierarchy
    assert any(d.get("hierarchy") for d in model["dimensions"])


def test_missing_optional_fields_degrade_gracefully(tmp_path):
    """鲁棒性：无 objects/time_dimension/hierarchy 的旧 YAML 仍有效（缺省 None/[]）。"""
    model = load_semantic_model(_write_model(
        tmp_path, metrics=[{"name": "m"}], dimensions=[{"name": "d"}], relationships=[],
    ))
    assert model["objects"] == []
    assert model["metrics"][0]["time_dimension"] is None
    assert model["dimensions"][0]["hierarchy"] is None


def test_malformed_time_dimension_fails_loudly(tmp_path):
    """鲁棒性：time_dimension 是字符串（非 dict）→ loader ValueError，不在消费点崩溃。"""
    with pytest.raises(ValueError, match="time_dimension must be a mapping"):
        load_semantic_model(_write_model(
            tmp_path, metrics=[{"name": "m", "time_dimension": "order_date"}],
        ))


def test_time_dimension_missing_field_fails_loudly(tmp_path):
    """鲁棒性：time_dimension 缺必填 field → ValueError。"""
    with pytest.raises(ValueError, match="time_dimension missing required 'field'"):
        load_semantic_model(_write_model(
            tmp_path, metrics=[{"name": "m", "time_dimension": {"default_grain": "month"}}],
        ))


def test_malformed_hierarchy_fails_loudly(tmp_path):
    """鲁棒性：hierarchy 是字符串（非 dict）→ ValueError。"""
    with pytest.raises(ValueError, match="hierarchy must be a mapping"):
        load_semantic_model(_write_model(
            tmp_path, dimensions=[{"name": "d", "hierarchy": "region"}],
        ))


def test_hierarchy_missing_parent_fails_loudly(tmp_path):
    """鲁棒性：hierarchy 缺必填 parent → ValueError。"""
    with pytest.raises(ValueError, match="hierarchy missing required 'parent'"):
        load_semantic_model(_write_model(
            tmp_path, dimensions=[{"name": "d", "hierarchy": {"level": 1}}],
        ))


def test_object_missing_name_fails_loudly(tmp_path):
    """鲁棒性：object 缺 name → ValueError。"""
    with pytest.raises(ValueError, match="object missing required 'name'"):
        load_semantic_model(_write_model(
            tmp_path, objects=[{"table": "customers"}],
        ))
