"""审批端点集成测试：session+CSRF 保护 + 404 + 转正生效。"""
from fastapi.testclient import TestClient

from src.web_main import app


def test_approve_endpoint_requires_session():
    bare = TestClient(app)
    assert bare.post("/admin/skills/skill-0001/approve").status_code == 401
    assert bare.get("/admin/skills/candidates").status_code == 401


def test_approve_flow_end_to_end(client, monkeypatch, tmp_path):
    # candidate 技能落库（通过公开反馈接口产生）
    monkeypatch.setattr("src.audit_store._DEFAULT_PATH", tmp_path / "ops.sqlite3")
    fb = client.post("/feedback", json={"question": "总销售额", "sql": "SELECT 1", "feedback": "like"})
    assert fb.status_code == 200, fb.text
    sid = fb.json()["skill_learning"]["skill_id"]
    assert sid

    r = client.get("/admin/skills/candidates")
    assert r.status_code == 200
    assert sid in {c["id"] for c in r.json()["candidates"]}

    ok = client.post(f"/admin/skills/{sid}/approve")
    assert ok.status_code == 200
    assert ok.json()["skill"]["status"] == "approved"

    r = client.get("/admin/skills/candidates")
    assert sid not in {c["id"] for c in r.json()["candidates"]}


def test_approve_unknown_returns_404(client):
    r = client.post("/admin/skills/skill-9999/approve")
    assert r.status_code == 404
