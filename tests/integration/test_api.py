"""集成测试：API 端点（P0 测试体系）。

用 FastAPI TestClient 测试 API 端点（无需启动 Web 服务）。
"""
from fastapi.testclient import TestClient

from src.web_main import app


def test_health_endpoint():
    """测试 /health 端点：返回服务状态。"""
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert response.headers.get("x-request-id")
    assert float(response.headers["x-process-time-ms"]) >= 0


def test_request_id_header_is_preserved():
    response = TestClient(app).get("/health", headers={"x-request-id": "test-request-123"})
    assert response.headers["x-request-id"] == "test-request-123"


def test_whatif_endpoint(client):
    """测试 /whatif 端点：情景分析。"""
    response = client.post("/whatif", json={
        "baseline_value": 100000,
        "scenarios": [{"name": "乐观", "change_pct": 20}],
        "metric_name": "销售额",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "report" in data





def test_admin_skills_endpoint(client):
    """测试 /admin/skills 端点：技能库。"""
    response = client.get("/admin/skills")
    assert response.status_code == 200
    data = response.json()
    assert "total" in data
    assert "success_rate" in data


def test_admin_endpoint_requires_session_and_csrf(client):
    assert TestClient(app).get("/admin/skills").status_code == 401
    del client.headers["x-csrf-token"]
    assert client.post("/admin/refresh-vectors").status_code == 403
    assert client.get("/admin/skills").status_code == 200


def test_admin_traces_endpoint(client):
    """测试 /admin/traces 端点：推理链。"""
    response = client.get("/admin/traces")
    assert response.status_code == 200
    data = response.json()
    assert "total" in data
    assert "traces" in data


def test_admin_evolve_history_endpoint(client):
    """测试 /admin/evolve-history 端点：自进化历史。"""
    response = client.get("/admin/evolve-history")
    assert response.status_code == 200
    data = response.json()
    assert "total" in data
    assert "history" in data


def test_whatif_invalid_request(client):
    """测试 /whatif 端点：无效请求（缺字段）返回 422。"""
    response = client.post("/whatif", json={"baseline_value": 100000})
    # 缺 scenarios 字段，应返回 422（验证错误）
    assert response.status_code == 422
