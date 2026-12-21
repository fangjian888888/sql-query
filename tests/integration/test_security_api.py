from fastapi.testclient import TestClient

from src.web_main import app


def test_ask_rejects_unknown_role_before_model_or_database(client):
    response = client.post("/ask", json={"question": "总销售额", "role": "unknown"})
    assert response.status_code == 403


def test_ask_rejects_business_without_scope(client):
    response = client.post("/ask", json={"question": "总销售额", "role": "business"})
    assert response.status_code == 403


def test_multi_ask_rejects_business_without_scope(client):
    response = client.post("/ask-multi", json={"question": "对比销售额", "role": "business"})
    assert response.status_code == 403


def test_semantic_model_endpoint_exposes_version(client):

    response = client.get("/admin/semantic-model")
    assert response.status_code == 200
    assert response.json()["version"] == "1.1.0"
