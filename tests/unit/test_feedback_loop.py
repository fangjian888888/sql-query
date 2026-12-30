"""用户反馈闭环（学习闭环反馈层，Spotter「使用中学习」同思路）。

like：同题沉淀（含本次 candidate）→ approved（下次同题 VQR 直接复用）；
dislike：reject 同题 approved VQR + 删 samples.json 同题样例 + 重建向量索引（防污染）。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from src import records, verified_query_store as vqs


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """VQR 存储指向临时库；样例文件指向临时 JSON；索引重建 no-op。"""
    real = records.RecordStore

    def _fake(path=None):
        return real(path=tmp_path / "ops.sqlite3")

    monkeypatch.setattr("src.records.RecordStore", _fake)
    samples = tmp_path / "samples.json"
    samples.write_text(json.dumps([
        {"question": "总销售额是多少", "sql": "SELECT SUM(1) FROM orders"},
        {"question": "各门店销售额", "sql": "SELECT store_id, SUM(1) FROM orders GROUP BY store_id"},
    ], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("src.web_main.SAMPLES_PATH", samples)
    monkeypatch.setattr("src.vector_store.refresh_vector_index", lambda config: {"rebuilt": True})
    return samples


@pytest.fixture
def client(monkeypatch):
    from src.web_main import app
    # 全局中间件对非豁免路径统一要求登录+CSRF（写操作安全底线）——测试伪造已登录身份。
    monkeypatch.setattr("src.web_main._admin_claims",
                        lambda request: {"user_id": 1, "role": "admin", "sub": "tester", "must_change_password": False})
    return TestClient(app)


def test_like_approves_deposited_vqr(client):
    v = vqs.save_vqr(question="总销售额是多少", sql="SELECT SUM(1) FROM orders",
                     model_version="v1", status="candidate")
    resp = client.post("/feedback", json={"question": "总销售额是多少", "sql": "SELECT SUM(1) FROM orders",
                                          "feedback": "like"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["learning_loop"]["vqr"] == "approved"
    assert body["vqr_candidate"]["status"] == "candidate"  # 本次写入的 candidate
    # 同题 candidate 全部转正（含本次）
    statuses = [e["status"] for e in vqs.list_vqrs()]
    assert statuses and all(s == "approved" for s in statuses)
    # 学习闭环消费端：同题提问直接复用
    assert vqs.find_vqr("总销售额是多少") is not None


def test_dislike_rejects_and_removes_sample(client, isolated):
    v = vqs.save_vqr(question="总销售额是多少", sql="SELECT SUM(1) FROM orders",
                     model_version="v1", status="approved")
    resp = client.post("/feedback", json={"question": "总销售额是多少", "sql": "SELECT SUM(1) FROM orders",
                                          "feedback": "dislike"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["learning_loop"]["vqr"] == "rejected"
    assert body["learning_loop"]["sample_removed"] is True
    assert body["learning_loop"]["index_rebuilt"] is True
    stored = [e for e in vqs.list_vqrs() if e["id"] == v["id"]][0]
    assert stored["status"] == "archived"  # reject_vqr 的终态：永不复用
    # 样例已删：同题不在，其他样例保留
    samples = json.loads(isolated.read_text(encoding="utf-8"))
    assert all(s["question"] != "总销售额是多少" for s in samples)
    assert any(s["question"] == "各门店销售额" for s in samples)
    # 被否定的 VQR 不再被复用
    assert vqs.find_vqr("总销售额是多少") is None


def test_dislike_without_deposit_is_clean_noop(client):
    resp = client.post("/feedback", json={"question": "没问过的问题", "sql": "SELECT 1",
                                          "feedback": "dislike"})
    assert resp.status_code == 200
    loop = resp.json()["learning_loop"]
    assert loop["vqr"] == "none" and loop["sample_removed"] is False
