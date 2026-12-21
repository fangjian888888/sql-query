import pytest
import yaml

from src.semantic_model import load_semantic_model, load_verified_queries, validate_verified_queries


def test_loads_versioned_semantic_model():
    model = load_semantic_model()
    assert model["version"] == "1.1.0"
    assert model["metrics"]
    assert model["dimensions"]
    assert model["relationships"]


def test_loads_verified_query_repository():
    entries = load_verified_queries()
    validate_verified_queries(entries)
    assert entries and entries[0]["status"] == "draft"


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
