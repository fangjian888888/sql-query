"""向量索引知识指纹新鲜度（审计改进 #2：知识更新自动重建，不静默用旧索引）。"""
from __future__ import annotations

import json

import pytest

from src import vector_store


@pytest.fixture
def fake_knowledge(tmp_path, monkeypatch):
    """把知识目录指到临时目录，并伪造一个已发布的活动索引。"""
    kb = tmp_path / "knowledge"
    (kb / "samples" / ".chroma").mkdir(parents=True)
    (kb / "practice_semantic.yaml").write_text("version: 1.0\n", encoding="utf-8")
    (kb / "samples" / "samples.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(vector_store, "_KNOWLEDGE_DIR", kb)
    return kb


def _cfg(**kw):
    return {"database": {"db_type": "mysql", "host": "h", "port": 1, "database": "db"},
            "omlx": {"embedding_model": "m1"}, **kw}


def _publish_active(fake_knowledge, fingerprint):
    root = __import__("pathlib").Path(vector_store._default_vector_dir(_cfg()))
    (root / "ver1").mkdir(parents=True)
    (root / "ver1" / "knowledge_fingerprint.json").write_text(
        json.dumps({"fingerprint": fingerprint}), encoding="utf-8")
    (root / "active.json").write_text(json.dumps({"version": "ver1"}), encoding="utf-8")


def test_fingerprint_stable_and_sensitive(fake_knowledge):
    c = _cfg()
    fp1 = vector_store.knowledge_fingerprint(c)
    fp2 = vector_store.knowledge_fingerprint(c)
    assert fp1 == fp2  # 同内容稳定
    (fake_knowledge / "practice_semantic.yaml").write_text("version: 2.0\n", encoding="utf-8")
    assert vector_store.knowledge_fingerprint(c) != fp1  # 语义模型更新 → 指纹变化
    c2 = _cfg(omlx={"embedding_model": "m2"})
    assert vector_store.knowledge_fingerprint(c2) != vector_store.knowledge_fingerprint(c)  # 模型变化


def test_has_active_index_fresh(fake_knowledge):
    c = _cfg()
    _publish_active(fake_knowledge, vector_store.knowledge_fingerprint(c))
    assert vector_store.has_active_index(c) is True


def test_has_active_index_stale_after_knowledge_update(fake_knowledge):
    c = _cfg()
    _publish_active(fake_knowledge, "old-fingerprint")
    # 知识已更新但索引还是旧指纹 → 过期，触发重建
    assert vector_store.has_active_index(c) is False


def test_has_active_index_legacy_without_fingerprint(fake_knowledge):
    """旧版本目录无指纹文件 → 视为过期（一次性重建以获得新鲜度跟踪）。"""
    import pathlib
    root = pathlib.Path(vector_store._default_vector_dir(_cfg()))
    (root / "ver0").mkdir(parents=True)
    (root / "active.json").write_text(json.dumps({"version": "ver0"}), encoding="utf-8")
    assert vector_store.has_active_index(_cfg()) is False


def test_has_active_index_no_active(fake_knowledge):
    assert vector_store.has_active_index(_cfg()) is False
