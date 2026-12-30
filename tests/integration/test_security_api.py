from fastapi.testclient import TestClient

from src.web_main import app


def _login_as(client, username, password):
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf_token"]
    return client


def test_ask_rejects_business_without_scope_before_model_or_database(client):
    from src import admin_auth
    admin_auth.create_user("biz_sec", "password123", "business")
    _login_as(client, "biz_sec", "password123")
    response = client.post("/ask", json={"question": "总销售额"})
    assert response.status_code == 403


def test_multi_ask_rejects_business_without_scope(client):
    from src import admin_auth
    admin_auth.create_user("biz_sec2", "password123", "business")
    _login_as(client, "biz_sec2", "password123")
    response = client.post("/ask-multi", json={"question": "对比销售额"})
    assert response.status_code == 403


def test_semantic_model_endpoint_exposes_version(client):

    response = client.get("/admin/semantic-model")
    assert response.status_code == 200
    assert response.json()["version"] == "1.1.0"


def test_metrics_endpoint_is_scrapable_without_auth():
    """Prometheus 抓取 /metrics 不携带应用认证；中间件豁免它否则监控集成不可用（401）。"""
    bare = TestClient(app)
    response = bare.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers.get("content-type", "")
    # 指标正文可解析（Prometheus 文本格式至少包含一个 HELP/TYPE 或样本行）
    assert "#" in response.text or "\n" in response.text


def test_metrics_scrape_does_not_leak_admin_endpoints():
    """豁免仅限 /metrics 本身；相邻管理端点仍受保护。"""
    bare = TestClient(app)
    assert bare.get("/admin/audit").status_code == 401
    assert bare.get("/metricsadmin").status_code == 401
