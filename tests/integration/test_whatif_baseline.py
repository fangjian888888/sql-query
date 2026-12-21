"""whatif 集成：question 取真实基线 / 显式基线 / 校验失败路径。"""
from __future__ import annotations


def test_whatif_with_explicit_baseline(client):
    r = client.post("/whatif", json={
        "baseline_value": 100000,
        "scenarios": [{"name": "乐观", "change_pct": 20}],
        "metric_name": "销售额",
    })
    assert r.status_code == 200
    report = r.json()["report"]
    assert report["baseline_source"] == "manual"
    assert report["analysis"]["scenarios"][0]["new_value"] == 120000.0


def test_whatif_with_question_baseline(client, monkeypatch):
    monkeypatch.setattr("src.web_main.generate_sql_with_knowledge", lambda q, c: "SELECT SUM(pay_amount) FROM orders WHERE status=2")
    monkeypatch.setattr("src.permissions.apply_permission", lambda sql, **kw: sql)
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, cfg: [{"sales": 500000.0}])
    r = client.post("/whatif", json={
        "question": "总销售额是多少",
        "scenarios": [{"name": "增长10%", "change_pct": 10}],
    })
    assert r.status_code == 200
    report = r.json()["report"]
    assert report["baseline_source"] == "query"
    assert report["analysis"]["baseline_value"] == 500000.0
    assert report["analysis"]["metric_name"] == "总销售额是多少"  # 未显式给指标名时用问题代称


def test_whatif_question_query_empty_rejected(client, monkeypatch):
    monkeypatch.setattr("src.sql_generation.generate_sql_with_knowledge", lambda q, c: "SELECT 1")
    monkeypatch.setattr("src.permissions.apply_permission", lambda sql, **kw: sql)
    monkeypatch.setattr("src.execution.execute_sql", lambda sql, cfg: [])
    r = client.post("/whatif", json={"question": "总销售额", "scenarios": []})
    assert r.status_code == 400


def test_whatif_neither_baseline_nor_question(client):
    r = client.post("/whatif", json={"scenarios": []})
    assert r.status_code == 400
